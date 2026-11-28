# -*- coding: utf-8 -*-
"""POP 库存导出：后端生成 xlsx（两个 sheet + 商品图嵌入）。

结构对齐自营的库存矩阵导出（``backend/app/matrix_export.py``），POP 只是把
「184 列宽表 × 8 城 × 20 个指标后缀」换成「15 列窄表 × 7 城 × 4 个量」：

- 「按SKU」：一个 SKU 一块 = 身份列（合并单元格）+ 城市行 + 合计行；
  身份列跨 7 个城市行合并，合计行不并入合并区（模版同款）。
- 「按城市」：按 7 城分组（分组头 + 每 SKU 一行 + 每城小计 + 表尾总计）。

单元格口径（表头底色/字体、列宽、`_display_number` 两位小数、`_text_cell`
缺值写「—」、商品图嵌入、行高）**直接复用** ``restock_export``，
保证「页面 = POP 导出 = 自营矩阵导出 = 自营补货导出」同一套显示规则，不二次实现
（与 ADR-0008 的分工同口径）。

与自营矩阵导出的两处**有意**差异（POP 数据模型没有对应物，硬套会写出假事实）：

1. **没有「ERP编码」列**。自营的 ERP 编码来自 ``erp_map`` 映射表；POP 的 13 个
   SKU 在该表与源表 ``ERP编码表.xlsx`` 里**一条都没有**，写出来会是一整列 0，
   而「未登记」与「ERP 编码是 0」永远是两件事（ADR-0009）。故不设该列。
2. **指标列固定 4 个**，不随勾选变化。POP 没有「指标配置」面板，页面固定展示
   库存数量 / 店铺库存预占 / 组套占用量 / 可售（可售 = 库存 − 预占 − 组套占用，
   导出带上它才能在 Excel 里自行核对）。

数据来源：端点用 ``pop_inventory_api._sku_rows`` 装配 payload —— 与页面
``/rows``、``/matrix`` **同一个函数**，因此导出恒等于页面所见（含缺货补 0、
按 SKU 分组、当前筛选与排序），不会与页面漂移。
"""
from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from . import restock_export as _re

# 身份列（顺序即展示顺序）。按 SKU 与按城市两个 sheet 的身份列**顺序不同**，
# 与自营矩阵导出同款（模版如此）：按 SKU 把「商品名称」放在「SKU编码」前，
# 按城市则把「SKU编码」提到最前。
_SKU_IDENTITY = [
    "商品图", "商品名称", "SKU编码", "事业部商品编码", "店铺",
    "店铺编码", "店铺管理方式", "事业部名称", "事业部编码",
]
_CITY_IDENTITY = [
    "商品图", "SKU编码", "商品名称", "店铺", "店铺编码",
    "店铺管理方式", "事业部商品编码", "事业部名称", "事业部编码",
]

# 列宽（自营矩阵导出口径：图片列取导出通用值，其余按内容长度）
_SKU_WIDTHS = [_re.PIC_COL_WIDTH, 34, 16, 18, 10, 14, 12, 18, 16, 8]
_CITY_WIDTHS = [_re.PIC_COL_WIDTH, 16, 34, 10, 14, 12, 18, 18, 16]

# 城市级指标：(表头, 行内取值键)。顺序与页面 KPI 卡一致；
# 四个都是**可累加**的量（自营的「数量周转」「预计可售天数」是比率，合计行写「—」，
# POP 没有比率型指标，故全部可合计）。
_METRICS = [
    ("库存数量", "stock_qty"),
    ("店铺预占", "shop_prestore"),
    ("组套占用", "combo_occupy"),
    ("可售", "available"),
]

# 指标列宽（自营口径 11）
_METRIC_WIDTH = 11

# 「按SKU」sheet 的统一行高（磅，模版口径）：块内 7 个城市行 + 合计行一律同高。
# 嵌图不参与行高——图片浮在工作表网格之上（见 matrix_export 同款说明）。
ROW_HEIGHT = 20.0

# 合并单元格的对齐：内容居中（水平 + 垂直）。
_CENTER = Alignment(horizontal="center", vertical="center")
_CENTER_WRAP = Alignment(horizontal="center", vertical="center", wrap_text=True)

# 合计 / 小计 / 总计行的强调样式（模版里这几行是纯文本，这里加粗便于扫读；
# 值写成**数字**而不是「合计:88」文本——下游要在 Excel 里继续算，别自断后路）
_TOTAL_FONT = Font(bold=True)


