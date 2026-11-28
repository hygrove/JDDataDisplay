# -*- coding: utf-8 -*-
"""店铺运营数据手动刷新端点：重读月报目录 + 日报目录并幂等导入。

为什么单独一个文件（而不是塞进 ``ops_daily_api.py``）：
``ops_daily_api.py`` 是**纯查询**模块，本模块会写 ``ops_shop_daily`` / ``ops_ingest_log``，
混进去会让「哪些端点会写库」的边界失守（与 ``inventory_refresh.py`` /
``brush_order_refresh.py`` 同一条约定）。

与 ``POST /api/refresh`` 的区别：
后者走 ``run_batch.run_once()``，会连带重跑 POP 明细 / 库存 / 缩略图等整条批处理，
耗时数十秒；运营数据页只需要重读自己的两个源目录。本端点只调
``ops_daily.import_monthly()`` + ``ops_daily_daily.import_daily()``，与夜链的
日报增量环节**共用同一对导入函数**，口径不漂移（ADR-0033）。

导入顺序：**先月报、后日报**。月报是「全量基线」（整月、全 19 列），日报是
「每日增量」（单日、字段子集，空值不覆盖）。先月报回填漏抓字段、后日报补最新天；
两者按列合并收敛到同一份数据（月报/日报可任意顺序导入，见 ADR-0033）。

数据安全：
- 两个导入函数都幂等，命中墓碑的行跳过，``is_manual=1`` 的人工行不被覆盖；
  受保护表（``daily_detail`` / ``inventory_*`` / ``erp_map`` 等）前后指纹核对，
  变化即整体回滚。
- ⚠️ 只 upsert 当前文件夹里的文件：**从文件夹删掉某份文件不会删掉库里对应的行**。
  台账行的删除入口仍是页面编辑（软删 + 登记墓碑），别把「刷新」当「同步删除」。

并发：
- 两个导入是同步阻塞调用（当前数据量下秒级），FastAPI 的 ``def`` 端点会放进
  线程池执行，不阻塞事件循环。
- 进程内用非阻塞锁挡住重复点击，第二次立刻 503「正在刷新中」，不排队；
  跨进程（与夜链撞车）挡不住，靠 SQLite 写锁与夜链容错兜底
  （与 ``inventory_refresh.py`` 同口径）。
"""
from __future__ import annotations

import hashlib
import threading
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api/ops-daily", tags=["ops-daily"])

# 进程内并发闸门：SQLite 单写者模型，重复点击时第二个请求直接 503，不排成队。
_REFRESH_LOCK = threading.Lock()


class OpsDailyRefreshResult(BaseModel):
    """运营数据刷新结果（前端据此渲染状态胶囊）。

    Fields:
        ok: 是否整体成功。两个源目录都缺失或导入抛错时为 False；源文件没变化仍算成功。
        reason: 结果短语，供前端直接显示（"已刷新 · 月报 N 份 · 日报 M 份" / "已是最新…"）。
        monthly_files: 本次探测到的月报源文件数。
        daily_files: 本次探测到的日报源文件数。
        rows: 本次解析出的数据行数（月报 + 日报，含墓碑跳过与未变更行）。
        changed: ``ops_shop_daily`` 内容是否真的变了（指纹比对；False = 源未变化）。
        skipped: 日报中因 content_hash 未变而跳过的文件数。
        warnings: 按级告警计数（info / warn / error）。
        data_through: 刷新后库内最近有数据日，供前端更新日期控件上界。
        last_ingested_at: 刷新后库内最后一次导入时间。
        duration_seconds: 本次刷新耗时（秒）。
        error: 失败原因；成功时为空串。
    """

    ok: bool
    reason: str
    monthly_files: int
    daily_files: int
    rows: int
    changed: bool
    skipped: int
    warnings: dict[str, int]
    data_through: Optional[str] = None
    last_ingested_at: Optional[str] = None
    duration_seconds: float
    error: str = ""


def _ops_fingerprint(conn: Any) -> str:
    """给 ``ops_shop_daily`` 拍内容指纹，用于判定「这次刷新到底改没改数据」。

    导入函数只返回「处理了多少行」（幂等场景下每次都是全量行数），不返回
    「实际改了几行」，所以不能拿 ``rows`` 判断有没有变化——用表内容指纹前后比对，
    与受保护表指纹核对同一套路（见 ``ops_daily.protected_fingerprint``）。

    Args:
        conn: 已打开的 SQLite 连接。

    Returns:
        str: 表内容 sha256；表不存在时返回空串（空串间相等 ⇒ 视为「没变」）。
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_shop_daily'"
    ).fetchone()
    if not exists:
        return ""
    rows = conn.execute(
        "SELECT * FROM ops_shop_daily ORDER BY date, shop, shop_type"
    ).fetchall()
    return hashlib.sha256(repr([tuple(r) for r in rows]).encode("utf-8")).hexdigest()


def _bounds(conn: Any) -> tuple[Optional[str], Optional[str]]:
    """读刷新后的数据上界与最后一次导入时间（库为空时均为 None）。

    Args:
        conn: 已打开的 SQLite 连接。

    Returns:
        tuple[Optional[str], Optional[str]]: ``(data_through, last_ingested_at)``。
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_shop_daily'"
    ).fetchone()
    if not exists:
        return None, None
    row = conn.execute("SELECT MAX(date) AS d_through FROM ops_shop_daily").fetchone()
    data_through = row["d_through"] if row else None
    log_row = conn.execute("SELECT MAX(ingested_at) AS last_at FROM ops_ingest_log").fetchone()
    last_at = log_row["last_at"] if log_row else None
    return data_through, last_at


