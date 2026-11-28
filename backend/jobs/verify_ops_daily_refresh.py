# -*- coding: utf-8 -*-
"""店铺运营数据**手动刷新端点**验证（独立脚本 + 自制断言，⛔ 不引入 pytest、⛔ 不碰生产库）。

运行：仓库根 ``python -m backend.jobs.verify_ops_daily_refresh``

隔离手段：在 ``import backend.*`` **之前**把 ``JD_DATA_DIR`` / ``JD_DB_PATH`` /
``JD_OPS_DAILY_DIR``（月报目录）/ ``JD_OPS_DAILY_DAILY_DIR``（日报目录）全部指向
临时目录——``config.DB_PATH`` 是导入期常量，事后改环境无效（与
``verify_brush_order_refresh.py`` 同口径）。

覆盖点：
  1. 端点注册 + ``response_model``（OpenAPI 里有 OpsDailyRefreshResult）
  2. 月报 / 日报目录都缺失 -> ``ok=false``，不抛 500
  3. 首次导入 -> 月报/日报文件数、行数、changed、data_through 正确
  4. 二次导入 -> ``changed=false`` 且 ``ops_shop_daily`` 内容哈希不变（幂等）
  5. 人工行（``is_manual=1``）不被源表覆盖
  6. 墓碑跳过 + 撤销墓碑后下一次刷新恢复
  7. 受保护表指纹全程不变
  8. 刷新锁被占用 -> 503（重复点击不排队）
  9. 坏日报文件 -> 错误落 warnings，不抛 500
 10. 刷新后 ``/meta`` 的 data_through 与库内一致
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

_TMP = tempfile.mkdtemp(prefix="ops_refresh_verify_")
os.environ["JD_DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["JD_DB_PATH"] = os.path.join(_TMP, "data", "app.db")
os.environ["JD_OPS_DAILY_DIR"] = os.path.join(_TMP, "monthly")
os.environ["JD_OPS_DAILY_DAILY_DIR"] = os.path.join(_TMP, "daily")

# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)


from fastapi.testclient import TestClient  # noqa: E402

from backend.app import ops_daily_refresh as refresh_api  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.jobs import ops_daily  # noqa: E402

BASE = "/api/ops-daily"
MONTHLY = Path(os.environ["JD_OPS_DAILY_DIR"])
DAILY = Path(os.environ["JD_OPS_DAILY_DAILY_DIR"])
SHOP = "甲店"

_passed = 0
_failed: list[str] = []


def check(desc: str, condition: bool) -> None:
    """断言并计数；写反参数（把条件当说明）会在运行期直接抛 TypeError，防假绿。"""
    global _passed
    if not isinstance(condition, bool):
        raise TypeError(f"check() 第二个参数必须是 bool，实为 {type(condition).__name__}（说明: {desc}）")
    if condition:
        _passed += 1
        print(f"  PASS  {desc}")
    else:
        _failed.append(desc)
        print(f"  FAIL  {desc}")


def _monthly_row(**overrides: str) -> dict[str, str]:
    """一份含全部 25 个源字段的月报行（19 原子 + 5 派生 + 1 冗余「日期」）。"""
    row: dict[str, str] = {
        "销售额": "1000.00", "访客数": "100", "成交人数": "10", "搜索流量": "50",
        "赔付金额": "0", "退款金额": "5.00", "退款时长": "1.50",
        "补单本金": "0", "补单佣金": "0", "补单量": "0",
        "点击量": "200", "成交额": "800.00", "花费": "60.00",
        "佣金": "20.00", "成交金额": "400.00",
        "客服咨询": "9.5", "物流履约": "9.0", "售后服务": "9.2", "商品体验": "9.1",
        "转化率": "10.00%", "客单价": "100.00", "PPC": "0.30", "ROI": "13.33", "佣金比例": "5.00%",
        "日期": "11月1日",
    }
    row.update(overrides)
    return row


def write_monthly(month: str = "2026-11", token: str = "自营") -> Path:
    """写一份月报 JSON（单店单日），返回文件路径。"""
    payload = {f"{month}店铺日常运营数据": {SHOP: {"11月01日": _monthly_row()}}}
    path = MONTHLY / f"{month}{token}店铺日常运营数据.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def write_daily(name: str, payload: dict[str, Any]) -> Path:
    """写一份日报 JSON，返回文件路径。"""
    path = DAILY / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def seed_protected() -> None:
    """建 6 张受保护表并各插一行哨兵，让「零影响」有可核对的内容。"""
    with closing(ops_daily.get_conn()) as conn:
        for table in ops_daily.PROTECTED_TABLES:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, v TEXT)")
            conn.execute(f"INSERT INTO {table}(v) VALUES (?)", (f"sentinel-{table}",))
        conn.commit()


def table_hash(table: str) -> str:
    """单表全行 sha256（独立实现，⛔ 复用被测函数的指纹）。"""
    h = hashlib.sha256()
    with closing(ops_daily.get_conn()) as conn:
        for row in conn.execute(f"SELECT * FROM {table}"):
            h.update(repr(tuple(row)).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def protected_state() -> dict[str, str]:
    """受保护表内容指纹（独立读取）。"""
    return {t: table_hash(t) for t in ops_daily.PROTECTED_TABLES}


def row_of(date: str) -> sqlite3.Row | None:
    """按日期直查数据行（单店夹具，日期即身份）。"""
    with closing(ops_daily.get_conn()) as conn:
        return conn.execute(
            "SELECT * FROM ops_shop_daily WHERE date=? AND shop=?", (date, SHOP)
        ).fetchone()


def post_refresh(client: TestClient) -> Any:
    """调用刷新端点。"""
    return client.post(f"{BASE}/refresh", json={})


def main() -> int:
    """执行全部断言，返回进程退出码。"""
    print("店铺运营数据手动刷新端点验证（临时库 + 临时源目录）\n")
    client = TestClient(app)
    seed_protected()
    protected0 = protected_state()

    print("[1] 端点与响应模型")
    spec = client.get("/openapi.json").json()
    path_spec = spec.get("paths", {}).get(f"{BASE}/refresh", {}).get("post")
    check("POST /api/ops-daily/refresh 已注册", path_spec is not None)
    schema_ref = path_spec["responses"]["200"]["content"]["application/json"]["schema"].get("$ref", "")
    check(f"声明了 response_model（{schema_ref}）", schema_ref.endswith("/OpsDailyRefreshResult"))

    print("\n[2] 月报与日报目录都缺失 -> 失败且不抛 500")
    shutil.rmtree(MONTHLY, ignore_errors=True)
    shutil.rmtree(DAILY, ignore_errors=True)
    r = post_refresh(client)
    body = r.json()
    check("两个目录都缺 -> HTTP 200 + ok=false", r.status_code == 200 and body["ok"] is False)
    check(f"原因文案点明目录不存在（{body['reason']}）", "不存在" in body["reason"])

    print("\n[3] 首次导入")
    write_monthly()
    write_daily("2026-11-02自营店铺日常运营数据.json", {
        "2026-11-02" + SHOP: {"销售额": "500.00", "访客数": "20", "成交人数": "5"}
    })
    r = post_refresh(client)
    body = r.json()
    check("刷新成功", r.status_code == 200 and body["ok"] is True)
    check(f"月报 1 份 / 日报 1 份（实际 {body['monthly_files']}/{body['daily_files']}）",
          body["monthly_files"] == 1 and body["daily_files"] == 1)
    check(f"共解析 2 行（实际 {body['rows']}）", body["rows"] == 2)
    check(f"changed=true（实际 {body['changed']}）", body["changed"] is True)
    check(f"data_through=2026-11-02（实际 {body['data_through']}）", body["data_through"] == "2026-11-02")
    check("已刷新 · 月报 1 份 · 日报 1 份", "已刷新" in body["reason"])
    check("duration_seconds >= 0", body["duration_seconds"] >= 0)
    check("两行均已入库", row_of("2026-11-01") is not None and row_of("2026-11-02") is not None)
    check("受保护表指纹零变化", protected_state() == protected0)

    print("\n[4] 幂等：再刷一次")
    hash_before = table_hash("ops_shop_daily")
    r = post_refresh(client)
    body = r.json()
    check(f"二次刷新 changed=false（实际 {body['changed']}）", body["ok"] is True and body["changed"] is False)
    check(f"结果短语报「已是最新」（{body['reason']}）", "已是最新" in body["reason"])
    check("ops_shop_daily 内容哈希不变", table_hash("ops_shop_daily") == hash_before)
    check("受保护表指纹依旧零变化", protected_state() == protected0)

    print("\n[5] 人工行不被源表覆盖")
    with closing(ops_daily.get_conn()) as conn:
        conn.execute(
            "UPDATE ops_shop_daily SET is_manual=1, sales_amount=999 WHERE date=? AND shop=?",
            ("2026-11-02", SHOP),
        )
        conn.commit()
    write_daily("2026-11-02自营店铺日常运营数据.json", {
        "2026-11-02" + SHOP: {"销售额": "501.00", "访客数": "20", "成交人数": "5"}
    })
    r = post_refresh(client)
    check("刷新成功（源变了但被人工保护挡下）", r.json()["ok"] is True)
    check("人工行销售额仍是 999（未被源 501 覆盖）",
          abs(float(row_of("2026-11-02")["sales_amount"]) - 999.0) < 1e-9)

    print("\n[6] 墓碑：删除后不复活，撤销后恢复")
    with closing(ops_daily.get_conn()) as conn:
        deleted = ops_daily.delete_row(conn, date="2026-11-01", shop=SHOP, shop_type="self")
    check("删除 11-01 行成功", deleted and row_of("2026-11-01") is None)
    r = post_refresh(client)
    check("刷新命中墓碑，不复活", r.json()["ok"] is True and row_of("2026-11-01") is None)
    with closing(ops_daily.get_conn()) as conn:
        restored = ops_daily.restore_row(conn, "2026-11-01", SHOP, "self")
    check("撤销墓碑成功", restored)
    r = post_refresh(client)
    check("撤销后下一次刷新把行插回", r.json()["changed"] is True and row_of("2026-11-01") is not None)

    print("\n[7] 并发锁：正在刷新时第二次点击 -> 503")
    got = refresh_api._REFRESH_LOCK.acquire(blocking=False)
    check("测试线程占住刷新锁", got)
    try:
        r = post_refresh(client)
        check(f"锁被占用 -> 503（实际 {r.status_code}）", r.status_code == 503)
        check("503 文案点明正在刷新", "正在刷新" in r.json().get("detail", ""))
    finally:
        refresh_api._REFRESH_LOCK.release()
    check("释放后刷新恢复 200", post_refresh(client).status_code == 200)

    print("\n[8] 坏日报文件 -> 告警而非 500")
    bad = write_daily("2026-11-03自营店铺日常运营数据.json", {"顶层键不是对象": "坏数据"})
    # 顶层键不以日期开头 -> parse 判为「键不以日期开头」逐条告警但文件不整体失败；
    # 换成真正的坏结构（JSON 里塞非法内容）更能暴露「不抛 500」。
    bad.write_text("这不是合法 JSON", encoding="utf-8")
    r = post_refresh(client)
    body = r.json()
    check("坏文件不影响整体成功", r.status_code == 200 and body["ok"] is True)
    check(f"错误落入 warnings（实际 {body['warnings']}）", body["warnings"]["error"] >= 1)
    bad.unlink()

    print("\n[9] 刷新后 /meta 与库内一致")
    meta = client.get(f"{BASE}/meta").json()
    check(f"/meta data_through 同步（{meta['data_through']}）", meta["data_through"] == "2026-11-02")
    check("/meta 有 total_rows", meta["total_rows"] == 2)
    check("受保护表指纹全程零变化", protected_state() == protected0)

    print(f"\n合计：PASS {_passed} / FAIL {len(_failed)}")
    if _failed:
        for label in _failed:
            print(f"  - {label}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001 —— 端点异常要原样暴露，不能静默吞掉
        print(f"\n脚本中止（端点未按预期响应）：{type(exc).__name__}: {exc}")
        print(f"已 PASS {_passed} 条，剩余未执行 -> 判定失败")
        code = 1
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
