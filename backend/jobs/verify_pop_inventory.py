# -*- coding: utf-8 -*-
"""POP 库存模块独立断言：ETL 映射 / 7 城补 0 / 主键 / 图片 / 只读隔离 / API 契约。

临时目录造 fixture（临时库 + 临时源目录 + 临时图片目录），⛔ 不碰生产 app.db。
跑法：python -m backend.jobs.verify_pop_inventory
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# ⚠️ 必须在 import backend.* 之前注入临时路径（config.DB_PATH 是导入期常量）。
_TMP = tempfile.mkdtemp(prefix="pop_inv_test_")
os.environ["JD_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["JD_INVENTORY_DIR"] = str(Path(_TMP) / "src")
os.environ["JD_INV_PIC_DIR"] = str(Path(_TMP) / "pics")

# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)


_PASS = 0
_FAIL = 0


def check(name: str, cond: bool) -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
    else:
        _FAIL += 1
        print(f"  ✗ {name}")


_HEADER = [
    "事业部编码", "事业部名称", "店铺编码", "店铺名称", "销售平台", "店铺管理方式",
    "仓库编码", "仓库名称", "店铺商品编码", "店铺商品名称", "事业部商品编码",
    "事业部商品名称", "商家商品标识", "销售平台商品编码", "商家商品编码",
    "库存数量", "店铺库存预占", "组套占用量", "计量单位", "库存渠道",
]


def _build_src() -> None:
    import openpyxl

    src = Path(os.environ["JD_INVENTORY_DIR"])
    src.mkdir(parents=True, exist_ok=True)
    rows = [
        # sku 10066272241200 在沈阳 + 成都两仓（其余 5 城缺货，验证补 0）
        ["EBU4418055126217", "深圳蓝科优科技有限公司", "ESP0020012046388", "钻芯旗舰店",
         "京东", "独占", "110007583", "沈阳常温C平台仓17号库-CHN", "ESG4419272146385",
         "商品A", "EMG4418963551899", "商品A", "POP10097226937107", "10066272241200",
         "10066272241200", 14, 2, 0, "件", "一般渠道"],
        ["EBU4418055126217", "深圳蓝科优科技有限公司", "ESP0020012046388", "钻芯旗舰店",
         "京东", "独占", "118065543", "成都常温C平台仓5号库-CHN", "ESG4419272146385",
         "商品A", "EMG4418963551899", "商品A", "POP10097226937107", "10066272241200",
         "10066272241200", 22, 2, 0, "件", "一般渠道"],
        ["EBU4418055126217", "深圳蓝科优科技有限公司", "ESP0020010308269", "钻芯饮水电器旗舰店",
         "京东", "独占", "110017081", "武汉常温C中件消费品10号库-CHN", "ESG4419078411675",
         "商品B", "EMG4418927463633", "商品B", "POP10135619917661", "10135619917661",
         "10135619917661", 4, 0, 0, "件", "一般渠道"],
        ["EBU4418055126217", "深圳蓝科优科技有限公司", "ESP0020012046388", "钻芯旗舰店",
         "京东", "独占", "118110333", "北京常温C平台仓45号库-CHN", "ESG4419272161329",
         "商品C", "EMG4419008936368", "商品C", "POP10207652874970", "10026139607646",
         "10026139607646", 5, 0, 0, "件", "一般渠道"],
    ]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(_HEADER)
    for r in rows:
        ws.append(r)
    wb.save(src / "2026-11-27库存明细POP.xlsx")


def _build_pics() -> None:
    pics = Path(os.environ["JD_INV_PIC_DIR"]) / "pop"
    pics.mkdir(parents=True, exist_ok=True)
    # 只有 10066272241200 有图；其余 SKU 无图（验证缺图不带 pic 字段）
    (pics / "10066272241200.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 16)


def main() -> int:
    _build_src()
    _build_pics()

    from fastapi.testclient import TestClient

    from backend.app.main import app
    from backend.jobs import db as jobdb
    from backend.jobs import inventory, pop_inventory
    from backend.jobs.pop_inventory_metrics import (
        POP_CITIES,
        POP_CITY_CODES,
        TABLE_NAME,
        TABLE_THRESHOLDS,
    )

    # 1) 自营 ETL 不摄入 POP 文件（文件名互斥）
    self_res = inventory.ingest_inventory_to_db()
    check("自营 ETL 不摄入 POP 文件", self_res["files"] == 0)

    # 2) POP 摄入 + 幂等
    res = pop_inventory.ingest_pop_inventory()
    check("POP 摄入 changed 且 4 行", res["changed"] and res["rows"] == 4)
    res2 = pop_inventory.ingest_pop_inventory()
    check("二次摄入幂等 changed=False", res2["changed"] is False)

    conn = jobdb.get_conn()
    try:
        n = conn.execute(f"SELECT COUNT(*) c FROM {TABLE_NAME}").fetchone()["c"]
        s = conn.execute(
            f"SELECT SUM(stock_qty), SUM(shop_prestore), SUM(combo_occupy) FROM {TABLE_NAME}"
        ).fetchone()
        sku_n = conn.execute(f"SELECT COUNT(DISTINCT sku) FROM {TABLE_NAME}").fetchone()[0]
        cities = {r[0] for r in conn.execute(f"SELECT DISTINCT city FROM {TABLE_NAME}")}
        dup = conn.execute(
            f"SELECT COUNT(*) FROM (SELECT date, shop_code, warehouse_code, sku "
            f"FROM {TABLE_NAME} GROUP BY 1,2,3,4 HAVING COUNT(*)>1)"
        ).fetchone()[0]
        self_n = conn.execute("SELECT COUNT(*) c FROM inventory_daily").fetchone()["c"]
    finally:
        conn.close()

    check("入库 4 行", n == 4)
    check("合计 stock=45", abs(s[0] - 45) < 1e-6)
    check("合计 prestore=4", abs(s[1] - 4) < 1e-6)
    check("合计 combo=0", abs(s[2]) < 1e-6)
    check("distinct sku=3", sku_n == 3)
    check("城市均为 7 城白名单", cities.issubset(set(POP_CITIES)))
    check("主键无重复", dup == 0)
    check("自营 inventory_daily 未被写入", self_n == 0)

    # 3) API 契约
    client = TestClient(app)
    meta = client.get("/api/inventory-pop/meta").json()
    check("meta cities == 固定 7 城", meta["cities"] == POP_CITIES and len(POP_CITIES) == 7)
    check("meta data_through == 2026-11-27", meta["data_through"] == "2026-11-27")

    summ = client.get("/api/inventory-pop/summary").json()
    check("summary total_stock=45", abs(summ["total_stock"] - 45) < 1e-6)
    check("summary available=41", abs(summ["available"] - 41) < 1e-6)
    check("summary sku_count=3", summ["sku_count"] == 3)
    check("summary total_cells=21", summ["total_cells"] == 21)
    check("summary out_of_stock=17", summ["out_of_stock_cells"] == 17)

    rows = client.get("/api/inventory-pop/rows").json()
    check("rows total=3", rows["total"] == 3)
    check("每 SKU cities 补 0 到 7", all(len(r["cities"]) == 7 for r in rows["rows"]))
    by_sku = {r["sku"]: r for r in rows["rows"]}
    a = by_sku["10066272241200"]
    sy = next(c for c in a["cities"] if c["city"] == "沈阳")
    bj = next(c for c in a["cities"] if c["city"] == "北京")
    check("沈阳 stock=14 可售=12", sy["stock_qty"] == 14 and sy["available"] == 12)
    check("北京缺货补 0", bj["stock_qty"] == 0 and bj["available"] == 0)
    check("图片命中", a.get("pic") == "/inv-pics/pop/10066272241200.jpg")
    check("无图 SKU pic 为空", by_sku["10135619917661"].get("pic") is None)
    check("身份列齐备", a["shop"] == "钻芯旗舰店" and a["division_sku"] == "EMG4418963551899")

    matrix = client.get("/api/inventory-pop/matrix").json()
    check("matrix total=3 且补 0", matrix["total"] == 3 and len(matrix["rows"][0]["cities"]) == 7)

    # 4) 阈值端点（独立表 alert_thresholds_pop，7 城 seed 默认 10）
    alerts = client.get("/api/inventory-pop/alerts/summary").json()
    check("alerts 7 城", len(alerts["cities"]) == 7)
    check(
        "alerts 顺序 == POP_CITIES",
        [c["city"] for c in alerts["cities"]] == POP_CITIES,
    )
    bj = next(c for c in alerts["cities"] if c["code"] == "bj")
    check("alerts bj 阈值默认 10 且城市名北京", bj["threshold"] == 10 and bj["city"] == "北京")

    r = client.put(
        "/api/inventory-pop/alerts/thresholds", json={"thresholds": {"bj": 5, "cd": -3}}
    )
    check("PUT 返回 ok", r.json().get("ok") is True)
    check("PUT bj=5 落库", r.json()["thresholds"]["bj"] == 5)
    check("PUT cd 负数钳 0", r.json()["thresholds"]["cd"] == 0)

    alerts2 = client.get("/api/inventory-pop/alerts/summary").json()
    by_code = {c["code"]: c["threshold"] for c in alerts2["cities"]}
    check("GET 回读 bj=5", by_code["bj"] == 5)
    check("GET 回读 cd=0", by_code["cd"] == 0)
    check("GET 回读未提交城市仍默认 10", by_code["wh"] == 10)

    r422 = client.put(
        "/api/inventory-pop/alerts/thresholds", json={"thresholds": {"zz": 9}}
    )
    check("非法城市码 422", r422.status_code == 422)

    conn2 = jobdb.get_conn()
    try:
        pop_n = conn2.execute(
            f"SELECT COUNT(*) c FROM {TABLE_THRESHOLDS}").fetchone()["c"]
        self_bj = conn2.execute(
            "SELECT threshold FROM alert_thresholds WHERE city='bj'").fetchone()
    finally:
        conn2.close()
    check("alert_thresholds_pop 7 行", pop_n == 7)
    check(
        "POP PUT 不污染自营 alert_thresholds",
        self_bj is not None and self_bj["threshold"] == 10,
    )

    print(f"\n断言：{_PASS} 通过 / {_FAIL} 失败")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
