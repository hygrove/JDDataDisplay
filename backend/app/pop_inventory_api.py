# -*- coding: utf-8 -*-
"""POP 店铺库存 API：/api/inventory-pop/{meta,summary,matrix,rows}。

与自营 inventory_api 平行：POP 是窄表（15 列）+ 7 城，明细以 **SKU 为单位**，
每行携带固定 7 城库存（缺货城市补 0），图片复用 inv_pics（/inv-pics/pop/<sku>.jpg）。

只读端点四个；写入（刷新）在 pop_inventory_refresh.py，职责分离与自营同约定。
"""
from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from ..jobs import config
from ..jobs import db as jobdb
from ..jobs import inv_pics
from ..jobs.alert_rules import DEFAULT_THRESHOLD
from ..jobs.pop_inventory_metrics import (
    POP_CITIES,
    POP_CITY_CODES,
    TABLE_NAME,
    TABLE_THRESHOLDS,
)

router = APIRouter(prefix="/api/inventory-pop", tags=["inventory-pop"])


def _conn():
    return jobdb.get_conn()


def _latest_date(conn) -> Optional[str]:
    """库内最新快照日期（= data_through）；无数据返回 None。"""
    row = conn.execute(f"SELECT MAX(date) AS d FROM {TABLE_NAME}").fetchone()
    return row["d"] if row and row["d"] else None


def _load_rows(date: str) -> list[dict]:
    """拉取某快照日期的全部行（数据量小，83 行级，全量拉回后 Python 分组）。"""
    conn = _conn()
    try:
        cur = conn.execute(f"SELECT * FROM {TABLE_NAME} WHERE date=?", (date,))
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def _cell(stock_qty: float, shop_prestore: float, combo_occupy: float) -> dict[str, Any]:
    """一个城市格的库存三值 + 可售（派生，查询时现算，不落库）。"""
    return {
        "stock_qty": stock_qty,
        "shop_prestore": shop_prestore,
        "combo_occupy": combo_occupy,
        "available": stock_qty - shop_prestore - combo_occupy,
    }


def _sku_rows(date: str, shop: Optional[str], keyword: Optional[str]) -> list[dict]:
    """按 SKU 分组：每 SKU 一行，cities 固定 7 城（缺货补 0），附图片与合计。

    这是 /rows 与 /matrix 共用的唯一实现，避免「明细缺货不补 0、矩阵补 0」的口径漂移。
    """
    data = _load_rows(date)
    if shop:
        data = [d for d in data if d.get("shop") == shop]
    if keyword and keyword.strip():
        kw = keyword.strip().lower()
        data = [
            d for d in data
            if kw in str(d.get("sku") or "").lower()
            or kw in str(d.get("product_name") or "").lower()
            or kw in str(d.get("shop") or "").lower()
        ]

    groups: dict[str, dict] = {}
    for d in data:
        sku = d["sku"]
        g = groups.get(sku)
        if g is None:
            g = groups[sku] = {
                "sku": sku,
                "product_name": d.get("product_name"),
                "shop": d.get("shop"),
                "shop_code": d.get("shop_code"),
                "shop_mgmt_mode": d.get("shop_mgmt_mode"),
                "division_code": d.get("division_code"),
                "division_name": d.get("division_name"),
                "division_sku": d.get("division_sku"),
                "by_city": {},
            }
        g["by_city"][d["city"]] = d

    out: list[dict] = []
    for sku, g in groups.items():
        cells = []
        for city in POP_CITIES:
            d = g["by_city"].get(city)
            if d:
                cells.append({
                    "city": city,
                    **_cell(d["stock_qty"], d["shop_prestore"], d["combo_occupy"]),
                })
            else:
                cells.append({"city": city, **_cell(0.0, 0.0, 0.0)})
        row = {
            "sku": sku,
            "product_name": g["product_name"],
            "shop": g["shop"],
            "shop_code": g["shop_code"],
            "shop_mgmt_mode": g["shop_mgmt_mode"],
            "division_code": g["division_code"],
            "division_name": g["division_name"],
            "division_sku": g["division_sku"],
            "cities": cells,
            "total_stock": sum(c["stock_qty"] for c in cells),
            "total_prestore": sum(c["shop_prestore"] for c in cells),
            "total_available": sum(c["available"] for c in cells),
        }
        row["pic"] = inv_pics.pic_path(sku)  # None = 无图，前端回落占位
        out.append(row)
    return out


