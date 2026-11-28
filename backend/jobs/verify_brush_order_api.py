# -*- coding: utf-8 -*-
"""``/api/brush-order/*`` 只读接口验证（独立脚本 + 自制断言，⛔ 不引入 pytest）。

运行：仓库根 ``./.venv/Scripts/python.exe -m backend.jobs.verify_brush_order_api``

⛔ 全程只碰临时库与只读查询生产库，绝不写 ``app.db``：接口跑完对 6 张受保护表
+ 4 张 brush 表逐表拍全行 sha256，前后不一致即失败。

按 ai-rules §3：后端改完必须**真导入 + TestClient 真发请求**（``app.routes`` 里
挂的是 ``_IncludedRouter``，只数注册数会误判；SPA 回退也会把未注册路径伪装成 200 HTML）。

分层职责（与 ``verify_brush_order.py`` 互补，⛔ 重叠）：
  - 本脚本管**接口层契约**：整组不跨页、``page_start_index``、组汇总 = 筛选范围内
    全量、KPI 独立重算、NULL/0 分离、参数校验、response_model/OpenAPI、只读隔离。
  - 分页基线用**手工推演的页表**（``EXPECT_PAGES``）而不是再实现一遍贪心算法——
    否则就是「自己验自己」，贪心写错两边一起错。
  - 「源 xlsx → 库」的数据真相由 ``verify_brush_order.py``（69 条）负责。
"""
from __future__ import annotations

import os

import hashlib
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.app import brush_order_api
# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)

from backend.app.main import app
from backend.jobs import brush_order
from backend.jobs import config as job_config
from backend.jobs import ops_daily

BRUSH_TABLES = ("brush_order", "brush_row_tombstone", "brush_ingest_log", "brush_ingest_warning")
BASE_URL = "/api/brush-order"
D1, D2, D3, D4, D5, D6 = (f"2026-01-0{i}" for i in range(1, 7))
# 组大小（按日期分组）：凑出「正好等于预算」「单组超预算」「组尾散行」三类边界
GROUP_SIZES = {D1: 20, D2: 30, D3: 5, D4: 60, D5: 1, D6: 1}
# 手工推演的页表（贪心装页 + 整组不跨页 + 超预算组独占一页）
EXPECT_PAGES: dict[int, list[list[str]]] = {
    50: [[D1, D2], [D3], [D4], [D5, D6]],
    30: [[D1], [D2], [D3], [D4], [D5, D6]],
    20: [[D1], [D2], [D3], [D4], [D5, D6]],
}

_passed = 0
_failed: list[str] = []


def check(condition: bool, label: str) -> None:
    """记录一条断言结果；失败不中断，最后统一汇总。"""
    global _passed
    if condition:
        _passed += 1
        print(f"  PASS  {label}")
    else:
        _failed.append(label)
        print(f"  FAIL  {label}")


def table_hash(conn: sqlite3.Connection, table: str) -> str:
    """整表内容 sha256（行序按存储顺序，逐行 repr）。"""
    h = hashlib.sha256()
    for row in conn.execute(f"SELECT * FROM {table}"):
        h.update(repr(tuple(row)).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def all_hashes() -> dict[str, str]:
    """对 6 张受保护表 + 4 张 brush 表拍指纹，用于证明接口零写入。"""
    tables = list(ops_daily.PROTECTED_TABLES) + list(BRUSH_TABLES)
    with closing(brush_order.get_conn()) as conn:
        return {t: table_hash(conn, t) for t in tables}


def get_page(client: TestClient, **params: Any) -> dict[str, Any]:
    """取 ``/data`` 一页，非 200 立即抛错（⛔ 让 4xx/5xx 静默变成空结果通过断言）。"""
    r = client.get(f"{BASE_URL}/data", params=params)
    if r.status_code != 200:
        raise AssertionError(f"/data {params} -> {r.status_code} {r.text[:160]}")
    return r.json()


def collect(client: TestClient, page_size: int, **flt: Any) -> list[dict[str, Any]]:
    """逐页取回全部结果（页 1 的 total_pages 决定页数）。"""
    first = get_page(client, page_size=page_size, page=1, **flt)
    return [
        first if p == 1 else get_page(client, page_size=page_size, page=p, **flt)
        for p in range(1, first["total_pages"] + 1)
    ]


def seed(conn: sqlite3.Connection, order_no: str, date: str, shop: str,
         amount: float | None, commission: float | None, manual: int = 0) -> None:
    """写一行测试数据（直连 SQL 而非 ``insert_row``：后者会强制 ``is_manual=1``）。"""
    conn.execute(
        "INSERT INTO brush_order (order_no, date, shop, amount, commission, "
        "source_file, content_hash, is_manual, imported_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (order_no, date, shop, amount, commission,
         "2026-01/fixture.xlsx", "fixture-hash", manual, "2026-01-07T00:00:00Z"),
    )


