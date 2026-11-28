# -*- coding: utf-8 -*-
"""店铺日常运营数据（日报 JSON）→ ``ops_shop_daily`` 每日增量导入。

职责边界：
  1. 解析日报文件（``YYYY-MM-DD(POP|自营)店铺日常运营数据.json``），把单日快照
     映射到 19 个原子列（字段口径见 ADR-0033）；
  2. **按列合并**写 ``ops_shop_daily``：日报只覆盖它实际带了的列，缺失列
     （赔付金额 / 补单本金 / 补单佣金 / 补单量，以及自营缺的分数等）保持原值——
     ⛔ 绝不整行 REPLACE，否则会把月报已写进的赔付/补单抹成 NULL（静默损坏数据）；
     ⛔ 日报里的空值/占位符（"/"、""）同样视为「没抓到」，不覆盖月报已定稿的值；
  3. 幂等去重：按文件 content_hash 跳过未变化的文件；同 key 值不变则不写；
  4. 异常记录：缺文件 / 未知字段 / 值解析失败 / 文件解析失败都记入报告，不中断整批；
  5. 受保护表（daily_detail / inventory_* 等）指纹核对，导入前后不变。

与月报模块（``ops_daily``）的关系：共用同一张 ``ops_shop_daily`` 与 ``ops_ingest_log``，
但月报是「全量基线」（整月、全 19 列），日报是「每日增量」（单日、字段子集）。
两者可任意顺序导入，结果收敛到同一份数据。

运行（仓库根）：
  python -m backend.jobs.ops_daily_daily
  python -m backend.jobs.ops_daily_daily --no-guard --dir <日报目录>
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.jobs import config  # noqa: E402
from backend.jobs.ops_daily import (  # noqa: E402
    ATOMIC_KEYS,
    SHOP_TYPE_BY_TOKEN,
    _sha256_file,
    _utcnow,
    ensure_schema,
    parse_number,
    protected_fingerprint,
)

# 源目录：日报 JSON 所在位置（当前落在 ResourceData 根，见 config 注释 / ADR-0033）。
SOURCE_DIR: Path = config.OPS_DAILY_DAILY_DIR

# 日报文件名：YYYY-MM-DD(POP|自营)店铺日常运营数据.json。与月报（YYYY-MM，无日）区分。
_DAILY_FILE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(POP|自营)店铺日常运营数据\.json$")

# 日报字段名 → 原子列 key。POP 日报用了「推广总*」前缀与「*分数」后缀，自营日报沿用
# 月报字段名；两者在此统一到同一原子列（同店同日值已逐格验证一致，见 ADR-0033）。
# 这是日报口径的唯一事实来源：改字段名只改这里，别在解析逻辑里散落硬编码。
DAILY_FIELD_TO_KEY: dict[str, str] = {
    "销售额": "sales_amount",
    "访客数": "visitors",
    "成交人数": "buyers",
    "退款金额": "refund_amount",
    "退款时长": "refund_duration",
    "搜索流量": "search_traffic",
    # 点击量：自营「点击量」/ POP「推广总点击数」
    "点击量": "promo_clicks",
    "推广总点击数": "promo_clicks",
    # 推广成交金额：自营「成交额」/ POP「推广总订单金额」
    "成交额": "promo_order_amount",
    "推广总订单金额": "promo_order_amount",
    # 花费：自营「花费」/ POP「推广总花费」
    "花费": "promo_cost",
    "推广总花费": "promo_cost",
    # JD联盟佣金：自营「佣金」/ POP「付款佣金金额」
    "佣金": "jd_union_commission",
    "付款佣金金额": "jd_union_commission",
    # JD联盟成交金额：自营「成交金额」/ POP「完成订单金额」
    "成交金额": "jd_union_order_amount",
    "完成订单金额": "jd_union_order_amount",
    # 分数：月报「客服咨询/物流履约/售后服务/商品体验」/ 日报「客服分数/…」
    "客服咨询": "service_consult_score",
    "客服分数": "service_consult_score",
    "物流履约": "logistics_score",
    "物流分数": "logistics_score",
    "售后服务": "aftersale_score",
    "售后分数": "aftersale_score",
    "商品体验": "product_experience_score",
    "商品体验分数": "product_experience_score",
}


def discover_daily_files(src_dir: Path) -> list[Path]:
    """列出符合日报命名约定的 JSON 文件。

    只认 ``YYYY-MM-DD(POP|自营)店铺日常运营数据.json``；月报（``YYYY-MM``）与其它
    json 会被自然排除（正则不同），不猜测其结构。

    Args:
        src_dir: 源目录。

    Returns:
        list[Path]: 按文件名排序的日报文件。

    Raises:
        FileNotFoundError: 源目录不存在。
    """
    if not src_dir.is_dir():
        raise FileNotFoundError(f"日报目录不存在: {src_dir}")
    return sorted(
        p for p in src_dir.glob("*.json") if _DAILY_FILE_RE.match(p.name)
    )


def parse_daily_file(path: Path) -> tuple[list[tuple[dict[str, Any], list[str]]], list[str]]:
    """解析单个日报 JSON，产出「行 + 该行实际带了的列」与告警。

    顶层键 = 日期 + 店铺名（无分隔符，如 ``"2026-11-26钻芯旗舰店"``）；日期身份由
    文件名重建（``YYYY-MM-DD``），店铺名 = 去掉 10 位日期前缀后的剩余串。

    Args:
        path: 日报 JSON 路径。

    Returns:
        tuple: ``(rows, warnings)``。每个 row 是 ``(字段字典, 实际带了的原子列 key 列表)``；
        字典含 date/shop/shop_type/source_file/content_hash/created_at/updated_at
        以及「日报带了的」那些原子列。warnings 是异常记录列表（未知字段 / 脏值 / 缺店铺名）。

    Raises:
        ValueError: 文件名、顶层结构不符合约定时抛出。
    """
    match = _DAILY_FILE_RE.match(path.name)
    if not match:
        raise ValueError(f"非日报文件名: {path.name}")
    year, month, day, token = match.group(1), match.group(2), match.group(3), match.group(4)
    date_str = f"{year}-{month}-{day}"
    shop_type = SHOP_TYPE_BY_TOKEN[token]

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name}: 顶层应为对象，实为 {type(payload).__name__}")

    content_hash = _sha256_file(path)
    now = _utcnow()
    rows: list[tuple[dict[str, Any], list[str]]] = []
    warnings: list[str] = []

    for key, raw_fields in payload.items():
        if not isinstance(raw_fields, dict):
            warnings.append(f"{path.name}/{key!r}: 条目不是对象，跳过")
            continue
        if not key.startswith(date_str):
            warnings.append(f"{path.name}/{key!r}: 键不以 {date_str} 开头，跳过")
            continue
        shop = key[len(date_str):]
        if not shop:
            warnings.append(f"{path.name}/{key!r}: 缺少店铺名，跳过")
            continue

        values: dict[str, float] = {}
        for field, value in raw_fields.items():
            atomic = DAILY_FIELD_TO_KEY.get(field)
            if atomic is None:
                # 未知字段 = 商家后台改了导出模版，必须留痕但不中断
                warnings.append(f"{path.name}/{shop}: 未知字段 {field!r}（忽略）")
                continue
            try:
                parsed = parse_number(value)
            except ValueError as exc:
                # 脏值 = 数据质量异常，留痕但视作「没抓到」，不覆盖月报已有值
                warnings.append(f"{path.name}/{shop}/{field}: {exc}（跳过，保留原值）")
                continue
            if parsed is None:
                # 空值/占位符（"/"、""）= 日报没抓到该指标。日报是「增量补录」：
                # 只填坑、只更新已知值，⛔ 绝不用空缺抹掉月报已定稿的值（ADR-0033）。
                continue
            values[atomic] = parsed

        present_keys = [k for k in ATOMIC_KEYS if k in values]
        if not present_keys:
            warnings.append(f"{path.name}/{shop}: 无任何可映射字段，跳过")
            continue

        row: dict[str, Any] = {
            "date": date_str,
            "shop": shop,
            "shop_type": shop_type,
            "source_file": path.name,
            "content_hash": content_hash,
            "created_at": now,
            "updated_at": now,
        }
        row.update(values)
        rows.append((row, present_keys))
    return rows, warnings


def _merge_daily_row(conn: sqlite3.Connection, row: dict[str, Any], present_keys: list[str]) -> None:
    """按列合并写入一行：只更新日报带了的列，缺失列保持原值。

    与月报 ``_upsert_row`` 的区别只在一处：``UPDATE SET`` 与变化判定里只含
    ``present_keys`` 那几列，⛔ 不把缺失列（赔付/补单）置回 NULL。``is_manual=0``
    守卫、``IS NOT`` 变化判定、``created_at`` 只在首次插入写，均与月报同源。
    """
    cols = ("date", "shop", "shop_type") + tuple(present_keys) + (
        "source_file", "content_hash", "created_at", "updated_at",
    )
    update_cols = [c for c in cols if c not in ("date", "shop", "shop_type", "created_at")]
    set_sql = ", ".join(f"{c}=excluded.{c}" for c in update_cols)
    # IS NOT 是 NULL 安全比较：只当「带了的列或来源真的变了」才更新，避免无谓写。
    compare_cols = tuple(present_keys) + ("source_file", "content_hash")
    changed_sql = " OR ".join(
        f"ops_shop_daily.{c} IS NOT excluded.{c}" for c in compare_cols
    )
    sql = (
        f"INSERT INTO ops_shop_daily ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
        f"ON CONFLICT(date, shop, shop_type) DO UPDATE SET {set_sql} "
        f"WHERE ops_shop_daily.is_manual = 0 AND ({changed_sql})"
    )
    conn.execute(sql, tuple(row[c] for c in cols))


def import_daily(
    conn: sqlite3.Connection,
    src_dir: Path = SOURCE_DIR,
    guard: bool = True,
) -> dict[str, Any]:
    """导入日报文件到 ``ops_shop_daily``（幂等、按列合并、受保护表零影响）。

    整个导入在一个事务内完成：前置拍受保护表指纹 → 逐文件 parse + merge → 后置核对，
    任一受保护表内容变化就抛错回滚。删除墓碑中的 key 不会被重新导入；单文件解析失败
    只记报告、不中断整批。

    Args:
        conn: 数据库连接。
        src_dir: 日报目录。
        guard: 是否执行受保护表前后指纹核对（临时库自测可关掉）。

    Returns:
        dict: 文件数、写入行数、跳过文件数、失败文件数、告警列表、指纹核对结论。

    Raises:
        RuntimeError: 受保护表指纹发生变化时抛出（事务已回滚）。
    """
    files = discover_daily_files(src_dir)
    before = protected_fingerprint(conn) if guard else {}
    # executescript 会隐式 COMMIT，必须放在导入事务之外，否则整段导入不再原子。
    ensure_schema(conn)
    total: dict[str, Any] = {
        "files": [p.name for p in files],
        "rows": 0,
        "skipped": 0,
        "failed": 0,
        "warnings": [],
        "protected_tables_unchanged": None,
    }
    with conn:
        tombstones = {
            (r["date"], r["shop"], r["shop_type"])
            for r in conn.execute("SELECT date, shop, shop_type FROM ops_row_tombstone")
        }
        for path in files:
            content_hash = _sha256_file(path)
            prev = conn.execute(
                "SELECT content_hash FROM ops_ingest_log WHERE rel_path = ?", (path.name,)
            ).fetchone()
            if prev is not None and prev["content_hash"] == content_hash:
                total["skipped"] += 1
                continue
            try:
                rows, warnings = parse_daily_file(path)
            except ValueError as exc:
                total["failed"] += 1
                total["warnings"].append(f"{path.name}: {exc}（跳过该文件）")
                continue
            inserted = 0
            for row, present_keys in rows:
                key = (row["date"], row["shop"], row["shop_type"])
                if key in tombstones:
                    continue
                _merge_daily_row(conn, row, present_keys)
                inserted += 1
            conn.execute(
                "INSERT INTO ops_ingest_log(rel_path, content_hash, rows, ingested_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(rel_path) DO UPDATE SET "
                "content_hash=excluded.content_hash, rows=excluded.rows, "
                "ingested_at=excluded.ingested_at",
                (path.name, content_hash, inserted, _utcnow()),
            )
            total["warnings"].extend(warnings)
            total["rows"] += inserted
        if guard:
            after = protected_fingerprint(conn)
            if before != after:
                raise RuntimeError("受保护表内容发生变化，导入已回滚")
            total["protected_tables_unchanged"] = True
    return total


def _print_report(total: dict[str, Any]) -> None:
    """把导入报告以可读文本打到 stdout（供 CLI 与人工排障）。"""
    print(f"文件 {len(total['files'])} 个：{', '.join(total['files']) or '(无)'}")
    print(f"写入行 {total['rows']} · 跳过 {total['skipped']}（内容未变）· 失败 {total['failed']}")
    if total["warnings"]:
        print(f"异常记录 {len(total['warnings'])} 条：")
        for w in total["warnings"]:
            print(f"  - {w}")
    if total["protected_tables_unchanged"] is not None:
        print(f"受保护表零影响：{total['protected_tables_unchanged']}")


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：执行一次日报导入并打印报告。

    Returns:
        int: 0 成功；1 受保护表被写入或源目录不存在。
    """
    parser = argparse.ArgumentParser(description="店铺日常运营数据（日报）增量导入")
    parser.add_argument("--dir", type=Path, default=SOURCE_DIR, help="日报目录")
    parser.add_argument("--no-guard", action="store_true", help="跳过受保护表指纹核对")
    args = parser.parse_args(argv)

    conn = None
    try:
        conn = sqlite3.connect(str(config.DB_PATH))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        total = import_daily(conn, args.dir, guard=not args.no_guard)
    except Exception as exc:  # noqa: BLE001 —— CLI 兜底，给出可读错误并返回非 0
        print(f"导入失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()
    _print_report(total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
