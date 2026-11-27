# -*- coding: utf-8 -*-
"""刷单数据手动刷新端点：重新读取 ``ResourceData/刷单数据表/yyyy-mm/*.xlsx`` 并入库。

为什么单独一个文件（而不是塞进 ``brush_order_api.py``）：
``brush_order_api.py`` 是**纯查询**模块，本模块会写 ``brush_*`` 表，混进去会让
「哪些端点会写库」的边界失守（与 ``inventory_refresh.py`` 同一条约定）。

与 ``POST /api/refresh`` 的区别：
后者走 ``run_batch.run_once()``，会连带重跑 POP 明细 / 库存 / 缩略图等整条批处理，
耗时数十秒；刷单页只需要重读自己的文件夹。本端点只调 ``brush_order.import_all()``，
与夜链的刷单附加环节**共用同一个导入函数**，口径不漂移。

数据安全：
- ``import_all`` 幂等；命中墓碑的订单号跳过，``is_manual=1`` 的人工行不被覆盖，
  受保护表（``daily_detail`` / ``inventory_*`` / ``ops_*`` / ``erp_map`` 等）
  前后指纹核对，变化即整体回滚。
- ⚠️ 只 upsert 当前文件夹里的文件：**从文件夹删掉某份文件不会删掉库里对应的行**。
  台账行的删除入口仍是页面操作列（硬删 + 登记墓碑），别把「刷新」当「同步删除」。

并发：
- ``import_all`` 是同步阻塞调用（当前数据量下秒级），FastAPI 的 ``def`` 端点会放进
  线程池执行，不阻塞事件循环。
- 进程内用非阻塞锁挡住重复点击，第二次立刻 503「正在刷新中」，不排队；
  跨进程（与 23:15 计划任务撞车）挡不住，靠 SQLite 写锁与夜链容错兜底
  （与 ``inventory_refresh.py`` 同口径）。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api/brush-order", tags=["brush-order"])

# 进程内并发闸门：SQLite 单写者模型，重复点击时第二个请求直接 503，不排成队。
_REFRESH_LOCK = threading.Lock()


class BrushRefreshResult(BaseModel):
    """刷单刷新结果（前端据此渲染状态胶囊）。

    Fields:
        ok: 是否整体成功。目录不存在 / 解析导入抛错时为 False；源文件没变化仍算成功。
        reason: 结果短语，供前端直接显示（"已是最新数据…" / "已更新 N 行…"）。
        files: 本次探测到的刷单源文件数。
        rows: 本次解析出的数据行数（含墓碑跳过与未变更行）。
        changed: 本次真正新增或改动的行数（0 = 文件夹内容未变化）。
        skipped: 命中删除墓碑而跳过的行数。
        warnings: 按级告警计数（info / warn / error）。
        data_through: 刷新后库内最近有数据日，供前端更新日期控件上界。
        last_ingested_at: 刷新后库内最后一次导入时间。
        duration_seconds: 本次刷新耗时（秒）。
        error: 失败原因；成功时为空串。
    """

    ok: bool
    reason: str
    files: int
    rows: int
    changed: int
    skipped: int
    warnings: dict[str, int]
    data_through: Optional[str] = None
    last_ingested_at: Optional[str] = None
    duration_seconds: float
    error: str = ""


def _bounds(conn: Any) -> tuple[Optional[str], Optional[str]]:
    """读刷新后的数据上界与最后一次导入时间（库为空时均为 None）。

    Args:
        conn: 已打开的 SQLite 连接。

    Returns:
        tuple[Optional[str], Optional[str]]: ``(data_through, last_ingested_at)``。
    """
    row = conn.execute("SELECT MAX(date) AS d_through FROM brush_order").fetchone()
    data_through = row["d_through"] if row else None
    log_row = conn.execute("SELECT MAX(ingested_at) AS last_at FROM brush_ingest_log").fetchone()
    last_at = log_row["last_at"] if log_row else None
    return data_through, last_at


def _run_refresh() -> dict[str, Any]:
    """执行一次刷单文件夹重导入，返回结果字典（不抛异常）。

    ⚠️ 重依赖（openpyxl）由 ``brush_order`` 模块延迟带入，本模块顶层不 import，
    保持「仅启动 API 服务」不加载批处理依赖链（与 ``/api/refresh`` 同一约定）。

    Returns:
        dict[str, Any]: 字段与 ``BrushRefreshResult`` 一致。
    """
    from ..jobs import brush_order

    t0 = time.time()
    conn = None
    try:
        conn = brush_order.get_conn()
        result = brush_order.import_all(conn)
        data_through, last_at = _bounds(conn)
        files = len(result["files"])
        rows = int(result["rows"])
        changed = int(result["changed"])
        skipped = int(result["skipped"])
        warnings = {k: int(v) for k, v in result["warnings"].items()}
        if files == 0:
            reason = "源目录没有刷单文件，请确认已放入 yyyy-mm 目录"
        elif changed == 0:
            reason = "已是最新数据，文件夹内容未变化"
        else:
            reason = f"已更新 {changed} 行 · 共 {files} 份文件"
        return {
            "ok": True,
            "reason": reason,
            "files": files,
            "rows": rows,
            "changed": changed,
            "skipped": skipped,
            "warnings": warnings,
            "data_through": data_through,
            "last_ingested_at": last_at,
            "duration_seconds": round(time.time() - t0, 3),
            "error": "",
        }
    except FileNotFoundError as e:
        return {
            "ok": False,
            "reason": "刷单数据目录不存在",
            "files": 0,
            "rows": 0,
            "changed": 0,
            "skipped": 0,
            "warnings": {"info": 0, "warn": 0, "error": 0},
            "data_through": None,
            "last_ingested_at": None,
            "duration_seconds": round(time.time() - t0, 3),
            "error": str(e),
        }
    except Exception as e:  # noqa: BLE001 —— 失败原因必须原样回给页面，不能静默
        return {
            "ok": False,
            "reason": "刷单数据导入失败",
            "files": 0,
            "rows": 0,
            "changed": 0,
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


@router.post("/refresh", response_model=BrushRefreshResult)
def refresh_brush_order() -> BrushRefreshResult:
    """手动刷新刷单数据：重新读取源文件夹并幂等导入（**不跑 POP / 库存链路**）。

    Returns:
        BrushRefreshResult: 刷新结果。``ok=False`` 表示目录缺失或导入失败，
            数据没有更新；``changed=0`` 且 ``ok=True`` 表示源表没变化（秒回）。

    Raises:
        HTTPException: 503 —— 已有刷新在执行中（前端提示"正在刷新中"）。

    Example:
        POST /api/brush-order/refresh
        -> {"ok": true, "reason": "已更新 3 行 · 共 8 份文件", ...}
    """
    if not _REFRESH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="正在刷新中，请稍候")
    try:
        return BrushRefreshResult(**_run_refresh())
    finally:
        _REFRESH_LOCK.release()