def build_fixture(db: Path) -> None:
    """造一个「分页与空值语义都能卡边界」的临时库。

    组大小 20/30/5/60/1/1：D1+D2 正好吃满 50 预算（验证闭包边界用的是 ``>`` 而不是
    ``>=``），D4 单组 60 行超预算（验证整组独占一页），D3/D6 全空值（验证 NULL
    不被 0 伪装），D5 全 0（验证真实 0 与缺失可区分）。
    """
    with closing(brush_order.get_conn(db)) as conn:
        brush_order.ensure_schema(conn)
        seq = 100_000

        def put(date: str, shop: str, count: int, amount: Any, commission: Any,
                manual: int = 0) -> None:
            nonlocal seq
            for i in range(count):
                seq += 1
                amt = amount if not callable(amount) else amount(i)
                com = commission if not callable(commission) else commission(i)
                seed(conn, str(seq), date, shop, amt, com, manual)

        put(D1, "甲店", 12, lambda i: i + 0.5, 1.0)
        put(D1, "乙店", 8, 2.0, None)          # 佣金缺失（NULL），⛔ 不是 0
        put(D2, "甲店", 30, 100.0, 5.0)
        put(D3, "乙店", 5, None, None)          # 整组全空 ⇒ 组汇总必须是 None
        put(D4, "甲店", 30, 10.0, 1.0)
        put(D4, "乙店", 30, 10.0, 1.0)
        # D5 同时是「真实 0」与「人工新增行」两个语义的样本，⛔ 另插一行会打乱
        # 后面所有基于 117 行的分页断言
        put(D5, "丙店", 1, 0.0, 0.0, manual=1)
        put(D6, "丁店", 1, None, None)          # 全空店铺 ⇒ /shops 的 total 为 None
        conn.execute(
            "INSERT INTO brush_ingest_log VALUES (?,?,?,?,?)",
            ("2026-01/fixture.xlsx", "fixture-hash", 117, 0, "2026-01-07T00:00:00Z"),
        )
        for idx, (level, category, detail) in enumerate(
            (("info", "alias", "订单 → 订单号"),
             ("warn", "row_skipped", "缺店铺名"),
             ("error", "cross_check", "金额不平")),
            start=1,
        ):
            conn.execute(
                "INSERT INTO brush_ingest_warning (rel_path, sheet, level, category, detail, created_at) "
                "VALUES (?,?,?,?,?,?)",
                ("2026-01/fixture.xlsx", "补单", level, category, detail,
                 f"2026-01-07T00:00:0{idx}Z"),
            )
        conn.commit()