class PopCityCell(BaseModel):
    city: str
    stock_qty: float
    shop_prestore: float
    combo_occupy: float
    available: float


class PopSkuRow(BaseModel):
    sku: str
    product_name: Optional[str] = None
    shop: Optional[str] = None
    shop_code: Optional[str] = None
    shop_mgmt_mode: Optional[str] = None
    division_code: Optional[str] = None
    division_name: Optional[str] = None
    division_sku: Optional[str] = None
    cities: list[PopCityCell]
    total_stock: float
    total_prestore: float
    total_available: float
    pic: Optional[str] = None


class PopRowsResponse(BaseModel):
    total: int
    page: int
    page_size: int
    rows: list[PopSkuRow]
    data_through: Optional[str] = None


class PopMetaResponse(BaseModel):
    cities: list[str]
    shops: list[str]
    dates: list[str]
    data_through: Optional[str] = None
    source_dir: str
    db_path: str


class PopSummaryResponse(BaseModel):
    total_stock: float
    total_prestore: float
    total_combo: float
    available: float
    sku_count: int
    shop_count: int
    city_count: int
    covered_cells: int
    total_cells: int
    out_of_stock_cells: int
    data_through: Optional[str] = None


@router.get("/meta", response_model=PopMetaResponse)
def get_meta() -> PopMetaResponse:
    """元信息：固定 7 城、店铺、日期列表与 data_through（前端首屏拉一次）。"""
    conn = _conn()
    try:
        shops = [r["shop"] for r in conn.execute(
            f"SELECT DISTINCT shop FROM {TABLE_NAME} ORDER BY shop")]
        dates = [r["date"] for r in conn.execute(
            f"SELECT DISTINCT date FROM {TABLE_NAME} ORDER BY date DESC")]
    finally:
        conn.close()
    return PopMetaResponse(
        cities=POP_CITIES,
        shops=shops,
        dates=dates,
        data_through=dates[0] if dates else None,
        source_dir=str(config.INVENTORY_SOURCE_DIR),
        db_path=str(jobdb.DB_PATH),
    )


@router.get("/summary", response_model=PopSummaryResponse)
def get_summary() -> PopSummaryResponse:
    """KPI：总库存/预占/可售/SKU 数/店铺数 + 履约覆盖（缺货格 = SKU×7 − 实际有货格）。"""
    conn = _conn()
    try:
        date = _latest_date(conn)
    finally:
        conn.close()
    if not date:
        return PopSummaryResponse(
            total_stock=0, total_prestore=0, total_combo=0, available=0,
            sku_count=0, shop_count=0, city_count=0,
            covered_cells=0, total_cells=0, out_of_stock_cells=0, data_through=None,
        )
    data = _load_rows(date)
    total_stock = sum(d["stock_qty"] for d in data)
    total_prestore = sum(d["shop_prestore"] for d in data)
    total_combo = sum(d["combo_occupy"] for d in data)
    sku_count = len({d["sku"] for d in data})
    shop_count = len({d["shop_code"] for d in data})
    city_count = len({d["city"] for d in data})
    covered_cells = len(data)
    total_cells = sku_count * len(POP_CITIES)
    return PopSummaryResponse(
        total_stock=total_stock,
        total_prestore=total_prestore,
        total_combo=total_combo,
        available=total_stock - total_prestore - total_combo,
        sku_count=sku_count,
        shop_count=shop_count,
        city_count=city_count,
        covered_cells=covered_cells,
        total_cells=total_cells,
        out_of_stock_cells=total_cells - covered_cells,
        data_through=date,
    )