def _identity_values(row: dict[str, Any]) -> list[Any]:
    """按 SKU sheet 的身份列顺序取值（图片列留 None，由嵌图占位）。"""
    return [
        None,  # 商品图（嵌图用）
        _re._text_cell(row.get("product_name")),
        str(row.get("sku") or ""),
        _re._text_cell(row.get("division_sku")),
        _re._text_cell(row.get("shop")),
        _re._text_cell(row.get("shop_code")),
        _re._text_cell(row.get("shop_mgmt_mode")),
        _re._text_cell(row.get("division_name")),
        _re._text_cell(row.get("division_code")),
    ]


def _city_values(row: dict[str, Any]) -> list[Any]:
    """按城市 sheet 的身份列顺序取值（图片列留 None，由嵌图占位）。"""
    return [
        None,  # 商品图（嵌图用）
        str(row.get("sku") or ""),
        _re._text_cell(row.get("product_name")),
        _re._text_cell(row.get("shop")),
        _re._text_cell(row.get("shop_code")),
        _re._text_cell(row.get("shop_mgmt_mode")),
        _re._text_cell(row.get("division_sku")),
        _re._text_cell(row.get("division_name")),
        _re._text_cell(row.get("division_code")),
    ]


def _city_cell(row: dict[str, Any], ci: int) -> dict[str, Any]:
    """取某 SKU 在第 ci 个城市（POP_CITIES 顺序）的格子。"""
    cells = row.get("cities") or []
    return cells[ci] if ci < len(cells) else {}


def _city_total(rows: list[dict[str, Any]], ci: int, key: str) -> float:
    """某城某指标的合计（跨全部 SKU 求和）。"""
    return sum(_re._to_float(_city_cell(r, ci).get(key)) for r in rows)


def _grand_total(rows: list[dict[str, Any]], key: str) -> float:
    """某指标的表尾总计（跨全部 SKU × 全部城市求和）。"""
    return sum(
        _re._to_float(_city_cell(r, ci).get(key))
        for r in rows
        for ci in range(len(r.get("cities") or []))
    )


def _sku_total(row: dict[str, Any], key: str) -> float:
    """某 SKU 某指标跨 7 城的合计（= 页面该 SKU 的【合计】）。"""
    return sum(
        _re._to_float(_city_cell(row, ci).get(key))
        for ci in range(len(row.get("cities") or []))
    )


def _sku_sheet(wb: Workbook, payload: dict[str, Any]) -> None:
    """「按SKU」sheet：一个 SKU 一块（身份列合并 + 7 个城市行 + 合计行）。"""
    ws = wb.create_sheet("按SKU")
    cities: list[str] = payload["cities"]
    rows: list[dict[str, Any]] = payload["rows"]

    headers = _SKU_IDENTITY + ["城市"] + [title for title, _key in _METRICS]
    widths = _SKU_WIDTHS + [_METRIC_WIDTH] * len(_METRICS)
    _re._write_header(ws, headers, widths)

    n_id = len(_SKU_IDENTITY)          # 身份列数（前 n_id 列，块内合并）
    city_col = n_id + 1                # 「城市」列
    first_metric_col = n_id + 2        # 第一个指标列

    row_idx = 2
    for r in rows:
        block_start = row_idx
        sku = str(r.get("sku") or "")
        # 身份列只写块首行，随后跨 7 个城市行合并（模版同款）
        for col, value in enumerate(_identity_values(r), start=1):
            cell = ws.cell(row=row_idx, column=col, value=value)
            # 合并区内容居中；商品名称（第 2 列）开自动换行防长描述被裁
            cell.alignment = _CENTER_WRAP if col == 2 else _CENTER
        # 7 个城市行
        for ci, city in enumerate(cities):
            ws.cell(row=row_idx, column=city_col, value=city)
            cell_data = _city_cell(r, ci)
            for mi, (_title, key) in enumerate(_METRICS):
                ws.cell(
                    row=row_idx,
                    column=first_metric_col + mi,
                    value=_re._display_number(cell_data.get(key)),
                )
            row_idx += 1
        block_end = row_idx - 1  # 最后一个城市行
        # 合计行（模版结构）：身份列不合并进来，指标值单独一行
        label = ws.cell(row=row_idx, column=city_col, value="合计")
        label.font = _TOTAL_FONT
        for mi, (_title, key) in enumerate(_METRICS):
            cell = ws.cell(
                row=row_idx,
                column=first_metric_col + mi,
                value=_re._display_number(_sku_total(r, key)),
            )
            cell.font = _TOTAL_FONT
        # 合并：身份列跨 7 个城市行（不含合计行）
        for col in range(1, n_id + 1):
            ws.merge_cells(start_row=block_start, start_column=col, end_row=block_end, end_column=col)
        # 商品图：锚在块首行（落在合并的商品图单元格上），图片浮网格之上，不影响行高
        _re._add_picture(ws, block_start, 1, sku)
        # 行高统一：块首行与其它城市行、合计行同高
        for rr in range(block_start, row_idx + 1):
            ws.row_dimensions[rr].height = ROW_HEIGHT
        row_idx += 1


