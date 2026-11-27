# -*- coding: utf-8 -*-
"""店铺运营数据导出：与页面指标矩阵**同构**的 xlsx（双层分组表头 + 单位）。

口径（2026-11-26 用户拍板，ADR-0029）：

- 表头结构与页面一致：第 1 行六组业务域（合并横跨本组列），第 2 行
  「指标名 + 小字单位」；日期 / 店铺 / 类型三列纵向合并。
- 类型列显示中文（``self`` → 自营、``pop`` → POP），未知类型原样回显。
- 数值写**真数字**并配 Excel 数字格式：显示带千分位，底层仍可求和 / 透视；
  真实 0 显示 ``0``，缺失（NULL / 分母为 0）写 ``--``，与页面 NULL/0 分离一致。
- 派生列表头带单元格批注（中文公式），补上页面 tooltip 在文件里丢失的信息。
- 列与分组**由前端下发**（``layout``）：六组业务域是前端视图层配置（SSOT），
  后端只按入参渲染，⛔ 不复制一份分组常量。

为什么不前端拼 CSV：双层合并表头与「千分位显示 + 数值可计算」无法在 CSV 中
同时成立；服务端 openpyxl 是既有依赖（ADR-0027 刷单导出同模式），⛔ 新增依赖。
"""
from __future__ import annotations

import io
import json
from typing import Any, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

XLSX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

# layout 是前端视图配置的序列化结果，给足余量即可；超长直接 400，不静默截断。
_MAX_LAYOUT_CHARS = 8000
_MAX_GROUPS = 32
_MAX_TITLE_LEN = 40

FIXED_HEADERS: tuple[str, ...] = ("日期", "店铺", "类型")
FIXED_WIDTHS: tuple[int, ...] = (12, 22, 8)
SHOP_TYPE_LABELS: dict[str, str] = {"self": "自营", "pop": "POP"}

_HEADER_FONT = Font(bold=True, color="1E3A8A")
_HEADER_FILL = PatternFill("solid", fgColor="DBEAFE")
_GROUP_FONT = Font(bold=True, color="1D4ED8")
_GROUP_FILL = PatternFill("solid", fgColor="EFF6FF")
_ZEBRA_FILL = PatternFill("solid", fgColor="F8FAFC")
_MISSING_FONT = Font(color="94A3B8")
_THIN = Side(style="thin", color="D9E2EC")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_TEXT_FORMAT = "@"
_NUM_FMT_2 = "#,##0.00;-#,##0.00;0"
_NUM_FMT_0 = "#,##0;-#,##0;0"
_NUM_FMT_PCT = "#,##0.00%;-#,##0.00%;0"
_COMMENT_AUTHOR = "运营指标字典"


def shop_type_label(value: str) -> str:
    """把库内 ``shop_type`` 原码翻成页面同款中文；未知类型原样回显。

    Args:
        value: 库内类型码（``self`` / ``pop`` / 将来的新类型）。

    Returns:
        str: 中文标签；未登记的类型返回原值（与前端 ``shopTypeLabel`` 同规则）。
    """
    return SHOP_TYPE_LABELS.get(value, value)


def metric_number_format(unit: str, precision: int) -> str:
    """指标单元格的 Excel 数字格式：千分位 + 页面同款的「0 显示 0」。

    Args:
        unit: 字典单位；``%`` 走百分比格式。
        precision: 小数位（由 ``_precision_for`` 算出：人/次/单为 0，其余 2）。

    Returns:
        str: 形如 ``#,##0.00;-#,##0.00;0`` 的三段格式（正 / 负 / 零）。
    """
    if unit == "%":
        return _NUM_FMT_PCT
    return _NUM_FMT_2 if precision > 0 else _NUM_FMT_0


