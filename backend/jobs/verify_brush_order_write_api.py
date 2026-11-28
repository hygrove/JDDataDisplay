# -*- coding: utf-8 -*-
"""刷单**写端点**验证（独立脚本 + 自制断言，⛔ 不引入 pytest、⛔ 不碰生产库）。

运行：仓库根 ``./.venv/Scripts/python.exe -m backend.jobs.verify_brush_order_write_api``

隔离手段：在 ``import backend.*`` **之前**把 ``JD_DB_PATH`` / ``JD_DATA_DIR`` /
``JD_BRUSH_ORDER_DIR`` / ``JD_AUTH_CONFIG_FILE`` 全部指向临时目录——
``config.DB_PATH`` 是导入期常量，事后改环境无效（``ops_daily_write_api`` 同口径）。

覆盖工单 05 的验收清单：
  1. 未配置口令 ⇒ 503；``/write-status`` 报 write_enabled=False
  2. 口令错 ⇒ 401；口令对 ⇒ 令牌 + 有效期
  3. 无令牌 / 畸形 / 过期 / **ops 令牌串用** ⇒ 401（反向也验：刷单令牌写不了 ops）
  4. 新增：字段非法与重复订单号 ⇒ 422 且逐字段；成功 ⇒ ``is_manual=1``
  5. 人工新增行**紧接着重导入不被覆盖**（`_upsert_row` 的 ``is_manual = 0`` 门禁）
  6. 删除：行消失 + 墓碑登记 + 重导入不复活 + 重复删 ⇒ 404
  7. 撤销墓碑：下一次导入恢复该行；无墓碑 ⇒ 404；格式非法 ⇒ 422
  8. 受保护表指纹：每步写前后逐表哈希相等；篡改指纹 ⇒ 500 告警（并如实记录
     「已提交的行不回滚」这一诚实边界）
  9. 写端点全部 ``response_model``、OpenAPI 方法正确、写后只读 ``/data`` 立刻可见
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

_TMP = tempfile.mkdtemp(prefix="brush_write_verify_")
os.environ["JD_DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["JD_DB_PATH"] = os.path.join(_TMP, "data", "app.db")
os.environ["JD_BRUSH_ORDER_DIR"] = os.path.join(_TMP, "src")
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(_TMP, "brush-test-auth.json")
os.environ.pop("JD_OPS_WRITE_PASSWORD", None)
os.environ["JD_OPS_TOKEN_TTL"] = "7200"

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from backend.app import brush_order_write_api as w  # noqa: E402
from backend.app import ops_daily_write_api as ow  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.jobs import brush_order  # noqa: E402
from backend.jobs import config, ops_daily  # noqa: E402

BASE = "/api/brush-order"
PASSWORD = "影刀写口令2026"
SRC = Path(os.environ["JD_BRUSH_ORDER_DIR"])
AUTH_FILE = Path(os.environ["JD_AUTH_CONFIG_FILE"])
DETAIL_HEADER = ["序号", "日期", "店铺", "订单", "金额", "佣金", "小计"]
PAYMENT_HEADER = ["日期", "店铺", "金额", "佣金", "小计"]
# 真实京东订单号是 16 位数字，夹具必须照实写：API 的 ``^\\d{6,20}$`` 会把「2001」
# 这种 4 位号判成非法，用它当夹具就等于把校验本身测成了假红。
O1, O2, O3, O4, O9, O77 = (f"368943501238{n:0>4}" for n in ("1", "2", "3", "4", "9", "77"))
NO_TOMBSTONE = "3689435012389999"
# v1：三条正常记录；O2/O3 留给「人工新增」与「删除→墓碑」两条主线
V1: list[tuple[str, str, str, float, float]] = [
    ("2026-11-20", "甲店", O1, 100.0, 10.0),
    ("2026-11-20", "乙店", O2, 60.0, 6.0),
    ("2026-11-21", "甲店", O3, 250.0, 20.0),
]
# v2：源表多出人工行的订单号（金额不同），用于证明人工修订不被覆盖
V2 = V1 + [("2026-11-22", "丙店", O4, 88.0, 8.0)]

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


def write_src(rows: list[tuple[str, str, str, float, float]]) -> None:
    """按「(日期, 店铺, 订单号, 金额, 佣金)」铺一份补单 xlsx（含吻合的付款明细）。"""
    detail: list[list[Any]] = [DETAIL_HEADER]
    groups: dict[tuple[str, str], list[float]] = {}
    for idx, (day, shop, order, amount, comm) in enumerate(rows, start=1):
        detail.append([idx, day, shop, order, amount, comm, amount + comm])
        bucket = groups.setdefault((day, shop), [0.0, 0.0])
        bucket[0] += amount
        bucket[1] += comm
    detail.append([None, None, None, "合计",
                   sum(r[3] for r in rows), sum(r[4] for r in rows),
                   sum(r[3] + r[4] for r in rows)])
    payment: list[list[Any]] = [["补单付款申请单"], PAYMENT_HEADER]
    payment += [[day, shop, v[0], v[1], v[0] + v[1]] for (day, shop), v in sorted(groups.items())]
    path = SRC / "2026-11" / "11月补单记录.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    for name, body in (("补单", detail), ("付款明细", payment)):
        ws = wb.create_sheet(title=name)
        for line in body:
            ws.append(line)
    wb.save(path)


def seed_protected() -> None:
    """建 6 张受保护表并各插一行哨兵，让「零影响」有可核对的内容。"""
    with closing(brush_order.get_conn()) as conn:
        for table in ops_daily.PROTECTED_TABLES:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, v TEXT)")
            conn.execute(f"INSERT INTO {table}(v) VALUES (?)", (f"sentinel-{table}",))
        conn.commit()


def table_hash(conn: sqlite3.Connection, table: str) -> str:
    """单表全行 sha256（⛔ 用 brush_order 的指纹函数「自己验自己」）。"""
    h = hashlib.sha256()
    for row in conn.execute(f"SELECT * FROM {table}"):
        h.update(repr(tuple(row)).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def protected_state() -> dict[str, str]:
    """独立读取受保护表的实际内容指纹。"""
    with closing(brush_order.get_conn()) as conn:
        return {t: table_hash(conn, t) for t in ops_daily.PROTECTED_TABLES}


def brush_state() -> dict[str, str]:
    """独立读取 4 张 brush 表的内容指纹。"""
    with closing(brush_order.get_conn()) as conn:
        return {
            t: table_hash(conn, t)
            for t in ("brush_order", "brush_row_tombstone", "brush_ingest_log", "brush_ingest_warning")
        }


def set_auth_file(data: dict | None) -> None:
    """写（或删除）临时 auth.json；``None`` 表示文件不存在 ⇒ 口令未配置。"""
    if data is None:
        AUTH_FILE.unlink(missing_ok=True)
        return
    AUTH_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def auth(client: TestClient) -> str:
    """取一个可用的刷单令牌。"""
    r = client.post(f"{BASE}/auth", json={"password": PASSWORD})
    if r.status_code != 200:
        raise AssertionError(f"认证失败：{r.status_code} {r.text[:200]}")
    return r.json()["token"]


def hdr(token: str | None) -> dict[str, str]:
    """组装令牌请求头（``None`` 表示不带）。"""
    return {w._TOKEN_HEADER: token} if token else {}


def row_of(order_no: str) -> sqlite3.Row | None:
    """按订单号直查数据行。"""
    with closing(brush_order.get_conn()) as conn:
        return brush_order.find_by_order_no(conn, order_no)


def tombstone_of(order_no: str) -> sqlite3.Row | None:
    """按订单号直查墓碑。"""
    with closing(brush_order.get_conn()) as conn:
        return conn.execute(
            "SELECT * FROM brush_row_tombstone WHERE order_no = ?", (order_no,)
        ).fetchone()


def do_import() -> dict[str, Any]:
    """跑一次真实导入（guard 打开，受保护表零影响由 jobs 层同时自检）。"""
    with closing(brush_order.get_conn()) as conn:
        return brush_order.import_all(conn, SRC, ["2026-11"])


def fields_of(r: Any) -> dict[str, str]:
    """取 422 响应里的逐字段错误映射。"""
    detail = r.json()["detail"]
    return detail.get("fields", {}) if isinstance(detail, dict) else {}


def main() -> int:
    """执行全部断言，返回进程退出码。"""
    print("刷单写端点验证（临时库 + 临时口令文件）\n")
    client = TestClient(app)
    write_src(V1)
    result = do_import()
    check(result["rows"] >= 3 and row_of(O1) is not None,
          f"夹具导入 {result['rows']} 行，{O1} 已入库")
    check(row_of(O1)["is_manual"] == 0, "导入行 is_manual=0（人工标记未被污染）")
    seed_protected()
    state0 = protected_state()

    print("\n[1] 未配置口令 ⇒ 503（⛔ 静默放开）")
    set_auth_file(None)
    check(client.get(f"{BASE}/write-status").json()["write_enabled"] is False,
          "/write-status write_enabled=False")
    check(client.post(f"{BASE}/auth", json={"password": PASSWORD}).status_code == 503,
          "POST /auth 未配口令 ⇒ 503")
    check(client.post(f"{BASE}/rows", json={"order_no": O9, "date": "2026-11-20", "shop": "甲店"}).status_code == 503,
          "POST /rows 未配口令 ⇒ 503")
    check(client.delete(f"{BASE}/rows/1").status_code == 503, "DELETE /rows 未配口令 ⇒ 503")
    check(client.delete(f"{BASE}/tombstones/{O9}").status_code == 503,
          "DELETE /tombstones 未配口令 ⇒ 503")

    print("\n[2] 口令换取令牌")
    set_auth_file({"write_password": PASSWORD, "write_token_ttl_seconds": 3600})
    check(client.post(f"{BASE}/auth", json={"password": "错的"}).status_code == 401,
          "口令错误 ⇒ 401")
    # compare_digest 对 str 只支持 ASCII：非 ASCII 口令若不走 bytes 会抛 TypeError ⇒ 500
    check(client.post(f"{BASE}/auth", json={"password": "中文口令但不对"}).status_code == 401,
          "非 ASCII 的错误口令 ⇒ 401 而非 500")
    r = client.post(f"{BASE}/auth", json={"password": PASSWORD})
    body = r.json()
    check(r.status_code == 200 and body["token"] and body["expires_at"] > int(time.time()),
          "口令正确 ⇒ 200 + 令牌 + 过期时间戳")
    check(client.get(f"{BASE}/write-status").json()["write_enabled"] is True,
          "/write-status 口令已配置 ⇒ True")
    token = body["token"]

    print("\n[3] 令牌防线（含受众隔离）")
    check(client.post(f"{BASE}/rows", json={"order_no": O9, "date": "2026-11-20", "shop": "甲店"}).status_code == 401,
          "无令牌 ⇒ 401")
    check(client.post(f"{BASE}/rows", headers=hdr("garbage"),
                      json={"order_no": O9, "date": "2026-11-20", "shop": "甲店"}).status_code == 401,
          "畸形令牌 ⇒ 401（不 500）")
    expired_payload = f"v1.{int(time.time()) - 5}"
    expired = base64.urlsafe_b64encode(
        f"{expired_payload}.{w._sign(expired_payload)}".encode("utf-8")).decode("ascii").rstrip("=")
    check(client.post(f"{BASE}/rows", headers=hdr(expired),
                      json={"order_no": O9, "date": "2026-11-20", "shop": "甲店"}).status_code == 401,
          "过期令牌 ⇒ 401")
    ops_token = ow._issue_token()[0]
    check(client.post(f"{BASE}/rows", headers=hdr(ops_token),
                      json={"order_no": O9, "date": "2026-11-20", "shop": "甲店"}).status_code == 401,
          "ops 令牌不能写刷单表（受众 jd-brush-write| 与 ops 不同）")
    check(client.post("/api/ops-daily/rows", headers=hdr(token),
                      json={"date": "2026-11-20", "shop": "甲店", "shop_type": "pop",
                            "metrics": {"sales_amount": 1}}).status_code == 401,
          "刷单令牌不能写运营表（反向同样隔离）")
    with closing(brush_order.get_conn()) as conn:
        check(conn.execute("SELECT COUNT(*) FROM brush_order").fetchone()[0] == 3,
              "上述所有被拒请求零写入（行数仍为 3）")

    print("\n[4] 新增：422 逐字段")
    bad_cases = [
        ({"order_no": "abc123456", "date": "2026-11-20", "shop": "甲店"}, "order_no"),
        ({"order_no": "12345", "date": "2026-11-20", "shop": "甲店"}, "order_no"),
        ({"order_no": "", "date": "2026-11-20", "shop": "甲店"}, "order_no"),
        ({"order_no": O9, "date": "2026-11-20", "shop": ""}, "shop"),
        ({"order_no": O9, "date": "20261120", "shop": "甲店"}, "date"),
        ({"order_no": O9, "date": "2026-02-30", "shop": "甲店"}, "date"),
    ]
    for payload, key in bad_cases:
        r = client.post(f"{BASE}/rows", headers=hdr(token), json=payload)
        check(r.status_code == 422 and key in fields_of(r),
              f"{payload} ⇒ 422 且字段 {key} 带说明（文案：{fields_of(r).get(key, '-')[:22]}）")
    # Infinity 只能靠裸 JSON 体送进来（httpx 的 json= 会拒绝序列化 inf），
    # 而 SQLite 的 REAL 会照单全收 ⇒ 变成一个永不等于任何数的金额
    r = client.post(
        f"{BASE}/rows",
        headers={**hdr(token), "content-type": "application/json"},
        content=f'{{"order_no":"{O9}","date":"2026-11-20","shop":"甲店","amount":1e309}}',
    )
    check(r.status_code == 422 and "amount" in fields_of(r),
          f"amount=1e309（Infinity）⇒ 422 逐字段（实为 {r.status_code}）")
    dup = client.post(f"{BASE}/rows", headers=hdr(token),
                      json={"order_no": O1, "date": "2026-11-20", "shop": "甲店", "amount": 1})
    check(dup.status_code == 422 and "已存在" in fields_of(dup).get("order_no", ""),
          "重复订单号 ⇒ 422 且提示「已存在」")

    print("\n[5] 新增成功 ⇒ is_manual=1，且重导入不覆盖")
    state = protected_state()
    r = client.post(f"{BASE}/rows", headers=hdr(token),
                    json={"order_no": O4, "date": "2026-11-22", "shop": "丙店",
                          "amount": 500.0, "commission": 50.0})
    check(r.status_code == 200 and r.json()["ok"] and r.json()["row_id"],
          f"人工新增 {O4} ⇒ 200 + row_id（{r.status_code} {r.text[:120]}）")
    man = row_of(O4)
    check(man is not None and man["is_manual"] == 1 and man["source_file"] == "manual"
          and man["amount"] == 500.0 and man["commission"] == 50.0,
          "落库 is_manual=1 / source_file=manual / 金额原样")
    check(protected_state() == state, "新增后 6 张受保护表内容零变化（铁律 1）")
    # 源文件后来出现同一订单号（金额不同）：夜链重导入必须**不覆盖**人工修订
    write_src(V2)
    reimport = do_import()
    check(reimport["rows"] == 4, f"重导入读到 4 条源记录（含 {O4}）")
    after = row_of(O4)
    check(after["amount"] == 500.0 and after["commission"] == 50.0 and after["is_manual"] == 1,
          "源表出现同订单号时人工值不被覆盖（⛔ 被 20:15 夜链冲掉）")
    check(row_of(O3)["is_manual"] == 0, "非人工行仍按源表维护（门禁只认 is_manual）")

    print("\n[6] 删除 = 硬删 + 墓碑")
    state = protected_state()
    target = row_of(O1)
    r = client.delete(f"{BASE}/rows/{target['id']}", headers=hdr(token))
    check(r.status_code == 200 and r.json()["order_no"] == O1,
          f"DELETE /rows/{target['id']} ⇒ 200（{r.status_code} {r.text[:120]}）")
    check(row_of(O1) is None, "数据行已消失")
    check(tombstone_of(O1) is not None, "墓碑已登记（防下次导入复活）")
    check(protected_state() == state, "删除后受保护表零变化")
    check(client.delete(f"{BASE}/rows/{target['id']}", headers=hdr(token)).status_code == 404,
          "重复删除同一 id ⇒ 404")
    check(client.delete(f"{BASE}/rows/999999", headers=hdr(token)).status_code == 404,
          "删除不存在的 id ⇒ 404")
    dup_after_tomb = client.post(f"{BASE}/rows", headers=hdr(token),
                                 json={"order_no": O1, "date": "2026-11-20", "shop": "甲店"})
    check(dup_after_tomb.status_code == 422 and "墓碑" in fields_of(dup_after_tomb).get("order_no", ""),
          "被删订单号直接人工重建 ⇒ 422 并指向「先撤销墓碑」")
    do_import()
    check(row_of(O1) is None, "重导入后墓碑行未复活")

    print("\n[7] 撤销墓碑 ⇒ 下一次导入恢复")
    check(client.delete(f"{BASE}/tombstones/abc", headers=hdr(token)).status_code == 422,
          "非法订单号格式 ⇒ 422")
    check(client.delete(f"{BASE}/tombstones/{NO_TOMBSTONE}", headers=hdr(token)).status_code == 404,
          "无墓碑 ⇒ 404")
    r = client.delete(f"{BASE}/tombstones/{O1}", headers=hdr(token))
    check(r.status_code == 200 and tombstone_of(O1) is None,
          f"撤销墓碑 ⇒ 200 且墓碑清空（{r.status_code} {r.text[:120]}）")
    do_import()
    check(row_of(O1) is not None, "撤销墓碑后重导入把该行补回")
    check(row_of(O1)["is_manual"] == 0, "恢复的行是导入行（is_manual=0），不是人工行")
    check(client.get(f"{BASE}/data", params={"page_size": 50}).json()["total_rows"] == 4,
          "只读 /data 立刻看到恢复后的 4 行（读写两侧同库同源）")

    print("\n[8] 受保护表指纹告警（写入期间被改动 ⇒ 500）")
    original_fp = brush_order.protected_fingerprint
    calls = {"n": 0}

    def tampered(conn: sqlite3.Connection) -> dict[str, str | None]:
        """只在**写后**那次取指纹时注入差异。

        ⚠️ 前一次也返回 TAMPERED 的话 before == after，断言会自证失败——
        真实场景是「拍完指纹之后、核对之前」被别人改了受保护表，所以要按调用次序区分。
        """
        calls["n"] += 1
        fp = dict(original_fp(conn))
        if calls["n"] >= 2:
            fp["daily_detail"] = "TAMPERED"
        return fp

    brush_order.protected_fingerprint = tampered
    try:
        r = client.post(f"{BASE}/rows", headers=hdr(token),
                        json={"order_no": O77, "date": "2026-11-23", "shop": "甲店", "amount": 1})
        check(r.status_code == 500 and "受保护表" in r.json()["detail"] and calls["n"] == 2,
              f"指纹变化 ⇒ 500 + 运维告警文案（实为 {r.status_code}，取指纹 {calls['n']} 次）")
        # 诚实边界：jobs 的写函数自带事务、返回即提交，本端点不回滚（见模块 docstring）。
        # 这条断言把行为钉住，⛔ 让「能回滚」的错误预期悄悄进文档。
        check(row_of(O77) is not None, "告警不撤销已提交行（诚实边界：外部并发的写不回滚）")
    finally:
        brush_order.protected_fingerprint = original_fp
    state = brush_state()
    check(client.delete(f"{BASE}/rows/{row_of(O77)['id']}", headers=hdr(token)).status_code == 200,
          "清场：删掉告警样本行")
    check(brush_state()["brush_row_tombstone"] != state["brush_row_tombstone"],
          "删除确实写进了墓碑表（指纹在跟踪表内容，不是恒等）")
    check(client.delete(f"{BASE}/tombstones/{O77}", headers=hdr(token)).status_code == 200,
          "清场：撤销其墓碑")
    check(brush_state()["brush_row_tombstone"] == state["brush_row_tombstone"],
          "撤销墓碑把墓碑表恢复到删除前那一刻（两步可逆、可比对）")
    check(protected_state() == state0, "全部写操作后受保护表仍等于基线（哨兵行未被牵连）")

    print("\n[9] response_model / OpenAPI 与鉴权前置")
    spec = app.openapi()["paths"]
    for path, method in ((f"{BASE}/auth", "post"), (f"{BASE}/rows", "post"),
                         (f"{BASE}/rows/{{row_id}}", "delete"),
                         (f"{BASE}/tombstones/{{order_no}}", "delete"),
                         (f"{BASE}/write-status", "get")):
        check(method in spec.get(path, {}), f"OpenAPI 含 {method.upper()} {path}")
    schemas = app.openapi().get("components", {}).get("schemas", {})
    check({"BrushWriteOut", "BrushWriteStatus", "BrushRowCreateIn"} <= set(schemas),
          "写端点响应模型已注册（/docs 不空白）")
    ref = spec[f"{BASE}/rows"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    check(ref.endswith("BrushWriteOut"), "POST /rows 200 绑定 BrushWriteOut")
    # 鉴权必须在业务校验之前：⛔ 未登录时泄露「该订单号已存在」这类数据事实
    set_auth_file(None)
    r = client.post(f"{BASE}/rows", json={"order_no": O2, "date": "2026-11-20", "shop": "乙店"})
    check(r.status_code == 503, "口令撤掉后连重复订单号也只会 503（鉴权前置）")
    set_auth_file({"write_password": PASSWORD})
    check(client.post(f"{BASE}/rows", json={"order_no": O2, "date": "2026-11-20", "shop": "乙店"}).status_code == 401,
          "有效口令但无令牌 ⇒ 401（同样先于查重）")
    check(client.post(f"{BASE}/rows", headers=hdr(auth(client)),
                      json={"order_no": O2, "date": "2026-11-20", "shop": "乙店"}).status_code == 422,
          "带令牌时才轮到业务查重 ⇒ 422")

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
        code = main()
    except AssertionError as exc:
        print(f"\n断言中止（端点未按预期响应）：{exc}")
        print(f"已 PASS {_passed} 条，剩余未执行 ⇒ 判定失败")
        code = 1
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
