# -*- coding: utf-8 -*-
"""``/api/ops-daily/*`` 接口验证（独立脚本 + 自制断言，⛔ 不引入 pytest）。

按 ai-rules §3：后端改完必须真导入 + 真发请求验路由（``app.routes`` 里挂的是
``_IncludedRouter`` 条目，只数注册数会误判）。本脚本用 ``TestClient`` 真发 HTTP 请求，
并用**独立公式**（不复用接口 SQL）重算派生值，防止「自己验自己」。

只读保证：前后对 6 张受保护表 + 4 张 ops 表逐表拍全行 sha256，不一致即失败。

基线取法（2026-11-24 改）：⛔ 不写死「1564 行 / 17 店 / 8~10 月」。这些数字每加
一个月报就集体变红，红海里分不清「真回归」和「数据涨了」，闸门等于没装。现在
行数 / 店数 / 首末日期 / 月份集合全部从 `ops_shop_daily` 现取，接口值与直查 SQL 比对；
「源 JSON → 库」的数据真相由 `.scratch/ops-daily/verify_month_sync.py`（独立解析、
逐格比对）负责，两者缺一层就有一类事故没人拦。另加一条覆盖断言：月报目录里有的
月份，库里就必须有，直接拦「新月份忘了同步」。⚠️ 是**子集**而非相等：日报 ETL
（ADR-0033）会把「当月」写进库，而月报目录只有**已完结**月份的文件 ⇒ 库可比目录
多出当前月份，相等断言会被它误判成红。

运行：``./.venv/Scripts/python.exe -m backend.jobs.verify_ops_daily_api``
"""
from __future__ import annotations

import os

import calendar
import hashlib
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)

from backend.app.main import app
from backend.jobs import config as job_config
from backend.jobs import ops_daily

_passed = 0
_failed: list[str] = []


def check(condition: bool, label: str) -> None:
    """记录一条断言结果。"""
    global _passed
    if condition:
        _passed += 1
        print(f"  PASS  {label}")
    else:
        _failed.append(label)
        print(f"  FAIL  {label}")