def parse_layout(
    raw: str, metrics: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """解析并校验前端下发的分组布局。

    ``raw`` 形如 ``[{"title": "店铺核心数据", "keys": ["sales_amount", ...]}]``，
    顺序即页面列序。未知 / 重复指标按以下规则处理：**未知 key 直接报错**
    （静默丢列会让导出与页面错位）；重复 key 只保留首次出现，避免同列两遍。

    Args:
        raw: 查询参数 ``layout`` 的原始字符串（JSON 数组）。
        metrics: ``ops_metric_dict`` 全量字典行，用于校验 key 是否合法。

    Returns:
        list[dict]: ``[{title, keys}]``；空组被丢弃，保持组序与组内列序。

    Raises:
        ValueError: JSON 非法 / 结构不符 / 未知指标 / 无有效指标 / 超长。
    """
    if len(raw) > _MAX_LAYOUT_CHARS:
        raise ValueError("layout 过长，请减少勾选列")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("layout 必须是 JSON 数组") from exc
    if not isinstance(data, list) or not data:
        raise ValueError("layout 不能为空")
    if len(data) > _MAX_GROUPS:
        raise ValueError("layout 分组过多")

    valid_keys = {str(m["metric_key"]) for m in metrics}
    seen: set[str] = set()
    groups: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("layout 每项必须是 {title, keys}")
        title = item.get("title")
        keys = item.get("keys")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("layout 分组缺少 title")
        title = title.strip()
        if len(title) > _MAX_TITLE_LEN:
            raise ValueError(f"layout 分组名过长：{title}")
        if not isinstance(keys, list):
            raise ValueError(f"layout 分组 {title} 的 keys 必须是数组")
        picked: list[str] = []
        for key in keys:
            if not isinstance(key, str) or key not in valid_keys:
                raise ValueError(f"layout 含未知指标：{key}")
            if key in seen:
                continue
            seen.add(key)
            picked.append(key)
        if picked:
            groups.append({"title": title, "keys": picked})
    if not groups:
        raise ValueError("未选择任何指标")
    return groups


def filename_for(start: str, end: str) -> str:
    """导出文件名：``店铺运营数据_2026-10-01_2026-10-31.xlsx``。

    Args:
        start: 起始日期（含）。
        end: 截止日期（含）。

    Returns:
        str: 带 xlsx 后缀的文件名（不含路径）。
    """
    return f"店铺运营数据_{start}_{end}.xlsx"


def _style_range(
    ws,
    row1: int,
    col1: int,
    row2: int,
    col2: int,
    *,
    fill: PatternFill,
    border: Border = _BORDER,
) -> None:
    """给合并区 / 表头区的**每个**单元格补填充与框线（openpyxl 只保留左上角样式）。"""
    for r in range(row1, row2 + 1):
        for c in range(col1, col2 + 1):
            cell = ws.cell(r, c)
            cell.fill = fill
            cell.border = border
            cell.alignment = Alignment(horizontal="center", vertical="center")


def _formula_comment(
    metric: Mapping[str, Any], by_key: Mapping[str, Mapping[str, Any]]
) -> str | None:
    """派生列的中文公式批注，如「转化率 = 成交人数 ÷ 访客数」；原子列返回 None。"""
    if metric.get("kind") != "derived":
        return None
    parts = [p.strip() for p in str(metric.get("formula") or "").split("/")]
    if len(parts) == 2 and parts[0] in by_key and parts[1] in by_key:
        num = by_key[parts[0]]["cn_name"]
        den = by_key[parts[1]]["cn_name"]
        return f"{metric['cn_name']} = {num} ÷ {den}"
    return None


def _metric_width(metric: Mapping[str, Any]) -> int:
    """按指标名与单位估列宽（中文按 2 个字符宽估，限制在 10~18）。"""
    name_len = len(str(metric["cn_name"]))
    unit_len = len(str(metric.get("unit") or ""))
    return max(10, min(18, name_len * 2 + unit_len + 2))


def _write_headers(
    ws,
    groups: Sequence[Mapping[str, Any]],
    by_key: Mapping[str, Mapping[str, Any]],
) -> tuple[int, list[tuple[int, Mapping[str, Any]]]]:
    """写双层表头，返回「下一数据行号」与「(列号, 指标) 列表」。

    固定三列纵向合并；每组组名横向合并；指标行写「指标名 + 小字单位」，
    派生列追加中文公式批注。
    """
    for col, (name, width) in enumerate(zip(FIXED_HEADERS, FIXED_WIDTHS), start=1):
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
        ws.column_dimensions[get_column_letter(col)].width = width
        # 先铺底色 / 框线（会统一写 alignment），再盖回页面同款的左对齐
        _style_range(ws, 1, col, 2, col, fill=_HEADER_FILL)
        cell = ws.cell(1, col, name)
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)

    columns: list[tuple[int, Mapping[str, Any]]] = []
    col = len(FIXED_HEADERS) + 1
    for group in groups:
        start_col = col
        for key in group["keys"]:
            metric = by_key[key]
            columns.append((col, metric))
            unit = str(metric.get("unit") or "")
            if unit:
                cell = ws.cell(2, col)
                cell.value = CellRichText(
                    [
                        TextBlock(
                            InlineFont(
                                sz=10, b=True, color="1E3A8A",
                                i=metric.get("kind") == "derived",
                            ),
                            str(metric["cn_name"]),
                        ),
                        TextBlock(InlineFont(sz=8, color="64748B"), f" {unit}"),
                    ]
                )
            else:
                cell = ws.cell(2, col, str(metric["cn_name"]))
                cell.font = Font(
                    bold=True, italic=metric.get("kind") == "derived", color="1E3A8A"
                )
            cell = ws.cell(2, col)
            cell.border = _BORDER
            cell.fill = _HEADER_FILL
            cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
            comment = _formula_comment(metric, by_key)
            if comment:
                cell.comment = Comment(comment, _COMMENT_AUTHOR)
            ws.column_dimensions[get_column_letter(col)].width = _metric_width(metric)
            col += 1

        # 单列组不合并：openpyxl 会写出 "H1:H1" 这种单格合并区，Excel 打开会提示修复
        if col - 1 > start_col:
            ws.merge_cells(start_row=1, start_column=start_col, end_row=1, end_column=col - 1)
        _style_range(ws, 1, start_col, 1, col - 1, fill=_GROUP_FILL)
        group_cell = ws.cell(1, start_col, str(group["title"]))
        group_cell.font = _GROUP_FONT
        group_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)

    ws.row_dimensions[1].height = 22
    ws.row_dimensions[2].height = 22
    return 3, columns


