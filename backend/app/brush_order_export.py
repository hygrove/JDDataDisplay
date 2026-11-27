# -*- coding: utf-8 -*-
"""刷单数据导出：一个 xlsx、三个 sheet（全部数据 / 按日期分类 / 按店铺分类）。

口径（用户 2026-11-26 拍板）：

- **全部数据**：7 列（序号 / 日期 / 店铺 / 订单号 / 金额 / 佣金 / 合计），
  按 日期 → 店铺 → 订单号 排序，表尾一行「总计」。
- **按日期分类**：日期分组头（`2026-11-03 · 12 笔`）+ 组内明细 + 组小计，表尾总计。
- **按店铺分类**：店铺分组头 + 组内明细 + 组小计，表尾总计。
- 序号在各 sheet 内从 1 连续；分组 sheet 的组间顺序与页面 `_ORDER_SQL` 一致
  （按日期 = 日期升序，按店铺 = 店名升序、组内按日期推进）。

数据语义与页面同口径：

- **合计 = 金额 + 佣金**，两者皆空才留空（与 `brushTotal` / `_total` 同一规则），
  ⛔ 不用 0 伪装「源表没填」；NULL 单元格一律留空。
- 组小计 / 总计同样「全空才留空」，不是 Excel 的 `SUM()`（它会把空格当 0，
  导出的账要能直接看出「这一组根本没填金额」）。

为什么后端生成：多 sheet xlsx 需要 openpyxl 写包结构，前端拼 CSV 做不到；
且导出必须与库内数据同口径，放在读接口同一层最容易核对（ADR-0027）。
"""
from __future__ import annotations

import io
import re
from calendar import monthrange
from itertools import groupby
from typing import Any, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# 三张 sheet 的列头与列宽（分组 sheet 复用同一套列，组头 / 小计行跨列合并）
HEADERS: tuple[str, ...] = ("序号", "日期", "店铺", "订单号", "金额", "佣金", "合计")
COL_WIDTHS: tuple[int, ...] = (7, 12, 18, 22, 13, 13, 13)

_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_YEAR_RE = re.compile(r"^(\d{4})$")

# 样式与页面同一套克制蓝：表头实心蓝白字、分组头浅蓝、小计浅灰、总计加深一档
_TITLE_FONT = Font(size=13, bold=True, color="1E3A8A")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill("solid", fgColor="2563EB")
_GROUP_FONT = Font(bold=True, color="1D4ED8")
_GROUP_FILL = PatternFill("solid", fgColor="EFF6FF")
_SUBTOTAL_FILL = PatternFill("solid", fgColor="F8FAFC")
_TOTAL_FILL = PatternFill("solid", fgColor="E2E8F0")
_BOLD = Font(bold=True)
_THIN = Side(style="thin", color="D9E2EC")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_MONEY_FORMAT = "#,##0.00"
_TEXT_FORMAT = "@"
_MONEY_COLUMNS = (5, 6, 7)


def parse_period(period: str) -> tuple[str, str, str]:
    """把导出期间解释成闭区间与展示文案。

    Args:
        period: ``YYYY-MM``（按月）或 ``YYYY``（按年）。

    Returns:
        tuple[str, str, str]: ``(起始日, 截止日, 展示文案)``；
        按月为 ``("2026-11-01", "2026-11-30", "2026-11")``，
        按年为 ``("2026-01-01", "2026-12-31", "2026年")``。

    Raises:
        ValueError: 格式非法或月份不在 01~12。

    Example:
        ```python
        parse_period("2026-02")   # ("2026-02-01", "2026-02-28", "2026-02")
        parse_period("2026")      # ("2026-01-01", "2026-12-31", "2026年")
        ```
    """
    month_match = _MONTH_RE.match(period or "")
    if month_match:
        year, month = int(month_match.group(1)), int(month_match.group(2))
        if not 1 <= month <= 12:
            raise ValueError("period 的月份必须在 01~12 之间")
        last_day = monthrange(year, month)[1]
        label = f"{year}-{month:02d}"
        return f"{label}-01", f"{label}-{last_day:02d}", label

    year_match = _YEAR_RE.match(period or "")
    if year_match:
        year = int(year_match.group(1))
        return f"{year}-01-01", f"{year}-12-31", f"{year}年"

    raise ValueError("period 只支持 YYYY-MM（按月）或 YYYY（按年）")