def table_hash(conn: sqlite3.Connection, table: str) -> str:
    """对一张表按主键顺序取全行内容的 sha256（用于证明接口零写入）。"""
    h = hashlib.sha256()
    for row in conn.execute(f"SELECT * FROM {table}"):
        h.update(repr(tuple(row)).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def all_hashes() -> dict[str, str]:
    """对 6 张受保护表 + 4 张 ops 表拍指纹。"""
    tables = list(ops_daily.PROTECTED_TABLES) + [
        "ops_shop_daily",
        "ops_metric_dict",
        "ops_ingest_log",
        "ops_row_tombstone",
    ]
    with closing(ops_daily.get_conn()) as conn:
        return {t: table_hash(conn, t) for t in tables}


def month_bounds(month: str) -> tuple[str, str]:
    """给定 ``YYYY-MM``，返回该自然月的首末日 ``YYYY-MM-01`` / ``YYYY-MM-末``。

    筛选类断言需要「一个完整的自然月」当样本，⛔ 不能写死 ``2026-09-01~09-30``——
    语料换了月份，样本区间就会筛到空集，断言退化成「0 == 0」的空转。
    """
    year, mm = (int(x) for x in month.split("-"))
    return f"{year}-{mm:02d}-01", f"{year}-{mm:02d}-{calendar.monthrange(year, mm)[1]:02d}"


def independent_derived(
    values: dict[str, Any], pairs: dict[str, tuple[str, str]]
) -> dict[str, float | None]:
    """用 Python 独立重算派生值：分母 > 0 且分子非 None 才除，否则 None。"""
    out: dict[str, float | None] = {}
    for key, (num, den) in pairs.items():
        n, d = values.get(num), values.get(den)
        if d is None or d <= 0 or n is None:
            out[key] = None
        else:
            out[key] = n / d
    return out


def main() -> int:
    """执行全部断言，返回进程退出码（0 全绿 / 1 有失败）。"""
    client = TestClient(app)
    before = all_hashes()

    # 语料基线**从库里现取**，⛔ 不写死「1564 行 / 17 店 / 8~10 月」这类会过期的数字：
    # 那些常量每加一个月报就集体变红，而红海里分不清「真回归」和「数据涨了」，
    # 闸门等于没有。本脚本的职责是**接口层契约**（API 返回值 vs 直查 SQL），
    # 「源文件 → 库」的数据真相核对另有独立实现的 `.scratch/ops-daily/verify_month_sync.py`
    # （不复用 ETL 解析代码，逐格比对），两者分工见 ai-rules 附录 B。
    with closing(ops_daily.get_conn()) as conn:
        corpus = dict(
            conn.execute(
                "SELECT MIN(date) AS d_from, MAX(date) AS d_through, "
                "COUNT(*) AS rows, COUNT(DISTINCT shop) AS shops FROM ops_shop_daily"
            ).fetchone()
        )
        corpus_months = [
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT substr(date,1,7) FROM ops_shop_daily ORDER BY 1"
            )
        ]
    source_months = sorted({p.name[:7] for p in ops_daily.discover_monthly_files(ops_daily.SOURCE_DIR)})
    # 「本月 + 上月」区间：给筛选类断言当样本月，随语料增长自动换位，不写死 9 月。
    sample_month = corpus_months[-2] if len(corpus_months) > 1 else corpus_months[-1]
    sample_start, sample_end = month_bounds(sample_month)
    last_month = str(corpus["d_through"])[:7]
    # 全语料区间：给「全区间 / 分页 / 导出 / 图表」这类需要覆盖全部月份的断言用，
    # 随语料增长自动换位，⛔ 不再写死 from/to。
    base = {"from": corpus["d_from"], "to": corpus["d_through"]}

    print("\n[1] meta 端点与字典驱动")
    r_meta = client.get("/api/ops-daily/meta")
    check(r_meta.status_code == 200, "GET /meta 返回 200（未被 SPA 回退吞掉）")
    check(
        "application/json" in r_meta.headers.get("content-type", ""),
        "响应是 JSON 而非 index.html",
    )
    meta = r_meta.json()
    metrics = meta.get("metrics", [])
    check(len(metrics) == 24, f"字典 24 项（实为 {len(metrics)}）")
    check(sum(m["kind"] == "atomic" for m in metrics) == 19, "19 个原子指标")
    check(sum(m["kind"] == "derived" for m in metrics) == 5, "5 个派生指标")
    required = {
        "metric_key", "cn_name", "source_name", "kind", "db_column",
        "formula", "unit", "is_baseline", "sort_order", "precision",
    }
    check(all(required <= set(m) for m in metrics), "每项含 10 个契约字段（含 precision）")
    orders = [m["sort_order"] for m in metrics]
    check(orders == sorted(orders), "sort_order 严格递增，前端列序可依赖")
    check(
        all(m["db_column"] == "" and m["formula"] for m in metrics if m["kind"] == "derived"),
        "派生项 db_column 为空且公式非空",
    )
    check(meta.get("data_through") == corpus["d_through"], f"数据截至 == 库内 MAX(date) {corpus['d_through']}")
    check(
        meta.get("data_from") == corpus["d_from"],
        f"数据起始 == 库内 MIN(date) {corpus['d_from']}（供前端「全区间」按钮）",
    )
    check(len(meta.get("shops", [])) == corpus["shops"], f"筛选项覆盖库内全部 {corpus['shops']} 个店铺")
    check(meta.get("total_rows") == corpus["rows"], f"meta.total_rows == 库内 COUNT(*) {corpus['rows']}")
    check(
        set(source_months) <= set(corpus_months),
        f"月报目录里的月份都在库内（库 {corpus_months} / 目录 {source_months}）⇒ 新增月份不会被漏同步",
    )

    # 2026-11-08 D9：店铺 → 类型映射，供筛选下拉的分组 / 徽章 / 底色。
    # 必须来自库内 DISTINCT，⛔ 不在后端写死 self/pop，也不从当前页 50 行反推
    # （后者受筛选影响会漏店）。老服务没这个字段时前端走单组扁平降级。
    type_by_shop = meta.get("shop_type_by_shop")
    is_map = isinstance(type_by_shop, dict)
    check(is_map, "/meta 下发 shop_type_by_shop 字典")
    check(
        is_map and len(type_by_shop) == corpus["shops"],
        f"映射覆盖全部 {corpus['shops']} 店（实为 {len(type_by_shop) if is_map else '缺失'}）",
    )
    check(
        is_map and set(type_by_shop) == set(meta.get("shops", [])),
        "映射 key 集合 == /meta.shops 集合",
    )
    check(
        is_map and set(type_by_shop.values()) <= set(meta.get("shop_types", [])),
        "映射值全部来自 /meta.shop_types（字典驱动，不写死类型）",
    )
    # 独立重算：直接查库逐项比对，避免「自己验自己」。
    # MIN(shop_type) 让「一店多类型」的异常未来也有确定值，不随行序漂移。
    with closing(ops_daily.get_conn()) as conn:
        pairs = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT shop, MIN(shop_type) FROM ops_shop_daily GROUP BY shop"
            )
        }
    check(
        is_map and type_by_shop == pairs,
        "映射与库内 GROUP BY shop / MIN(shop_type) 独立重算逐项一致",
    )

    print("\n[2] 参数校验与分页")
    check(client.get("/api/ops-daily/data").status_code == 422, "缺 from/to → 422")
    check(
        client.get("/api/ops-daily/data", params={"from": "2026/08/01", "to": "2026-10-31"}).status_code == 400,
        "日期格式非法 → 400",
    )
    check(
        client.get(
            "/api/ops-daily/data",
            params={"from": corpus["d_through"], "to": corpus["d_from"]},
        ).status_code == 400,
        "from 晚于 to → 400",
    )
    # 2026-11-08：⛔ 不再断言「未知 shop_type → 400」。类型集合改由库内
    # DISTINCT shop_type 驱动（/meta.shop_types），写死白名单会让新增第 3 类时
    # 筛选侧与图表侧行为不一致。未知类型按普通筛选返回空结果即可。
    unknown = client.get(
        "/api/ops-daily/data",
        params={**base, "shop_type": "xxx"},
    )
    check(unknown.status_code == 200, "未知 shop_type 不报 400（字典驱动，不写死 self/pop）")
    check(unknown.json()["total"] == 0, "未知 shop_type 按普通筛选返回 0 行")
    check(
        set(meta.get("shop_types", [])) == {"self", "pop"},
        f"/meta.shop_types 来自库内 DISTINCT shop_type（实为 {meta.get('shop_types')}）",
    )
    r = client.get("/api/ops-daily/data", params=base)
    check(r.status_code == 200, "GET /data 返回 200")
    data = r.json()
    check(
        data.get("total") == corpus["rows"],
        f"total == 库内 COUNT(*) {corpus['rows']}（实为 {data.get('total')}）",
    )
    check(len(data.get("rows", [])) == 50, "默认每页 50 行（SPEC §4.1 性能契约）")
    # D14：day_count 是「区间内有数据的天数」，⛔ 不是行数。用 DB 独立重算，
    # 并证明全部店铺时两者不等（total = 天数 × 店数），单店时才相等。
    with closing(ops_daily.get_conn()) as conn:
        expect_days = conn.execute(
            "SELECT COUNT(DISTINCT date) FROM ops_shop_daily "
            "WHERE date >= ? AND date <= ?",
            (base["from"], base["to"]),
        ).fetchone()[0]
        sample_shop = conn.execute(
            "SELECT shop FROM ops_shop_daily LIMIT 1"
        ).fetchone()[0]
    check(
        data.get("day_count") == expect_days,
        f"day_count = {expect_days}（实为 {data.get('day_count')}）",
    )
    check(
        data.get("day_count") != data.get("total"),
        "day_count 是天数、不等于 total 行数",
    )
    single = client.get(
        "/api/ops-daily/data", params={**base, "shop": sample_shop, "page_size": 1}
    ).json()
    check(
        single.get("day_count") == single.get("total"),
        "单店筛选时 day_count == total（每天一行）",
    )
    keys = {m["metric_key"] for m in metrics}
    check(
        all(set(row["values"]) == keys for row in data["rows"]),
        "每行 values 键集合 == 字典 24 个 metric_key",
    )
    page2 = client.get("/api/ops-daily/data", params={**base, "page": 2}).json()
    first_ids = {(x["date"], x["shop"], x["shop_type"]) for x in data["rows"]}
    second_ids = {(x["date"], x["shop"], x["shop_type"]) for x in page2["rows"]}
    check(not (first_ids & second_ids), "第 1 / 2 页无重复行")

    print("\n[3] 三条件筛选与 DB 直查一致")
    # 必须挑一个 9 月确实有 pop 行的店铺：若取 shops[0] 恰好是自营店，
    # 「0 == 0」也能通过断言，却完全没验到筛选逻辑（自检时抓到过这个弱断言）。
    # ⚠️ 默认页大小从 200 收到 50 后，不能再依赖「首页里碰巧有 pop 行」，
    # 直接从 DB 取样本店铺；顺带去掉脚本里写死的真实店名（§6.1 推前扫描④）。
    with closing(ops_daily.get_conn()) as conn:
        hit = conn.execute(
            "SELECT shop FROM ops_shop_daily WHERE shop_type = 'pop' "
            "AND date BETWEEN ? AND ? LIMIT 1",
            (sample_start, sample_end),
        ).fetchone()
        shop = hit[0] if hit else meta["shops"][0]
        expected = conn.execute(
            "SELECT COUNT(*) FROM ops_shop_daily "
            "WHERE date >= ? AND date <= ? AND shop = ? AND shop_type = ?",
            (sample_start, sample_end, shop, "pop"),
        ).fetchone()[0]
    filt = {**base, "shop": shop, "shop_type": "pop", "from": sample_start, "to": sample_end}
    fr = client.get("/api/ops-daily/data", params=filt).json()
    check(
        expected > 0,
        f"筛选样本非空（{shop} 在 {sample_month} 有 {expected} 行），断言不空转",
    )
    check(fr["total"] == expected, f"筛选 total 与 DB 直查一致（{fr['total']} == {expected}）")
    check(
        all(x["shop"] == shop and x["shop_type"] == "pop" for x in fr["rows"]),
        "返回的每一行都符合店铺 + 类型条件",
    )

    print("\n[4] 派生值独立重算（SUM/SUM 与单行粒度）")
    with closing(ops_daily.get_conn()) as conn:
        dict_rows = [dict(x) for x in ops_daily.metric_dict_rows(conn)]
    pairs: dict[str, tuple[str, str]] = {}
    for m in dict_rows:
        if m["kind"] == "derived":
            a, b = m["formula"].split("/")
            pairs[m["metric_key"]] = (a, b)
    row_mismatches = 0
    for row in data["rows"]:
        expect = independent_derived(row["values"], pairs)
        for key, val in expect.items():
            got = row["values"][key]
            if val is None:
                if got is not None:
                    row_mismatches += 1
            elif got is None or abs(got - val) > 1e-9:
                row_mismatches += 1
    check(row_mismatches == 0, f"50 行 × 5 派生与独立公式零误差（不一致 {row_mismatches} 处）")

    # summary = 筛选范围整体先求和再相除，用 DB 直查独立聚合。
    # ⚠️ 独立 SQL 必须带与接口同一个 WHERE：2026-11-24 新增 2026-07 月报后本条转红，
    # 才暴露出原写法漏了区间过滤——它拿全库合计去比筛选区间结果，此前只是
    # 「语料恰好等于筛选区间」才一直没报错。少一个月多一个月都会假红/假绿。
    with closing(ops_daily.get_conn()) as conn:
        cols = sorted({c for pair in pairs.values() for c in pair})
        sums = dict(
            conn.execute(
                f"SELECT {', '.join(f'SUM({c}) AS {c}' for c in cols)} FROM ops_shop_daily "
                "WHERE date >= ? AND date <= ?",
                (base["from"], base["to"]),
            ).fetchone()
        )
    expect_summary = independent_derived(sums, pairs)
    sum_mismatches = 0
    for key, val in expect_summary.items():
        got = data["summary"].get(key)
        if val is None:
            if got is not None:
                sum_mismatches += 1
        elif got is None or abs(got - val) > 1e-9:
            sum_mismatches += 1
    check(sum_mismatches == 0, "summary 整体 SUM/SUM 与独立聚合零误差")
    check(
        data["summary"].get("conversion_rate") is not None,
        "KPI 卡转化率有值（首屏必须出真数据，非空态）",
    )

    print("\n[5] NULL 与 0 分离")
    full = client.get("/api/ops-daily/data", params={**base, "all": "true"}).json()
    null_rows = [x for x in full["rows"] if x["values"]["visitors"] is None]
    check(len(null_rows) > 0, f"存在访客数 NULL 的行（{len(null_rows)} 行）")
    check(
        all(x["values"]["conversion_rate"] is None for x in null_rows),
        "分母 NULL ⇒ 转化率 None（前端渲染 --）",
    )
    zero_rows = [x for x in full["rows"] if x["values"]["sales_amount"] == 0.0]
    check(len(zero_rows) > 0, f"存在销售额真实 0 的行（{len(zero_rows)} 行）")
    check(
        all(x["values"]["sales_amount"] is not None for x in zero_rows),
        "真实 0 返回 0.0 而非 None / --",
    )

    print("\n[6] 导出全量请求")
    check(
        len(full["rows"]) == full["total"] == corpus["rows"],
        f"all=true 返回筛选全量 {corpus['rows']} 行",
    )
    check(
        full["page_size"] == corpus["rows"] and full["page"] == 1,
        "全量模式 page_size 回填真实行数",
    )
    check(
        all(set(x["values"]) == keys for x in full["rows"]),
        "全量行键集合仍与字典一致（导出列序可依赖 meta）",
    )

    print("\n[7] response_model 与 OpenAPI")
    spec = app.openapi()
    check("/api/ops-daily/meta" in spec["paths"], "OpenAPI 含 /meta 路径")
    check("/api/ops-daily/data" in spec["paths"], "OpenAPI 含 /data 路径")
    schemas = spec.get("components", {}).get("schemas", {})
    check("OpsMetricMeta" in schemas and "OpsDailyData" in schemas, "两个响应模型已注册（/docs 响应体不空白）")
    check(
        spec["paths"]["/api/ops-daily/meta"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        .endswith("OpsMetricMeta"),
        "/meta 200 响应绑定 OpsMetricMeta",
    )
    check("OpsMonthlyPoint" in schemas, "月度趋势点模型已注册（方案 C 响应体不空白）")

    print("\n[7.5] 月度趋势点（方案 C 数据源：仍只有两个 GET）")
    monthly = data.get("monthly", [])
    check(
        len(monthly) == len(corpus_months),
        f"全区间 monthly = {len(corpus_months)} 个月（实为 {len(monthly)}）",
    )
    check(
        [m["month"] for m in monthly] == corpus_months,
        "月份升序且与库内 DISTINCT 月份一致（新增月份自动进图）",
    )
    # 独立 SQL：用 LIKE 而不是 substr，避免「接口自己验自己」
    mismatches = 0
    with closing(ops_daily.get_conn()) as conn:
        for m in monthly:
            row = conn.execute(
                "SELECT SUM(sales_amount) AS s, SUM(visitors) AS v "
                "FROM ops_shop_daily WHERE date LIKE ?",
                (m["month"] + "-%",),
            ).fetchone()
            if m["sales_amount"] is None or abs(m["sales_amount"] - row["s"]) > 1e-6:
                mismatches += 1
            if m["visitors"] is None or abs(m["visitors"] - row["v"]) > 1e-6:
                mismatches += 1
            for t, amount in m["by_type"].items():
                one = conn.execute(
                    "SELECT SUM(sales_amount) AS s FROM ops_shop_daily "
                    "WHERE date LIKE ? AND shop_type = ?",
                    (m["month"] + "-%", t),
                ).fetchone()["s"]
                if amount is None or abs(amount - one) > 1e-6:
                    mismatches += 1
            if abs(sum(x or 0 for x in m["by_type"].values()) - (m["sales_amount"] or 0)) > 1e-6:
                mismatches += 1
    check(
        mismatches == 0,
        f"{len(monthly)} 个月 ×（合计 / 访客 / 分类型 / 拆分求和）与独立 SQL 零误差（不一致 {mismatches} 处）",
    )
    check(
        all(set(m["by_type"]) == {"pop", "self"} for m in monthly),
        "每月 by_type 键集合为库内全部类型 {pop, self}，前端双折线不错位",
    )
    # 有意口径：类型筛选不收窄图表，否则方案 C 会退化成方案 A
    typed = client.get(
        "/api/ops-daily/data", params={**base, "shop_type": "pop", "page_size": 1}
    ).json()
    check(
        all(set(m["by_type"]) == {"pop", "self"} for m in typed["monthly"]),
        "shop_type=pop 时 monthly 仍含 self 键（结构对比不被筛选破坏）",
    )
    check(page2.get("monthly") == monthly, "翻到第 2 页 monthly 不变（不受分页影响）")
    shop_monthly = client.get(
        "/api/ops-daily/data", params={**base, "shop": shop, "page_size": 1}
    ).json()["monthly"]
    check(
        bool(shop_monthly)
        and sum(m["sales_amount"] or 0 for m in shop_monthly)
        < sum(m["sales_amount"] or 0 for m in monthly),
        "按店铺筛选时 monthly 随之收窄（与 KPI 卡同批数据）",
    )
    # 首屏场景（D13）：默认区间是最后一个有数据月份的整月自然段，只落在一个月，
    # monthly 仍必须给全库所有月份，否则图表只有 1 个点、算不出月份间环比、首屏变空态。
    single_month = client.get(
        "/api/ops-daily/data",
        params={"from": f"{last_month}-01", "to": corpus["d_through"]},
    ).json()
    check(
        [m["month"] for m in single_month["monthly"]] == corpus_months,
        f"默认整月区间 monthly 仍含全库 {len(corpus_months)} 个月（首屏能算环比，不空态）",
    )
    empty = client.get(
        "/api/ops-daily/data", params={"from": "2027-01-01", "to": "2027-01-31"}
    ).json()
    check(
        empty["monthly"] == monthly,
        f"无数据的日期区间 monthly 仍为全库 {len(corpus_months)} 行（图表是历史走势，不随日期收窄）",
    )

    print("\n[8] 字典驱动：临时库新增 1 项派生指标，接口 0 改码自动出列")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_db = Path(tmp) / "ops_api_test.db"
        original = job_config.DB_PATH
        try:
            with closing(ops_daily.get_conn(tmp_db)) as conn:
                ops_daily.ensure_schema(conn)
                ops_daily.insert_row(
                    conn,
                    {
                        "date": "2026-09-01",
                        "shop": "验证用店",
                        "shop_type": "pop",
                        "metrics": {"visitors": 100.0, "buyers": 5.0, "sales_amount": 500.0},
                    },
                )
                conn.execute(
                    "INSERT INTO ops_metric_dict "
                    "(metric_key, cn_name, source_name, kind, db_column, formula, unit, is_baseline, sort_order) "
                    "VALUES ('test_ratio', '测试比率', '测试比率', 'derived', '', 'buyers/visitors', '%', 1, 99)"
                )
                conn.commit()
            job_config.DB_PATH = tmp_db
            t_meta = client.get("/api/ops-daily/meta").json()
            t_data = client.get(
                "/api/ops-daily/data",
                params={"from": "2026-09-01", "to": "2026-09-01"},
            ).json()
        finally:
            job_config.DB_PATH = original
        check(len(t_meta["metrics"]) == 25, "字典新增 1 项 ⇒ meta 自动 25 项")
        check(
            t_data["rows"] and abs(t_data["rows"][0]["values"].get("test_ratio", -1) - 0.05) < 1e-9,
            "新派生项自动出列且值 = 5/100 = 0.05（0 改码）",
        )
        check(t_data["summary"].get("test_ratio") is not None, "summary 也自动含新派生项")

    print("\n[9] 只读隔离")
    after = all_hashes()
    check(before == after, "10 张表（6 受保护 + 4 ops）内容指纹零变化，接口未写入")

    print(f"\n{'=' * 60}")
    print(f"PASS {_passed} / FAIL {len(_failed)}")
    if _failed:
        for label in _failed:
            print(f"  ✗ {label}")
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
