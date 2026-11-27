# -*- coding: utf-8 -*-
"""刷单数据**只读** API：``/api/brush-order/{meta,data,shops,warnings}``。

只读 ``brush_*`` 表：不建表、不写库、不触发导入。写端点全部在
``brush_order_write_api.py``（工单 05），与 ops-daily 的读写分文件同口径
（ADR-0021），便于一眼看清「哪些端点会写库」。

设计要点：
- **分页以「组」为最小单位**（2026-11-25 拍板）：``page_size``（20/30/50）是
  **行预算**而非硬切分——整组装进同一页、组永不跨页，单组超预算时独占一页。
  这样每组汇总行合计的必然是该组全量，⛔ 出现「只合计本页可见部分」的误导读数。
  代价是页内实际行数 ≤ 预算，所以响应必须回 ``page_start_index``（本页首行的
  全局序号），⛔ 让前端用 ``(page-1)*size+1`` 推算（组不跨页后该式不再成立）。
- **月份清单由前端推导**：``meta`` 只发 ``date_from`` / ``data_through`` 两个端点，
  前端 ``utils/month.ts`` 按 ``[min, max]`` 连续跨度推月份。⛔ 后端再发一份月份
  列表——两处口径必然漂移。已知取舍：跨度中间真正无数据的月份也会可点，
  点了得到空结果 + 空态行，与 POP 单品明细页行为一致。
- KPI = 区间总金额 / 总佣金 / 订单数 / 覆盖天数（佣金率已按需求去掉）。
  比率类数值一律**先求和再相除**，⛔ 平均每日比率（本页已不展示比率，口径留着）。
- NULL 与 0 分离：全空的列返回 ``None`` 由前端渲染 ``--``，⛔ 用 0 伪装缺失。
- 日期过滤闭区间；``shop`` 精确等值。所有值走参数化 SQL，列名走白名单。
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from ..jobs import brush_order

router = APIRouter(prefix="/api/brush-order")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# 每页行数白名单：前端下拉的唯一来源是 /meta.page_sizes，两处必须同一份常量
PAGE_SIZES: tuple[int, ...] = (20, 30, 50)
_DEFAULT_PAGE_SIZE = 50
_DEFAULT_WARNING_LIMIT = 200
_MAX_WARNING_LIMIT = 1000
# group 既是排序键也是 SQL 列名 ⇒ 必须白名单，⛔ 把请求参数拼进 SQL
GROUP_COLUMNS: dict[str, str] = {"date": "date", "shop": "shop"}
# 组内次序与组间次序：按日期分组时店内订单号升序，按店铺分组时按时间推进，
# 都是「台账读法」，⛔ 随分页或筛选变化而重排
_ORDER_SQL = {
    "date": "date, shop, order_no",
    "shop": "shop, date, order_no",
}


# ---- 响应模型（新端点必写 response_model，ai-rules §3） ----

class BrushRow(BaseModel):
    """一条刷单订单行。

    Fields:
        id: 数据库主键，写端点按它定位行。
        date: ``YYYY-MM-DD``。
        shop: 店铺名。
        order_no: 订单号，本模块的**行身份**（全局唯一）。
        amount: 金额（本金）；源表未填时为 None。
        commission: 佣金；源表未填时为 None。
        is_manual: 页面手工新增的行；下次导入不会覆盖它。
    """

    id: int
    date: str
    shop: str
    order_no: str
    amount: Optional[float] = None
    commission: Optional[float] = None
    is_manual: bool


class BrushGroupSummary(BaseModel):
    """一组（一天 / 一店）的汇总，落在该组明细行下方。

    Fields:
        orders: 组内订单数。
        amount: 组内金额合计；全空时 None。
        commission: 组内佣金合计；全空时 None。
    """

    orders: int
    amount: Optional[float] = None
    commission: Optional[float] = None


class BrushGroup(BaseModel):
    """一个分页单位：整组永不跨页。

    Fields:
        key: 分组键（日期或店铺名）。
        rows: 该组全部明细行。
        summary: 该组全量汇总（与 rows 同源，⛔ 只合计本页可见部分）。
    """

    key: str
    rows: list[BrushRow]
    summary: BrushGroupSummary


class BrushKpi(BaseModel):
    """筛选区间的 KPI 卡数据（与分页无关，始终是全区间口径）。

    Fields:
        total_amount: 区间总金额。
        total_commission: 区间总佣金。
        order_count: 区间订单数。
        day_count: 区间内有数据的天数（覆盖天数）。
        shop_count: 区间内出现的店铺数（KPI 卡「订单数」的脚注口径）。
    """

    total_amount: Optional[float] = None
    total_commission: Optional[float] = None
    order_count: int
    day_count: int
    shop_count: int


class BrushData(BaseModel):
    """``/data`` 响应体。

    Fields:
        groups: 本页的整组数据（可能少于 ``page_size`` 行，也可能整组超预算）。
        kpi: 筛选区间整体 KPI。
        page: 当前页码（从 1 起）。
        page_size: 生效的行预算；非白名单入参已回退为 50 并在此回显。
        page_start_index: 本页首行在筛选结果中的全局序号（1 起），供跨页连续编号。
        total_rows: 筛选结果总行数。
        total_pages: 按整组分页后的总页数。
        group_by: 生效的分组维度。
    """

    groups: list[BrushGroup]
    kpi: BrushKpi
    page: int
    page_size: int
    page_start_index: int
    total_rows: int
    total_pages: int
    group_by: str


class BrushMeta(BaseModel):
    """``/meta`` 响应体：筛选控件的唯一初始化来源。

    Fields:
        shops: 库内全部店铺（字典序），店铺下拉的唯一来源。
        date_from: 最早有数据日，前端日期控件的 ``min``。
        data_through: 最近有数据日，前端日期控件的 ``max`` 与「最近一天」的锚点。
        total_rows: 全库行数（不受筛选影响）。
        last_ingested_at: 最后一次导入时间；未导入过为 None。
        warning_counts: 按级告警计数，警示条收起态用。
        page_sizes: 每页行数白名单。
    """

    shops: list[str]
    date_from: Optional[str] = None
    data_through: Optional[str] = None
    total_rows: int
    last_ingested_at: Optional[str] = None
    warning_counts: dict[str, int]
    page_sizes: list[int]


class BrushShopAgg(BaseModel):
    """按店铺聚合的一行（概览的排名柱与占比环共用同一份）。

    Fields:
        shop: 店铺名。
        amount: 金额合计。
        commission: 佣金合计。
        orders: 订单数。
        total: 刷单总金额 = 金额 + 佣金（排名柱的柱长）。
    """

    shop: str
    amount: Optional[float] = None
    commission: Optional[float] = None
    orders: int
    total: Optional[float] = None


class BrushWarning(BaseModel):
    """一条导入告警。

    Fields:
        id: 主键。
        rel_path: 含月份目录的相对路径。
        sheet: 相关 sheet 名；整文件级问题为 ``-``。
        level: info / warn / error。
        category: alias / row_skipped / header / cross_check / date_parse / duplicate / month_dir / number_parse。
        detail: 面向运维的说明文本。
        created_at: 落库时间（UTC ISO）。
    """

    id: int
    rel_path: str
    sheet: str
    level: str
    category: str
    detail: str
    created_at: str


# ---- 内部工具 ----

def _conn() -> sqlite3.Connection:
    """打开刷单库连接；调用方负责关闭。"""
    return brush_order.get_conn()


def _total(amount: Optional[float], commission: Optional[float]) -> Optional[float]:
    """刷单总金额 = 金额 + 佣金；两者皆空才是 None（⛔ 用 0 假装「没有」）。"""
    if amount is None and commission is None:
        return None
    return round((amount or 0.0) + (commission or 0.0), 2)


def _where(
    start: Optional[str], end: Optional[str], shop: Optional[str]
) -> tuple[str, list[object]]:
    """构造闭区间筛选 WHERE 与参数（全部参数化，值不拼进 SQL）。"""
    clauses: list[str] = []
    params: list[object] = []
    if start:
        clauses.append("date >= ?")
        params.append(start)
    if end:
        clauses.append("date <= ?")
        params.append(end)
    if shop:
        clauses.append("shop = ?")
        params.append(shop)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _extend(where: str, clause: str) -> str:
    """把追加条件接在已有 WHERE 之后，返回**完整**条件段（含原 ``where``）。

    无筛选（如「全区间 + 全部店铺」）时 ``where`` 是空串，直接拼 ``AND`` 会写出
    ``FROM brush_order AND shop IN (...)`` 这种语法错误——只在带筛选时才复现。
    返回整段而不是只返回增量：调用点写成 ``FROM brush_order{_extend(...)}`` 就不会
    漏掉原 ``where``（漏了不报语法错，而是**静默把筛选条件丢掉**，返回别的店铺的行）。
    """
    return f"{where}{' AND' if where else ' WHERE'} {clause}"


def _validate_range(start: Optional[str], end: Optional[str]) -> None:
    """校验日期格式与先后顺序；未给 = 不限，交给 SQL 兜底。

    Raises:
        HTTPException: 格式非法或起始晚于结束时 400。
    """
    for label, value in (("start", start), ("end", end)):
        if value and not _DATE_RE.match(value):
            raise HTTPException(status_code=400, detail=f"{label} 必须是 YYYY-MM-DD")
    if start and end and start > end:
        raise HTTPException(status_code=400, detail="start 不得晚于 end")


def _effective_page_size(page_size: Optional[int]) -> int:
    """行预算白名单化：非 20/30/50 一律回退 50，并在响应的 ``page_size`` 回显。"""
    return page_size if page_size in PAGE_SIZES else _DEFAULT_PAGE_SIZE


def plan_pages(group_counts: list[tuple[str, int]], size: int) -> list[list[str]]:
    """把「组按序 + 组大小」贪心装进页，返回每页的组键列表。

    规则：页内累计行数 ≤ 预算；装不下就换页；**单组行数超预算时独占一页**
    （当前页为空则无条件收下这组）。空输入返回空列表 ⇒ 至少 0 页，
    与 ``total_pages = len(...)`` 的口径一致（前端据此显示「无数据」而不是「第 1/0 页」）。

    Args:
        group_counts: ``[(组键, 该组行数), ...]``，顺序即展示顺序。
        size: 每页行预算。

    Returns:
        list[list[str]]: 每页包含的组键。
    """
    pages: list[list[str]] = []
    current: list[str] = []
    used = 0
    for key, count in group_counts:
        if current and used + count > size:
            pages.append(current)
            current = []
            used = 0
        current.append(key)
        used += count
    if current:
        pages.append(current)
    return pages


def _group_stats(
    conn: sqlite3.Connection, column: str, where: str, params: list[object]
) -> list[sqlite3.Row]:
    """一次查出各组的全量汇总（行数 / 金额 / 佣金），既供分页也供汇总行。

    ``column`` 来自 ``GROUP_COLUMNS`` 白名单，⛔ 用请求参数直接拼列名。
    """
    return conn.execute(
        f"SELECT {column} AS gkey, COUNT(*) AS orders, "
        f"ROUND(SUM(amount), 2) AS amount, ROUND(SUM(commission), 2) AS commission "
        f"FROM brush_order{where} GROUP BY gkey ORDER BY gkey",
        params,
    ).fetchall()


# ---- 端点 ----

@router.get("/meta", response_model=BrushMeta)
def get_meta() -> BrushMeta:
    """下发店铺清单、数据日期区间两端、总行数与告警计数（只读）。

    ``date_from`` / ``data_through`` 是前端 ``<DateRangePicker :min :max>`` 的两个
    入参，月份清单与置灰由 ``utils/month.ts`` 自行推导（⛔ 后端另发月份列表）。

    Returns:
        BrushMeta: 见模型字段说明；库内无数据时日期端点与导入时间为 None。
    """
    with closing(_conn()) as conn:
        try:
            bounds = conn.execute(
                "SELECT COUNT(*) AS rows, COUNT(DISTINCT shop) AS shops, "
                "MIN(date) AS d_from, MAX(date) AS d_through FROM brush_order"
            ).fetchone()
            shops = [
                r[0] for r in conn.execute("SELECT DISTINCT shop FROM brush_order ORDER BY shop")
            ]
            counts = {"info": 0, "warn": 0, "error": 0}
            for row in conn.execute(
                "SELECT level, COUNT(*) AS n FROM brush_ingest_warning GROUP BY level"
            ):
                counts[row[0]] = int(row["n"])
            last = conn.execute(
                "SELECT MAX(ingested_at) AS t FROM brush_ingest_log"
            ).fetchone()["t"]
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
            ) from exc

    return BrushMeta(
        shops=shops,
        date_from=bounds["d_from"],
        data_through=bounds["d_through"],
        total_rows=int(bounds["rows"] or 0),
        last_ingested_at=last,
        warning_counts=counts,
        page_sizes=list(PAGE_SIZES),
    )


@router.get("/data", response_model=BrushData)
def get_data(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    shop: Optional[str] = Query(None),
    group: str = Query("date"),
    page: int = Query(1, ge=1),
    page_size: Optional[int] = Query(None),
) -> BrushData:
    """按闭区间 / 店铺筛选，以「组」为最小分页单位返回明细 + 组汇总 + KPI。

    Args:
        start / end: ``YYYY-MM-DD`` 闭区间边界；省略表示不限。
        shop: 店铺精确匹配。
        group: ``date``（按日期分类）或 ``shop``（按店铺分类）。
        page: 页码，从 1 起。
        page_size: 行预算，白名单 20/30/50；其它值回退 50 并在响应里回显。

    Returns:
        BrushData: 本页整组数据 + 各组全量汇总 + 区间 KPI + 分页元信息。

    Raises:
        HTTPException: 日期格式非法 / start > end / group 未知 ⇒ 400；表不可用 ⇒ 503。
    """
    _validate_range(start, end)
    if group not in GROUP_COLUMNS:
        raise HTTPException(status_code=400, detail=f"group 只支持 {'/'.join(GROUP_COLUMNS)}")
    size = _effective_page_size(page_size)
    column = GROUP_COLUMNS[group]

    with closing(_conn()) as conn:
        where, params = _where(start, end, shop)
        try:
            stats = _group_stats(conn, column, where, params)
            counts = [(str(r["gkey"]), int(r["orders"])) for r in stats]
            pages = plan_pages(counts, size)
            total_rows = sum(c for _, c in counts)
            summary_by_key = {
                str(r["gkey"]): BrushGroupSummary(
                    orders=int(r["orders"]), amount=r["amount"], commission=r["commission"]
                )
                for r in stats
            }
            kpi_row = conn.execute(
                f"SELECT COUNT(*) AS order_count, COUNT(DISTINCT date) AS day_count, "
                f"COUNT(DISTINCT shop) AS shop_count, "
                f"ROUND(SUM(amount), 2) AS amount, ROUND(SUM(commission), 2) AS commission "
                f"FROM brush_order{where}",
                params,
            ).fetchone()

            rows_by_group = dict(counts)
            if not pages or page > len(pages):
                keys: list[str] = []
                start_index = 0
                raw_rows: list[sqlite3.Row] = []
            else:
                keys = pages[page - 1]
                # 首行全局序号 = 前面各页的行数累加。⛔ 用 (page-1)*size+1 推算：
                # 组不跨页后每页实际行数 ≤ 预算，那个式子根本不再成立。
                start_index = 1 + sum(
                    rows_by_group[k] for prev in pages[: page - 1] for k in prev
                )
                placeholders = ", ".join("?" for _ in keys)
                raw_rows = conn.execute(
                    f"SELECT id, date, shop, order_no, amount, commission, is_manual "
                    f"FROM brush_order{_extend(where, f'{column} IN ({placeholders})')} "
                    f"ORDER BY {_ORDER_SQL[group]}",
                    [*params, *keys],
                ).fetchall()
            grouped: dict[str, list[BrushRow]] = {key: [] for key in keys}
            for r in raw_rows:
                grouped[str(r[column])].append(
                    BrushRow(
                        id=int(r["id"]),
                        date=str(r["date"]),
                        shop=str(r["shop"]),
                        order_no=str(r["order_no"]),
                        amount=r["amount"],
                        commission=r["commission"],
                        is_manual=bool(r["is_manual"]),
                    )
                )
            groups = [
                BrushGroup(
                    key=key,
                    rows=grouped[key],
                    summary=summary_by_key[key],
                )
                for key in keys
            ]
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
            ) from exc

    return BrushData(
        groups=groups,
        kpi=BrushKpi(
            total_amount=kpi_row["amount"],
            total_commission=kpi_row["commission"],
            order_count=int(kpi_row["order_count"] or 0),
            day_count=int(kpi_row["day_count"] or 0),
            shop_count=int(kpi_row["shop_count"] or 0),
        ),
        page=page,
        page_size=size,
        page_start_index=start_index,
        total_rows=total_rows,
        total_pages=len(pages),
        group_by=group,
    )


@router.get("/shops", response_model=list[BrushShopAgg])
def get_shops(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    shop: Optional[str] = Query(None),
) -> list[BrushShopAgg]:
    """按店铺聚合金额 / 佣金 / 单数 / 总金额，按总金额倒序（只读）。

    概览视图的「店铺刷单总金额排名横向堆叠柱」与「店铺金额占比环」共用这一份数据，
    ⛔ 再为占比环单开一个端点。

    Args:
        start / end: ``YYYY-MM-DD`` 闭区间边界。
        shop: 只统计某一家店（前端筛选联动用）。

    Returns:
        list[BrushShopAgg]: 按 ``total`` 倒序，同额时按店名升序，保证刷新不跳序。

    Raises:
        HTTPException: 日期非法 400；表不可用 503。
    """
    _validate_range(start, end)
    with closing(_conn()) as conn:
        where, params = _where(start, end, shop)
        try:
            rows = conn.execute(
                f"SELECT shop, COUNT(*) AS orders, ROUND(SUM(amount), 2) AS amount, "
                f"ROUND(SUM(commission), 2) AS commission FROM brush_order{where} "
                f"GROUP BY shop",
                params,
            ).fetchall()
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
            ) from exc

    items = [
        BrushShopAgg(
            shop=str(r["shop"]),
            amount=r["amount"],
            commission=r["commission"],
            orders=int(r["orders"]),
            total=_total(r["amount"], r["commission"]),
        )
        for r in rows
    ]
    # 排序放在 Python 侧：total 是「两列皆空才是 None」的派生值，
    # 在 SQL 里用 COALESCE 排会把「全空」与「合计 0」混在一起。
    items.sort(key=lambda x: (-(x.total if x.total is not None else -1.0), x.shop))
    return items


@router.get("/warnings", response_model=list[BrushWarning])
def get_warnings(
    level: Optional[str] = Query(None),
    limit: int = Query(_DEFAULT_WARNING_LIMIT, ge=1, le=_MAX_WARNING_LIMIT),
) -> list[BrushWarning]:
    """按时间倒序列出导入告警（只读）。

    Args:
        level: info / warn / error 过滤；省略表示全部。
        limit: 返回上限，1~1000。

    Returns:
        list[BrushWarning]: 最新的在前。

    Raises:
        HTTPException: level 非法 400；表不可用 503。
    """
    if level and level not in ("info", "warn", "error"):
        raise HTTPException(status_code=400, detail="level 只支持 info/warn/error")
    with closing(_conn()) as conn:
        try:
            rows = brush_order.warning_rows(conn, level, limit)
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="刷单告警表不可用，请先导入刷单记录"
            ) from exc
    return [
        BrushWarning(
            id=int(r["id"]),
            rel_path=str(r["rel_path"]),
            sheet=str(r["sheet"]),
            level=str(r["level"]),
            category=str(r["category"]),
            detail=str(r["detail"]),
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]


@router.get(
    "/export",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {}
            },
            "description": "导出 xlsx（全部数据 / 按日期分类 / 按店铺分类 三个 sheet）",
        }
    },
)
def export_orders(
    period: str = Query(..., description="导出期间：YYYY-MM（按月）或 YYYY（按年）"),
    shop: Optional[str] = Query(None, description="店铺精确匹配；省略 = 全部店铺"),
) -> Response:
    """按月 / 按年导出刷单数据为 xlsx（三个 sheet，只读、免口令）。

    三个 sheet 依次为「全部数据 / 按日期分类 / 按店铺分类」；后两者带组小计与
    表尾总计，口径见 ``brush_order_export`` 模块文档。导出范围由 ``period`` 与
    ``shop`` 决定，**与页面当前筛选解耦**（用户 2026-11-26 拍板，ADR-0027）。

    Args:
        period: ``YYYY-MM`` 或 ``YYYY``；月份必须在 01~12。
        shop: 店铺名精确匹配；省略表示全部店铺。

    Returns:
        Response: xlsx 二进制流，附件文件名形如 ``刷单数据_2026-11.xlsx``，
        ``Cache-Control: no-store``（导出是此刻快照，不能被缓存成旧文件）。

    Raises:
        HTTPException: period 非法 400；该期间无数据 404；表不可用 503。

    Example:
        GET /api/brush-order/export?period=2026-11&shop=家配
    """
    # openpyxl 延迟导入：只读查询页启动时不该被导出依赖拖慢（与 brush_order_refresh 同口径）
    from . import brush_order_export

    try:
        start, end, label = brush_order_export.parse_period(period)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with closing(_conn()) as conn:
        where, params = _where(start, end, shop)
        try:
            rows = conn.execute(
                f"SELECT date, shop, order_no, amount, commission "
                f"FROM brush_order{where} ORDER BY date, shop, order_no",
                params,
            ).fetchall()
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
            ) from exc

    if not rows:
        raise HTTPException(status_code=404, detail=f"{label} 没有刷单数据")

    content = brush_order_export.build_workbook(rows, label, shop or "全部店铺")
    filename = brush_order_export.filename_for(label)
    return Response(
        content=content,
        media_type=brush_order_export.XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )
