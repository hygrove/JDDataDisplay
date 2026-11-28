# -*- coding: utf-8 -*-
"""运营数据**导出端点**验证（独立脚本 + 自制断言，⛔ 不引入 pytest、⛔ 不碰生产库）。

运行：仓库根 ``./.venv/Scripts/python.exe -m backend.jobs.verify_ops_daily_export``

隔离手段：在 ``import backend.*`` **之前**把 ``JD_DATA_DIR`` / ``JD_DB_PATH``
指向临时目录——``config.DB_PATH`` 是导入期常量，事后改环境无效
（与 ``verify_brush_order_export.py`` 同口径）。临时库里写入固定样本后，
导出请求与只读核对都在临时库上完成，生产库零接触。

覆盖点：
  1. layout 解析：合法顺序 / 未知指标 / 空数组 / 非法 JSON / 重复 key 去重 /
     空组丢弃 / 非 dict 项 / 缺 title / 非数组 keys / 超长分组名 / 超长 layout
  2. 纯函数：``shop_type_label`` 中文映射与未知类型回显、``metric_number_format``
     的三段格式（金额 / 计数 / 百分比）、``filename_for``
  3. 端点注册与响应头：xlsx media type、UTF-8 文件名、``Cache-Control: no-store``、
     ``X-Export-Rows`` / ``X-Export-Columns``
  4. 工作簿结构：sheet 名、冻结窗格 ``D3``、双层表头（固定列纵向合并、组名横向
     合并、单列组不产生单格合并区）、派生列批注、富文本「指标名 + 小字单位」
  5. 数值语义：真数字（可求和）、三段数字格式、缺失 ``--``、真实 0 保留、
     日期文本格式、类型中文
  6. 列序 / 行序：layout 组序 = 列序；行按 日期→店铺→类型 排序；行数与
     ``X-Export-Rows`` 一致
  7. 筛选：``shop`` / ``shop_type`` 只导出命中的行；空区间 ⇒ 200 仅表头
  8. 参数校验：非法日期 / 起止倒挂 / 非法 layout / 缺 layout ⇒ 400 或 422
  9. 只读隔离：导出前后全库所有表内容 sha256 一致
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from typing import Any

_TMP = tempfile.mkdtemp(prefix="ops_export_verify_")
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

from backend.app import ops_daily_export  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.jobs import ops_daily  # noqa: E402

BASE = "/api/ops-daily"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# layout 用两组：多列组（合并 + 派生批注）+ 单列组（不得写成 H1:H1 单格合并）。
_LAYOUT = [
    {"title": "店铺核心数据", "keys": ["sales_amount", "visitors", "conversion_rate", "buyers"]},
    {"title": "动态评分类", "keys": ["logistics_score"]},
]

# 5 行覆盖：多列组 / 单列组、派生值可算与分母为 0、真实 0、整行 NULL、
# 跨日期与店铺排序、区间外一行（用于证明 date 闭区间筛选）。
_ROWS: list[tuple[str, str, str, dict[str, Any]]] = [
    (
        "2026-10-01", "A店", "self",
        {
            "sales_amount": 1000.5, "visitors": 100, "buyers": 10,
            "logistics_score": 4.5,
        },
    ),
    (
        "2026-10-01", "B店", "pop",
        {
            "sales_amount": 0.0, "visitors": 0.0, "buyers": 0.0,
            "logistics_score": None,
        },
    ),
    (
        "2026-10-02", "A店", "self",
        {key: None for key in ops_daily.ATOMIC_KEYS},
    ),
    (
        "2026-10-02", "B店", "pop",
        {
            "sales_amount": 250000.25, "visitors": 40000, "buyers": 2000,
            "logistics_score": 4.8,
        },
    ),
    (
        "2026-11-01", "A店", "self",
        {
            "sales_amount": 88.8, "visitors": 8, "buyers": 1,
            "logistics_score": 4.0,
        },
    ),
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
    """建表（含字典种子）并写入固定样本，只写临时库。"""
    with closing(ops_daily.get_conn()) as conn:
        ops_daily.ensure_schema(conn)
        now = "2026-11-26T00:00:00+00:00"
        columns = ("date", "shop", "shop_type") + ops_daily.ATOMIC_KEYS + (
            "source_file", "content_hash", "created_at", "updated_at",
        )
        placeholders = ", ".join("?" for _ in columns)
        for day, shop, shop_type, values in _ROWS:
            conn.execute(
                f"INSERT INTO ops_shop_daily ({', '.join(columns)}) VALUES ({placeholders})",
                (
                    day, shop, shop_type,
                    *(values.get(key) for key in ops_daily.ATOMIC_KEYS),
                    "fixture.xlsx", "h", now, now,
                ),
            )
        conn.commit()


def table_hash(conn: sqlite3.Connection, table: str) -> str:
    """按主键顺序对单表全行内容取 sha256。"""
    h = hashlib.sha256()
    for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid"):
        h.update(repr(tuple(row)).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def db_fingerprint() -> str:
    """全库所有用户表的内容 sha256（表名参与哈希，增删表也会被发现）。"""
    digest = hashlib.sha256()
    with closing(ops_daily.get_conn()) as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for name in names:
            digest.update(f"#{name}\n".encode("utf-8"))
            digest.update(table_hash(conn, name).encode("utf-8"))
    return digest.hexdigest()


def export(client: TestClient, **params: Any):
    """发导出请求；layout 默认用固定两组布局。"""
    query = {"from": "2026-10-01", "to": "2026-10-31", "layout": json.dumps(_LAYOUT, ensure_ascii=False)}
    query.update(params)
    return client.get(f"{BASE}/export", params=query)


def load(resp) -> Any:
    """把响应体读成 openpyxl 工作簿（``rich_text=True`` 才会还原富文本表头）。"""
    return load_workbook(io.BytesIO(resp.content), rich_text=True)


def cell_text(ws, row: int, col: int) -> str:
    """单元格文本（富文本也按纯文本比较）。"""
    value = ws.cell(row, col).value
    return "" if value is None else str(value)


def metric_rows(ws) -> list[dict[str, Any]]:
    """把数据区按列读成「指标 -> 列号」映射（表头名去掉单位后的匹配）。"""
    out: list[dict[str, Any]] = []
    for col in range(4, ws.max_column + 1):
        out.append({"col": col, "name": cell_text(ws, 2, col).split(" ")[0]})
    return out


def find_col(ws, name: str) -> int:
    """按第二行指标名找列号；找不到抛 AssertionError（断言消息足够定位）。"""
    for item in metric_rows(ws):
        if item["name"] == name:
            return item["col"]
    raise AssertionError(f"表头缺少指标列：{name}")


def main() -> int:
    """执行全部断言，返回进程退出码（0 全绿 / 1 有失败）。"""
    seed_rows()
    client = TestClient(app)

    print("\n[1] 纯函数：layout 解析")
    with closing(ops_daily.get_conn()) as conn:
        metrics = [dict(m) for m in ops_daily.metric_dict_rows(conn)]
    parsed = ops_daily_export.parse_layout(json.dumps(_LAYOUT, ensure_ascii=False), metrics)
    check(parsed == _LAYOUT, "合法 layout 原样保留组序与列序")
    check(
        ops_daily_export.parse_layout(
            json.dumps(
                [
                    {"title": "A", "keys": ["sales_amount", "visitors"]},
                    {"title": "B", "keys": ["visitors", "buyers"]},
                ]
            ),
            metrics,
        )
        == [
            {"title": "A", "keys": ["sales_amount", "visitors"]},
            {"title": "B", "keys": ["buyers"]},
        ],
        "跨组重复 key 只保留首次出现",
    )
    check(
        ops_daily_export.parse_layout(
            json.dumps([{"title": "空组", "keys": []}, {"title": "有列", "keys": ["buyers"]}]),
            metrics,
        )
        == [{"title": "有列", "keys": ["buyers"]}],
        "空组被丢弃",
    )
    for raw, label in (
        ("not-json", "非法 JSON 报错"),
        ("[]", "空数组报错"),
        ('[{"title":"A"}]', "缺 keys 报错"),
        ('[{"title":"A","keys":["nope"]}]', "未知指标报错"),
        ('[{"keys":["sales_amount"]}]', "缺 title 报错"),
        ('"x"', "非数组报错"),
        ('[{"title":"A","keys":"sales_amount"}]', "keys 非数组报错"),
        ('[{"title":"A","keys":[]}]', "全空组报错"),
        ('["x"]', "非 dict 项报错"),
        ('[{"title":"' + "长" * 41 + '","keys":["sales_amount"]}]', "超长组名报错"),
        (json.dumps([{"title": f"G{i}", "keys": ["sales_amount"]} for i in range(33)]), "分组数超限报错"),
        ("x" * 8001, "layout 超长报错"),
    ):
        try:
            ops_daily_export.parse_layout(raw, metrics)
        except ValueError:
            check(True, label)
        else:
            check(False, label)

    print("\n[2] 纯函数：类型标签 / 数字格式 / 文件名")
    check(ops_daily_export.shop_type_label("self") == "自营", "self → 自营")
    check(ops_daily_export.shop_type_label("pop") == "POP", "pop → POP")
    check(ops_daily_export.shop_type_label("new") == "new", "未知类型原样回显")
    check(
        ops_daily_export.metric_number_format("元", 2) == "#,##0.00;-#,##0.00;0",
        "金额列三段数字格式",
    )
    check(
        ops_daily_export.metric_number_format("人", 0) == "#,##0;-#,##0;0",
        "计数列零位小数",
    )
    check(
        ops_daily_export.metric_number_format("%", 2) == "#,##0.00%;-#,##0.00%;0",
        "百分比列百分比格式（存储小数仍可计算）",
    )
    check(
        ops_daily_export.filename_for("2026-10-01", "2026-10-31")
        == "店铺运营数据_2026-10-01_2026-10-31.xlsx",
        "文件名含日期区间与 xlsx 后缀",
    )

    print("\n[3] 端点注册与响应头")
    spec = client.get("/openapi.json").json()
    path = spec["paths"].get(f"{BASE}/export")
    check(path is not None, "OpenAPI 注册 GET /api/ops-daily/export")
    params = {p["name"] for p in (path or {}).get("get", {}).get("parameters", [])}
    check({"from", "to", "layout", "shop", "shop_type"} <= params, "导出参数齐全（含 from alias）")

    resp = export(client)
    check(resp.status_code == 200, "GET /export 返回 200")
    check(resp.headers.get("content-type") == XLSX_MEDIA, "响应 media type 是 xlsx")
    disposition = resp.headers.get("content-disposition", "")
    check("filename*=UTF-8''" in disposition, "Content-Disposition 用 UTF-8 文件名")
    check("2026-10-01_2026-10-31.xlsx" in disposition, "文件名含导出区间")
    check(resp.headers.get("cache-control") == "no-store", "Cache-Control: no-store")
    check(resp.headers.get("x-export-rows") == "4", "X-Export-Rows = 区间内 4 行")
    check(resp.headers.get("x-export-columns") == "5", "X-Export-Columns = layout 5 列")

    print("\n[4] 工作簿结构：sheet / 冻结 / 双层表头")
    wb = load(resp)
    ws = wb.active
    check(ws.title == "店铺运营数据", "sheet 名为 店铺运营数据")
    check(ws.freeze_panes == "D3", "冻结窗格 D3（固定三列 + 双层表头）")
    check(ws.max_row == 6, "4 行数据 + 2 行表头 = 6 行")
    check(ws.max_column == 8, "3 固定列 + 5 指标列 = 8 列")
    merges = {str(m) for m in ws.merged_cells.ranges}
    check({"A1:A2", "B1:B2", "C1:C2"} <= merges, "日期 / 店铺 / 类型纵向合并两行")
    check("D1:G1" in merges, "多列组横向合并 4 列")
    check("H1:H1" not in merges, "单列组不写单格合并区（防 Excel 修复提示）")
    check([cell_text(ws, 1, c) for c in (1, 2, 3)] == ["日期", "店铺", "类型"], "固定列表头")
    check(cell_text(ws, 1, 4) == "店铺核心数据", "组名写在合并区左上角")
    check(cell_text(ws, 1, 8) == "动态评分类", "第二组组名")
    check(
        [cell_text(ws, 2, c).split(" ")[0] for c in range(4, 9)]
        == ["销售额", "访客数", "转化率", "成交人数", "物流履约"],
        "第二行指标名按 layout 列序",
    )
    rich = ws.cell(2, 4).value
    check(rich.__class__.__name__ == "CellRichText", "指标名 + 单位写富文本（小字单位）")
    check(str(rich) == "销售额 元", "富文本含指标名与单位")
    check(ws.cell(2, find_col(ws, "转化率")).comment is not None, "派生列带公式批注")
    check(
        "转化率 = 成交人数 ÷ 访客数" in ws.cell(2, find_col(ws, "转化率")).comment.text,
        "批注文案是中文公式",
    )
    check(ws.cell(2, find_col(ws, "销售额")).comment is None, "原子列无公式批注")

    print("\n[5] 数值语义：真数字 / 格式 / -- / 0")
    header_cols = {item["name"]: item["col"] for item in metric_rows(ws)}
    first = header_cols["销售额"]
    data = ws.cell(3, first)
    check(isinstance(data.value, (int, float)), "数值写真数字而非文本")
    check(data.number_format == "#,##0.00;-#,##0.00;0", "金额列数字格式")
    check(ws.cell(3, header_cols["访客数"]).number_format == "#,##0;-#,##0;0", "计数列数字格式")
    conv = ws.cell(3, header_cols["转化率"])
    check(abs(float(conv.value) - 0.1) < 1e-9, "转化率存小数 0.1（非 10%）")
    check(conv.number_format == "#,##0.00%;-#,##0.00%;0", "转化率列百分比格式")
    check(cell_text(ws, 3, 1) == "2026-10-01", "日期文本保持原样")
    check(ws.cell(3, 1).number_format == "@", "日期列文本格式（防 Excel 改写）")
    check(cell_text(ws, 3, 3) == "自营", "self 导出为自营")
    check(ws.cell(4, 3).value == "POP", "pop 导出为 POP")

    # 行序：日期 → 店铺 → 类型；第 4 行应是 10-01 B店（同日 A店在前）
    check(cell_text(ws, 4, 2) == "B店", "同日按店铺升序（A店 → B店）")
    zero_col = header_cols["销售额"]
    check(ws.cell(4, zero_col).value == 0, "真实 0 保留为数字 0")
    check(ws.cell(4, header_cols["转化率"]).value == "--", "分母为 0 的派生值写 --")
    check(cell_text(ws, 5, 1) == "2026-10-02", "跨日期按升序推进")
    row5_sales = ws.cell(5, zero_col)
    check(row5_sales.value == "--", "整行 NULL 的金额写 --")
    check(str(row5_sales.font.color.rgb).endswith("94A3B8"), "缺失值用灰字（不伪装成 0）")
    check(ws.cell(6, zero_col).value == 250000.25, "大额浮点值逐字保留")

    print("\n[6] 筛选：店铺 / 类型 / 空区间")
    only_a = export(client, shop="A店")
    wsa = load(only_a).active
    check(only_a.status_code == 200 and only_a.headers.get("x-export-rows") == "2", "店铺筛选只导出区间内 2 行")
    check({cell_text(wsa, r, 2) for r in range(3, wsa.max_row + 1)} == {"A店"}, "店铺筛选行内只有 A店")
    only_pop = export(client, shop_type="pop")
    wsp = load(only_pop).active
    check(only_pop.headers.get("x-export-rows") == "2", "类型筛选只导出 2 行")
    check({cell_text(wsp, r, 3) for r in range(3, wsp.max_row + 1)} == {"POP"}, "类型筛选行内只有 POP")
    empty = export(client, **{"from": "2020-01-01", "to": "2020-01-02"})
    wse = load(empty).active
    check(empty.status_code == 200, "空区间仍返回 200（不发 404）")
    check(empty.headers.get("x-export-rows") == "0", "空区间 X-Export-Rows = 0")
    check(wse.max_row == 2, "空区间只出双层表头")
    check(wse.max_column == 8, "空区间列结构完整")

    print("\n[7] 参数校验")
    bad = {
        "from": "2026-13-01",
        "to": "2026-10-31",
        "layout": json.dumps(_LAYOUT, ensure_ascii=False),
    }
    check(client.get(f"{BASE}/export", params=bad).status_code == 400, "非法日期 ⇒ 400")
    check(
        client.get(
            f"{BASE}/export",
            params={
                "from": "2026-11-01",
                "to": "2026-10-01",
                "layout": json.dumps(_LAYOUT, ensure_ascii=False),
            },
        ).status_code
        == 400,
        "起止倒挂 ⇒ 400",
    )
    check(
        client.get(
            f"{BASE}/export",
            params={"from": "2026-10-01", "to": "2026-10-31", "layout": "not-json"},
        ).status_code
        == 400,
        "非法 layout ⇒ 400",
    )
    check(
        client.get(
            f"{BASE}/export",
            params={
                "from": "2026-10-01",
                "to": "2026-10-31",
                "layout": json.dumps([{"title": "A", "keys": ["nope"]}]),
            },
        ).status_code
        == 400,
        "未知指标 ⇒ 400",
    )
    check(
        client.get(f"{BASE}/export", params={"from": "2026-10-01", "to": "2026-10-31"}).status_code
        == 422,
        "缺 layout ⇒ 422（必填参数）",
    )

    print("\n[8] 只读隔离：导出前后全库内容不变")
    before = db_fingerprint()
    export(client)
    export(client, shop="A店", shop_type="self")
    export(client, **{"from": "2020-01-01", "to": "2020-01-02"})
    after = db_fingerprint()
    check(before == after, "所有表 sha256 一致（导出零写入）")

    print(f"\n合计：PASS {_passed} / FAIL {len(_failed)}")
    if _failed:
        print("失败项：")
        for label in _failed:
            print(f"  - {label}")
        print("验证失败 ❌")
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())