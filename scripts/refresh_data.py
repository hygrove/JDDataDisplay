# -*- coding: utf-8 -*-
"""每日数据刷新入口（跨平台核心逻辑，Windows / Linux / Docker 通用）。

为什么单独抽一个 Python 入口：
  「计划任务」是 Windows 专属概念，而「刷新数据」这件事本身与操作系统无关。
  把逻辑放在这里之后：Windows 用计划任务调它，Linux / Docker 用 cron 或 entrypoint 调它，
  命令完全一样——
      python scripts/refresh_data.py
  将来迁到 Docker 时不需要重写任何业务代码，只换调度方式即可。

迁移兼容性设计（换电脑 / 换盘符 / 换系统都成立）：
  1. 项目根 ROOT 由 __file__ 推导，绝不写死 E:\\ 之类的绝对路径；
  2. 主动把 ROOT 塞进 sys.path，保证从任意工作目录（cron 常常是 /）被唤起都能 import backend；
  3. 「找哪个 python 解释器」交给外层启动器在运行期解析，不把路径烧进计划任务里，
     这样 .venv 重建或位置变动后，定时任务依然能跑（见 refresh_daily.ps1）；
  4. 刷新接口地址走环境变量 JD_REFRESH_URL，Docker 里换 host/port 不用改代码。

职责：
  1. 调用 backend.jobs.run_batch.run_once() 跑完整批处理（Excel -> SQLite -> JSON）。
     **这一步不依赖 uvicorn 服务是否启动**，服务没起也照样把最新数据准备好；
  2. 附加环节：调用 backend.jobs.brush_order.import_all() 增量导入刷单（补单）表。
     ⚠️ 它**不属于主链**：失败只在日志里留一行 ``BRUSH FAIL``，退出码照旧由主链决定
     （理由见 `brush_ingest_step` 的 docstring）；用 `--no-brush` 可整段跳过；
  3. 可选：尽力 POST /api/refresh，仅用于让「正好在运行」的服务立刻清缓存（失败忽略）；
  4. 把结果与批处理捕获输出以 UTF-8 追加写进 logs/refresh.log。

环境变量：
  JD_REFRESH_URL            刷新接口地址，默认 http://127.0.0.1:8000/api/refresh
  JD_REFRESH_POST_TIMEOUT   尽力 POST 的超时秒数，默认 10
  JD_DB_PATH                数据库文件位置（主链与刷单环节共用）；临时库自测时指向副本，
                            ⚠️ 必须是**生产库的拷贝**，否则受保护表指纹核对没有意义

用法：
  python scripts/refresh_data.py            # 跑批 + 刷单导入 + 尽力 POST
  python scripts/refresh_data.py --no-post  # 跑批 + 刷单导入，不通知服务
  python scripts/refresh_data.py --no-brush # 只跑主链（跳过刷单附加环节）

退出码：
  0 = 成功；1 = 失败（供计划任务 / cron 判断是否报警）。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

# ROOT：项目根目录（scripts/ 的上级）。从 __file__ 推导而非写死盘符，保证换机器/换盘符可用
ROOT = Path(__file__).resolve().parents[1]

# 把根目录塞进 sys.path：cron / 计划任务唤起时当前工作目录可能是任意位置，
# 不补这一行会出现「直接跑脚本时找不到 backend 包」的经典问题
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 日志文件：与既有约定保持一致（logs/refresh.log，UTF-8 追加）
LOG_FILE = ROOT / "logs" / "refresh.log"

# 刷新接口地址与超时：均可用环境变量覆盖，便于 Docker 里换成容器名/其它端口
DEFAULT_URL = os.getenv("JD_REFRESH_URL", "http://127.0.0.1:8000/api/refresh")
DEFAULT_POST_TIMEOUT = float(os.getenv("JD_REFRESH_POST_TIMEOUT", "10"))


def log(message: str) -> None:
    """把一行日志以 UTF-8 追加写入 logs/refresh.log（目录不存在时自动创建）。

    Args:
        message: 要记录的文本（允许中文；统一 UTF-8 落盘，避免控制台编码把中文搞乱）。
    """
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{stamp} {message}\n")


def best_effort_post(url: str, timeout: float) -> str:
    """尽力 POST 刷新接口：只为让「正在运行」的服务立刻清缓存，失败不影响数据已更新。

    Args:
        url: 刷新接口完整地址（如 http://127.0.0.1:8000/api/refresh）。
        timeout: 请求超时秒数；服务没起时应当很快失败，不要拖长整个刷新。

    Returns:
        str: 一行结果描述，成功形如 "POST OK 200"，失败形如 "POST SKIP (...)"。
    """
    try:
        req = urllib.request.Request(url, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return f"POST OK {resp.status}"
    except Exception as e:  # noqa: BLE001
        # 服务没启动是**正常**情况（本脚本的定位就是不依赖服务），跳过即可
        return f"POST SKIP ({type(e).__name__}: {e})"


def brush_ingest_step() -> str:
    """夜链附加环节：导入刷单（补单）Excel 到 ``brush_*`` 表，返回一行结果文本。

    为什么失败只记日志、不改退出码：主链语义是「run_batch 失败 ⇒ 整链失败」，
    而刷单是**后加的独立模块**（自成一套 ``brush_`` 表，不参与 daily_detail）。
    若让它拖垮整链，一份放错目录名的补单表就会让运营数据/库存页一起停更，
    还会触发计划任务的误报警。⚠️ 因此这里刻意**捕获一切异常**并降级成日志，
    真实故障要看 ``BRUSH FAIL`` 这行，而不是退出码。

    Returns:
        str: 一行以 ``BRUSH `` 开头的结果文本，供 log() 落盘：
            成功 ``BRUSH OK files=… rows=… changed=…``；
            失败 ``BRUSH FAIL (…)`` / ``BRUSH SKIP (…)``（⛔ 返回空串，
            否则调用方无法区分「没跑」和「跑成 0 行」）。
    """
    try:
        from backend.jobs.brush_order import get_conn, import_all
    except Exception as e:  # noqa: BLE001 —— 依赖缺失同样只降级，不拖垮主链
        return f"BRUSH SKIP (import: {type(e).__name__}: {e})"

    conn = None
    try:
        conn = get_conn()
        r = import_all(conn)
        return (
            f"BRUSH OK files={len(r['files'])} rows={r['rows']} changed={r['changed']} "
            f"skipped={r['skipped']} warnings={r['warnings']}"
        )
    except Exception as e:  # noqa: BLE001
        return f"BRUSH FAIL ({type(e).__name__}: {e})"
    finally:
        if conn is not None:
            conn.close()


def ops_daily_daily_step() -> str:
    """夜链附加环节：导入店铺运营数据的日报（单日快照）到 ``ops_shop_daily``。

    与 brush 同理：日报是**后加的独立增量链路**（日报字段是月报的子集，按列合并，
    见 ADR-0033）。若让它拖垮整链，一个坏日报文件就会让运营数据页停更，还会触发
    计划任务的误报警。⚠️ 因此这里刻意**捕获一切异常**并降级成日志，真实故障要看
    ``OPS-DAILY-DAILY FAIL`` 这行，而不是退出码。

    Returns:
        str: 一行以 ``OPS-DAILY-DAILY `` 开头的结果文本，供 log() 落盘。
    """
    try:
        from backend.jobs.ops_daily import get_conn
        from backend.jobs.ops_daily_daily import import_daily
    except Exception as e:  # noqa: BLE001 —— 依赖缺失同样只降级，不拖垮主链
        return f"OPS-DAILY-DAILY SKIP (import: {type(e).__name__}: {e})"

    conn = None
    try:
        conn = get_conn()
        r = import_daily(conn)
        return (
            f"OPS-DAILY-DAILY OK files={len(r['files'])} rows={r['rows']} "
            f"skipped={r['skipped']} failed={r['failed']} warnings={len(r['warnings'])}"
        )
    except Exception as e:  # noqa: BLE001
        return f"OPS-DAILY-DAILY FAIL ({type(e).__name__}: {e})"
    finally:
        if conn is not None:
            conn.close()


def log_rotation_step() -> str:
    """夜链收尾：轮转 logs/*.log，只留最近 7 天。失败只记日志、不改退出码（同 brush）。

    Returns:
        str: 一行以 ``CLEAN `` 开头的结果文本：
             ``CLEAN OK deleted=… bytes=…`` / ``CLEAN FAIL (…)``。
    """
    try:
        from backend.jobs.workspace_cleanup import run as cleanup_run
    except Exception as e:  # noqa: BLE001 —— 依赖缺失同样只降级，不拖垮主链
        return f"CLEAN SKIP (import: {type(e).__name__}: {e})"
    try:
        r = cleanup_run(mode="on", logs_only=True)
        return f"CLEAN OK deleted={len(r['deleted'])} bytes={r['total_bytes']}"
    except Exception as e:  # noqa: BLE001
        return f"CLEAN FAIL ({type(e).__name__}: {e})"


def main() -> int:
    """执行一次完整刷新，返回进程退出码。

    Returns:
        int: 0 表示批处理成功；1 表示导入失败 / 批处理抛异常 / 批处理返回失败状态。
    """
    parser = argparse.ArgumentParser(description="刷新 JD 数据（跑批处理 + 可选通知服务）")
    parser.add_argument("--no-post", action="store_true", help="跳过向服务 POST 刷新通知")
    parser.add_argument("--no-brush", action="store_true", help="跳过刷单（补单）表导入附加环节")
    parser.add_argument("--no-ops-daily-daily", action="store_true", help="跳过店铺运营数据日报导入附加环节")
    parser.add_argument("--no-clean", action="store_true", help="跳过 logs 日志轮转（保留最近 7 天）")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"刷新接口地址，默认 {DEFAULT_URL}")
    parser.add_argument("--post-timeout", type=float, default=DEFAULT_POST_TIMEOUT, help="POST 超时秒数")
    args = parser.parse_args()

    log("===== refresh start =====")
    try:
        from backend.jobs.run_batch import run_once
    except Exception as e:  # noqa: BLE001
        # 典型场景：换机器后 .venv 没建 / 依赖没装。必须写日志，否则计划任务失败是哑的
        log(f"IMPORT ERROR {type(e).__name__}: {e}")
        print(f"导入 backend.jobs.run_batch 失败：{e}", file=sys.stderr)
        return 1

    # 捕获批处理自身的 print 输出：统一以 UTF-8 落盘，绕开 Windows 控制台 GBK 编码的坑
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            status = run_once()
    except Exception as e:  # noqa: BLE001
        log(f"BATCH ERROR {type(e).__name__}: {e}")
        log(buf.getvalue().strip())
        log("===== refresh end (fail) =====")
        print(f"批处理异常：{e}", file=sys.stderr)
        return 1

    ok = bool(getattr(status, "success", False))
    log("BATCH " + ("OK" if ok else "FAIL") + " "
        + json.dumps(json.loads(status.model_dump_json()), ensure_ascii=False))
    # 批处理输出可能很长，只留最后 20 行，避免日志文件无限膨胀
    tail = "\n".join(buf.getvalue().strip().splitlines()[-20:])
    if tail:
        log(f"BATCH OUTPUT:\n{tail}")

    if not args.no_brush:
        # 附加链路：放在主链之后、通知服务之前，无论 OK/FAIL/SKIP 都不影响退出码
        log(brush_ingest_step())

    if not args.no_ops_daily_daily:
        # 附加链路：店铺运营数据日报增量，同样无论 OK/FAIL/SKIP 都不影响退出码
        log(ops_daily_daily_step())

    if not args.no_post:
        log(best_effort_post(args.url, args.post_timeout))

    if not args.no_clean:
        log(log_rotation_step())

    log("===== refresh end " + ("ok" if ok else "fail") + " =====")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