def _run_refresh() -> dict[str, Any]:
    """执行一次月报 + 日报重导入，返回结果字典（不抛异常）。

    ⚠️ 重依赖（json / openpyxl 等）由 ``ops_daily`` / ``ops_daily_daily`` 模块
    延迟带入，本模块顶层不 import，保持「仅启动 API 服务」不加载批处理依赖链
    （与 ``/api/refresh``、``brush_order_refresh`` 同一约定）。

    月报 / 日报目录各自独立容错：某一目录缺失时跳过它、仍跑另一个，只有**两个
    都缺失**才判失败；单文件解析失败只记 warnings、不中断整批（由导入函数保证）。

    Returns:
        dict[str, Any]: 字段与 ``OpsDailyRefreshResult`` 一致。
    """
    from ..jobs import ops_daily, ops_daily_daily

    t0 = time.time()
    conn = None
    monthly_files = 0
    monthly_rows = 0
    daily_files = 0
    daily_rows = 0
    daily_skipped = 0
    warn_count = 0
    error_files = 0
    monthly_missing = False
    daily_missing = False
    try:
        conn = ops_daily.get_conn()
        before = _ops_fingerprint(conn)

        try:
            m = ops_daily.import_monthly(conn)
            monthly_files = len(m["files"])
            monthly_rows = int(m["rows"])
        except FileNotFoundError:
            monthly_missing = True  # 月报目录不存在：跳过月报，只跑日报

        try:
            d = ops_daily_daily.import_daily(conn)
            daily_files = len(d["files"])
            daily_rows = int(d["rows"])
            daily_skipped = int(d["skipped"])
            warn_count = len(d["warnings"])
            error_files = int(d["failed"])
        except FileNotFoundError:
            daily_missing = True  # 日报目录不存在：跳过日报，只跑月报

        changed = before != _ops_fingerprint(conn)
        data_through, last_at = _bounds(conn)
        total_files = monthly_files + daily_files

        if monthly_missing and daily_missing:
            ok = False
            reason = "运营数据源目录不存在（月报与日报目录均未找到）"
        elif total_files == 0:
            ok = True
            reason = "源目录没有运营数据文件，请确认月报与日报文件已就位"
        elif not changed:
            ok = True
            reason = "已是最新数据，源文件未变化"
        else:
            ok = True
            reason = f"已刷新 · 月报 {monthly_files} 份 · 日报 {daily_files} 份"
        return {
            "ok": ok,
            "reason": reason,
            "monthly_files": monthly_files,
            "daily_files": daily_files,
            "rows": monthly_rows + daily_rows,
            "changed": changed,
            "skipped": daily_skipped,
            "warnings": {"info": 0, "warn": warn_count, "error": error_files},
            "data_through": data_through,
            "last_ingested_at": last_at,
            "duration_seconds": round(time.time() - t0, 3),
            "error": "",
        }
    except Exception as e:  # noqa: BLE001 —— 失败原因必须原样回给页面，不能静默
        return {
            "ok": False,
            "reason": "运营数据导入失败",
            "monthly_files": monthly_files,
            "daily_files": daily_files,
            "rows": 0,
            "changed": False,
            "skipped": 0,
            "warnings": {"info": 0, "warn": 0, "error": 0},
            "data_through": None,
            "last_ingested_at": None,
            "duration_seconds": round(time.time() - t0, 3),
            "error": f"{type(e).__name__}: {e}",
        }
    finally:
        if conn is not None:
            conn.close()


@router.post("/refresh", response_model=OpsDailyRefreshResult)
def refresh_ops_daily() -> OpsDailyRefreshResult:
    """手动刷新运营数据：重读月报 + 日报目录并幂等导入（**不跑 POP / 库存链路**）。

    Returns:
        OpsDailyRefreshResult: 刷新结果。``ok=False`` 表示两个源目录都缺失或导入失败，
            数据没有更新；``changed=False`` 且 ``ok=True`` 表示源文件没变化（秒回）。

    Raises:
        HTTPException: 503 —— 已有刷新在执行中（前端提示"正在刷新中"）。

    Example:
        POST /api/ops-daily/refresh
        -> {"ok": true, "reason": "已刷新 · 月报 2 份 · 日报 2 份", ...}
    """
    if not _REFRESH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="正在刷新中，请稍候")
    try:
        return OpsDailyRefreshResult(**_run_refresh())
    finally:
        _REFRESH_LOCK.release()