def verify_fixture(client: TestClient) -> None:
    """临时库上的分页 / 汇总 / 空值 / 排序断言。"""

    print("\n[F1] 整组不跨页：页表与手工推演逐页一致")
    for size, expected in EXPECT_PAGES.items():
        pages = collect(client, size)
        got = [[g["key"] for g in p["groups"]] for p in pages]
        check(got == expected, f"page_size={size} 分页结构 == 推演页表（实为 {got}）")
        check(pages[0]["total_pages"] == len(expected), f"page_size={size} total_pages={len(expected)}")
        check(pages[0]["total_rows"] == 117, f"page_size={size} total_rows=117（实为 {pages[0]['total_rows']}）")
        starts = [p["page_start_index"] for p in pages]
        expect_starts, acc = [], 1
        for p in pages:
            expect_starts.append(acc)
            acc += sum(len(g["rows"]) for g in p["groups"])
        check(starts == expect_starts, f"page_size={size} page_start_index 与逐页行数累加一致：{starts}")
        # 组既不分裂也不重复：所有页的组键集合 == 全部 6 个组
        flat = [k for keys in got for k in keys]
        check(sorted(flat) == sorted(GROUP_SIZES), f"page_size={size} 每组恰好出现一次：{flat}")
        check(
            all(len(g["rows"]) == GROUP_SIZES[g["key"]] for p in pages for g in p["groups"]),
            f"page_size={size} 页内每组都是全量行数（组永不跨页）",
        )
        check(
            all(sum(len(g["rows"]) for g in p["groups"]) <= max(size, max(GROUP_SIZES.values()))
                for p in pages),
            f"page_size={size} 页内行数不超「预算与最大组」二者取大",
        )
        check(
            all(p["page_size"] == size for p in pages),
            f"page_size={size} 回显生效预算",
        )
    big = get_page(client, page_size=50, page=3)
    d4 = next(g for g in big["groups"] if g["key"] == D4)
    check(len(d4["rows"]) == 60 and big["total_pages"] == 4,
          f"超预算组独占一页并整组返回（{len(d4['rows'])} 行 > 预算 50）")

    print("\n[F2] 组汇总 = 筛选范围内全量（不是本页可见部分）")
    with closing(brush_order.get_conn()) as conn:
        direct = {
            r[0]: (int(r[1]), r[2], r[3])
            for r in conn.execute(
                "SELECT date, COUNT(*), ROUND(SUM(amount),2), ROUND(SUM(commission),2) "
                "FROM brush_order GROUP BY date"
            )
        }
    mismatch = 0
    for p in collect(client, 20):
        for g in p["groups"]:
            exp_orders, exp_amount, exp_com = direct[g["key"]]
            s = g["summary"]
            if s["orders"] != exp_orders:
                mismatch += 1
            for got, exp in ((s["amount"], exp_amount), (s["commission"], exp_com)):
                if (got is None) != (exp is None) or (
                    got is not None and exp is not None and abs(got - exp) > 0.011
                ):
                    mismatch += 1
    check(mismatch == 0, f"6 组 × (单数/金额/佣金) 汇总与 DB 直查零差异（不一致 {mismatch} 处）")
    # 店铺筛选会把组切小：汇总必须跟着筛选走，⛔ 回落到「整天的全量」
    filtered = get_page(client, page_size=50, page=1, group="date", shop="甲店")
    g1 = next((g for g in filtered["groups"] if g["key"] == D1), None)
    check(g1 is not None and g1["summary"]["orders"] == 12 and len(g1["rows"]) == 12,
          "shop=甲店 时 D1 组汇总与行数都收窄到 12（该店当日实数）")
    check(all(r["shop"] == "甲店" for p in collect(client, 20, shop="甲店")
              for g in p["groups"] for r in g["rows"]),
          "shop=甲店 时全部分页只返回该店行")

    print("\n[F3] KPI 独立重算")
    with closing(brush_order.get_conn()) as conn:
        k = conn.execute(
            "SELECT COUNT(*) AS n, COUNT(DISTINCT date) AS days, "
            "ROUND(SUM(amount),2) AS a, ROUND(SUM(commission),2) AS c FROM brush_order"
        ).fetchone()
    kpi = get_page(client, page_size=50)["kpi"]
    check(kpi["order_count"] == int(k["n"]) == 117, f"KPI 订单数 == 直查 {k['n']}")
    check(kpi["day_count"] == int(k["days"]) == 6, f"KPI 覆盖天数 == COUNT(DISTINCT date) {k['days']}")
    check(abs((kpi["total_amount"] or 0) - k["a"]) < 0.011, f"KPI 总金额 == 直查 {k['a']}")
    check(abs((kpi["total_commission"] or 0) - k["c"]) < 0.011, f"KPI 总佣金 == 直查 {k['c']}")
    part = get_page(client, page_size=50, start=D3, end=D3)["kpi"]
    check(part["total_amount"] is None and part["total_commission"] is None
          and part["order_count"] == 5,
          "全空区间 KPI 给 None 而不是 0（⛔ 用 0 伪装缺失）")

    print("\n[F4] NULL 与 0 分离")
    rows = {r["order_no"]: r for p in collect(client, 20) for g in p["groups"] for r in g["rows"]}
    with closing(brush_order.get_conn()) as conn:
        nulls = [dict(r) for r in conn.execute("SELECT * FROM brush_order WHERE commission IS NULL")]
        zeros = dict(conn.execute(
            "SELECT order_no, amount, commission FROM brush_order WHERE date = ?", (D5,)).fetchone())
    check(
        all(rows[n["order_no"]]["commission"] is None for n in nulls),
        f"库内 {len(nulls)} 行佣金 NULL ⇒ JSON null（不塌成 0）",
    )
    check(rows[zeros["order_no"]]["amount"] == 0.0 and rows[zeros["order_no"]]["commission"] == 0.0,
          "真实 0 ⇒ JSON 0.0（与缺失可区分）")
    g3 = next(g for p in collect(client, 20) for g in p["groups"] if g["key"] == D3)
    check(g3["summary"]["amount"] is None and g3["summary"]["commission"] is None,
          "整组全空 ⇒ 组汇总为 None（⛔ 显示 0.00 的假账）")

    print("\n[F5] 逐格一致 + 行身份/人工标记")
    with closing(brush_order.get_conn()) as conn:
        db_rows = {r["order_no"]: dict(r) for r in conn.execute("SELECT * FROM brush_order")}
    api_rows = {r["order_no"]: r for p in collect(client, 20) for g in p["groups"] for r in g["rows"]}
    check(set(api_rows) == set(db_rows), "全部分页拼回 = 库内全量订单号（不丢不重）")
    cell_mismatch = sum(
        1
        for no, r in api_rows.items()
        if (r["date"] != db_rows[no]["date"] or r["shop"] != db_rows[no]["shop"]
            or r["amount"] != db_rows[no]["amount"] or r["commission"] != db_rows[no]["commission"]
            or r["is_manual"] != bool(db_rows[no]["is_manual"]))
    )
    check(cell_mismatch == 0, f"117 行 × 5 字段与直查逐格一致（不一致 {cell_mismatch} 处）")
    mrow = next(r for g in get_page(client, page_size=50, shop="丙店")["groups"]
                for r in g["rows"] if r["date"] == D5)
    check(mrow["is_manual"] is True and isinstance(mrow["id"], int),
          "人工新增行 is_manual=true 且下发 id（写端点定位用）")
    check(sum(r["is_manual"] for p in collect(client, 20)
              for g in p["groups"] for r in g["rows"]) == 1,
          "导入行 is_manual=false，仅夹具那一行为 true（标记不串味）")

    print("\n[F6] 按店铺分组模式")
    pages = collect(client, 50, group="shop")
    keys = [g["key"] for p in pages for g in p["groups"]]
    check(keys == sorted(keys), f"group=shop 时组键按店名升序（稳定序，刷新不跳序）：{keys}")
    check(pages[0]["group_by"] == "shop", "响应回显生效的 group_by")
    with closing(brush_order.get_conn()) as conn:
        sizes = {r[0]: int(r[1]) for r in conn.execute(
            "SELECT shop, COUNT(*) FROM brush_order GROUP BY shop")}
    check(all(len(g["rows"]) == sizes[g["key"]] for p in pages for g in p["groups"]),
          "group=shop 时每组整组返回（含 72 行的甲店 > 预算 50）")
    check(sizes["甲店"] == 72, "甲店组 72 行（ fixture 校验）")
    ordered = []
    for p in pages:
        for g in p["groups"]:
            ordered += [r["order_no"] for r in g["rows"]]
    with closing(brush_order.get_conn()) as conn:
        expect_order = [r[0] for r in conn.execute(
            "SELECT order_no FROM brush_order ORDER BY shop, date, order_no")]
    check(ordered == expect_order, "group=shop 的组内次序 = shop,date,order_no（台账读法，与分页无关）")

    print("\n[F7] /shops 排名与聚合")
    with closing(brush_order.get_conn()) as conn:
        agg = {r["shop"]: (int(r["orders"]), r["amount"], r["commission"])
               for r in conn.execute(
                   "SELECT shop, COUNT(*) AS orders, ROUND(SUM(amount),2) AS amount, "
                   "ROUND(SUM(commission),2) AS commission FROM brush_order GROUP BY shop")}
    shops = client.get(f"{BASE_URL}/shops").json()
    check({s["shop"] for s in shops} == set(agg), "/shops 店铺集合 == 库内 DISTINCT shop")
    check(all(s["orders"] == agg[s["shop"]][0] for s in shops), "/shops 单数与直查一致")
    check(all(abs((s["amount"] or 0) - (agg[s["shop"]][1] or 0)) < 0.011
              and abs((s["commission"] or 0) - (agg[s["shop"]][2] or 0)) < 0.011 for s in shops),
          "/shops 金额/佣金合计与直查一致")
    check(all(s["total"] == (None if s["amount"] is None and s["commission"] is None
                             else round((s["amount"] or 0) + (s["commission"] or 0), 2))
              for s in shops),
          "total = 金额 + 佣金；两列皆空才是 None")
    totals = [s["total"] for s in shops]
    check(sorted((t for t in totals if t is not None), reverse=True)
          == [t for t in totals if t is not None], "按 total 倒序（None 排最后）⇒ 排名柱可直接画")
    check(next(s for s in shops if s["shop"] == "丁店")["total"] is None,
          "全空店铺 total=None（⛔ 与 0 混排）")
    check(next(s for s in shops if s["shop"] == "丙店")["total"] == 0.0,
          "真实 0 店铺 total=0.0")
    one = client.get(f"{BASE_URL}/shops", params={"shop": "乙店"}).json()
    check(len(one) == 1 and one[0]["shop"] == "乙店", "/shops 支持单店筛选")
    rng = client.get(f"{BASE_URL}/shops", params={"start": D4, "end": D4}).json()
    check({s["shop"] for s in rng} == {"甲店", "乙店"} and rng[0]["orders"] == 30,
          "/shops 日期区间生效（只统计 D4）")

    print("\n[F8] /warnings 与 /meta")
    warns = client.get(f"{BASE_URL}/warnings").json()
    check([w["level"] for w in warns] == ["error", "warn", "info"], "告警按 id 倒序（最新在前）")
    check(all({"id", "rel_path", "sheet", "level", "category", "detail", "created_at"} <= set(w)
              for w in warns), "每条告警 7 个契约字段")
    check(len(client.get(f"{BASE_URL}/warnings", params={"level": "error"}).json()) == 1,
          "level=error 过滤生效")
    check(len(client.get(f"{BASE_URL}/warnings", params={"limit": 2}).json()) == 2, "limit 生效")
    meta = client.get(f"{BASE_URL}/meta").json()
    check(sorted(meta["shops"]) == meta["shops"] and set(meta["shops"]) == set(agg),
          "/meta shops 升序且覆盖全库店铺")
    check(meta["date_from"] == D1 and meta["data_through"] == D6, "/meta 日期端点 == MIN/MAX(date)")
    check(meta["total_rows"] == 117 and meta["page_sizes"] == [20, 30, 50],
          "/meta 行数与每页白名单")
    check(meta["warning_counts"] == {"info": 1, "warn": 1, "error": 1}, "/meta 告警分级计数")
    check(meta["last_ingested_at"] == "2026-01-07T00:00:00Z", "/meta 最后导入时间取 ingest_log")

    print("\n[F9] 越界与空结果")
    beyond = get_page(client, page_size=50, page=99)
    check(beyond["groups"] == [] and beyond["page_start_index"] == 0
          and beyond["total_pages"] == 4 and beyond["kpi"]["order_count"] == 117,
          "page 越界 ⇒ 空组 + start_index 0，KPI/总页数仍为全区间口径")
    empty = get_page(client, page_size=50, start="2027-01-01", end="2027-01-31")
    check(empty["total_pages"] == 0 and empty["groups"] == [] and empty["total_rows"] == 0,
          "无数据区间 ⇒ total_pages=0（前端显示「无数据」而非「第 1/0 页」）")
    check(empty["kpi"]["order_count"] == 0 and empty["kpi"]["total_amount"] is None,
          "无数据区间 KPI 归零/None，不报错")
    unknown = get_page(client, page_size=50, shop="不存在的店")
    check(unknown["total_rows"] == 0, "未知 shop 按普通筛选返回 0 行（⛔ 不 400）")


