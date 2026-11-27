# -*- coding: utf-8 -*-
"""刷单（补单）记录 Excel → SQLite ``brush_*`` 表。

职责边界：
  1. 解析 ``ResourceData/刷单数据表/yyyy-mm/*.xlsx`` 的「补单」sheet，
     只投影 5 列（日期 / 店铺 / 订单 / 金额 / 佣金），产出订单台账行；
  2. 以 ``order_no`` 为行身份做幂等 upsert，人工新增行（``is_manual=1``）
     与删除墓碑（``brush_row_tombstone``）都不会被下次导入冲掉；
  3. 把解析过程中的口径问题写成三级告警（``brush_ingest_warning``），
     供页面警示条展示——列名变体、串日期补年、付款明细对不上都走这里；
  4. 用同文件的「付款明细」sheet 交叉核对 (日期, 店铺) 的本金/佣金合计，
     这是本模块唯一的「数据真相」自动化验收。

与既有表的隔离：本模块只创建 / 写入以 ``brush_`` 开头的表，
绝不读写 ``daily_detail`` 与 ``inventory_*``；受保护表指纹直接复用
``ops_daily.protected_fingerprint``（只读引用，不改它的表清单）。
行身份、墓碑、告警与交叉核对的选型理由见 **ADR-0025**。

⚠️ 刻意**不做**「content_hash 未变就跳过解析」的门禁：``brush_ingest_log``
只作溯源记录。撤销墓碑后要靠下一次导入把数据行插回来，若按哈希跳过文件，
「撤销删除 → 下次导入恢复」这条语义就会静默失效（工单 05 的验收项，理由见 ADR-0025 决策 2）。
现有 8 个文件共 100 余行，全量重解析的代价可以忽略。

运行（仓库根）：
  python -m backend.jobs.brush_order ensure
  python -m backend.jobs.brush_order import [--months 2026-10,2026-11]
  python -m backend.jobs.brush_order list [--start 2026-11-01 --end 2026-11-30] [--shop X]
  python -m backend.jobs.brush_order warnings [--level error]
  python -m backend.jobs.brush_order guard
  python -m backend.jobs.brush_order delete --order-no 3689435012388655
  python -m backend.jobs.brush_order restore --order-no 3689435012388655
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from openpyxl import load_workbook

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.jobs import config  # noqa: E402
from backend.jobs import ops_daily  # noqa: E402

# 源目录：刷单 Excel 所在处，按 yyyy-mm 月份子目录分类
SOURCE_DIR: Path = config.BRUSH_ORDER_SOURCE_DIR

# 明细 sheet 的必备列（缺一即不是明细表）；「订单」列是明细表与付款申请单的判别器
_DETAIL_NAMES = ("日期", "店铺", "订单", "金额", "佣金")
# 列名 → 可接受的源表头写法。源表是人手工维护的，列名会漂（需求明确要求「单独提醒」）
_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "日期": ("日期",),
    "店铺": ("店铺", "店铺名称"),
    "订单": ("订单", "订单号", "单号", "订单编号"),
    "金额": ("金额", "本金"),
    "佣金": ("佣金",),
}
# 第 7 列「小计」= 金额 + 佣金，是派生值，⛔ 不投影（避免与两列不同步时不知信谁）；
# 第 1 列「序号」是展示编号，同样不入库，且**不落告警**——每份文件都有它，
# 报了只会让警示条常年长亮，真正的列名变体提醒反而被淹没。

_MONTH_DIR_RE = re.compile(r"^(\d{4})-(\d{2})$")
_CN_DATE_RE = re.compile(r"^(\d{1,2})月(\d{1,2})日$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TOTAL_TOKENS = ("合计", "总计")
_NULL_TOKENS = {"", "/", "-", "--", "—", "null", "None", "NULL"}
_TEMP_PREFIX = "~$"  # Excel 打开文件时留下的锁文件，不是数据
# Excel 日期序列号的合理区间（1909~2064 年）：越界说明单元格根本不是日期，
# 宁可告警跳过，也不要把它折算成公元 1900 年污染区间筛选
_SERIAL_MIN = 40_000
_SERIAL_MAX = 60_000
_EXCEL_EPOCH = date(1899, 12, 30)  # 含 Excel 的 1900 闰年 bug 偏移
# 交叉核对容差：金额是两位小数，多条浮点相加的累积误差远小于此值
_CROSS_TOLERANCE = 0.011


def _utcnow() -> str:
    """返回 UTC ISO 时间戳（带时区），用于 imported_at / deleted_at / created_at。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    """按块计算文件 sha256，避免大文件一次读入内存。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def schema_sql() -> str:
    """生成 4 张 ``brush_*`` 表 + 索引的 DDL（幂等）。

    Returns:
        str: 可直接交给 ``conn.executescript`` 的 SQL。
    """
    return """