def _city_sheet(wb: Workbook, payload: dict[str, Any]) -> None:
    """「按城市」sheet：7 城分组（分组头 + 每 SKU 一行 + 每城小计 + 表尾总计）。"""
    ws = wb.create_sheet("按城市")
    cities: list[str] = payload["cities"]
    rows: list[dict[str, Any]] = payload["rows"]

    headers = _CITY_IDENTITY + [title for title, _key in _METRICS]
    widths = _CITY_WIDTHS + [_METRIC_WIDTH] * len(_METRICS)
    _re._write_header(ws, headers, widths)

    n_id = len(_CITY_IDENTITY)
    first_metric_col = n_id + 1
    sku_col = 2  # 小计/总计标签写在「SKU编码」列

    row_idx = 2
    seen_sku: set[str] = set()
    for ci, city in enumerate(cities):
        # 分组头（模版同款：贯通整行的灰底条目，内容居中）
        head = ws.cell(row=row_idx, column=1, value=f"{city}　{len(rows)} 个 SKU")
        head.font = _re._GROUP_FONT
        head.fill = _re._GROUP_FILL
        head.alignment = _CENTER
        ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=len(headers))
        row_idx += 1
        for r in rows:
            sku = str(r.get("sku") or "")
            for col, value in enumerate(_city_values(r), start=1):
                ws.cell(row=row_idx, column=col, value=value)
            cell_data = _city_cell(r, ci)
            for mi, (_title, key) in enumerate(_METRICS):
                ws.cell(
                    row=row_idx,
                    column=first_metric_col + mi,
                    value=_re._display_number(cell_data.get(key)),
                )
            _re._set_wrap(ws, row_idx, 3)  # 商品名称列
            ws.row_dimensions[row_idx].height = _re._row_height_for_name(r.get("product_name"))
            # 嵌图去重：同一 SKU 只在首次出现处嵌（openpyxl 对相同字节图片不去重）
            if sku and sku not in seen_sku:
                seen_sku.add(sku)
                _re._add_picture(ws, row_idx, 1, sku)
            row_idx += 1
        # 每城小计：可累加指标写该城合计（与页面该城的【合计】同口径）
        label = ws.cell(row=row_idx, column=sku_col, value="小计")
        label.font = _TOTAL_FONT
        for mi, (_title, key) in enumerate(_METRICS):
            cell = ws.cell(
                row=row_idx,
                column=first_metric_col + mi,
                value=_re._display_number(_city_total(rows, ci, key)),
            )
            cell.font = _TOTAL_FONT
        row_idx += 1
    # 表尾总计：跨全部 SKU × 全部城市
    label = ws.cell(row=row_idx, column=sku_col, value="总计")
    label.font = _TOTAL_FONT
    for mi, (_title, key) in enumerate(_METRICS):
        cell = ws.cell(
            row=row_idx,
            column=first_metric_col + mi,
            value=_re._display_number(_grand_total(rows, key)),
        )
        cell.font = _TOTAL_FONT


def build_workbook(payload: dict[str, Any]) -> bytes:
    """把 POP 库存装配成 xlsx 字节流（两个 sheet + 商品图嵌入）。

    Args:
        payload: POP 导出数据：
            {"rows"（按 SKU 分组的行，已过滤/排序，不分页），
             "cities"（固定 7 城顺序）}。
            每行须含 ``cities``（与 cities 同序的城市格子列表，缺货城市补 0）。

    Returns:
        bytes: xlsx 文件内容。
    """
    wb = Workbook()
    wb.remove(wb.active)  # 去掉默认空 sheet
    # sheet 顺序：按SKU 在前（明细是主用途）、按城市 在后（按城分组带小计），与模版一致
    _sku_sheet(wb, payload)
    _city_sheet(wb, payload)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