@router.get("/matrix", response_model=PopRowsResponse)
def get_matrix(
    shop: Optional[str] = Query(None, description="店铺名；空=全部店铺"),
    keyword: Optional[str] = Query(None, description="SKU / 商品名称 / 店铺 模糊搜索"),
) -> PopRowsResponse:
    """覆盖矩阵数据源：SKU × 7 城（缺货补 0），与 /rows 同一份 _sku_rows。"""
    conn = _conn()
    try:
        date = _latest_date(conn)
    finally:
        conn.close()
    if not date:
        return PopRowsResponse(total=0, page=1, page_size=500, rows=[], data_through=None)
    skus = _sku_rows(date, shop, keyword)
    return PopRowsResponse(total=len(skus), page=1, page_size=500, rows=skus, data_through=date)


@router.get("/rows", response_model=PopRowsResponse)
def get_rows(
    shop: Optional[str] = Query(None, description="店铺名；空=全部店铺"),
    date: Optional[str] = Query(None, description="快照日期 YYYY-MM-DD；空=最新"),
    keyword: Optional[str] = Query(None, description="SKU / 商品名称 / 店铺 模糊搜索"),
    sort_by: Optional[str] = Query(None, description="排序字段：stock / available；空=按 SKU"),
    sort_order: str = Query("desc", description="排序方向：desc（默认）/ asc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> PopRowsResponse:
    """SKU 明细（以 SKU 为单位分页）：每行携带固定 7 城库存与图片。"""
    conn = _conn()
    try:
        latest = date or _latest_date(conn)
    finally:
        conn.close()
    if not latest:
        return PopRowsResponse(total=0, page=page, page_size=page_size, rows=[], data_through=None)

    skus = _sku_rows(latest, shop, keyword)
    if sort_by in ("stock", "available"):
        key = "total_stock" if sort_by == "stock" else "total_available"
        skus.sort(key=lambda g: g[key], reverse=(sort_order != "asc"))
    total = len(skus)
    start = (page - 1) * page_size
    page_rows = skus[start:start + page_size]
    return PopRowsResponse(
        total=total, page=page, page_size=page_size,
        rows=page_rows, data_through=latest,
    )


# ---------------------------------------------------------------- 导出

# 快照日期格式（YYYY-MM-DD）。只校验格式，不做日历语义判断——
# 库里没有该日期时由「无数据」分支统一报 404。
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# xlsx 二进制媒体类型（与自营矩阵导出、刷单导出一致）
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def filename_for(date: Optional[str]) -> str:
    """导出文件名：``POP库存_2026-11-27.xlsx`` / ``POP库存_最新.xlsx``。

    与前端 ``popExportFilename``（src/modules/popInventory.ts）**同规则**：
    浏览器 ``<a download>`` 用前端给的名字，后端 Content-Disposition 用这里的，
    两处必须一致，否则用户下载到的名字与预期不符。

    Args:
        date: 快照日期 YYYY-MM-DD；None/空表示最新。

    Returns:
        str: 带 xlsx 后缀的文件名（不含路径）。
    """
    return f"POP库存_{date or '最新'}.xlsx"


@router.api_route(
    "/export",
    methods=["GET"],
    response_class=Response,
    responses={
        200: {
            "content": {XLSX_MEDIA_TYPE: {}},
            "description": "POP 库存 xlsx（含「按SKU」与「按城市」两个 sheet + 商品图）",
        }
    },
)
def export_pop_inventory(
    shop: Optional[str] = Query(None, description="店铺名；空=全部店铺"),
    date: Optional[str] = Query(None, description="快照日期 YYYY-MM-DD；空=最新"),
    keyword: Optional[str] = Query(None, description="SKU / 商品名称 / 店铺 模糊搜索"),
    sort_by: Optional[str] = Query(None, description="排序字段：stock / available；空=按 SKU"),
    sort_order: str = Query("desc", description="排序方向：desc（默认）/ asc"),
) -> Response:
    """导出 POP 库存为 xlsx（两个 sheet + 商品图嵌入）。

    @remarks
    - **口径与 /rows 完全一致**（同一套 ``_sku_rows`` 装配 + 同一套筛选/排序），
      只是**不分页**：导出的是当前筛选下的全量 SKU。
    - 失败用 JSON 错误体（不是附件 txt）：前端用 fetch 取 Blob，能把错误消息
      显示在页面上，而不是下载一个用户看不懂的 txt 文件。
    - 无数据 ⇒ 404（⛔ 返回空表：空表下载后与「文件坏了」无法区分）。
    """
    if date and not _DATE_RE.match(date):
        raise HTTPException(status_code=400, detail="date 必须是 YYYY-MM-DD")

    conn = _conn()
    try:
        latest = date or _latest_date(conn)
    finally:
        conn.close()
    if not latest:
        raise HTTPException(status_code=404, detail="POP 库存暂无数据，请先点击「刷新 POP 库存」")

    skus = _sku_rows(latest, shop, keyword)
    if sort_by in ("stock", "available"):
        key = "total_stock" if sort_by == "stock" else "total_available"
        skus.sort(key=lambda g: g[key], reverse=(sort_order != "asc"))
    if not skus:
        raise HTTPException(status_code=404, detail="当前筛选下没有可导出的 POP 库存数据")

    # openpyxl 延迟导入：只读查询页启动时不该被导出依赖拖慢
    # （与 brush_order_export / ops_daily_export 同口径）。
    from . import pop_inventory_export

    try:
        content = pop_inventory_export.build_workbook({
            "rows": skus,
            "cities": POP_CITIES,
        })
    except Exception as e:  # noqa: BLE001 —— 导出失败要给出可读说明，而不是 500 页面
        raise HTTPException(
            status_code=500,
            detail=f"POP 库存导出失败：{type(e).__name__}: {e}",
        ) from e

    filename = filename_for(latest)
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )


class PopAlertCityStat(BaseModel):
    city: str
    code: str
    threshold: float


class PopAlertsSummary(BaseModel):
    cities: list[PopAlertCityStat]


class PopThresholdUpdate(BaseModel):
    """PUT /alerts/thresholds 请求体：城市码 → 阈值（只提交要改的城市即可）。"""

    thresholds: dict[str, float]


def _threshold_map() -> dict[str, float]:
    """城市码 → 阈值 全量映射（查询时补默认值，防旧库缺行）。"""
    conn = _conn()
    try:
        rows = {r["city"]: r["threshold"] for r in conn.execute(
            f"SELECT city, threshold FROM {TABLE_THRESHOLDS}")}
    finally:
        conn.close()
    return {code: rows.get(code, DEFAULT_THRESHOLD) for code in POP_CITY_CODES.values()}


@router.get("/alerts/summary", response_model=PopAlertsSummary)
def get_alerts_summary() -> PopAlertsSummary:
    """7 城阈值汇总（顺序与 meta.cities 一致）。

    只回阈值，不算红/黄/绿计数与补货合计——POP 无销速/在途数据，预警是两档
    （可售 < 阈值 → 预警），由前端按阈值对明细/矩阵着色。
    """
    tmap = _threshold_map()
    cities = [
        PopAlertCityStat(city=city, code=POP_CITY_CODES[city], threshold=tmap[POP_CITY_CODES[city]])
        for city in POP_CITIES
    ]
    return PopAlertsSummary(cities=cities)


@router.put("/alerts/thresholds")
def put_alert_thresholds(body: PopThresholdUpdate) -> dict[str, Any]:
    """批量保存城市阈值（UPSERT，服务重启不丢；提交的城市码必须是 7 城之一）。

    阈值钳制：负数按 0 处理（0 = 该城不检测）。返回规范化后的全量阈值。
    """
    from datetime import datetime, timezone

    valid = set(POP_CITY_CODES.values())
    wanted = {c: max(0.0, float(v)) for c, v in body.thresholds.items() if c in valid}
    if not wanted:
        raise HTTPException(422, "thresholds 至少包含一个合法城市码（bj/cd/sx/sy/wh/xa/zq）")
    now = datetime.now(timezone.utc).isoformat()
    conn = _conn()
    try:
        conn.executemany(
            f"INSERT INTO {TABLE_THRESHOLDS} (city, threshold, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(city) DO UPDATE SET threshold=excluded.threshold, updated_at=excluded.updated_at",
            [(c, v, now) for c, v in wanted.items()],
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "thresholds": _threshold_map()}
