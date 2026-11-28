# -*- coding: utf-8 -*-
"""刷单**导出端点**验证（独立脚本 + 自制断言，勿用不引入 pytest、勿用不碰生产库）。

运行：仓库根 ``./.venv/Scripts/python.exe -m backend.jobs.verify_brush_order_export``

隔离手段：在 ``import backend.*`` **之前**把 ``JD_DATA_DIR`` / ``JD_DB_PATH``
指向临时目录——``config.DB_PATH`` 是导入期常量，事后改环境无效
（与 ``verify_brush_order_refresh.py`` 同口径）。

覆盖点：
  1. 端点注册（OpenAPI 有 GET /api/brush-order/export）与文件响应头
     （xlsx media type / UTF-8 文件名 / no-store）
  2. 三个 sheet 名称与顺序：全部数据 / 按日期分类 / 按店铺分类
  3. Sheet1：7 列表头、按 日期→店铺→订单号 排序、序号连续、NULL 留空
     （勿用导出成 0）、表尾总计、订单号为**文本格式**（防科学计数）
  4. Sheet2：日期分组头 / 组内明细 / 组小计 / 表尾总计；小计与总计逐格独立重算
  5. Sheet3：店铺分组 + 组内按日期推进；小计与总计逐格独立重算
  6. 店铺筛选只导出该店；多月年份口径含跨年边界；2 月天数按闰年
  7. 空期间 -> 404；4 种非法期间 -> 400
  8. 只读隔离：导出请求前后**全库所有表**内容哈希不变（含 brush_* 与受保护表）
"""
from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import tempfile
from contextlib import closing
from typing import Any
from urllib.parse import unquote

