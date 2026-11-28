# -*- coding: utf-8 -*-
"""POP 店铺库存 ETL：把 库存数据表/*POP*.xlsx 按列名白名单投影进 inv_pop_inventory。

设计要点（与自营 inventory.py 平行、互斥）：
- 文件识别：本模块只认文件名含 `POP` 的 xlsx；自营只认 `*自营库存明细*.xlsx`；
- 列名白名单来自 pop_inventory_metrics（唯一事实来源），ETL 与建表共用；
- 城市 = warehouse_name 前两字（当前 7 城全是 2 字地名；3 字城市会截断，
  warehouse_code 保留作未来字典映射兜底）；
- date 从文件名解析（POP 表内无日期列），不读表内字段；
- 快照表语义：按 date 先删后插（INSERT OR REPLACE + DELETE 旧 date），
  与 daily_detail 长表只增不减相反（见 ai-rules §1.5 / ADR-0030）；
- 文件级 sha256 门控，独立门控表 inv_pop_processed_file（不共用自营的）。

为什么不用 polars：POP 表是「每文件一张窄快照」，openpyxl 直读 + 列名投影最直观，
与自营 inventory.py 同一约定。
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .pop_inventory_metrics import (
    COLUMNS,
    PROCESSED_TABLE,
    TABLE_NAME,
    all_field_names,
    numeric_fields,
    source_to_field,
)

# 文件名识别：POP 表文件名含大写 "POP"（如「2026-11-27库存明细POP.xlsx」）。
POP_NAME_MARKER = "POP"


def _sha256(path: Path) -> str:
    """计算文件 sha256 十六进制串（按块读取，避免大文件一次占满内存）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_date(name: str) -> str:
    """从文件名解析快照日期：「2026-11-27库存明细POP.xlsx」→「2026-11-27」。

    认不出 YYYY-MM-DD 前缀时返回空串（由调用方跳过该文件，绝不猜日期）。
    """
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", name)
    return m.group(1) if m else ""


def _to_text(value) -> str | None:
    """文本列规整：None/空串 → None；整数值浮点去小数尾巴（避免「xxx.0」脏展示）。

    编码列（14 位数字）按文本读：若 Excel 误存为数字，转回完整字符串，
    防止丢前导零 / 科学计数法。
    """
    if value is None:
        return None
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        s = value.strip()
        return s or None
    return str(value)


def _to_num(value) -> float:
    """数值列规整：None/空串/非数字 → 0.0（数值列缺值写 0）。"""
    if value is None:
        return 0.0
    if isinstance(value, str):
        s = value.strip()
        if s == "":
            return 0.0
        try:
            return float(s)
        except ValueError:
            return 0.0
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _parse_file(path: Path) -> tuple[str, list[dict]] | None:
    """解析单个 POP xlsx：投影成 (date, 行字典列表)。

    跳过规则：锁文件、缺必需列、无数据行、date 解析失败。

    Args:
        path: xlsx 文件路径。

    Returns:
        tuple[str, list[dict]] | None: 成功返回 (date, rows)；应跳过返回 None。
    """
    import openpyxl

    try:
        # ⚠️ 必须 read_only=False：POP 表（导出工具产出的 xlsx）dimension 记录异常，
        #   read_only=True 模式依赖 dimension，会只读到 1 列（表头被截断）。
        #   自营表是规范导出、dimension 正确才敢用 read_only=True；POP 表文件仅 ~14KB，
        #   全量读入无内存压力，故此处用普通模式。
        wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    except Exception:
        return None  # 单个文件损坏不拖垮整批，跳过
    if not rows:
        return None

    header = [str(h).strip() if h is not None else "" for h in rows[0]]
    idx = {h: i for i, h in enumerate(header) if h}
    # 必需列缺失 → 不是有效 POP 表，跳过
    required = {"店铺编码", "仓库编码", "商家商品编码", "库存数量"}
    if not required.issubset(idx.keys()):
        return None

    date = _parse_date(path.name)
    if not date:
        return None

    src_map = source_to_field()
    numeric_set = set(numeric_fields())
    out: list[dict] = []
    for raw in rows[1:]:
        if raw is None or all(v is None for v in raw):
            continue  # 空行
        rec: dict = {}
        for fld, src, ctype in COLUMNS:
            if src is None:
                continue  # date / city 稍后填
            col = idx.get(src)
            if col is None or col >= len(raw):
                rec[fld] = 0.0 if ctype == "real" else None
            else:
                v = raw[col]
                rec[fld] = _to_num(v) if ctype == "real" else _to_text(v)
        rec["date"] = date
        rec["city"] = (rec.get("warehouse_name") or "")[:2]
        if not rec.get("sku") or not rec.get("shop_code"):
            continue  # 主键成分缺失，跳过
        out.append(rec)

    if not out:
        return None
    return date, out