def filename_for(period_label: str) -> str:
    """导出文件名：``刷单数据_2026-11.xlsx`` / ``刷单数据_2026年.xlsx``。

    Args:
        period_label: :func:`parse_period` 返回的展示文案。

    Returns:
        str: 带 xlsx 后缀的文件名（不含路径）。
    """
    return f"刷单数据_{period_label}.xlsx"


def _total(amount: Any, commission: Any) -> float | None:
    """合计 = 金额 + 佣金；两者皆空才返回 None（与页面 ``brushTotal`` 同口径）。"""
    if amount is None and commission is None:
        return None
    return round((amount or 0.0) + (commission or 0.0), 2)


def _sum(rows: Sequence[Mapping[str, Any]], key: str) -> float | None:
    """列求和；全列为空时返回 None，⛔ 返回 0 伪装「有数据但金额是 0」。"""
    values = [row[key] for row in rows if row[key] is not None]
    return round(sum(values), 2) if values else None


def _write_title(ws, text: str) -> None:
    """第 1 行合并标题（含导出期间与店铺范围）。"""
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(HEADERS))
    cell = ws.cell(1, 1, text)
    cell.font = _TITLE_FONT
    cell.alignment = Alignment(vertical="center")
    ws.row_dimensions[1].height = 24


def _write_header(ws) -> None:
    """第 2 行列头与列宽（三个 sheet 共用同一套列）。"""
    for col, (name, width) in enumerate(zip(HEADERS, COL_WIDTHS), start=1):
        cell = ws.cell(2, col, name)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _BORDER
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[2].height = 20


def _write_detail_row(ws, row: int, seq: int, record: Mapping[str, Any]) -> int:
    """写一行明细，返回下一可用行号（不填 0、NULL 留空）。"""
    values = (
        seq,
        record["date"],
        record["shop"],
        record["order_no"],
        record["amount"],
        record["commission"],
        _total(record["amount"], record["commission"]),
    )
    for col, value in enumerate(values, start=1):
        cell = ws.cell(row, col, value)
        cell.border = _BORDER
        cell.alignment = Alignment(
            horizontal="center" if col == 1 else ("left" if col in (2, 3, 4) else "right"),
            vertical="center",
        )
        if col in (2, 4):
            # 日期与订单号强制文本格式：16 位订单号被 Excel 当数字会显示成科学计数
            cell.number_format = _TEXT_FORMAT
        elif col in _MONEY_COLUMNS:
            cell.number_format = _MONEY_FORMAT
    return row + 1


def _write_group_header(ws, row: int, text: str) -> None:
    """分组头行：跨 7 列合并，浅蓝底加粗。"""
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(HEADERS))
    cell = ws.cell(row, 1, text)
    cell.font = _GROUP_FONT
    for col in range(1, len(HEADERS) + 1):
        target = ws.cell(row, col)
        target.fill = _GROUP_FILL
        target.border = _BORDER
    ws.row_dimensions[row].height = 19


def _write_summary_row(
    ws,
    row: int,
    label: str,
    rows: Sequence[Mapping[str, Any]],
    fill: PatternFill,
) -> None:
    """小计 / 总计行：A:D 合并放文案，金额 / 佣金 / 合计三列求和（NULL 语义见 ``_sum``）。"""
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
    cell = ws.cell(row, 1, label)
    cell.font = _BOLD
    cell.alignment = Alignment(horizontal="right", vertical="center")
    for col in range(1, 5):
        target = ws.cell(row, col)
        target.fill = fill
        target.border = _BORDER

    amount = _sum(rows, "amount")
    commission = _sum(rows, "commission")
    for col, value in ((5, amount), (6, commission), (7, _total(amount, commission))):
        target = ws.cell(row, col, value)
        target.font = _BOLD
        target.fill = fill
        target.border = _BORDER
        target.alignment = Alignment(horizontal="right", vertical="center")
        target.number_format = _MONEY_FORMAT


