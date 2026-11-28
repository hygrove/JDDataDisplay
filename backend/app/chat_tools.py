# -*- coding: utf-8 -*-
"""AI 对话的数据接地层：查询工具 schema、执行分发、结果压缩、数据概览。

ADR-0016 的落地：工具是后端既有查询函数的**只读包装**——POP 与库存两套
聚合逻辑分别复用 api / inventory_api 的路由函数，口径与页面同源（SSOT），
模型只决定"调哪个、传什么参数"，执行与口径都在项目代码里。

只读铁律：本模块**绝不写**任何业务表；包装函数捕获一切异常并转成
``{"error": ...}`` 结果——查询失败 / 空库对模型而言只是"拿到的数据
说没有"，绝不炸断对话流。

Token 纪律（成本控制）：
- 明细类工具默认小页（10 条）且硬顶（20 条），模型要更多自己翻页；
- 浮点统一四舍五入（金额 2 位 / 比率 4 位），截断图片路径等大而无用的字段；
- 每个工具的返回都是"够回答问题的最小数据面"，不是接口全量转储。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import HTTPException

from ..jobs.inventory_metrics import CITY_CODES
from . import api as pop_api
from . import brush_order_api as brush_api
from . import inventory_api as inv_api
from . import ops_daily_api as ops_api
from . import pop_inventory_api as pop_inv_api
from .api import DayMetric

# ---------------------------------------------------------------------------
# 通用小工具：数值规整 / 参数夹取
# ---------------------------------------------------------------------------


def _round_floats(obj: Any, ndigits: int = 2) -> Any:
    """递归四舍五入所有 float（省 token；金额 2 位已远超业务精度）。"""
    if obj is None or isinstance(obj, (bool, str, int)):
        return obj
    if isinstance(obj, float):
        return round(obj, ndigits)
    if isinstance(obj, dict):
        return {k: _round_floats(v, ndigits) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_round_floats(v, ndigits) for v in obj]
    return obj


def _strip_keys(obj: Any, keys: tuple[str, ...] = ("image", "sku_pic", "erp_code")) -> Any:
    """递归剔除图片路径 / ERP 等对模型回答无用的键。"""
    if isinstance(obj, dict):
        return {k: _strip_keys(v, keys) for k, v in obj.items() if k not in keys}
    if isinstance(obj, list):
        return [_strip_keys(v, keys) for v in obj]
    return obj


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    """把入参安全地转成区间内整数（模型给的可能是字符串 / None / 越界值）。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _opt_float(value: Any) -> Optional[float]:
    """可选数值参数：缺省 / 非法一律 None（端点会夹回默认值）。"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _opt_str(value: Any) -> Optional[str]:
    """可选字符串参数：空白视为缺省。"""
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _default_module_id() -> str:
    """POP 默认模块（manifest 第一个）；空库时退回固定 ID 让端点报"暂无数据"。"""
    try:
        manifest = pop_api.get_manifest()
        if manifest.modules:
            return manifest.modules[0].module_id
    except Exception:  # noqa: BLE001 —— 空库 / 库异常都走兜底
        pass
    return "pop_spu_detail"


def _pop_module_range(module_id: str) -> tuple[Optional[str], Optional[str]]:
    """模块全区间（首日, 末日）；空库 / 模块未登记 / 查库异常返回 (None, None)。"""
    try:
        manifest = pop_api.get_manifest()
        for mod in manifest.modules:
            if mod.module_id == module_id and mod.date_range:
                return mod.date_range[0], mod.date_range[-1]
    except Exception:  # noqa: BLE001 —— 回显只是增强，取不到不阻断查询
        pass
    return None, None


def get_pop_data_end() -> Optional[str]:
    """POP 全部模块里的最新日期（"本月至今"的锚）；空库 / 异常返回 None。"""
    try:
        manifest = pop_api.get_manifest()
        ends = [mod.date_range[-1] for mod in manifest.modules if mod.date_range]
        return max(ends) if ends else None
    except Exception:  # noqa: BLE001 —— 锚点只是增强，取不到退化为"未知"
        return None


def _queried_range(
    module_id: str, start: Optional[str], end: Optional[str]
) -> list[Optional[str]]:
    """实际查询区间的回显：漏传日期 = 模块全区间。

    manifest 取不到时退化为 [None, None]（区间未知，但不阻断查询本身）。
    与 SpuAnalysisOut 自带的 date_range（实际有数据的日期）语义不同：
    这里回显的是**查询口径**，供模型核对是否等于用户所问区间。
    """
    full_start, full_end = _pop_module_range(module_id)
    return [start or full_start, end or full_end]


# ---------------------------------------------------------------------------
# POP 指标区间聚合：与 MetricRecord / transforms 同一套「先求和再相除」
# ---------------------------------------------------------------------------

# 11 个可累加原始列（与 sources.base.LONG_COLUMNS 的口径说明一致）
_POP_SUM_KEYS = (
    "visitors", "buyers", "orders", "items", "amount",
    "search_impressions", "search_clicks",
    "promotion_cost", "promotion_amount",
    "refund_orders", "refund_amount",
)


def _pop_interval_metrics(days: list[DayMetric]) -> dict[str, Any]:
    """把逐日指标聚合为区间指标。

    ⚠️ 比率一律「先分别累加分子分母再相除」（ai-rules §2 SSOT），
    与 MetricRecord 各字段的定义逐条对应——绝不逐日求平均。
    """
    sums = {k: 0.0 for k in _POP_SUM_KEYS}
    for d in days:
        m = d.metrics
        for k in _POP_SUM_KEYS:
            sums[k] += getattr(m, k, None) or 0.0

    def ratio(num: float, den: float) -> Optional[float]:
        return round(num / den, 4) if den else None

    return {
        **{k: round(v, 2) for k, v in sums.items()},
        "conversion_rate": ratio(sums["buyers"], sums["visitors"]),
        "avg_price": ratio(sums["amount"], sums["buyers"]),
        "search_click_rate": ratio(sums["search_clicks"], sums["search_impressions"]),
        "roi": ratio(sums["promotion_amount"], sums["promotion_cost"]),
        "promotion_ratio": ratio(sums["promotion_cost"], sums["amount"]),
    }


# ---------------------------------------------------------------------------
# 工具实现（全部只读；异常统一由 execute_tool 兜底转 error 结果）
# ---------------------------------------------------------------------------


def _tool_pop_module_summary(args: dict[str, Any]) -> dict[str, Any]:
    """POP 模块汇总：店铺×日期趋势、TOP SPU、店铺区间汇总。"""
    module_id = _opt_str(args.get("module_id")) or _default_module_id()
    summary = pop_api.get_summary(module_id)
    data = _strip_keys(_round_floats(summary.model_dump(mode="json")))
    data.pop("module_id", None)
    data.pop("updated_at", None)
    # 汇总是全区间口径：显式回显，防止模型把全区间数字当"本月"引用
    data["queried_range"] = _queried_range(module_id, None, None)
    return data


def _tool_pop_rows(args: dict[str, Any]) -> dict[str, Any]:
    """POP 明细分页：按店铺 / 日期区间 / 关键词过滤，按指标排序。"""
    module_id = _opt_str(args.get("module_id")) or _default_module_id()
    start = _opt_str(args.get("start"))
    end = _opt_str(args.get("end"))
    result = pop_api.get_rows(
        module_id=module_id,
        shop=_opt_str(args.get("shop")),
        start=start,
        end=end,
        date=None,
        keyword=_opt_str(args.get("keyword")),
        sort_by=_opt_str(args.get("sort_by")),
        sort_order=_opt_str(args.get("sort_order")) or "desc",
        page=_clamp_int(args.get("page"), 1, 1, 1000),
        page_size=_clamp_int(args.get("page_size"), 10, 1, 20),
    )
    rows = []
    for r in result.rows:
        # 单日模式 days 仅 1 项；区间模式承载全部数据——统一从 days 聚合
        days = r.days or ([DayMetric(date=r.date, metrics=r.metrics)] if r.date else [])
        rows.append(
            {
                "shop": r.shop,
                "spu": r.spu,
                "spu_name": r.spu_name,
                "category": r.category,
                "dates": [days[0].date, days[-1].date] if days else [],
                "metrics": _pop_interval_metrics(days),
            }
        )
    return {
        # 回显实际查询区间：漏传日期=全区间，模型据此发现自己查错了口径
        "queried_range": _queried_range(module_id, start, end),
        "total": result.total,
        "page": result.page,
        "page_size": result.page_size,
        "rows": rows,
    }


def _tool_pop_spu_analysis(args: dict[str, Any]) -> dict[str, Any]:
    """单品分析：某 SPU 逐日指标 + 工作日/节假日对比 + 综合分析文案。"""
    spu = _opt_str(args.get("spu"))
    if not spu:
        return {"error": "缺少参数 spu（SPU 编号）"}
    module_id = _opt_str(args.get("module_id")) or _default_module_id()
    start = _opt_str(args.get("start"))
    end = _opt_str(args.get("end"))
    out = pop_api.get_spu_analysis(
        module_id=module_id,
        spu=spu,
        shop=_opt_str(args.get("shop")),
        start=start,
        end=end,
    )
    data = _strip_keys(_round_floats(out.model_dump(mode="json")))
    data["queried_range"] = _queried_range(module_id, start, end)
    return data


def _tool_inventory_summary(args: dict[str, Any]) -> dict[str, Any]:
    """库存 KPI 汇总（现货 / 在途 / 滞销等全国口径）。"""
    return _round_floats(
        inv_api.get_summary(shop=_opt_str(args.get("shop")), date=_opt_str(args.get("date")))
    )


# 库存行投影：身份列 + 全国关键指标 + 8 城现货/滞销（转中文可读名）
_INV_ID_KEYS = ("date", "shop", "sku", "sku_name", "spu", "category", "seller", "shelf_status")
_INV_NAT_KEYS = ("nat_stock", "nat_stock_units", "nat_slow", "nat_unsalable")


def _project_inv_row(row: dict[str, Any]) -> dict[str, Any]:
    """把 184 列的库存宽表行压缩成模型需要的小字典。"""
    out: dict[str, Any] = {}
    for k in _INV_ID_KEYS:
        v = row.get(k)
        if v not in (None, ""):
            out[k] = v
    for k in _INV_NAT_KEYS:
        v = row.get(k)
        if v is not None:
            out[k] = _round_floats(v)
    for city, code in CITY_CODES.items():
        for suffix, label in (("stock", "现货库存"), ("slow", "滞销件数")):
            v = row.get(f"{code}_{suffix}")
            if v is not None:
                out[f"{city}{label}"] = _round_floats(v)
    if row.get("slow_cities"):
        out["slow_cities"] = row["slow_cities"]
    return out


def _tool_inventory_rows(args: dict[str, Any]) -> dict[str, Any]:
    """库存明细分页：按店铺 / 日期 / 关键词 / 类目过滤，按指标排序。"""
    result = inv_api.get_rows(
        shop=_opt_str(args.get("shop")),
        date=_opt_str(args.get("date")),
        keyword=_opt_str(args.get("keyword")),
        # 多选参数允许数组或逗号串（端点按逗号分隔解析）
        category=_opt_str(",".join(args["category"]) if isinstance(args.get("category"), list) else args.get("category")),
        seller=_opt_str(",".join(args["seller"]) if isinstance(args.get("seller"), list) else args.get("seller")),
        shelf_status=_opt_str(",".join(args["shelf_status"]) if isinstance(args.get("shelf_status"), list) else args.get("shelf_status")),
        sort_by=_opt_str(args.get("sort_by")),
        sort_order=_opt_str(args.get("sort_order")) or "desc",
        page=_clamp_int(args.get("page"), 1, 1, 1000),
        page_size=_clamp_int(args.get("page_size"), 10, 1, 20),
    )
    return {
        "total": result["total"],
        "page": result["page"],
        "page_size": result["page_size"],
        "rows": [_project_inv_row(r) for r in result["rows"]],
        "totals": _round_floats(result.get("totals") or {}),
        "city_totals": _round_floats(result.get("city_totals") or {}),
    }


# 补货行投影：保留建议量与判定依据，剔除图片 / ERP / 分组装配
_RESTOCK_KEYS = (
    "sku", "sku_name", "shop", "city", "category", "shelf_status",
    "stock", "purchase", "out", "velocity", "velocity_kind", "avail",
    "sellable_days", "lost_sales", "gap_flag", "target", "qty", "status",
)


def _tool_inventory_restock(args: dict[str, Any]) -> dict[str, Any]:
    """补货建议清单（默认参数 9 天 / 20% / 14 日窗，可覆盖）。"""
    result = inv_api.get_restock(
        shop=_opt_str(args.get("shop")),
        date=_opt_str(args.get("date")),
        keyword=_opt_str(args.get("keyword")),
        days=_opt_float(args.get("days")),
        safety=_opt_float(args.get("safety")),
        window=_opt_float(args.get("window")),
    )
    data = result.model_dump(mode="json") if hasattr(result, "model_dump") else dict(result)
    rows = [
        {k: _round_floats(r.get(k)) for k in _RESTOCK_KEYS if r.get(k) not in (None, "")}
        for r in data.get("rows", [])
    ][:30]
    return {
        "params": _round_floats(data.get("params") or {}),
        "totals": _round_floats(data.get("totals") or {}),
        "row_count": len(data.get("rows", [])),
        "rows": rows,
    }


def _tool_inventory_alerts(args: dict[str, Any]) -> dict[str, Any]:
    """8 城库存预警汇总：每城阈值、红/黄/绿计数、建议补货合计。"""
    return _round_floats(
        inv_api.get_alerts_summary(shop=_opt_str(args.get("shop")), date=_opt_str(args.get("date")))
    )


# ---------------------------------------------------------------------------
# 店铺运营数据（ops_shop_daily）：区间汇总 / 店铺排名 / 明细分页
# ---------------------------------------------------------------------------

# 排名行固定携带的核心指标：排名之外，模型常要「为什么它高」的旁证
# （访客、转化、客单、推广花费、ROI）；其余指标走 summary 全量。
_OPS_RANK_CORE = (
    "sales_amount", "visitors", "buyers", "conversion_rate", "avg_price",
    "promo_cost", "promo_order_amount", "roi",
)
# 比率类指标以小数存储（0.075 = 7.5%）：保留 4 位；金额 / 计数保留 2 位。
# ⛔ 不能统一 2 位：转化率会被抹成 0.07，模型引用时失真。
_OPS_RATIO_4D = ("conversion_rate", "jd_union_commission_rate")


def _round_ops_values(values: dict[str, Any]) -> dict[str, Any]:
    """运营指标四舍五入：比率 4 位（0.0750），金额 / 计数 2 位。"""
    return {
        k: (round(v, 4) if k in _OPS_RATIO_4D else round(v, 2))
        if isinstance(v, float) else v
        for k, v in values.items()
    }


def _ops_range(args: dict[str, Any], meta: Any) -> tuple[Optional[str], Optional[str]]:
    """运营查询区间：缺省 = 库内全区间（含头含尾）。"""
    return (
        _opt_str(args.get("start")) or meta.data_from,
        _opt_str(args.get("end")) or meta.data_through,
    )


def _tool_ops_daily_summary(args: dict[str, Any]) -> dict[str, Any]:
    """店铺运营区间汇总：KPI + 按指标排序的店铺排名 + 全库月度趋势。

    口径与「运营数据」页同源：汇总 / 排名全部复用 ``ops_daily_api.get_data``，
    派生指标由服务端按 SUM/SUM 重算（⛔ 工具层不得自行拼比率或求平均）。
    """
    meta = ops_api.get_meta()
    start, end = _ops_range(args, meta)
    if not start or not end:
        return {"error": "店铺运营数据尚未导入（ops_shop_daily 为空）"}
    shop = _opt_str(args.get("shop"))
    shop_type = _opt_str(args.get("shop_type"))
    top_metric = _opt_str(args.get("top_metric")) or "sales_amount"
    valid_keys = {m.metric_key for m in meta.metrics}
    if top_metric not in valid_keys:
        return {
            "error": f"未知指标 key：{top_metric}（可用：{', '.join(sorted(valid_keys))}）"
        }

    # all_rows 必须显式 False：直接调用端点函数时 FastAPI 的 Query 默认值是
    # 对象（真值），不传会走「全量导出」分支——返回全部行且忽略 page_size。
    data = ops_api.get_data(
        start=start, end=end, shop=shop, shop_type=shop_type, page=1, page_size=1,
        all_rows=False,
    )
    ranking: list[dict[str, Any]] = []
    # 一店一次汇总：复用端点函数，派生值口径与页面 KPI 完全一致。
    targets = [shop] if shop else list(meta.shops)
    for target in targets:
        sub = data if shop else ops_api.get_data(
            start=start, end=end, shop=target, shop_type=shop_type, page=1, page_size=1,
            all_rows=False,
        )
        if sub.total <= 0:
            continue
        sub_values = _round_ops_values(sub.summary)
        ranking.append(
            {
                "shop": target,
                "shop_type": meta.shop_type_by_shop.get(target),
                "value": sub_values.get(top_metric),
                "day_count": sub.day_count,
                **{k: sub_values.get(k) for k in _OPS_RANK_CORE},
            }
        )
    ranking.sort(key=lambda r: (r["value"] is None, -(r["value"] or 0.0), r["shop"]))

    monthly = [
        {
            "month": p.month,
            "sales_amount": None if p.sales_amount is None else round(p.sales_amount, 2),
            "visitors": None if p.visitors is None else round(p.visitors, 2),
            "by_type": {
                t: (None if v is None else round(v, 2)) for t, v in p.by_type.items()
            },
        }
        for p in data.monthly
    ]
    return {
        "queried_range": [start, end],
        "data_available": [meta.data_from, meta.data_through],
        "filters": {"shop": shop, "shop_type": shop_type},
        "total_rows": data.total,
        "day_count": data.day_count,
        "shop_count": len(ranking),
        "summary": _round_ops_values(data.summary),
        "ranking": {"metric": top_metric, "rows": ranking},
        "monthly": monthly,
        "notes": (
            "运营数据是店铺 × 日粒度；summary 是筛选区间整体（派生指标 = SUM/SUM）。"
            "monthly 是全库历史月度走势（不受 start/end 筛选、仅跟随 shop），看长期趋势用。"
            "比率以小数返回（0.075 = 7.5%），ROI 为倍数。"
        ),
    }


def _tool_ops_daily_rows(args: dict[str, Any]) -> dict[str, Any]:
    """店铺运营明细：按日期区间 / 店铺 / 类型过滤的店铺日粒度行（分页）。"""
    meta = ops_api.get_meta()
    start, end = _ops_range(args, meta)
    if not start or not end:
        return {"error": "店铺运营数据尚未导入（ops_shop_daily 为空）"}
    page = _clamp_int(args.get("page"), 1, 1, 1000)
    page_size = _clamp_int(args.get("page_size"), 10, 1, 20)
    data = ops_api.get_data(
        start=start,
        end=end,
        shop=_opt_str(args.get("shop")),
        shop_type=_opt_str(args.get("shop_type")),
        page=page,
        page_size=page_size,
        all_rows=False,
    )
    return {
        "queried_range": [start, end],
        "data_available": [meta.data_from, meta.data_through],
        "filters": {
            "shop": _opt_str(args.get("shop")),
            "shop_type": _opt_str(args.get("shop_type")),
        },
        "total": data.total,
        "page": data.page,
        "page_size": data.page_size,
        "rows": [
            {
                "date": r.date,
                "shop": r.shop,
                "shop_type": r.shop_type,
                "values": _round_ops_values(r.values),
            }
            for r in data.rows
        ],
        "notes": (
            "单行 = 一天一家店的原始值；区间聚合 / 排名请用 ops_daily_summary，"
            "⛔ 不要对明细行自行求平均充当区间指标。"
        ),
    }


# ---------------------------------------------------------------------------
# 刷单台账（brush_order）：区间 KPI / 店铺排名 / 组明细分页
# ---------------------------------------------------------------------------

# 与 brush_order_api.PAGE_SIZES 同源的白名单（模型给其它值一律回 20，省 token）
_BRUSH_PAGE_SIZES = (20, 30, 50)


def _brush_range(args: dict[str, Any], meta: Any) -> tuple[Optional[str], Optional[str]]:
    """刷单查询区间：缺省 = 库内全区间（含头含尾）。"""
    return (
        _opt_str(args.get("start")) or meta.date_from,
        _opt_str(args.get("end")) or meta.data_through,
    )


def _tool_brush_order_summary(args: dict[str, Any]) -> dict[str, Any]:
    """刷单区间汇总：KPI + 按总金额倒序的店铺排名（口径与刷单页同源）。"""
    meta = brush_api.get_meta()
    start, end = _brush_range(args, meta)
    if not start or not end:
        return {"error": "刷单数据尚未导入（brush_order 为空）"}
    shop = _opt_str(args.get("shop"))
    data = brush_api.get_data(
        start=start, end=end, shop=shop, group="date", page=1, page_size=20
    )
    shops = brush_api.get_shops(start=start, end=end, shop=shop)
    return {
        "queried_range": [start, end],
        "data_available": [meta.date_from, meta.data_through],
        "filters": {"shop": shop},
        "kpi": _round_floats(data.kpi.model_dump(mode="json")),
        "total_rows": data.total_rows,
        "by_shop": [
            {
                "shop": s.shop,
                "orders": s.orders,
                "amount": None if s.amount is None else round(s.amount, 2),
                "commission": None if s.commission is None else round(s.commission, 2),
                "total": None if s.total is None else round(s.total, 2),
            }
            for s in shops
        ],
        "notes": (
            "金额 = 刷单本金，佣金单列，total = 金额 + 佣金；kpi 是筛选区间整体口径，"
            "by_shop 已按 total 倒序。单笔订单明细用 brush_order_rows。"
        ),
    }


def _tool_brush_order_rows(args: dict[str, Any]) -> dict[str, Any]:
    """刷单订单明细：按日期或店铺分组的台账（整组不跨页）。"""
    meta = brush_api.get_meta()
    start, end = _brush_range(args, meta)
    if not start or not end:
        return {"error": "刷单数据尚未导入（brush_order 为空）"}
    group = _opt_str(args.get("group")) or "date"
    if group not in ("date", "shop"):
        return {"error": "group 只支持 date（按日期）或 shop（按店铺）"}
    size = _clamp_int(args.get("page_size"), 20, 20, 50)
    if size not in _BRUSH_PAGE_SIZES:
        size = 20
    data = brush_api.get_data(
        start=start,
        end=end,
        shop=_opt_str(args.get("shop")),
        group=group,
        page=_clamp_int(args.get("page"), 1, 1, 1000),
        page_size=size,
    )
    return {
        "queried_range": [start, end],
        "data_available": [meta.date_from, meta.data_through],
        "group_by": data.group_by,
        "kpi": _round_floats(data.kpi.model_dump(mode="json")),
        "page": data.page,
        "page_size": data.page_size,
        "page_start_index": data.page_start_index,
        "total_rows": data.total_rows,
        "total_pages": data.total_pages,
        "groups": [
            {
                "key": g.key,
                "summary": _round_floats(g.summary.model_dump(mode="json")),
                "rows": [
                    {
                        "date": r.date,
                        "shop": r.shop,
                        "order_no": r.order_no,
                        "amount": None if r.amount is None else round(r.amount, 2),
                        "commission": (
                            None if r.commission is None else round(r.commission, 2)
                        ),
                        **({"manual": True} if r.is_manual else {}),
                    }
                    for r in g.rows
                ],
            }
            for g in data.groups
        ],
        "notes": (
            "组永不跨页：每组 summary 是该组全量（不是本页可见部分）；"
            "page_start_index 从 1 起。"
        ),
    }


# ---------------------------------------------------------------------------
# POP 店铺库存（inv_pop_inventory）：KPI / SKU×7 城明细 / 城市预警统计
# ---------------------------------------------------------------------------


def _pop_thresholds() -> dict[str, float]:
    """7 城可售预警阈值（城市名 → 阈值）。"""
    return {c.city: c.threshold for c in pop_inv_api.get_alerts_summary().cities}


def _tool_pop_inventory_summary(args: dict[str, Any]) -> dict[str, Any]:
    """POP 库存最新快照 KPI：总现货 / 预占 / 可售 / 覆盖 + 7 城阈值。"""
    data = _round_floats(pop_inv_api.get_summary().model_dump(mode="json"))
    data["thresholds"] = _pop_thresholds()
    data["note"] = (
        "POP 库存数据尚未摄入（空库）"
        if not data.get("data_through")
        else "available = 现货 - 店铺预占 - 组合装占用；thresholds 为 7 城可售预警线。"
    )
    return data


def _tool_pop_inventory_rows(args: dict[str, Any]) -> dict[str, Any]:
    """POP 库存 SKU 明细（以 SKU 为单位，每行携带固定 7 城库存）。"""
    result = pop_inv_api.get_rows(
        shop=_opt_str(args.get("shop")),
        date=_opt_str(args.get("date")),
        keyword=_opt_str(args.get("keyword")),
        sort_by=_opt_str(args.get("sort_by")),
        sort_order=_opt_str(args.get("sort_order")) or "desc",
        page=_clamp_int(args.get("page"), 1, 1, 1000),
        page_size=_clamp_int(args.get("page_size"), 10, 1, 50),
    )
    return {
        "data_through": result.data_through,
        "total": result.total,
        "page": result.page,
        "page_size": result.page_size,
        "rows": [
            {
                "sku": r.sku,
                "product_name": r.product_name,
                "shop": r.shop,
                "total_stock": round(r.total_stock, 2),
                "total_available": round(r.total_available, 2),
                "cities": [
                    {
                        "city": c.city,
                        "stock": round(c.stock_qty, 2),
                        "prestore": round(c.shop_prestore, 2),
                        "combo": round(c.combo_occupy, 2),
                        "available": round(c.available, 2),
                    }
                    for c in r.cities
                ],
            }
            for r in result.rows
        ],
        "notes": "每行 = 一个 SKU 在 7 城的库存；无数据的城市补 0 列出。",
    }


def _tool_pop_inventory_alerts(args: dict[str, Any]) -> dict[str, Any]:
    """POP 库存城市级统计：每城可售合计、断货 SKU 数、低于阈值 SKU 数。

    ⚠️ 判定与页面 `popInventory.ts:popBelowThreshold` 同规则：
    断货 = 可售 ≤ 0；低于阈值 = 可售 > 0 且 可售 < 该城阈值（阈值 0 = 不检测）。
    """
    matrix = pop_inv_api.get_matrix(
        shop=_opt_str(args.get("shop")), keyword=_opt_str(args.get("keyword"))
    )
    alert_cities = pop_inv_api.get_alerts_summary().cities
    thresholds = {c.city: c.threshold for c in alert_cities}
    stats: dict[str, dict[str, Any]] = {
        c.city: {
            "city": c.city,
            "threshold": c.threshold,
            "sku_count": 0,
            "stock": 0.0,
            "available": 0.0,
            "out_of_stock": 0,
            "below_threshold": 0,
        }
        for c in alert_cities
    }
    for row in matrix.rows:
        for cell in row.cities:
            stat = stats.setdefault(
                cell.city,
                {
                    "city": cell.city,
                    "threshold": thresholds.get(cell.city),
                    "sku_count": 0,
                    "stock": 0.0,
                    "available": 0.0,
                    "out_of_stock": 0,
                    "below_threshold": 0,
                },
            )
            stat["sku_count"] += 1
            stat["stock"] += cell.stock_qty
            stat["available"] += cell.available
            if cell.available <= 0:
                stat["out_of_stock"] += 1
            elif stat["threshold"] and cell.available < stat["threshold"]:
                stat["below_threshold"] += 1
    for stat in stats.values():
        stat["stock"] = round(stat["stock"], 2)
        stat["available"] = round(stat["available"], 2)
    return {
        "data_through": matrix.data_through,
        "sku_total": matrix.total,
        "cities": list(stats.values()),
        "notes": (
            "below_threshold = 可售低于该城阈值（阈值 0 = 不检测）；"
            "out_of_stock = 可售 ≤ 0。与 POP 库存页矩阵着色规则一致。"
        ),
    }


# ---------------------------------------------------------------------------
# 工具 schema（OpenAI function calling 格式，描述即模型的"使用说明书"）
# ---------------------------------------------------------------------------

_POP_MODULE_DESC = "POP 单品明细模块的 module_id，如 pop_spu_detail；缺省用默认模块"
_DATE_DESC = "日期 YYYY-MM-DD"

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "pop_module_summary",
            "description": (
                "POP 销售模块汇总：店铺×日期逐日趋势（daily）、TOP SPU 榜单（top_spus）、"
                "店铺区间汇总（shop_totals）。适合回答「整体卖得怎么样」「哪家店铺最强」"
                "「TOP 商品是什么」类问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {"module_id": {"type": "string", "description": _POP_MODULE_DESC}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pop_rows",
            "description": (
                "POP 销售明细分页查询：按店铺 / 日期区间 / 关键词（SPU 号或商品名）过滤，"
                "按指标排序后取一页。适合回答「某段时间哪些商品销售额最高 / 访客最多」"
                "「某个商品卖了多少」类问题。返回的 metrics 是区间合计（比率已按先求和"
                "再相除的正确口径算好）。返回的 queried_range 是本次实际查询的日期区间"
                "（未传 start/end 即全区间）——回答前必须核对它与用户所问区间一致。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "module_id": {"type": "string", "description": _POP_MODULE_DESC},
                    "shop": {"type": "string", "description": "店铺名；缺省=全部店铺"},
                    "start": {"type": "string", "description": f"起始日期，{_DATE_DESC}"},
                    "end": {"type": "string", "description": f"截止日期，{_DATE_DESC}"},
                    "keyword": {"type": "string", "description": "SPU 编号或商品名称的模糊搜索词"},
                    "sort_by": {
                        "type": "string",
                        "description": (
                            "排序指标：visitors 访客 / buyers 成交客户 / orders 订单 / "
                            "items 件数 / amount 成交金额 / promotion_cost 推广花费 / "
                            "refund_amount 退款金额 等，也可 spu / shop"
                        ),
                    },
                    "sort_order": {"type": "string", "enum": ["asc", "desc"]},
                    "page": {"type": "integer", "description": "页码，从 1 开始"},
                    "page_size": {"type": "integer", "description": "每页条数（最大 20）"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pop_spu_analysis",
            "description": (
                "单个 SPU 的深度分析：逐日指标、工作日/节假日对比、自动生成的分析结论"
                "（insight）。适合回答「这个商品最近表现如何 / 周末和平时差多少」。"
                "建议传 start/end 限定区间，避免全区间数据过大。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "spu": {"type": "string", "description": "SPU 编号（必填）"},
                    "module_id": {"type": "string", "description": _POP_MODULE_DESC},
                    "shop": {"type": "string", "description": "店铺名；缺省=该 SPU 全部店铺合计"},
                    "start": {"type": "string", "description": f"起始日期，{_DATE_DESC}"},
                    "end": {"type": "string", "description": f"截止日期，{_DATE_DESC}"},
                },
                "required": ["spu"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventory_summary",
            "description": (
                "库存 KPI 汇总：现货库存总量、在途、滞销等全国口径合计。适合回答"
                "「现在库存总量多少」「滞销压了多少货」类问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shop": {"type": "string", "description": "店铺/业务线名；缺省=全部"},
                    "date": {"type": "string", "description": f"快照日期，{_DATE_DESC}；缺省=每店各自最新"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventory_rows",
            "description": (
                "库存明细分页查询：按店铺 / 快照日期 / 关键词（SKU / 商品名 / SPU）过滤，"
                "按指标排序。返回每行的全国现货 / 滞销与 8 城分城数据。适合回答"
                "「哪些 SKU 库存最高 / 滞销最严重」「某商品各城市库存分布」。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shop": {"type": "string", "description": "店铺/业务线名；缺省=全部"},
                    "date": {"type": "string", "description": f"快照日期，{_DATE_DESC}；缺省=每店各自最新"},
                    "keyword": {"type": "string", "description": "SKU / 商品名称 / SPU 模糊搜索"},
                    "category": {"type": "string", "description": "三级类目，多个逗号分隔"},
                    "seller": {"type": "string", "description": "销售员，多个逗号分隔"},
                    "shelf_status": {"type": "string", "description": "上下柜状态，多个逗号分隔"},
                    "sort_by": {
                        "type": "string",
                        "description": "排序指标 key：nat_stock 全国现货 / nat_slow 全国滞销 / bj_stock 北京现货 等",
                    },
                    "sort_order": {"type": "string", "enum": ["asc", "desc"]},
                    "page": {"type": "integer", "description": "页码，从 1 开始"},
                    "page_size": {"type": "integer", "description": "每页条数（最大 20）"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventory_restock",
            "description": (
                "补货建议清单：按销速与安全系数算出的每 SKU × 城市建议补货量"
                "（含销速可信度、缺货损失、预警状态）。适合回答「哪些货该补了 / "
                "每个城市补多少」。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shop": {"type": "string", "description": "店铺/业务线名；缺省=全部"},
                    "date": {"type": "string", "description": f"快照日期，{_DATE_DESC}；缺省=最新"},
                    "keyword": {"type": "string", "description": "SKU / 商品名称 / SPU 模糊搜索"},
                    "days": {"type": "number", "description": "覆盖天数，默认 9，范围 [1,60]"},
                    "safety": {"type": "number", "description": "安全系数，默认 0.2（20%）"},
                    "window": {"type": "integer", "description": "销速窗口天数：7/14/30，默认 14"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inventory_alerts",
            "description": (
                "8 城库存预警汇总：每城阈值、红/黄/绿 SKU 计数与建议补货合计。"
                "适合回答「哪个城市库存告急 / 预警最多」。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shop": {"type": "string", "description": "店铺/业务线名；缺省=全部"},
                    "date": {"type": "string", "description": f"快照日期，{_DATE_DESC}；缺省=最新"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ops_daily_summary",
            "description": (
                "店铺运营数据区间汇总：销售额 / 访客 / 成交人数 / 转化率 / 客单价 / 推广花费 / "
                "退款 / 客诉评分等 24 个指标的整体 KPI，按任意指标排序的店铺排名，以及全库"
                "月度销售 / 访客趋势。适合回答「本月哪家店销售额最高」「整体转化率多少」"
                "「自营和 POP 各卖了多少」类问题。日期缺省 = 库内全区间；返回的 "
                "queried_range 是实际查询区间，回答前必须核对。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": f"起始日期，{_DATE_DESC}"},
                    "end": {"type": "string", "description": f"截止日期，{_DATE_DESC}"},
                    "shop": {"type": "string", "description": "店铺名精确匹配；缺省=全部店铺"},
                    "shop_type": {
                        "type": "string",
                        "description": "店铺类型（如 self / pop，取值见数据概览）；缺省=全部",
                    },
                    "top_metric": {
                        "type": "string",
                        "description": (
                            "店铺排名所用指标 key，默认 sales_amount；"
                            "可用 key 见系统提示词里的运营指标字典"
                        ),
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ops_daily_rows",
            "description": (
                "店铺运营明细分页：按日期区间 / 店铺 / 店铺类型过滤，返回店铺 × 日粒度的"
                "24 个指标原始值。适合回答「某店某天卖了多少」「某几天的访客明细」。"
                "区间聚合 / 排名请用 ops_daily_summary，⛔ 不要对明细行求平均充当区间值。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": f"起始日期，{_DATE_DESC}"},
                    "end": {"type": "string", "description": f"截止日期，{_DATE_DESC}"},
                    "shop": {"type": "string", "description": "店铺名精确匹配；缺省=全部"},
                    "shop_type": {"type": "string", "description": "店铺类型；缺省=全部"},
                    "page": {"type": "integer", "description": "页码，从 1 开始"},
                    "page_size": {"type": "integer", "description": "每页条数（最大 20）"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "brush_order_summary",
            "description": (
                "刷单（补单）台账区间汇总：总金额、总佣金、订单数、覆盖天数、店铺数，"
                "以及按总金额倒序的店铺排名（金额 / 佣金 / 合计）。适合回答"
                "「本月刷了多少单」「哪家店刷单金额最高」类问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": f"起始日期，{_DATE_DESC}"},
                    "end": {"type": "string", "description": f"截止日期，{_DATE_DESC}"},
                    "shop": {"type": "string", "description": "店铺名精确匹配；缺省=全部"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "brush_order_rows",
            "description": (
                "刷单订单明细分页：按日期或店铺分组的台账（整组不跨页，每组带全量小计）。"
                "适合回答「某天刷了哪些订单」「某店最近的补单记录」。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {"type": "string", "description": f"起始日期，{_DATE_DESC}"},
                    "end": {"type": "string", "description": f"截止日期，{_DATE_DESC}"},
                    "shop": {"type": "string", "description": "店铺名精确匹配；缺省=全部"},
                    "group": {
                        "type": "string",
                        "enum": ["date", "shop"],
                        "description": "分组维度：date 按日期 / shop 按店铺；默认 date",
                    },
                    "page": {"type": "integer", "description": "页码，从 1 开始"},
                    "page_size": {
                        "type": "integer",
                        "enum": [20, 30, 50],
                        "description": "每页行预算（整组不跨页，实际行数可能略少）",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pop_inventory_summary",
            "description": (
                "POP 店铺库存最新快照 KPI：总现货、店铺预占、组合装占用、可售合计、SKU 数、"
                "店铺数、7 城履约覆盖与缺货格数，并附 7 城可售预警阈值。"
                "适合回答「POP 库存现在还压了多少货」「整体可售多少」。"
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pop_inventory_rows",
            "description": (
                "POP 库存 SKU 明细：每个 SKU 一行，携带固定 7 城的现货 / 预占 / 组合装 / 可售。"
                "可按店铺 / 快照日期 / 关键词过滤，按库存或可售排序。适合回答"
                "「某 SKU 各城市库存多少」「哪些 SKU 总库存最高」类问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shop": {"type": "string", "description": "店铺名；缺省=全部"},
                    "date": {"type": "string", "description": f"快照日期，{_DATE_DESC}；缺省=最新"},
                    "keyword": {"type": "string", "description": "SKU / 商品名称 / 店铺 模糊搜索"},
                    "sort_by": {
                        "type": "string",
                        "enum": ["stock", "available"],
                        "description": "排序字段：stock 总现货 / available 总可售",
                    },
                    "sort_order": {"type": "string", "enum": ["asc", "desc"]},
                    "page": {"type": "integer", "description": "页码，从 1 开始"},
                    "page_size": {"type": "integer", "description": "每页条数（最大 50）"},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pop_inventory_alerts",
            "description": (
                "POP 库存 7 城预警统计：每城可售合计、断货 SKU 数、低于阈值 SKU 数"
                "（判定与页面矩阵着色一致）。适合回答「哪个城市 POP 库存告急」"
                "「哪些城市可售低于预警线」类问题。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "shop": {"type": "string", "description": "店铺名；缺省=全部"},
                    "keyword": {"type": "string", "description": "SKU / 商品名称 模糊搜索"},
                },
                "additionalProperties": False,
            },
        },
    },
]

# 工具名 → 实现的分发表（execute_tool 的唯一事实来源）
_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "pop_module_summary": _tool_pop_module_summary,
    "pop_rows": _tool_pop_rows,
    "pop_spu_analysis": _tool_pop_spu_analysis,
    "inventory_summary": _tool_inventory_summary,
    "inventory_rows": _tool_inventory_rows,
    "inventory_restock": _tool_inventory_restock,
    "inventory_alerts": _tool_inventory_alerts,
    "ops_daily_summary": _tool_ops_daily_summary,
    "ops_daily_rows": _tool_ops_daily_rows,
    "brush_order_summary": _tool_brush_order_summary,
    "brush_order_rows": _tool_brush_order_rows,
    "pop_inventory_summary": _tool_pop_inventory_summary,
    "pop_inventory_rows": _tool_pop_inventory_rows,
    "pop_inventory_alerts": _tool_pop_inventory_alerts,
}

_TOOL_NAMES = tuple(_HANDLERS)


def execute_tool(name: str, args: Optional[dict[str, Any]]) -> dict[str, Any]:
    """执行一个查询工具，永远返回可 JSON 序列化的 dict（绝不抛出）。

    Args:
        name: 工具名（模型给出的 function name）。
        args: 模型给出的参数 dict；None / 非 dict 一律当空参。

    Returns:
        dict[str, Any]: 工具结果；查询失败 / 空库 / 参数错误时为
        ``{"error": "<面向模型的可读说明>"}``——模型据此向用户说明
        "没有数据"，而不是让对话流中断。
    """
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"error": f"未知工具：{name}（可用：{' / '.join(_TOOL_NAMES)}）"}
    if not isinstance(args, dict):
        args = {}
    try:
        return handler(args)
    except HTTPException as e:
        # 端点主动抛的业务错误（404 暂无数据 / 模块未登记等）→ 转成模型可读结果
        return {"error": str(e.detail)}
    except Exception as e:  # noqa: BLE001 —— 接地层的存在意义：单工具失败不炸整条对话
        return {"error": f"查询失败：{type(e).__name__}: {e}"}


def build_data_overview() -> str:
    """构建系统提示词里的动态数据概览（每次对话请求现查，秒级）。

    Returns:
        str: 多行概览文本；数据未摄入时给出明确说明（AI 会如实告知用户
        "还没数据"，而不是编造）。任何异常都吞掉——概览只是增强，不承载正确性。
    """
    lines: list[str] = []
    try:
        manifest = pop_api.get_manifest()
        for mod in manifest.modules:
            dr = mod.date_range
            rng = f"{dr[0]} ~ {dr[-1]}" if len(dr) == 2 else "（无数据）"
            lines.append(
                f"- POP 销售模块「{mod.title}」：店铺 {('、'.join(mod.shops)) or '无'}；"
                f"日期 {rng}；{mod.spu_count} 个 SPU"
            )
    except Exception:  # noqa: BLE001
        lines.append("- POP 销售数据尚未摄入（空库）")
    try:
        meta = inv_api.get_meta()
        shops = meta.get("shops") or []
        if shops:
            shop_dates = meta.get("shop_dates") or {}
            sd = "、".join(f"{s} 截至 {d}" for s, d in shop_dates.items())
            lines.append(f"- 自营库存模块：业务线 {'、'.join(shops)}；每店最新快照：{sd or '未知'}")
        else:
            lines.append("- 自营库存数据尚未摄入（空库）")
    except Exception:  # noqa: BLE001
        lines.append("- 自营库存数据尚未摄入（空库）")
    # 店铺运营：附带 24 项指标字典（key=中文名）——模型据此准确传 top_metric /
    # 解读 summary 的每个键，省掉一轮「先问字典」的往返。
    try:
        meta = ops_api.get_meta()
        if meta.total_rows:
            metric_keys = "、".join(f"{m.metric_key}={m.cn_name}" for m in meta.metrics)
            lines.append(
                f"- 店铺运营：日期 {meta.data_from} ~ {meta.data_through}；"
                f"{len(meta.shops)} 家店铺（类型：{'、'.join(meta.shop_types) or '未知'}）；"
                f"{meta.total_rows} 行店铺日数据"
            )
            lines.append(f"- 运营指标字典（key=中文名）：{metric_keys}")
        else:
            lines.append("- 店铺运营数据尚未摄入（空库）")
    except Exception:  # noqa: BLE001
        lines.append("- 店铺运营数据尚未摄入（空库）")
    try:
        bm = brush_api.get_meta()
        if bm.total_rows:
            lines.append(
                f"- 刷单台账：日期 {bm.date_from} ~ {bm.data_through}；"
                f"店铺 {'、'.join(bm.shops)}；{bm.total_rows} 条订单"
            )
        else:
            lines.append("- 刷单数据尚未摄入（空库）")
    except Exception:  # noqa: BLE001
        lines.append("- 刷单数据尚未摄入（空库）")
    try:
        ps = pop_inv_api.get_summary()
        if ps.data_through:
            lines.append(
                f"- POP 店铺库存快照：截至 {ps.data_through}；"
                f"{ps.sku_count} 个 SKU、{ps.shop_count} 家店铺、7 城"
            )
        else:
            lines.append("- POP 店铺库存尚未摄入（空库）")
    except Exception:  # noqa: BLE001
        lines.append("- POP 店铺库存尚未摄入（空库）")
    return "\n".join(lines)


def build_time_anchors() -> str:
    """各数据集最新日期（相对时间换算的锚点），逐项容错。

    Returns:
        str: 形如「POP 销售 2026-11-27；店铺运营 2026-11-27；…」；
        某个数据集取不到时该项显示「未知」，绝不因单个来源异常影响整句。
    """
    def _pop_end() -> Optional[str]:
        return get_pop_data_end()

    def _ops_end() -> Optional[str]:
        return ops_api.get_meta().data_through

    def _brush_end() -> Optional[str]:
        return brush_api.get_meta().data_through

    def _inv_end() -> Optional[str]:
        shop_dates = inv_api.get_meta().get("shop_dates") or {}
        return max(shop_dates.values()) if shop_dates else None

    def _pop_inv_end() -> Optional[str]:
        return pop_inv_api.get_summary().data_through

    labels = (
        ("POP 销售", _pop_end),
        ("店铺运营", _ops_end),
        ("刷单", _brush_end),
        ("自营库存快照", _inv_end),
        ("POP 库存快照", _pop_inv_end),
    )
    parts: list[str] = []
    for label, fn in labels:
        try:
            end = fn()
        except Exception:  # noqa: BLE001 —— 单项取不到只显示未知
            end = None
        parts.append(f"{label} {end or '未知'}")
    return "；".join(parts)
