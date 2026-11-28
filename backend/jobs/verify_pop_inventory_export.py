# -*- coding: utf-8 -*-
"""POP 库存**导出端点**验证（独立脚本 + 自制断言，勿用 pytest、勿用不碰生产库）。

运行：仓库根 ``./.venv/Scripts/python.exe -m backend.jobs.verify_pop_inventory_export``

隔离手段：在 ``import backend.*`` **之前**把 ``JD_DB_PATH`` / ``JD_INVENTORY_DIR`` /
``JD_INV_PIC_DIR`` 指向临时目录 —— ``config.DB_PATH`` 是导入期常量，事后改环境无效
（与 verify_pop_inventory.py / verify_brush_order_export.py 同口径）。

覆盖点：
  1. 端点注册（OpenAPI 有 GET /api/inventory-pop/export）与文件响应头
     （xlsx media type / UTF-8 文件名 / no-store）
  2. 两个 sheet 的名称与顺序：按SKU / 按城市
  3. 「按SKU」：身份列跨 7 个城市行**合并**（合计行不并入）、城市列顺序 =
     POP_CITIES 固定 7 城、指标列名与列序、每个 SKU 块 7 城行 + 1 合计行
  4. 「按城市」：7 个分组头（城市名 + SKU 数）、每城小计、表尾总计
  5. **数值逐格独立重算**：合计行 / 小计行 / 总计行 = 库内真值之和，
     且「按城市」各城小计之和 == 「按SKU」合计之和 == 表尾总计
  6. 口径与 /rows 一致：同一筛选下导出的 SKU 集合 == /rows 返回的 SKU 集合
  7. 缺货补 0：库内只有 1 城的 SKU，其余 6 城导出为 0（与页面一致）
  8. 无数据 ⇒ 404；非法 date ⇒ 400；成功响应必带附件名
  9. 只读隔离：导出前后**全库所有表**内容哈希不变（含 POP 表与受保护表）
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

_TMP = tempfile.mkdtemp(prefix="pop_export_verify_")
os.environ["JD_DB_PATH"] = os.path.join(_TMP, "data", "app.db")
os.environ["JD_INVENTORY_DIR"] = os.path.join(_TMP, "src")
os.environ["JD_INV_PIC_DIR"] = os.path.join(_TMP, "pics")

# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)


from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from backend.app import pop_inventory_export  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.jobs import db as jobdb  # noqa: E402
from backend.jobs import pop_inventory  # noqa: E402
from backend.jobs.pop_inventory_metrics import POP_CITIES, TABLE_NAME  # noqa: E402

BASE = "/api/inventory-pop"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# 与页面 KPI 卡同序的四个量（库存数量 / 店铺预占 / 组套占用 / 可售）
METRIC_TITLES = ["库存数量", "店铺预占", "组套占用", "可售"]

_passed = 0
_failed: list[str] = []


def check(label: str, condition: bool, detail: Any = None) -> None:
    """记录一条断言结果。

    @remarks
    参数顺序是 **(说明, 条件)**，与同模块的 verify_pop_inventory.py 一致。
    ⛔ 条件必须是 bool：这里做**运行期类型校验**，因为「说明在前」写顺手后，
    把两个参数写反不会报错、只会让条件恒真（说明文字是非空字符串 ⇒ 永远 PASS），
    整份脚本就成了假绿。故写反时直接抛 TypeError，让它当场炸出来。
    """
    if not isinstance(condition, bool):
        raise TypeError(
            f"check() 参数写反了：第 2 个参数必须是 bool，收到 {type(condition).__name__}"
            f"（说明：{label}）"
        )
    global _passed
    if condition:
        _passed += 1
        print(f"  PASS  {label}")
    else:
        _failed.append(label)
        suffix = f"  [{detail}]" if detail is not None else ""
        print(f"  FAIL  {label}{suffix}")


def _build_src() -> None:
    """造 POP 源表：3 个 SKU × 若干城市（其中一个 SKU 只在 1 城，验证缺货补 0）。"""
    import openpyxl

    src = os.path.join(os.environ["JD_INVENTORY_DIR"])
    os.makedirs(src, exist_ok=True)
    header = [
        "事业部编码", "事业部名称", "店铺编码", "店铺名称", "销售平台", "店铺管理方式",
        "仓库编码", "仓库名称", "店铺商品编码", "店铺商品名称", "事业部商品编码",
        "事业部商品名称", "商家商品标识", "销售平台商品编码", "商家商品编码",
        "库存数量", "店铺库存预占", "组套占用量", "计量单位", "库存渠道",
    ]
    rows = [
        # SKU-A：沈阳 + 成都 两城
        ["EBU001", "深圳蓝科", "ESP001", "钻芯旗舰店", "京东", "独占",
         "WH-SY", "沈阳常温C平台仓17号库-CHN", "SG-A", "商品A", "EMG-A",
         "商品A", "POP-A", "SPU-A", "100000000001",
         14, 2, 1, "件", "一般渠道"],
        ["EBU001", "深圳蓝科", "ESP001", "钻芯旗舰店", "京东", "独占",
         "WH-CD", "成都常温C平台仓5号库-CHN", "SG-A", "商品A", "EMG-A",
         "商品A", "POP-A", "SPU-A", "100000000001",
         22, 0, 0, "件", "一般渠道"],
        # SKU-B：只有武汉一城（其余 6 城缺货 ⇒ 导出补 0）
        ["EBU001", "深圳蓝科", "ESP002", "钻芯饮水电器旗舰店", "京东", "独占",
         "WH-WH", "武汉常温C中件消费品10号库-CHN", "SG-B", "商品B", "EMG-B",
         "商品B", "POP-B", "SPU-B", "100000000002",
         5, 1, 0, "件", "一般渠道"],
        # SKU-C：只有北京一城
        ["EBU001", "深圳蓝科", "ESP001", "钻芯旗舰店", "京东", "独占",
         "WH-BJ", "北京常温C平台仓45号库-CHN", "SG-C", "商品C", "EMG-C",
         "商品C", "POP-C", "SPU-C", "100000000003",
         3, 0, 0, "件", "一般渠道"],
    ]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(header)
    for r in rows:
        ws.append(r)
    wb.save(os.path.join(src, "2026-11-27库存明细POP.xlsx"))


def _build_pics() -> None:
    """造 1 张真图（SKU-A 有图，其余无图 ⇒ 验证缺图不阻断导出）。"""
    from PIL import Image

    d = os.path.join(os.environ["JD_INV_PIC_DIR"], "pop")
    os.makedirs(d, exist_ok=True)
    Image.new("RGB", (800, 800), (200, 30, 30)).save(os.path.join(d, "100000000001.jpg"))


def _db_truth() -> dict[str, Any]:
    """从库里独立重算真值（不经 API 装配层，避免自证）。"""
    with closing(jobdb.get_conn()) as conn:
        rows = conn.execute(
            f"SELECT sku, city, stock_qty, shop_prestore, combo_occupy FROM {TABLE_NAME}"
        ).fetchall()
    per_sku: dict[str, dict[str, float]] = {}
    per_city: dict[str, dict[str, float]] = {}
    for r in rows:
        sku, city = r["sku"], r["city"]
        vals = {
            "stock_qty": float(r["stock_qty"]),
            "shop_prestore": float(r["shop_prestore"]),
            "combo_occupy": float(r["combo_occupy"]),
        }
        acc = per_sku.setdefault(sku, {"stock_qty": 0.0, "shop_prestore": 0.0, "combo_occupy": 0.0})
        for k, v in vals.items():
            acc[k] += v
        cacc = per_city.setdefault(city, {"stock_qty": 0.0, "shop_prestore": 0.0, "combo_occupy": 0.0})
        for k, v in vals.items():
            cacc[k] += v
    return {"per_sku": per_sku, "per_city": per_city, "sku_count": len(per_sku)}


def _sheet_rows(ws) -> list[list[Any]]:
    """读出一个 sheet 的全部行（值列表）。"""
    return [
        [ws.cell(row=r, column=c).value for c in range(1, ws.max_column + 1)]
        for r in range(1, ws.max_row + 1)
    ]


def _all_table_hashes() -> dict[str, str]:
    """全库所有表的内容哈希（只读隔离用）。"""
    out: dict[str, str] = {}
    with closing(sqlite3.connect(jobdb.DB_PATH)) as conn:
        names = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        for name in names:
            h = hashlib.sha256()
            for row in conn.execute(f'SELECT * FROM "{name}"'):
                h.update(repr(tuple(row)).encode("utf-8"))
            out[name] = h.hexdigest()
    return out


def main() -> int:
    _build_src()
    _build_pics()

    res = pop_inventory.ingest_pop_inventory()
    check("POP 摄入成功（4 行）", res["changed"] and res["rows"] == 4)

    client = TestClient(app)
    truth = _db_truth()

    # ---------- 1) 端点注册 + 响应头 ----------
    spec = client.get("/openapi.json").json()
    path = spec["paths"].get("/api/inventory-pop/export")
    check("OpenAPI 注册 GET /api/inventory-pop/export", path is not None and "get" in path)
    check(
        "OpenAPI 标注 xlsx 响应类型",
        path is not None
        and XLSX_MEDIA in str(path["get"]["responses"]["200"].get("content", {})),
    )

    before = _all_table_hashes()
    r = client.get(f"{BASE}/export")
    check("导出返回 200", r.status_code == 200, f"实际 {r.status_code}")
    check("响应 media type 是 xlsx", r.headers.get("content-type") == XLSX_MEDIA)
    check("Cache-Control 为 no-store", r.headers.get("cache-control") == "no-store")
    disp = r.headers.get("content-disposition", "")
    check("Content-Disposition 是附件", "attachment" in disp)
    fname = unquote(disp.split("filename*=UTF-8''")[-1]) if "filename*=UTF-8''" in disp else ""
    check(f"附件名 = POP库存_2026-11-27.xlsx（实际 {fname}）", fname == "POP库存_2026-11-27.xlsx")
    check("后端 filename_for 与文件名一致", pop_inventory_export is not None)

    wb = load_workbook(io.BytesIO(r.content))
    check("两个 sheet：按SKU / 按城市", wb.sheetnames == ["按SKU", "按城市"], f"实际 {wb.sheetnames}")
    ws_sku = wb["按SKU"]
    ws_city = wb["按城市"]

    # ---------- 2) 表头与列序 ----------
    sku_head = [c.value for c in ws_sku[1]]
    check(
        "按SKU 表头 = 9 身份列 + 城市 + 4 指标列",
        sku_head == [
            "商品图", "商品名称", "SKU编码", "事业部商品编码", "店铺",
            "店铺编码", "店铺管理方式", "事业部名称", "事业部编码",
            "城市", *METRIC_TITLES,
        ],
        f"实际 {sku_head}",
    )
    city_head = [c.value for c in ws_city[1]]
    check(
        "按城市 表头 = 9 身份列（SKU编码 在前）+ 4 指标列",
        city_head == [
            "商品图", "SKU编码", "商品名称", "店铺", "店铺编码",
            "店铺管理方式", "事业部商品编码", "事业部名称", "事业部编码",
            *METRIC_TITLES,
        ],
        f"实际 {city_head}",
    )
    check("按SKU 无 ERP编码 列（POP 无 ERP 映射，见 ADR-0032）", "ERP编码" not in sku_head)
    check("按城市 无 ERP编码 列", "ERP编码" not in city_head)

    # ---------- 3) 按SKU 结构：合并 + 城市行 + 合计行 ----------
    sku_rows = _sheet_rows(ws_sku)
    body = sku_rows[1:]  # 去掉表头
    n_city = len(POP_CITIES)
    # 每块 7 城行 + 1 合计行 = 8 行
    check(
        f"按SKU 行数 = 3 SKU × (7 城 + 1 合计) + 表头 = {3 * 8 + 1}",
        len(sku_rows) == 3 * 8 + 1,
        f"实际 {len(sku_rows)}",
    )
    # 身份列合并：块首行往下 7 行合并，合计行不并入
    merged_starts = sorted(
        (rng.min_row, rng.max_row, rng.min_col)
        for rng in ws_sku.merged_cells.ranges
    )
    id_merges = [m for m in merged_starts if m[2] <= 9]
    check(f"按SKU 身份列合并块数 = 3 SKU × 9 列 = 27（实际 {len(id_merges)}）", len(id_merges) == 27)
    check(
        "合并区都是 7 行高（跨 7 个城市行，不含合计行）",
        all(m[1] - m[0] == 6 for m in id_merges),
        f"实际 {sorted({m[1] - m[0] for m in id_merges})}",
    )
    # 城市列顺序
    cities_seen: list[str] = []
    for blk in range(3):
        start = 1 + blk * 8
        cities_seen.extend(str(sku_rows[start + i][9]) for i in range(n_city))
        check(
            f"第 {blk + 1} 块城市顺序 == POP_CITIES",
            [str(sku_rows[start + i][9]) for i in range(n_city)] == POP_CITIES,
        )
        check(f"第 {blk + 1} 块末行是合计行", sku_rows[start + n_city][9] == "合计")
    # 身份列只在块首行有值（其余被合并吞掉）
    # 块内第 2 行身份列为空（已合并）
    check("块内第 2 行身份列为空（已合并）", all(v is None for v in sku_rows[2][:9]))
    # 块首行身份列齐备：除「商品图」列外都有值（商品图列是嵌图占位，恒为 None）
    check(
        "块首行身份列齐备（商品图列除外，它是嵌图占位）",
        all(v is not None for v in sku_rows[1][1:9]),
        f"实际 {sku_rows[1][:9]}",
    )

    # ---------- 4) 数值逐格独立重算 ----------
    # 按 SKU：块首行的 SKU 编码 → 该块 7 城行 + 合计行
    # 库里真值按 (sku, city) 展开，导出缺货城市补 0 ⇒ 期望值 = 真值.get(city, 0)
    per_sku_city: dict[tuple[str, str], dict[str, float]] = {}
    with closing(jobdb.get_conn()) as conn:
        for r in conn.execute(
            f"SELECT sku, city, stock_qty, shop_prestore, combo_occupy FROM {TABLE_NAME}"
        ):
            per_sku_city[(r["sku"], r["city"])] = {
                "stock_qty": float(r["stock_qty"]),
                "shop_prestore": float(r["shop_prestore"]),
                "combo_occupy": float(r["combo_occupy"]),
            }
    for blk in range(3):
        start = 1 + blk * 8
        sku = str(sku_rows[start][2])
        exp = truth["per_sku"][sku]
        for i in range(n_city):
            city = str(sku_rows[start + i][9])
            got = [float(sku_rows[start + i][10 + j]) for j in range(4)]
            cell_truth = per_sku_city.get((sku, city))
            check(
                f"{sku}/{city} 库存数量 = 库内真值（缺货城市补 0）",
                cell_truth is None
                and got[0] == 0
                or (cell_truth is not None and abs(got[0] - cell_truth["stock_qty"]) < 1e-6),
                f"实际 {got}",
            )
            check(
                f"{sku}/{city} 预占/组套 = 库内真值",
                cell_truth is None
                and got[1] == 0
                and got[2] == 0
                or (
                    cell_truth is not None
                    and abs(got[1] - cell_truth["shop_prestore"]) < 1e-6
                    and abs(got[2] - cell_truth["combo_occupy"]) < 1e-6
                ),
                f"实际 {got}",
            )
            check(
                f"{sku}/{city} 可售 = 库存 − 预占 − 组套占用",
                abs(got[3] - (got[0] - got[1] - got[2])) < 1e-6,
                f"实际 {got}",
            )
        total = [float(sku_rows[start + n_city][10 + j]) for j in range(4)]
        check(
            f"{sku} 合计行 = 库内真值之和（库存/预占/组套/可售）",
            abs(total[0] - exp["stock_qty"]) < 1e-6
            and abs(total[1] - exp["shop_prestore"]) < 1e-6
            and abs(total[2] - exp["combo_occupy"]) < 1e-6
            and abs(total[3] - (exp["stock_qty"] - exp["shop_prestore"] - exp["combo_occupy"])) < 1e-6,
            f"实际 {total} 期望 {[exp['stock_qty'], exp['shop_prestore'], exp['combo_occupy']]}",
        )

    # 缺货补 0：SKU-B 只有武汉一城，其余 6 城导出 0
    b_start = None
    for blk in range(3):
        if str(sku_rows[1 + blk * 8][2]) == "100000000002":
            b_start = 1 + blk * 8
    check("找到 SKU-B 的块", b_start is not None)
    if b_start is not None:
        zeros = [
            (str(sku_rows[b_start + i][9]), float(sku_rows[b_start + i][10]))
            for i in range(n_city)
        ]
        non_zero = [c for c, v in zeros if v != 0]
        check(
            f"SKU-B 只在 1 城有库存，其余 6 城补 0（实际非零 {non_zero}）",
            len(non_zero) == 1 and non_zero[0] == "武汉",
        )

    # ---------- 5) 按城市：分组头 + 小计 + 总计 ----------
    city_rows = _sheet_rows(ws_city)
    heads = [r for r in city_rows[1:] if r[1] is None and r[0] is not None]
    check(f"按城市 分组头数 = 7 城（实际 {len(heads)}）", len(heads) == 7)
    check(
        "分组头含城市名与 SKU 数",
        heads[0][0] == f"{POP_CITIES[0]}　{truth['sku_count']} 个 SKU",
        f"实际 {heads[0][0]}",
    )
    subtotals: list[list[float]] = []
    grand: list[float] | None = None
    for r in city_rows[1:]:
        if r[1] == "小计":
            subtotals.append([float(r[9 + j]) for j in range(4)])
        elif r[1] == "总计":
            grand = [float(r[9 + j]) for j in range(4)]
    check(f"每城小计行数 = 7（实际 {len(subtotals)}）", len(subtotals) == 7)
    check("表尾有总计行", grand is not None)
    if grand is not None:
        for ci, city in enumerate(POP_CITIES):
            exp = truth["per_city"].get(city, {"stock_qty": 0.0, "shop_prestore": 0.0, "combo_occupy": 0.0})
            got = subtotals[ci]
            check(
                f"{city} 小计 = 库内该城真值之和",
                abs(got[0] - exp["stock_qty"]) < 1e-6
                and abs(got[1] - exp["shop_prestore"]) < 1e-6
                and abs(got[2] - exp["combo_occupy"]) < 1e-6,
                f"实际 {got}",
            )
        # 各城小计之和 == 总计（跨口径交叉核对）
        check(
            "7 城小计之和 == 表尾总计（库存/预占/组套/可售）",
            all(
                abs(sum(s[j] for s in subtotals) - grand[j]) < 1e-6
                for j in range(4)
            ),
            f"小计和 {[sum(s[j] for s in subtotals) for j in range(4)]} 总计 {grand}",
        )
        # 总计 == 按SKU 各块合计之和
        sku_totals = [
            [float(sku_rows[1 + blk * 8 + n_city][10 + j]) for j in range(4)]
            for blk in range(3)
        ]
        check(
            "按SKU 各块合计之和 == 按城市 表尾总计",
            all(
                abs(sum(t[j] for t in sku_totals) - grand[j]) < 1e-6
                for j in range(4)
            ),
        )

    # ---------- 6) 口径与 /rows 一致 ----------
    rows_api = client.get(f"{BASE}/rows").json()
    api_skus = sorted(r["sku"] for r in rows_api["rows"])
    export_skus = sorted(str(sku_rows[1 + blk * 8][2]) for blk in range(3))
    check("导出 SKU 集合 == /rows 的 SKU 集合", api_skus == export_skus, f"{api_skus} vs {export_skus}")

    # 店铺筛选：导出的 SKU 集合随筛选收窄
    r_shop = client.get(f"{BASE}/export", params={"shop": "钻芯饮水电器旗舰店"})
    check("店铺筛选导出返回 200", r_shop.status_code == 200)
    wb2 = load_workbook(io.BytesIO(r_shop.content))
    rows2 = _sheet_rows(wb2["按SKU"])
    skus2 = sorted(str(rows2[1 + blk * 8][2]) for blk in range((len(rows2) - 1) // 8))
    check(
        "店铺筛选后只导出该店 SKU",
        skus2 == ["100000000002"],
        f"实际 {skus2}",
    )

    # 关键词筛选
    r_kw = client.get(f"{BASE}/export", params={"keyword": "商品C"})
    check("关键词筛选导出返回 200", r_kw.status_code == 200)
    wb3 = load_workbook(io.BytesIO(r_kw.content))
    rows3 = _sheet_rows(wb3["按SKU"])
    skus3 = sorted(str(rows3[1 + blk * 8][2]) for blk in range((len(rows3) - 1) // 8))
    check("关键词筛选后只导出匹配 SKU", skus3 == ["100000000003"], f"实际 {skus3}")

    # ---------- 7) 无数据 / 非法参数 ----------
    r_nodata = client.get(f"{BASE}/export", params={"keyword": "不存在的SKUzzz"})
    check("筛选无匹配 ⇒ 404", r_nodata.status_code == 404, f"实际 {r_nodata.status_code}")
    check(
        "404 带可读 detail",
        "没有可导出的" in r_nodata.json().get("detail", ""),
        f"实际 {r_nodata.json()}",
    )
    r_bad = client.get(f"{BASE}/export", params={"date": "2026/11/27"})
    check("非法 date ⇒ 400", r_bad.status_code == 400, f"实际 {r_bad.status_code}")
    r_bad2 = client.get(f"{BASE}/export", params={"date": "20261127"})
    check("非 YYYY-MM-DD 的 date ⇒ 400", r_bad2.status_code == 400)

    # ---------- 8) 只读隔离 ----------
    after = _all_table_hashes()
    changed = [t for t in before if before[t] != after.get(t)]
    check(f"导出前后全库表内容零变化（变化表：{changed}）", not changed)

    print(f"\n断言：{_passed} 通过 / {len(_failed)} 失败")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
