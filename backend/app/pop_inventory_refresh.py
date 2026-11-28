# -*- coding: utf-8 -*-
"""POP 库存手动刷新端点：只重跑 POP 摄入 + 缩略图，不碰自营库存链路。

与 pop_inventory_api.py 分离：那是纯查询模块，本模块写库（摄入快照），
分开后「哪些端点会写库」一眼可见（与 inventory_refresh.py 同一约定）。

⛔ 本端点**不带任何删除语义**：POP 快照先按 date 先删后插（ETL 内），
但不做「淘汰旧日期」——与自营的 apply=true 真删旧快照（ADR-0028）无关。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api/inventory-pop", tags=["inventory-pop"])

# 并发闸门：SQLite 单写者，本进程内挡重复点击；跨进程靠 SQLite 写锁兜底。
_REFRESH_LOCK = threading.Lock()


class PopInventoryRefreshResult(BaseModel):
    """POP 库存刷新结果（前端据此渲染状态胶囊）。"""

    ok: bool
    reason: str
    changed: bool
    files: int
    rows: int
    changed_files: int
    thumbs: int
    duration_seconds: float
    error: str = ""


@router.post("/refresh", response_model=PopInventoryRefreshResult)
def refresh_pop_inventory() -> PopInventoryRefreshResult:
    """手动刷新 POP 库存：重跑 POP 摄入 + SKU 缩略图（不碰自营）。

    摄入失败 = 整次失败（数据没更新）；缩略图失败只告警（缺图只是行里回落占位）。

    Raises:
        HTTPException: 503 —— 已有刷新在执行中。
    """
    if not _REFRESH_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="正在刷新中，请稍候")
    t_all = time.time()
    try:
        from ..jobs import inv_pics as inv_pics_mod
        from ..jobs import pop_inventory as pop_mod

        inv_result: dict[str, Any] = pop_mod.ingest_pop_inventory()
        thumb_count = 0
        try:
            thumb_count = inv_pics_mod.build_inv_thumbs()
        except Exception:  # noqa: BLE001 —— 缩略图失败只告警
            pass

        files = int(inv_result.get("files", 0))
        changed = bool(inv_result.get("changed", False))
        changed_files = int(inv_result.get("changed_files", 0))
        rows = int(inv_result.get("rows", 0))
        if files == 0:
            reason = "源目录没有 POP 库存文件，请确认已放入"
        elif not changed:
            reason = "已是最新数据，源表内容未变化"
        else:
            reason = f"已更新 {changed_files} 个文件 · {rows:,} 行"
        return PopInventoryRefreshResult(
            ok=True,
            reason=reason,
            changed=changed,
            files=files,
            rows=rows,
            changed_files=changed_files,
            thumbs=thumb_count,
            duration_seconds=round(time.time() - t_all, 3),
        )
    except Exception as e:  # noqa: BLE001 —— 摄入失败 = 整次失败
        return PopInventoryRefreshResult(
            ok=False,
            reason="POP 库存数据摄入失败",
            changed=False,
            files=0,
            rows=0,
            changed_files=0,
            thumbs=0,
            duration_seconds=round(time.time() - t_all, 3),
            error=f"{type(e).__name__}: {e}",
        )
    finally:
        _REFRESH_LOCK.release()