def main() -> int:
    """执行全部断言，返回进程退出码（0 全绿 / 1 有失败）。"""
    print("刷单只读 API 验证\n")
    client = TestClient(app)
    before = all_hashes()

    print("\n[1] 路由注册与生产库基线")
    r_meta = client.get(f"{BASE_URL}/meta")
    check(r_meta.status_code == 200, "GET /meta 返回 200（未被 SPA 回退吞掉）")
    check("application/json" in r_meta.headers.get("content-type", ""), "响应是 JSON 而非 index.html")
    prod = r_meta.json()
    with closing(brush_order.get_conn()) as conn:
        direct = dict(conn.execute(
            "SELECT COUNT(*) AS rows, MIN(date) AS d_from, MAX(date) AS d_through, "
            "COUNT(DISTINCT shop) AS shops FROM brush_order"
        ).fetchone())
        direct_shops = [r[0] for r in conn.execute(
            "SELECT DISTINCT shop FROM brush_order ORDER BY shop")]
        direct_counts = {"info": 0, "warn": 0, "error": 0}
        for r in conn.execute("SELECT level, COUNT(*) AS n FROM brush_ingest_warning GROUP BY level"):
            direct_counts[r[0]] = int(r["n"])
    check(prod["total_rows"] == int(direct["rows"]), f"meta.total_rows == 库内 COUNT(*) {direct['rows']}")
    check(prod["date_from"] == direct["d_from"] and prod["data_through"] == direct["d_through"],
          f"meta 日期端点 == 库内 MIN/MAX（{direct['d_from']} ~ {direct['d_through']}）")
    check(prod["shops"] == direct_shops, f"meta.shops == 库内 DISTINCT shop（{len(direct_shops)} 家）")
    check(prod["warning_counts"] == direct_counts, f"meta 告警计数与直查一致 {direct_counts}")
    check(int(direct["rows"]) > 0, f"生产库已有 {direct['rows']} 行（首屏必须出真数据）")
    if brush_order.SOURCE_DIR.is_dir():
        src_months = {m for m, _ in brush_order.discover_files(brush_order.SOURCE_DIR)}
        with closing(brush_order.get_conn()) as conn:
            db_months = {str(r[0]) for r in conn.execute(
                "SELECT DISTINCT substr(date,1,7) FROM brush_order")}
        check(src_months <= db_months,
              f"源目录月份 {sorted(src_months)} 全部已入库 ⇒ 新月份不会被漏同步")
    else:
        print(f"  SKIP  源目录不存在（{brush_order.SOURCE_DIR}），跳过月份覆盖断言")

    print("\n[2] 参数校验")
    check(client.get(f"{BASE_URL}/data", params={"start": "2026-1-1"}).status_code == 400,
          "start 非 YYYY-MM-DD ⇒ 400")
    check(client.get(f"{BASE_URL}/data", params={"end": "20261101"}).status_code == 400,
          "end 非 YYYY-MM-DD ⇒ 400")
    check(client.get(f"{BASE_URL}/data", params={"start": D6, "end": D1}).status_code == 400,
          "start 晚于 end ⇒ 400")
    check(client.get(f"{BASE_URL}/data", params={"group": "shop_type"}).status_code == 400,
          "未知 group ⇒ 400（列名白名单，⛔ 拼进 SQL）")
    check(client.get(f"{BASE_URL}/data", params={"page": 0}).status_code == 422, "page=0 ⇒ 422")
    check(client.get(f"{BASE_URL}/data", params={"page_size": 7}).status_code == 200
          and client.get(f"{BASE_URL}/data", params={"page_size": 7}).json()["page_size"] == 50,
          "page_size 非白名单 ⇒ 回退 50 并回显")
    check(client.get(f"{BASE_URL}/data").json()["total_rows"] == int(direct["rows"]),
          "不带任何筛选 = 全量（无筛选时 WHERE 必须整段省略，否则 SQL 语法错）")
    check(client.get(f"{BASE_URL}/shops", params={"start": "bad"}).status_code == 400,
          "/shops 日期非法 ⇒ 400")
    check(client.get(f"{BASE_URL}/warnings", params={"level": "fatal"}).status_code == 400,
          "/warnings 非法 level ⇒ 400")
    check(client.get(f"{BASE_URL}/warnings", params={"limit": 0}).status_code == 422
          and client.get(f"{BASE_URL}/warnings", params={"limit": 99999}).status_code == 422,
          "/warnings limit 越界 ⇒ 422")

    print("\n[3] 生产库：整组分页与直查逐格一致")
    with closing(brush_order.get_conn()) as conn:
        prod_rows = {r["order_no"]: dict(r) for r in conn.execute("SELECT * FROM brush_order")}
        prod_by_date: dict[str, int] = {
            r[0]: int(r[1]) for r in conn.execute("SELECT date, COUNT(*) FROM brush_order GROUP BY date")
        }
    pages = collect(client, 50)
    flat = [r for p in pages for g in p["groups"] for r in g["rows"]]
    check(len(flat) == len(prod_rows) == len({r["order_no"] for r in flat}),
          f"逐页拼回 {len(flat)} 行 = 库内全量且订单号唯一（不丢不重）")
    bad = sum(
        1 for r in flat
        if (r["date"] != prod_rows[r["order_no"]]["date"]
            or r["shop"] != prod_rows[r["order_no"]]["shop"]
            or r["amount"] != prod_rows[r["order_no"]]["amount"]
            or r["commission"] != prod_rows[r["order_no"]]["commission"])
    )
    check(bad == 0, f"生产库逐格与直查一致（不一致 {bad} 处）")
    check(all(len(g["rows"]) == prod_by_date[g["key"]] for p in pages for g in p["groups"]),
          "生产库每组整组返回（组大小与库内一致）")
    check(all(g["summary"]["orders"] == prod_by_date[g["key"]] for p in pages for g in p["groups"]),
          "生产库组汇总 orders == 组内全量行数")
    keys = [g["key"] for p in pages for g in p["groups"]]
    check(keys == sorted(keys), "group=date 时组键升序（台账读法）")
    check(pages[0]["page_start_index"] == 1, "第 1 页 page_start_index = 1")
    acc = 1
    for p in pages:
        check(p["page_start_index"] == acc, f"第 {p['page']} 页起始序号 {acc}")
        acc += sum(len(g["rows"]) for g in p["groups"])
    single_day = get_page(client, page_size=50, start=prod["data_through"], end=prod["data_through"])
    check(all(g["key"] == prod["data_through"] for g in single_day["groups"])
          and single_day["total_pages"] == 1,
          f"「最近一天」区间（{prod['data_through']}）只出 1 组 1 页")
    with closing(brush_order.get_conn()) as conn:
        day_kpi = dict(conn.execute(
            "SELECT COUNT(*) AS n, ROUND(SUM(amount),2) AS a, ROUND(SUM(commission),2) AS c "
            "FROM brush_order WHERE date = ?", (prod["data_through"],)).fetchone())
    check(single_day["kpi"]["order_count"] == int(day_kpi["n"])
          and abs((single_day["kpi"]["total_amount"] or 0) - (day_kpi["a"] or 0)) < 0.011
          and abs((single_day["kpi"]["total_commission"] or 0) - (day_kpi["c"] or 0)) < 0.011,
          f"最近一天 KPI 与单日直查一致（{day_kpi['n']} 单 / {day_kpi['a']}）")

    print("\n[4] 临时库夹具（分页边界 / 空值语义）")
    with tempfile.TemporaryDirectory(prefix="brush_api_") as tmp:
        db = Path(tmp) / "brush_api_test.db"
        build_fixture(db)
        original = job_config.DB_PATH
        job_config.DB_PATH = db
        try:
            verify_fixture(client)
        finally:
            job_config.DB_PATH = original
            print("  (临时库已随目录释放，生产库路径已复原)")

    print("\n[5] 空库与表缺失边界")
    with tempfile.TemporaryDirectory(prefix="brush_api_empty_") as tmp:
        db = Path(tmp) / "empty.db"
        original = job_config.DB_PATH
        job_config.DB_PATH = db
        try:
            with closing(brush_order.get_conn(db)) as conn:
                brush_order.ensure_schema(conn)
            m = client.get(f"{BASE_URL}/meta").json()
            check(m["date_from"] is None and m["total_rows"] == 0 and m["shops"] == []
                  and m["last_ingested_at"] is None,
                  "空库 /meta：端点与行数为空，⛔ 不造数")
            d = get_page(client, page_size=50)
            check(d["groups"] == [] and d["total_pages"] == 0 and d["page_start_index"] == 0,
                  "空库 /data：空数组 + 0 页，不 500")
            check(client.get(f"{BASE_URL}/shops").json() == [], "空库 /shops：[]")
            check(client.get(f"{BASE_URL}/warnings").json() == [], "空库 /warnings：[]")
            # 未建表的库（首次部署、启动建表失败）必须 503 且带可读文案，⛔ 500 或空态骗人
            fresh = Path(tmp) / "no_table.db"
            job_config.DB_PATH = fresh
            for ep in ("/meta", "/data", "/shops", "/warnings"):
                r = client.get(f"{BASE_URL}{ep}")
                check(r.status_code == 503 and "刷单" in r.json()["detail"],
                      f"表缺失 {ep} ⇒ 503 + 引导文案")
        finally:
            job_config.DB_PATH = original

    print("\n[6] response_model 与 OpenAPI")
    spec = app.openapi()
    for ep in ("/meta", "/data", "/shops", "/warnings"):
        path = f"{BASE_URL}{ep}"
        check(path in spec["paths"], f"OpenAPI 含 {path}")
        check(list(spec["paths"].get(path, {}).keys()) == ["get"],
              f"{path} 只暴露 GET（写端点在 brush_order_write_api，工单 05）")
    schemas = spec.get("components", {}).get("schemas", {})
    for name in ("BrushMeta", "BrushData", "BrushGroup", "BrushRow", "BrushKpi",
                 "BrushShopAgg", "BrushWarning"):
        check(name in schemas, f"响应模型 {name} 已注册（/docs 不空白）")
    ref = spec["paths"][f"{BASE_URL}/data"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    check(ref.endswith("BrushData"), "/data 200 绑定 BrushData")
    ref2 = spec["paths"][f"{BASE_URL}/shops"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    check(ref2.get("items", {}).get("$ref", "").endswith("BrushShopAgg"), "/shops 200 绑定 list[BrushShopAgg]")
    required = set(schemas["BrushData"].get("required", []))
    check({"groups", "kpi", "page", "page_size", "page_start_index", "total_rows",
           "total_pages", "group_by"} <= required, "BrushData 分页元字段全部必填（前端不判空）")
    # plan_pages 的三条边界单独做纯函数断言：HTTP 层只能验「结果对不对」，
    # 「正好等于预算留在本页（闭包用 > 而非 >=）」这类规则在函数层最省眼力。
    check(brush_order_api.plan_pages([("a", 30), ("b", 20)], 50) == [["a", "b"]],
          "plan_pages：累计正好等于预算时留在同一页")
    check(brush_order_api.plan_pages([("a", 31), ("b", 20)], 50) == [["a"], ["b"]],
          "plan_pages：超过预算才换页")
    check(brush_order_api.plan_pages([("a", 60), ("b", 5)], 50) == [["a"], ["b"]],
          "plan_pages：超预算组独占一页")
    check(brush_order_api.plan_pages([], 50) == [], "plan_pages：空输入 ⇒ 0 页")

    print("\n[7] 只读隔离")
    check(all_hashes() == before, "10 张表（6 受保护 + 4 brush）指纹零变化 ⇒ 接口未写库")

    print(f"\n{'=' * 60}")
    print(f"合计：PASS {_passed} / FAIL {len(_failed)}")
    if _failed:
        for label in _failed:
            print(f"  ✗ {label}")
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except AssertionError as exc:
        # 接口返回了非 200：后续断言跑不下去，但已跑过的结果必须留痕，
        # 否则「崩在中途」会被误读成「脚本本身有问题」而漏掉真回归。
        print(f"\n断言中止：{exc}")
        print(f"已 PASS {_passed} 条，剩余未执行 ⇒ 判定失败")
        rc = 1
    sys.exit(rc)