_TMP = tempfile.mkdtemp(prefix="brush_export_verify_")
os.environ["JD_DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["JD_DB_PATH"] = os.path.join(_TMP, "data", "app.db")

# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)


from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from backend.app import brush_order_export  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.jobs import brush_order  # noqa: E402

BASE = "/api/brush-order"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADERS = ["序号", "日期", "店铺", "订单号", "金额", "佣金", "合计"]

# 6 行覆盖：跨月（10 月 / 11 月 / 12 月）、同店同日多单、金额或佣金单边缺失、
# 两列全空。订单号固定前缀，便于断言「哪些行进了这次导出」。
_ROWS: list[tuple[str, str, str, Any, Any]] = [
    ("2026-11-20", "甲店", "3689435012380001", 100.0, 10.0),
    ("2026-11-20", "乙店", "3689435012380002", 60.0, 6.5),
    ("2026-11-21", "甲店", "3689435012380003", 250.0, None),
    ("2026-11-22", "乙店", "3689435012380004", None, None),
    ("2026-10-31", "甲店", "3689435012380005", 80.0, 8.0),
    ("2026-12-31", "乙店", "3689435012380006", 40.0, 4.0),
]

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


def seed_rows() -> None:
    """建表并写入固定样本（只写临时库）。"""
    with closing(brush_order.get_conn()) as conn:
        brush_order.ensure_schema(conn)
        now = "2026-11-26T00:00:00+00:00"
        for day, shop, order_no, amount, commission in _ROWS:
            conn.execute(
                "INSERT INTO brush_order"
                "(order_no, date, shop, amount, commission, source_file, content_hash, is_manual, imported_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (order_no, day, shop, amount, commission, "fixture.xlsx", "h", now),
            )
        conn.commit()


def db_fingerprint() -> str:
    """全库所有用户表的内容 sha256（表名参与哈希，增删表也会被发现）。"""
    digest = hashlib.sha256()
    with closing(brush_order.get_conn()) as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for name in names:
            digest.update(f"#{name}\n".encode("utf-8"))
            for row in conn.execute(f"SELECT * FROM {name} ORDER BY rowid"):
                digest.update(repr(tuple(row)).encode("utf-8"))
                digest.update(b"\n")
    return digest.hexdigest()


def read_workbook(resp) -> Any:
    """把响应体读成 openpyxl Workbook。"""
    return load_workbook(io.BytesIO(resp.content))


def rows_of(ws) -> list[tuple[Any, ...]]:
    """整张 sheet 读成元组列表。"""
    return [tuple(r) for r in ws.iter_rows(values_only=True)]


def total_of(items: list[tuple[str, str, str, Any, Any]]) -> tuple[Any, Any, Any]:
    """按页面口径独立重算 (金额, 佣金, 合计)：全空才 None。"""
    amounts = [r[3] for r in items if r[3] is not None]
    commissions = [r[4] for r in items if r[4] is not None]
    amount = round(sum(amounts), 2) if amounts else None
    commission = round(sum(commissions), 2) if commissions else None
    if amount is None and commission is None:
        return None, None, None
    return amount, commission, round((amount or 0.0) + (commission or 0.0), 2)


def test_period_parsing() -> None:
    """期间解析：月末天数、闰年 2 月、非法格式。"""
    print("\n[1] period 解析")
    check(brush_order_export.parse_period("2026-11") == ("2026-11-01", "2026-11-30", "2026-11"),
          "按月解析到当月最后一天")
    check(brush_order_export.parse_period("2026") == ("2026-01-01", "2026-12-31", "2026年"),
          "按年解析为自然年")
    check(brush_order_export.parse_period("2024-02")[1] == "2024-02-29", "闰年 2 月解析到 29 日")
    check(brush_order_export.filename_for("2026-11") == "刷单数据_2026-11.xlsx", "月文件名")
    check(brush_order_export.filename_for("2026年") == "刷单数据_2026年.xlsx", "年文件名")


def test_month_export(client: TestClient, clean_fp: str) -> None:
    """月度导出：响应头 + 三 sheet 结构与数值逐格核对。"""
    print("\n[2] 月度导出响应头与 sheet 结构")
    resp = client.get(f"{BASE}/export", params={"period": "2026-11"})
    check(resp.status_code == 200, "2026-11 导出返回 200")
    check(resp.headers.get("content-type", "").startswith(XLSX_MEDIA), "Content-Type 是 xlsx")
    disposition = resp.headers.get("content-disposition", "")
    check("filename*=UTF-8''" in disposition and "2026-11.xlsx" in unquote(disposition),
          "Content-Disposition 带 UTF-8 文件名")
    check(resp.headers.get("cache-control") == "no-store", "导出响应 no-store")

    wb = read_workbook(resp)
    check(wb.sheetnames == ["全部数据", "按日期分类", "按店铺分类"], "三个 sheet 名称与顺序")

    expected = sorted(
        [r for r in _ROWS if r[0].startswith("2026-11")],
        key=lambda r: (r[0], r[1], r[2]),
    )
    check(len(expected) == 4, "样本内 11 月有 4 行")

    # ---- Sheet1：全部数据 ----
    print("\n[3] Sheet1 全部数据")
    ws = wb["全部数据"]
    body = rows_of(ws)
    check(body[1] == tuple(HEADERS), "第 2 行是 7 列表头")
    details = body[2:-1]
    check(len(details) == len(expected), "明细行数 = 样本行数")
    check([r[0] for r in details] == [1, 2, 3, 4], "序号从 1 连续")
    check([r[3] for r in details] == [r[2] for r in expected], "按 日期→店铺→订单号 排序")
    check(all(ws.cell(3 + i, 4).data_type == "s" for i in range(len(expected))),
          "订单号单元格是文本格式（防科学计数）")
    null_row = next(r for r in details if r[3] == "3689435012380004")
    check(null_row[4] is None and null_row[5] is None and null_row[6] is None,
          "金额/佣金双空 -> 三列留空（勿用写成 0）")
    single_null = next(r for r in details if r[3] == "3689435012380003")
    check(single_null[4] == 250.0 and single_null[5] is None and single_null[6] == 250.0,
          "仅佣金为空时合计 = 金额")
    total_row = body[-1]
    check(str(total_row[0]).startswith("总计") and "4 笔" in str(total_row[0]), "表尾总计行文案")
    check(tuple(total_row[4:7]) == total_of(expected), "Sheet1 总计逐格等于独立重算")

    # ---- Sheet2：按日期分类 ----
    print("\n[4] Sheet2 按日期分类")
    ws2 = wb["按日期分类"]
    body2 = rows_of(ws2)
    labels2 = [str(r[0]) for r in body2 if r[1] is None and r[0] is not None]
    day_groups = {}
    for day in sorted({r[0] for r in expected}):
        items = [r for r in expected if r[0] == day]
        day_groups[day] = items
        check(any(label.startswith(f"{day} · {len(items)} 笔") for label in labels2),
              f"日期分组头 {day} · {len(items)} 笔")
        subtotal_ok = any(
            str(r[0]).startswith(f"小计 · {len(items)} 笔") and tuple(r[4:7]) == total_of(items)
            for r in body2
        )
        check(subtotal_ok, f"{day} 小计逐格正确")
    check(tuple(body2[-1][4:7]) == total_of(expected), "Sheet2 表尾总计逐格正确")
    check(any(str(rng) == "A3:G3" for rng in ws2.merged_cells.ranges), "分组头跨 7 列合并")

    # ---- Sheet3：按店铺分类 ----
    print("\n[5] Sheet3 按店铺分类")
    ws3 = wb["按店铺分类"]
    body3 = rows_of(ws3)
    labels3 = [str(r[0]) for r in body3 if r[1] is None and r[0] is not None]
    for shop in sorted({r[1] for r in expected}):
        items = [r for r in expected if r[1] == shop]
        check(any(label.startswith(f"{shop} · {len(items)} 笔") for label in labels3),
              f"店铺分组头 {shop} · {len(items)} 笔")
        subtotal_ok = any(
            str(r[0]).startswith(f"小计 · {len(items)} 笔") and tuple(r[4:7]) == total_of(items)
            for r in body3
        )
        check(subtotal_ok, f"{shop} 小计逐格正确")
    shop_details = [r for r in body3 if isinstance(r[0], int)]
    check([r[3] for r in shop_details] == [r[2] for r in sorted(expected, key=lambda r: (r[1], r[0], r[2]))],
          "店铺 sheet 内按 店铺→日期→订单号 排序")
    check(tuple(body3[-1][4:7]) == total_of(expected), "Sheet3 表尾总计逐格正确")

    check(db_fingerprint() == clean_fp, "月度导出前后全库内容哈希不变（只读）")


def test_shop_and_year(client: TestClient, clean_fp: str) -> None:
    """店铺筛选与年度口径。"""
    print("\n[6] 店铺筛选与年度口径")
    resp = client.get(f"{BASE}/export", params={"period": "2026-11", "shop": "甲店"})
    check(resp.status_code == 200, "单店导出返回 200")
    wb = read_workbook(resp)
    ws = wb["全部数据"]
    check("甲店" in str(ws.cell(1, 1).value), "标题带店铺范围")
    detail_orders = [ws.cell(r, 4).value for r in range(3, ws.max_row)]
    check(detail_orders == ["3689435012380001", "3689435012380003"], "只导出该店订单")
    check(tuple(ws.cell(ws.max_row, c).value for c in (5, 6, 7)) == (350.0, 10.0, 360.0),
          "单店总计只统计该店")

    resp_year = client.get(f"{BASE}/export", params={"period": "2026"})
    check(resp_year.status_code == 200, "按年导出返回 200")
    wb_year = read_workbook(resp_year)
    ws_year = wb_year["全部数据"]
    orders = [ws_year.cell(r, 4).value for r in range(3, ws_year.max_row)]
    check(set(orders) == {r[2] for r in _ROWS}, "按年包含 10 月与 12 月边界行")
    check(str(ws_year.cell(1, 1).value).startswith("刷单数据 · 2026年 · 全部店铺"), "年度标题文案")

    resp_empty = client.get(f"{BASE}/export", params={"period": "2025-01"})
    check(resp_empty.status_code == 404 and "没有刷单数据" in resp_empty.json()["detail"],
          "空期间 -> 404 + 可读文案")
    check(db_fingerprint() == clean_fp, "筛选/年度/空期间请求前后全库哈希不变")


def test_invalid_period(client: TestClient) -> None:
    """非法期间一律 400，且不返回文件。"""
    print("\n[7] 非法期间")
    for bad in ("2026-13", "2026-1", "2026-11-01", "abc"):
        resp = client.get(f"{BASE}/export", params={"period": bad})
        check(resp.status_code == 400 and "period" in resp.json()["detail"], f"非法 period={bad} -> 400")


def test_openapi(client: TestClient) -> None:
    """端点注册与参数描述。"""
    print("\n[8] OpenAPI")
    spec = app.openapi()
    path = spec["paths"].get("/api/brush-order/export", {})
    check("get" in path, "GET /api/brush-order/export 已注册")
    params = path["get"].get("parameters", [])
    names = {p["name"] for p in params}
    check(names == {"period", "shop"}, "查询参数为 period + shop")


def main() -> None:
    """执行全部断言并汇总退出码。"""
    seed_rows()
    client = TestClient(app)
    clean_fp = db_fingerprint()

    test_period_parsing()
    test_month_export(client, clean_fp)
    test_shop_and_year(client, clean_fp)
    test_invalid_period(client)
    test_openapi(client)

    print(f"\n== 通过 {_passed} 条，失败 {len(_failed)} 条 ==")
    if _failed:
        for label in _failed:
            print(f"  - {label}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()