def _replace_date_rows(date: str, rows: list[dict], key: str, h: str) -> None:
    """删除该日期旧行，重插新行，并刷新哈希（快照表语义：按 date 先删后插）。"""
    from .db import get_conn

    cols = all_field_names()
    col_sql = ", ".join(f'"{c}"' for c in cols)
    placeholders = ", ".join(["?"] * len(cols))
    data = [[r.get(c) for c in cols] for r in rows]
    conn = get_conn()
    try:
        conn.execute(f'DELETE FROM {TABLE_NAME} WHERE date=?', (date,))
        conn.executemany(
            f'INSERT OR REPLACE INTO {TABLE_NAME} ({col_sql}) VALUES ({placeholders})',
            data,
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            f'INSERT OR REPLACE INTO {PROCESSED_TABLE}(rel_path, content_hash, processed_at) VALUES (?,?,?)',
            (key, h, now),
        )
        conn.commit()
    finally:
        conn.close()


def ingest_pop_inventory(root: Path | None = None,
                         only_files: set[str] | None = None) -> dict[str, object]:
    """把 POP 库存 xlsx 增量摄入 SQLite（文件级哈希门控）。

    Args:
        root: 源目录；默认 config.INVENTORY_SOURCE_DIR（与自营同目录，靠文件名区分）。
        only_files: 只摄入这些**文件名**（集合）；None = 摄入目录里全部 POP 文件。

    Returns:
        dict[str, object]: {changed, files, rows, changed_files, reason}。
    """
    from .db import ensure_pop_inventory_schema, get_conn

    root = root or config.INVENTORY_SOURCE_DIR
    ensure_pop_inventory_schema()
    files = sorted(
        p for p in Path(root).glob("*.xlsx")
        if not p.name.startswith("~$") and POP_NAME_MARKER in p.name
    )
    if only_files is not None:
        files = [p for p in files if p.name in only_files]
    if not files:
        return {"changed": False, "files": 0, "rows": 0,
                "changed_files": 0, "reason": "no_pop_files"}

    hashes = {p.name: _sha256(p) for p in files}
    conn = get_conn()
    try:
        cur = conn.execute(f"SELECT rel_path, content_hash FROM {PROCESSED_TABLE}")
        old = {r["rel_path"]: r["content_hash"] for r in cur.fetchall()}
        has_rows = conn.execute(f"SELECT COUNT(*) AS c FROM {TABLE_NAME}").fetchone()["c"]
    finally:
        conn.close()

    total_rows = 0
    changed_files = 0
    for p in files:
        key = p.name
        if key in old and hashes[key] == old[key] and has_rows > 0:
            continue  # 哈希一致且库非空 → 跳过（增量收益点）
        parsed = _parse_file(p)
        if parsed is None:
            continue
        date, rows = parsed
        _replace_date_rows(date, rows, key, hashes[key])
        total_rows += len(rows)
        changed_files += 1

    return {
        "changed": changed_files > 0,
        "files": len(files),
        "rows": total_rows,
        "changed_files": changed_files,
        "reason": "ingested" if changed_files else "unchanged",
    }


def _main() -> int:
    """命令行入口：单独跑一次 POP 库存摄入（首次部署 / 手动刷新用）。

    用法：.venv/Scripts/python.exe -m backend.jobs.pop_inventory
    """
    result = ingest_pop_inventory()
    print(f"[pop_inventory] 结果：{result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