def _write_detail_sheet(ws, rows: Sequence[Mapping[str, Any]], title: str) -> None:
    """Sheet 1：不分类的明细长表 + 表尾总计。"""
    _write_title(ws, title)
    _write_header(ws)
    row = 3
    for seq, record in enumerate(rows, start=1):
        row = _write_detail_row(ws, row, seq, record)
    _write_summary_row(ws, row, f"总计 · {len(rows)} 笔", rows, _TOTAL_FILL)
    ws.freeze_panes = "A3"
    # 筛选只圈明细区（不含总计行），否则按订单号筛会把总计筛成 0
    ws.auto_filter.ref = f"A2:G{row - 1}" if rows else "A2:G2"


def _write_grouped_sheet(
    ws,
    rows: Sequence[Mapping[str, Any]],
    key: str,
    title: str,
) -> None:
    """Sheet 2/3：分组头 + 明细 + 组小计，表尾总计。

    ``rows`` 必须已按「组键 + 组内次序」排好；本函数不再排序，
    保证三张 sheet 对同一批数据给出一致的组序与行序。
    """
    _write_title(ws, title)
    _write_header(ws)
    row = 3
    seq = 0
    for key_value, chunk in groupby(rows, key=lambda record: str(record[key])):
        group_rows = list(chunk)
        _write_group_header(ws, row, f"{key_value} · {len(group_rows)} 笔")
        row += 1
        for record in group_rows:
            seq += 1
            row = _write_detail_row(ws, row, seq, record)
        _write_summary_row(ws, row, f"小计 · {len(group_rows)} 笔", group_rows, _SUBTOTAL_FILL)
        row += 1
    _write_summary_row(ws, row, f"总计 · {len(rows)} 笔", rows, _TOTAL_FILL)
    ws.freeze_panes = "A3"


def build_workbook(
    rows: Sequence[Mapping[str, Any]],
    period_label: str,
    scope_label: str,
) -> bytes:
    """生成三 sheet 的 xlsx 字节流。

    Args:
        rows: 每行需含 ``date`` / ``shop`` / ``order_no`` / ``amount`` / ``commission``
            键（sqlite3.Row 与 dict 均可）；本函数内部排序，调用方不必排。
        period_label: 期间文案（如 ``2026-11`` / ``2026年``）。
        scope_label: 店铺范围文案（店名或 ``全部店铺``）。

    Returns:
        bytes: xlsx 文件内容；可直接作为 ``Response(content=...)``。

    Example:
        ```python
        data = build_workbook(rows, "2026-11", "全部店铺")
        ```
    """
    ordered = sorted(
        rows, key=lambda record: (str(record["date"]), str(record["shop"]), str(record["order_no"]))
    )
    by_shop = sorted(
        rows, key=lambda record: (str(record["shop"]), str(record["date"]), str(record["order_no"]))
    )

    wb = Workbook()
    ws_all = wb.active
    ws_all.title = "全部数据"
    _write_detail_sheet(ws_all, ordered, f"刷单数据 · {period_label} · {scope_label}")

    ws_date = wb.create_sheet("按日期分类")
    _write_grouped_sheet(ws_date, ordered, "date", f"刷单数据（按日期分类） · {period_label} · {scope_label}")

    ws_shop = wb.create_sheet("按店铺分类")
    _write_grouped_sheet(ws_shop, by_shop, "shop", f"刷单数据（按店铺分类） · {period_label} · {scope_label}")

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()