CREATE TABLE IF NOT EXISTS brush_order (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL,
    date TEXT NOT NULL,
    shop TEXT NOT NULL,
    amount REAL,
    commission REAL,
    source_file TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    is_manual INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT NOT NULL,
    UNIQUE (order_no)
);
CREATE INDEX IF NOT EXISTS idx_brush_date ON brush_order(date);
CREATE INDEX IF NOT EXISTS idx_brush_shop ON brush_order(shop);

-- 删除墓碑：硬删数据行 + 登记订单号，导入时命中墓碑即跳过。
-- 只挡「同一 order_no 复活」，⛔ 不挡别的行。
CREATE TABLE IF NOT EXISTS brush_row_tombstone (
    order_no TEXT PRIMARY KEY,
    deleted_at TEXT NOT NULL
);

-- 溯源记录（不是门禁）：每个文件最后一次摄入的哈希与产出行数
CREATE TABLE IF NOT EXISTS brush_ingest_log (
    rel_path TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    rows INTEGER NOT NULL,
    skipped INTEGER NOT NULL,
    ingested_at TEXT NOT NULL
);

-- 告警落库：列名变体 / 串日期 / 交叉核对不平等口径问题，页面警示条的数据源
CREATE TABLE IF NOT EXISTS brush_ingest_warning (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT NOT NULL,
    sheet TEXT NOT NULL,
    level TEXT NOT NULL CHECK (level IN ('info', 'warn', 'error')),
    category TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def get_conn(db_path: Path | None = None) -> sqlite3.Connection:
    """打开 SQLite 连接（必要时建库文件），行按列名访问、外键开启。

    Args:
        db_path: 数据库路径；None 时用 ``config.DB_PATH``。

    Returns:
        sqlite3.Connection: 由调用方负责关闭。
    """
    target = Path(db_path) if db_path else config.DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    """幂等建表；重复调用不改动既有数据行。

    ⚠️ 必须放在 ``with conn:`` 事务**之外**调用：``executescript()`` 会隐式
    提交当前事务，塞进事务里会让「导入失败即整体回滚」的保证失效。
    """
    conn.executescript(schema_sql())
    conn.commit()


def protected_fingerprint(conn: sqlite3.Connection) -> dict[str, str | None]:
    """受保护表内容指纹——直接转发 ``ops_daily`` 的同名实现。

    复用而非重写：表清单（``daily_detail`` / ``inventory_*`` / ``ops_*``）由
    ops_daily 维护，两处各写一份必然漂移，而铁律 1「绝不让 daily_detail 减少」
    靠的就是这份指纹能被真正核对。

    Args:
        conn: 已打开的数据库连接。

    Returns:
        dict[str, str | None]: 表名 → sha256，表不存在时为 None。
    """
    return ops_daily.protected_fingerprint(conn)


def normalize_order_no(raw: Any) -> str:
    """订单号归一为纯文本。

    数字单元格必须先 ``int()`` 再 ``str()``——直接 ``str(3689435012388655.0)``
    会带 ``.0`` 尾巴，与文本单元格写的同一订单号变成两个 key，幂等 upsert 失效。

    Args:
        raw: 单元格原始值。

    Returns:
        str: 订单号文本；空值 / 占位符返回空串。
    """
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        return str(int(raw)) if raw.is_integer() else ""
    text = str(raw).strip()
    return "" if text in _NULL_TOKENS else text


def normalize_date(raw: Any, month_dir: str) -> str | None:
    """把日期单元格归一为 ``YYYY-MM-DD``；无法解析返回 None（由调用方告警）。

    串日期（``11月21日``）不带年份，年份一律取**所在目录名** ``yyyy-mm``——
    这是源表里唯一可信的年份来源，⛔ 猜系统当前年（跨年补录必然错）。

    Args:
        raw: 单元格原始值（Excel 序列号 / datetime / 文本）。
        month_dir: 文件所在月份目录名，形如 ``2026-11``。

    Returns:
        str | None: ``YYYY-MM-DD``，或 None 表示解析失败。
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, (int, float)):
        if not _SERIAL_MIN <= float(raw) <= _SERIAL_MAX:
            return None
        return (_EXCEL_EPOCH + timedelta(days=int(raw))).isoformat()
    text = str(raw).strip()
    if not text or text in _NULL_TOKENS:
        return None
    if _ISO_DATE_RE.match(text):
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    match = _CN_DATE_RE.match(text)
    if match:
        dir_match = _MONTH_DIR_RE.match(month_dir)
        if not dir_match:
            return None
        try:
            # 月份取文本、年份取目录名：源表偶尔把上月尾日写进本月目录，
            # 若连月份也用目录名，「12月31日」会被折成 11-01 而毫无线索。
            return date(
                int(dir_match.group(1)), int(match.group(1)), int(match.group(2))
            ).isoformat()
        except ValueError:
            return None
    return None


def _cell_text(raw: Any) -> str:
    """单元格转去空白文本；None → 空串。"""
    return "" if raw is None else str(raw).strip()


def _is_total_row(cells: Iterable[Any]) -> bool:
    """任一单元格文本含「合计 / 总计」即视为汇总行。

    源表的合计行写得很随意（订单列写「合计」、店铺列留空、付款明细写
    「本金合计：」），按列位置判断会漏，故整行扫描。
    """
    return any(tok in _cell_text(c) for c in cells for tok in _TOTAL_TOKENS)


def _header_map(cells: Iterable[Any]) -> tuple[dict[str, int], dict[str, str]]:
    """把一行文本映射成「规范列名 → 列下标」，并记录用了别名的列。

    ⒈ 表头行里 ``日期/店铺/佣金`` 会重复出现两次（付款明细把两组列并排放了），
    **首个出现者胜出**：数据只填在左侧那组，取到右侧就会静默读到全空。
    ⒉ 按列名投影，⛔ 按列位置——源表是手工维护的，插入一列就会让整表错位。

    Returns:
        tuple: ``(mapping, aliases)``；``aliases`` 为 规范名 → 源表头实际写法。
    """
    mapping: dict[str, int] = {}
    aliases: dict[str, str] = {}
    for idx, raw in enumerate(cells):
        text = _cell_text(raw)
        if not text:
            continue
        for canonical, accepted in _COLUMN_ALIASES.items():
            if canonical in mapping:
                continue
            if text in accepted:
                mapping[canonical] = idx
                if text != canonical:
                    aliases[canonical] = text
                break
    return mapping, aliases


def _find_detail_header(rows: list[tuple[Any, ...]]) -> tuple[int, dict[str, int], dict[str, str]] | None:
    """找「补单」明细表的表头行：同时含 日期+店铺+订单+金额+佣金。

    同一 sheet 里表头会重复出现多段（实测最多 3 段），本函数只定位首段，
    后续段在扫描数据行时按同样的判据识别并跳过。

    Returns:
        tuple | None: ``(表头行下标, 列映射, 别名)``；该 sheet 不是明细表时 None。
    """
    for idx, cells in enumerate(rows):
        mapping, aliases = _header_map(cells)
        if all(name in mapping for name in _DETAIL_NAMES):
            return idx, mapping, aliases
    return None


def _find_payment_header(rows: list[tuple[Any, ...]]) -> tuple[int, dict[str, int]] | None:
    """找「付款明细」的表头行：含 日期+店铺+金额 但**没有**订单列。

    订单列是两张表的天然判别器，⛔ 按 sheet 名硬编码——名字被改也能对上。

    Returns:
        tuple | None: ``(表头行下标, 列映射)``；该 sheet 不是付款申请单时 None。
    """
    for idx, cells in enumerate(rows):
        mapping, _ = _header_map(cells)
        if "订单" not in mapping and {"日期", "店铺", "金额"} <= set(mapping):
            return idx, mapping
    return None


def _sheet_rows(ws: Any) -> list[tuple[Any, ...]]:
    """整 sheet 读成行元组列表（明细表最多几十行，全量驻留内存无压力）。"""
    return [tuple(r) for r in ws.iter_rows(values_only=True)]


def parse_workbook(
    path: Path, month_dir: str
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """解析单个补单记录 xlsx，产出可入库行 + 告警清单。

    清洗规则（见 spec「清洗规则」）：多段重复表头逐段识别；合计行 / 空行跳过；
    第 7 列「小计」不投影；订单号与日期各自归一；列名别名照常入库但落 info 告警；
    有付款明细 sheet 时按 (日期, 店铺) 交叉核对本金与佣金合计。

    Args:
        path: xlsx 路径。
        month_dir: 所在月份目录名（``yyyy-mm``），串日期补年份的唯一依据。

    Returns:
        tuple: ``(rows, warnings)``。每 row 含 order_no/date/shop/amount/commission
        /source_file/content_hash；每 warning 含 sheet/level/category/detail。
        目录名非法或找不到明细表时返回空 rows，并带一条 error 告警。
    """
    warnings: list[dict[str, str]] = []

    def warn(sheet: str, level: str, category: str, detail: str) -> None:
        warnings.append({"sheet": sheet, "level": level, "category": category, "detail": detail})

    rel_path = f"{month_dir}/{path.name}"
    if not _MONTH_DIR_RE.match(month_dir):
        warn("-", "error", "month_dir", f"月份目录名非 yyyy-mm（{month_dir}），整个文件跳过：串日期无法补年份")
        return [], warnings

    content_hash = _sha256_file(path)
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        detail: tuple[str, list[tuple[Any, ...]], tuple[int, dict[str, int], dict[str, str]]] | None = None
        payment: tuple[str, list[tuple[Any, ...]], tuple[int, dict[str, int]]] | None = None
        for ws in workbook.worksheets:
            rows = _sheet_rows(ws)
            hit = _find_detail_header(rows)
            if hit is not None:
                if detail is not None:
                    warn(ws.title, "error", "header", f"出现第二张含订单列的明细表，只取首张 {detail[0]!r}")
                    continue
                detail = (ws.title, rows, hit)
                continue
            phit = _find_payment_header(rows)
            if phit is not None and payment is None:
                payment = (ws.title, rows, phit)
        if detail is None:
            warn("-", "error", "header", f"未找到含 {_DETAIL_NAMES} 的明细表，整个文件跳过")
            return [], warnings
        rows_out, detail_sums = _parse_detail(detail, rel_path, month_dir, content_hash, warn)
        if payment is not None:
            _cross_check(detail_sums, payment, month_dir, warn)
        else:
            warn("-", "info", "cross_check", "该文件没有付款明细 sheet，未做金额交叉核对")
    finally:
        workbook.close()
    return rows_out, warnings


def _cell(cells: tuple[Any, ...], mapping: dict[str, int], name: str) -> Any:
    """按列名取单元格值；该列在本行没写到（行比表头短）时返回 None。"""
    idx = mapping[name]
    return cells[idx] if idx < len(cells) else None


def _parse_detail(
    detail: tuple[str, list[tuple[Any, ...]], tuple[int, dict[str, int], dict[str, str]]],
    rel_path: str,
    month_dir: str,
    content_hash: str,
    warn: Callable[..., None],
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], list[float]]]:
    """把明细 sheet 扫成行；重复表头段、合计行、空行、脏行分别落告警。

    Returns:
        tuple: ``(rows, detail_sums)``。``detail_sums`` 是**已入库行**按
        ``(日期, 店铺)`` 累加的 [金额, 佣金]，交叉核对直接用它——与 rows 同源，
        ⛔ 另写一遍跳过规则（两处口径一旦漂移，交叉核对就会天天报假错）。
    """
    sheet, rows, (header_idx, mapping, aliases) = detail
    for canonical, source_name in sorted(aliases.items()):
        warn(sheet, "info", "alias", f"列名「{source_name}」按「{canonical}」列处理（已自动识别，请核对源表）")

    out: list[dict[str, Any]] = []
    detail_sums: dict[tuple[str, str], list[float]] = {}
    seen: dict[str, int] = {}
    for offset, cells in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if all(not _cell_text(c) for c in cells):
            continue
        if _find_detail_header([cells]) is not None:  # 下一段的重复表头
            continue
        excel_row = offset
        if _is_total_row(cells):
            continue
        order_no = normalize_order_no(_cell(cells, mapping, "订单"))
        if not order_no:
            warn(sheet, "warn", "row_skipped", f"第 {excel_row} 行缺订单号，已跳过")
            continue
        day = normalize_date(_cell(cells, mapping, "日期"), month_dir)
        if day is None:
            warn(sheet, "warn", "date_parse", f"第 {excel_row} 行（订单 {order_no}）日期无法解析，已跳过")
            continue
        shop = _cell_text(_cell(cells, mapping, "店铺"))
        if not shop:
            warn(sheet, "warn", "row_skipped", f"第 {excel_row} 行（订单 {order_no}）缺店铺，已跳过")
            continue
        if order_no in seen:
            warn(sheet, "warn", "duplicate", f"订单号 {order_no} 在本文件第 {seen[order_no]} 行与第 {excel_row} 行重复，只保留首行")
            continue
        seen[order_no] = excel_row
        amounts: dict[str, float | None] = {}
        for name, key in (("金额", "amount"), ("佣金", "commission")):
            raw = _cell(cells, mapping, name)
            try:
                amounts[key] = ops_daily.parse_number(raw)
            except ValueError:
                amounts[key] = None
                warn(sheet, "warn", "number_parse", f"第 {excel_row} 行（订单 {order_no}）{name}「{raw}」不是数值，按空值入库")
        bucket = detail_sums.setdefault((day, shop), [0.0, 0.0])
        bucket[0] += amounts["amount"] or 0.0
        bucket[1] += amounts["commission"] or 0.0
        out.append({
            "order_no": order_no,
            "date": day,
            "shop": shop,
            "amount": amounts["amount"],
            "commission": amounts["commission"],
            "source_file": rel_path,
            "content_hash": content_hash,
        })
    return out, detail_sums


def _payment_groups(
    rows: list[tuple[Any, ...]],
    header_idx: int,
    mapping: dict[str, int],
    month_dir: str,
) -> dict[tuple[str, str], list[float]]:
    """把付款明细聚合成 ``(日期, 店铺) → [本金合计, 佣金合计]``。"""
    sums: dict[tuple[str, str], list[float]] = {}
    for cells in rows[header_idx + 1:]:
        if all(not _cell_text(c) for c in cells) or _is_total_row(cells):
            continue
        day = normalize_date(_cell(cells, mapping, "日期"), month_dir)
        shop = _cell_text(_cell(cells, mapping, "店铺"))
        if day is None or not shop:
            continue
        bucket = sums.setdefault((day, shop), [0.0, 0.0])
        for pos, name in ((0, "金额"), (1, "佣金")):
            try:
                value = ops_daily.parse_number(_cell(cells, mapping, name))
            except ValueError:
                value = None
            if value is not None:
                bucket[pos] += value
    return sums


def _cross_check(
    detail_sums: dict[tuple[str, str], list[float]],
    payment: tuple[str, list[tuple[Any, ...]], tuple[int, dict[str, int]]],
    month_dir: str,
    warn: Callable[..., None],
) -> None:
    """补单行与付款明细逐组比对金额 / 佣金（数据真相自动化）。

    付款明细缺组**不算错**（不是所有补单都走付款申请），组值对不上才算 error——
    这类不一致意味着有人改了明细没改申请单，页面必须用红条提醒。
    """
    p_sheet, p_rows, (p_idx, p_map) = payment
    payment_sums = _payment_groups(p_rows, p_idx, p_map, month_dir)
    for (day, shop), (amount, commission) in sorted(payment_sums.items()):
        mine = detail_sums.get((day, shop))
        if mine is None:
            warn(p_sheet, "error", "cross_check", f"{day} {shop}：付款明细有申请、补单表无对应记录")
            continue
        for label, paid, recorded in (("金额", amount, mine[0]), ("佣金", commission, mine[1])):
            if abs(paid - recorded) > _CROSS_TOLERANCE:
                warn(p_sheet, "error", "cross_check",
                     f"{day} {shop}：{label} 付款明细 {paid:.2f} ≠ 补单合计 {recorded:.2f}")


def _upsert_row(conn: sqlite3.Connection, row: dict[str, Any]) -> bool:
    """写入一行；同订单号存在且未被人工修订时才更新，人工行保持不变。

    Returns:
        bool: 本次是否真的新增或改动了行（用于「本次变更行数」统计）。
    """
    columns = ("order_no", "date", "shop", "amount", "commission",
               "source_file", "content_hash", "imported_at")
    sql = (
        f"INSERT INTO brush_order ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)}) "
        "ON CONFLICT(order_no) DO UPDATE SET "
        + ", ".join(f"{c}=excluded.{c}" for c in columns if c != "order_no")
        + " WHERE brush_order.is_manual = 0 AND ("
        + " OR ".join(
            f"brush_order.{c} IS NOT excluded.{c}"
            for c in ("date", "shop", "amount", "commission", "source_file", "content_hash")
        )
        + ")"
    )
    cur = conn.execute(sql, tuple(row[c] for c in columns))
    return cur.rowcount > 0


def discover_files(
    src_dir: Path = SOURCE_DIR, months: Iterable[str] | None = None
) -> list[tuple[str, Path]]:
    """列出待导入的 xlsx，返回 ``(月份目录名, 路径)``。

    非 ``yyyy-mm`` 的目录名**照样返回**，由 ``parse_workbook`` 落 error 告警——
    静默过滤会让人以为「今天的文件没数据」，而真实原因是目录放错了。

    Args:
        src_dir: 刷单数据根目录。
        months: 形如 ``["2026-10"]`` 的月份过滤；None 表示全部。

    Returns:
        list[tuple[str, Path]]: 按目录名、文件名排序。

    Raises:
        FileNotFoundError: 源目录不存在。
    """
    if not src_dir.is_dir():
        raise FileNotFoundError(f"刷单数据目录不存在: {src_dir}")
    wanted = set(months) if months else None
    found: list[tuple[str, Path]] = []
    for month_dir in sorted(p for p in src_dir.iterdir() if p.is_dir()):
        if wanted and month_dir.name not in wanted:
            continue
        for path in sorted(month_dir.glob("*.xlsx")):
            if path.name.startswith(_TEMP_PREFIX):
                continue
            found.append((month_dir.name, path))
    return found


def import_all(
    conn: sqlite3.Connection,
    src_dir: Path = SOURCE_DIR,
    months: Iterable[str] | None = None,
    guard: bool = True,
) -> dict[str, Any]:
    """导入全部补单文件到 ``brush_order``（幂等，且受保护表零影响）。

    整个导入在一个事务内：前置拍受保护表指纹 → upsert → 后置核对，任一受保护表
    内容变化即抛错回滚。墓碑中的订单号不会被重新导入。

    Args:
        conn: 数据库连接。
        src_dir: 刷单数据根目录。
        months: 月份过滤；None 表示全部。
        guard: 是否执行受保护表前后指纹核对（临时库验证脚本可关掉）。

    Returns:
        dict: 文件数、入库行数、墓碑跳过数、本次变更数、告警计数、指纹核对结论。

    Raises:
        RuntimeError: 受保护表指纹发生变化（事务已回滚）。
        FileNotFoundError: 源目录不存在。
    """
    files = discover_files(src_dir, months)
    before = protected_fingerprint(conn) if guard else {}
    # executescript 会隐式 COMMIT，必须放在导入事务之外，否则整段导入不再原子。
    ensure_schema(conn)
    result: dict[str, Any] = {
        "files": [f"{m}/{p.name}" for m, p in files],
        "rows": 0,
        "skipped": 0,
        "changed": 0,
        "warnings": {"info": 0, "warn": 0, "error": 0},
        "protected_tables_unchanged": None,
    }
    now = _utcnow()
    with conn:
        tombstones = {r["order_no"] for r in conn.execute("SELECT order_no FROM brush_row_tombstone")}
        for month_dir, path in files:
            rel_path = f"{month_dir}/{path.name}"
            rows, warnings = parse_workbook(path, month_dir)
            content_hash = _sha256_file(path)
            # 告警按文件先删后插：同一份文件重复导入不能累积出 N 份同样的提醒
            conn.execute("DELETE FROM brush_ingest_warning WHERE rel_path = ?", (rel_path,))
            for item in warnings:
                conn.execute(
                    "INSERT INTO brush_ingest_warning(rel_path, sheet, level, category, detail, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (rel_path, item["sheet"], item["level"], item["category"], item["detail"], now),
                )
                result["warnings"][item["level"]] += 1
            skipped = 0
            changed = 0
            for row in rows:
                if row["order_no"] in tombstones:
                    skipped += 1
                    continue
                # imported_at 在写库环节补：解析函数保持无时钟，同一文件重复
                # 解析结果逐字节可比，验证脚本才不会因毫秒差抖动。
                row["imported_at"] = now
                if _upsert_row(conn, row):
                    changed += 1
            conn.execute(
                "INSERT INTO brush_ingest_log(rel_path, content_hash, rows, skipped, ingested_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(rel_path) DO UPDATE SET "
                "content_hash=excluded.content_hash, rows=excluded.rows, "
                "skipped=excluded.skipped, ingested_at=excluded.ingested_at",
                (rel_path, content_hash, len(rows), skipped, now),
            )
            result["rows"] += len(rows)
            result["skipped"] += skipped
            result["changed"] += changed
        if guard:
            after = protected_fingerprint(conn)
            if before != after:
                raise RuntimeError("受保护表内容发生变化，导入已回滚")
            result["protected_tables_unchanged"] = True
    return result


# ---- 写路径（供 CLI 与工单 05 的写端点复用） ----

def get_row(conn: sqlite3.Connection, row_id: int) -> sqlite3.Row | None:
    """按主键取一行。

    Args:
        conn: 数据库连接。
        row_id: 主键。

    Returns:
        sqlite3.Row | None: 命中行，不存在时 None。
    """
    return conn.execute("SELECT * FROM brush_order WHERE id = ?", (row_id,)).fetchone()


def find_by_order_no(conn: sqlite3.Connection, order_no: str) -> sqlite3.Row | None:
    """按订单号（行身份）取一行。

    Args:
        conn: 数据库连接。
        order_no: 订单号文本。

    Returns:
        sqlite3.Row | None: 命中行，不存在时 None。
    """
    return conn.execute("SELECT * FROM brush_order WHERE order_no = ?", (order_no,)).fetchone()


def insert_row(conn: sqlite3.Connection, payload: dict[str, Any]) -> int:
    """页面人工新增一条记录，标 ``is_manual=1`` 以免被下次导入覆盖。

    Args:
        conn: 数据库连接。
        payload: 需含 order_no / date / shop；amount / commission 可选。

    Returns:
        int: 新行 id。

    Raises:
        ValueError: 缺身份字段时抛出。
        sqlite3.IntegrityError: 订单号已存在时抛出，由调用方转 422。⚠️ 墓碑**不挡**
            人工新增（墓碑只管导入），所以「删掉后又手工加回同一个号」要由 API 层拦。
    """
    for required in ("order_no", "date", "shop"):
        if not str(payload.get(required) or "").strip():
            raise ValueError(f"缺少身份字段: {required}")
    now = _utcnow()
    row = {
        "order_no": str(payload["order_no"]).strip(),
        "date": str(payload["date"]).strip(),
        "shop": str(payload["shop"]).strip(),
        "amount": payload.get("amount"),
        "commission": payload.get("commission"),
        "source_file": "manual",
        "content_hash": "manual",
        "is_manual": 1,
        "imported_at": now,
    }
    columns = tuple(row)
    with conn:
        cur = conn.execute(
            f"INSERT INTO brush_order ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            tuple(row[c] for c in columns),
        )
    return int(cur.lastrowid)


def delete_row(
    conn: sqlite3.Connection, row_id: int | None = None, order_no: str | None = None
) -> bool:
    """删除一条记录并登记墓碑，防止下次导入把它复活。

    Args:
        conn: 数据库连接。
        row_id: 主键；给出时优先按主键定位。
        order_no: 订单号；未按主键定位时的行身份。

    Returns:
        bool: 确实删掉了行返回 True；目标不存在返回 False。

    Raises:
        ValueError: 既没给主键也没给订单号。
    """
    if row_id is not None:
        row = get_row(conn, row_id)
        if row is None:
            return False
        order_no = row["order_no"]
    elif not order_no:
        raise ValueError("删除需要 row_id 或 order_no")
    now = _utcnow()
    with conn:
        cur = conn.execute("DELETE FROM brush_order WHERE order_no = ?", (order_no,))
        if cur.rowcount:
            conn.execute(
                "INSERT INTO brush_row_tombstone(order_no, deleted_at) VALUES (?, ?) "
                "ON CONFLICT(order_no) DO UPDATE SET deleted_at = excluded.deleted_at",
                (order_no, now),
            )
    return cur.rowcount > 0


def restore_tombstone(conn: sqlite3.Connection, order_no: str) -> bool:
    """撤销删除墓碑：下次导入会把这个订单号重新写回库。

    只删墓碑，**不会立刻把数据行插回去**——恢复发生在下一次 ``import_all``，
    与 ops_daily 的 restore_row 同口径（撤销删除与重新摄入共用一条幂等路径）。

    Args:
        conn: 数据库连接。
        order_no: 订单号。

    Returns:
        bool: 确实删掉了墓碑返回 True；本来就没有墓碑返回 False。
    """
    with conn:
        cur = conn.execute("DELETE FROM brush_row_tombstone WHERE order_no = ?", (order_no,))
    return cur.rowcount > 0


# ---- 只读查询（供 CLI，API 层另有自己的聚合查询） ----

def list_rows(
    conn: sqlite3.Connection,
    start: str | None = None,
    end: str | None = None,
    shop: str | None = None,
    limit: int = 200,
) -> list[sqlite3.Row]:
    """按条件查询明细行。

    Args:
        conn: 数据库连接。
        start / end: 日期闭区间（``YYYY-MM-DD``），None 表示不限。
        shop: 店铺精确匹配。
        limit: 返回上限。

    Returns:
        list[sqlite3.Row]: 按日期、订单号排序的行。
    """
    clauses: list[str] = []
    params: list[Any] = []
    if start:
        clauses.append("date >= ?")
        params.append(start)
    if end:
        clauses.append("date <= ?")
        params.append(end)
    if shop:
        clauses.append("shop = ?")
        params.append(shop)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    return conn.execute(
        f"SELECT * FROM brush_order{where} ORDER BY date, order_no LIMIT ?", params
    ).fetchall()


def warning_rows(
    conn: sqlite3.Connection, level: str | None = None, limit: int = 200
) -> list[sqlite3.Row]:
    """按时间倒序取告警。

    Args:
        conn: 数据库连接。
        level: info / warn / error 过滤；None 表示全部。
        limit: 返回上限。

    Returns:
        list[sqlite3.Row]: 告警行。
    """
    if level:
        return conn.execute(
            "SELECT * FROM brush_ingest_warning WHERE level = ? "
            "ORDER BY id DESC LIMIT ?",
            (level, limit),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM brush_ingest_warning ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()


def _print_rows(rows: Iterable[sqlite3.Row]) -> None:
    """把查询行按 JSON 逐行打印，便于命令行与脚本消费。"""
    for row in rows:
        print(json.dumps(dict(row), ensure_ascii=False, default=str))


def _build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="刷单（补单）记录：解析入库与增删改查")
    parser.add_argument("--db", default=str(config.DB_PATH), help="SQLite 路径（默认生产库）")
    parser.add_argument("--src", default=str(SOURCE_DIR), help="刷单数据根目录")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ensure", help="幂等建 brush_* 表")

    p_import = sub.add_parser("import", help="导入补单记录 Excel")
    p_import.add_argument("--months", default="", help="逗号分隔月份，如 2026-10,2026-11")
    p_import.add_argument("--no-guard", action="store_true", help="关闭受保护表指纹核对（仅测试用）")

    p_list = sub.add_parser("list", help="查询明细行")
    p_list.add_argument("--start")
    p_list.add_argument("--end")
    p_list.add_argument("--shop")
    p_list.add_argument("--limit", type=int, default=200)

    p_warn = sub.add_parser("warnings", help="查询导入告警")
    p_warn.add_argument("--level", choices=("info", "warn", "error"))
    p_warn.add_argument("--limit", type=int, default=200)

    sub.add_parser("guard", help="打印受保护表内容指纹")

    p_delete = sub.add_parser("delete", help="删除一条记录并登记墓碑")
    p_delete.add_argument("--id", type=int)
    p_delete.add_argument("--order-no")

    p_restore = sub.add_parser("restore", help="撤销删除墓碑")
    p_restore.add_argument("--order-no", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    Args:
        argv: 参数列表；None 时取 ``sys.argv``。

    Returns:
        int: 0 成功；非 0 表示该子命令判定失败。
    """
    args = _build_parser().parse_args(argv)
    db_path = Path(args.db)
    src_dir = Path(args.src)
    months = (
        [m.strip() for m in args.months.split(",") if m.strip()]
        if hasattr(args, "months") and args.months
        else None
    )
    conn = get_conn(db_path)
    try:
        if args.command == "ensure":
            ensure_schema(conn)
            print(f"已确保 brush_* 表存在：{db_path}")
        elif args.command == "import":
            print(json.dumps(import_all(conn, src_dir, months, guard=not args.no_guard),
                             ensure_ascii=False, indent=2))
        elif args.command == "list":
            _print_rows(list_rows(conn, args.start, args.end, args.shop, args.limit))
        elif args.command == "warnings":
            _print_rows(warning_rows(conn, args.level, args.limit))
        elif args.command == "guard":
            print(json.dumps(protected_fingerprint(conn), ensure_ascii=False, indent=2))
        elif args.command == "delete":
            print(f"已删除：{delete_row(conn, args.id, args.order_no)}")
        elif args.command == "restore":
            print(f"已撤销墓碑：{restore_tombstone(conn, args.order_no)}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - CLI 需要把异常原样暴露给调度日志
        print(f"[brush_order] 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