def _write_rows(
    ws,
    start_row: int,
    columns: Sequence[tuple[int, Mapping[str, Any]]],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    """写数据行：类型转中文、数值配数字格式、缺失写 ``--``、斑马底。"""
    for offset, row in enumerate(rows):
        r = start_row + offset
        zebra = _ZEBRA_FILL if offset % 2 else None
        values = row["values"]
        fixed = (
            (1, str(row["date"]), _TEXT_FORMAT, "left"),
            (2, str(row["shop"]), None, "left"),
            (3, shop_type_label(str(row["shop_type"])), None, "left"),
        )
        for col, value, num_fmt, align in fixed:
            cell = ws.cell(r, col, value)
            cell.border = _BORDER
            cell.alignment = Alignment(horizontal=align, vertical="center")
            if num_fmt:
                cell.number_format = num_fmt
            if zebra:
                cell.fill = zebra
        for col, metric in columns:
            value = values.get(str(metric["metric_key"]))
            cell = ws.cell(r, col)
            cell.border = _BORDER
            cell.alignment = Alignment(horizontal="right", vertical="center")
            if zebra:
                cell.fill = zebra
            if value is None:
                cell.value = "--"
                cell.font = _MISSING_FONT
                continue
            cell.value = float(value)
            unit = str(metric.get("unit") or "")
            cell.number_format = metric_number_format(unit, int(metric["precision"]))


def build_workbook(
    groups: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    metrics_by_key: Mapping[str, Mapping[str, Any]],
) -> bytes:
    """生成与页面指标矩阵同构的 xlsx 字节流。

    Args:
        groups: :func:`parse_layout` 的结果（``[{title, keys}]``，顺序即列序）。
        rows: 每行含 ``date`` / ``shop`` / ``shop_type`` / ``values``；
            ``values`` 的键 = ``metric_key``，缺失值为 ``None``。
        metrics_by_key: ``metric_key`` → 字典项（须含 ``unit`` 与 ``precision``）。

    Returns:
        bytes: xlsx 文件内容，可直接作为 ``Response(content=...)``。

    Example:
        ```python
        data = build_workbook(groups, rows, metrics_by_key)
        ```
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "店铺运营数据"

    start_row, columns = _write_headers(ws, groups, metrics_by_key)
    _write_rows(ws, start_row, columns, rows)
    ws.freeze_panes = "D3"

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()