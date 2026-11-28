# -*- coding: utf-8 -*-
"""刷单**手动刷新端点**验证（独立脚本 + 自制断言，⛔ 不引入 pytest、⛔ 不碰生产库）。

运行：仓库根 ``./.venv/Scripts/python.exe -m backend.jobs.verify_brush_order_refresh``

隔离手段：在 ``import backend.*`` **之前**把 ``JD_DATA_DIR`` / ``JD_DB_PATH`` /
``JD_BRUSH_ORDER_DIR`` 全部指向临时目录——``config.DB_PATH`` 是导入期常量，
事后改环境无效（与 ``verify_brush_order_write_api.py`` 同口径）。

覆盖点：
  1. 端点注册 + ``response_model``（OpenAPI 里有 BrushRefreshResult）
  2. 源目录缺失 -> ``ok=false``，数据不动
  3. 首次导入 -> 文件数 / 行数 / changed / data_through 正确
  4. 二次导入 -> ``changed=0`` 且 ``brush_order`` 内容哈希不变（幂等）
  5. 人工行（``is_manual=1``）不被源表覆盖
  6. 墓碑跳过 + 撤销墓碑后下一次刷新恢复
  7. 受保护表指纹全程不变（jobs 层 guard + 脚本独立复核）
  8. 刷新锁被占用 -> 503（重复点击不排队）
  9. 放错目录名 -> 仍成功导入其它文件，错误落 warnings（不抛 500）
 10. 刷新后 ``/meta`` 的 data_through 与库内一致
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

_TMP = tempfile.mkdtemp(prefix="brush_refresh_verify_")
os.environ["JD_DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["JD_DB_PATH"] = os.path.join(_TMP, "data", "app.db")
os.environ["JD_BRUSH_ORDER_DIR"] = os.path.join(_TMP, "src")

# 登录门（ADR-0035）旁路：本脚本只验只读契约/ETL，不需要登录门；把口令配置指向
# 不存在的临时文件 ⇒ read_config() 返回 {} ⇒ needs_session() 恒 False（⛔ 不碰真实 auth.json）。
os.environ.pop("JD_LOGIN_PASSWORD", None)
os.environ["JD_AUTH_CONFIG_FILE"] = os.path.join(
    tempfile.mkdtemp(prefix="jd-noauth-"), "auth.json"
)


from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from backend.app import brush_order_refresh as refresh_api  # noqa: E402
from backend.app.main import app  # noqa: E402
from backend.jobs import brush_order  # noqa: E402
from backend.jobs import ops_daily  # noqa: E402

BASE = "/api/brush-order"
SRC = Path(os.environ["JD_BRUSH_ORDER_DIR"])
DETAIL_HEADER = ["序号", "日期", "店铺", "订单", "金额", "佣金", "小计"]
PAYMENT_HEADER = ["日期", "店铺", "金额", "佣金", "小计"]
O1, O2, O3 = (f"368943501238{n:0>4}" for n in ("1", "2", "3"))
V1: list[tuple[str, str, str, float, float]] = [
    ("2026-11-20", "甲店", O1, 100.0, 10.0),
    ("2026-11-20", "乙店", O2, 60.0, 6.0),
    ("2026-11-21", "甲店", O3, 250.0, 20.0),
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


def write_src(rows: list[tuple[str, str, str, float, float]], month: str = "2026-11") -> Path:
    """铺一份补单 xlsx（含与明细吻合的付款明细），返回文件路径。"""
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
    path = SRC / month / "补单记录.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    for name, body in (("补单", detail), ("付款明细", payment)):
        ws = wb.create_sheet(title=name)
        for line in body:
            ws.append(line)
    wb.save(path)
    return path


def seed_protected() -> None:
    """建 6 张受保护表并各插一行哨兵，让「零影响」有可核对的内容。"""
    with closing(brush_order.get_conn()) as conn:
        conn.executescript(brush_order.schema_sql())
        for table in ops_daily.PROTECTED_TABLES:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, v TEXT)")
            conn.execute(f"INSERT INTO {table}(v) VALUES (?)", (f"sentinel-{table}",))
        conn.commit()


def table_hash(table: str) -> str:
    """单表全行 sha256（独立实现，⛔ 复用被测函数的指纹）。"""
    h = hashlib.sha256()
    with closing(brush_order.get_conn()) as conn:
        for row in conn.execute(f"SELECT * FROM {table}"):
            h.update(repr(tuple(row)).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def protected_state() -> dict[str, str]:
    """受保护表内容指纹（独立读取）。"""
    return {t: table_hash(t) for t in ops_daily.PROTECTED_TABLES}


def row_of(order_no: str) -> sqlite3.Row | None:
    """按订单号直查数据行。"""
    with closing(brush_order.get_conn()) as conn:
        return brush_order.find_by_order_no(conn, order_no)


def post_refresh(client: TestClient) -> Any:
    """调用刷新端点。"""
    return client.post(f"{BASE}/refresh", json={})


def main() -> int:
    """执行全部断言，返回进程退出码。"""
    print("刷单手动刷新端点验证（临时库 + 临时源目录）\n")
    client = TestClient(app)
    seed_protected()
    protected0 = protected_state()

    print("[1] 端点与响应模型")
    spec = client.get("/openapi.json").json()
    path_spec = spec.get("paths", {}).get(f"{BASE}/refresh", {}).get("post")
    check(path_spec is not None, "POST /api/brush-order/refresh 已注册")
    schema_ref = path_spec["responses"]["200"]["content"]["application/json"]["schema"].get("$ref", "")
    check(schema_ref.endswith("/BrushRefreshResult"), f"声明了 response_model（{schema_ref}）")

    print("\n[2] 源目录缺失 -> 失败且不抛 500")
    shutil.rmtree(SRC, ignore_errors=True)
    r = post_refresh(client)
    body = r.json()
    check(r.status_code == 200 and body["ok"] is False, "目录不存在 -> HTTP 200 + ok=false")
    check("不存在" in body["reason"], f"原因文案点明目录不存在（{body['reason']}）")
    check(body["error"] != "", "error 字段带出具体异常，便于排障")

    print("\n[3] 首次导入")
    write_src(V1)
    r = post_refresh(client)
    body = r.json()
    check(r.status_code == 200 and body["ok"] is True, "刷新成功")
    check(body["files"] == 1 and body["rows"] == 3, f"探测 1 份 / 解析 3 行（实际 {body['files']} / {body['rows']}）")
    check(body["changed"] == 3, f"首次 changed=3（实际 {body['changed']}）")
    check(body["skipped"] == 0, "无墓碑时 skipped=0")
    check(body["data_through"] == "2026-11-21", f"data_through=2026-11-21（实际 {body['data_through']}）")
    check("已更新 3 行" in body["reason"], f"结果短语带变更行数（{body['reason']}）")
    check(body["duration_seconds"] >= 0, "返回耗时字段")
    check(row_of(O1) is not None and row_of(O3) is not None, "三行均已入库")
    check(protected_state() == protected0, "受保护表指纹零变化")

    print("\n[4] 幂等：再刷一次")
    hash_before = table_hash("brush_order")
    r = post_refresh(client)
    body = r.json()
    check(body["ok"] is True and body["changed"] == 0, f"二次刷新 changed=0（实际 {body['changed']}）")
    check("已是最新" in body["reason"], f"结果短语报「已是最新」（{body['reason']}）")
    check(table_hash("brush_order") == hash_before, "brush_order 内容哈希不变")
    check(protected_state() == protected0, "受保护表指纹依旧零变化")

    print("\n[5] 人工行不被源表覆盖")
    with closing(brush_order.get_conn()) as conn:
        conn.execute("UPDATE brush_order SET is_manual=1, amount=999 WHERE order_no=?", (O1,))
        conn.commit()
    write_src([(V1[0][0], V1[0][1], O1, 111.0, V1[0][4])] + V1[1:])
    r = post_refresh(client)
    body = r.json()
    check(body["ok"] is True and body["changed"] == 2, f"只有两条非人工行随文件哈希更新（changed={body['changed']}）")
    check(abs(float(row_of(O1)["amount"]) - 999.0) < 1e-9, "人工行金额仍是 999（未被源表 111 覆盖）")

    print("\n[6] 墓碑：删除后不复活，撤销后恢复")
    with closing(brush_order.get_conn()) as conn:
        deleted = brush_order.delete_row(conn, order_no=O2)
    check(deleted and row_of(O2) is None, "删除 O2 成功且行已消失")
    r = post_refresh(client)
    body = r.json()
    check(body["skipped"] >= 1, f"刷新命中墓碑并跳过（skipped={body['skipped']}）")
    check(row_of(O2) is None, "O2 没有被导入复活")
    with closing(brush_order.get_conn()) as conn:
        restored = brush_order.restore_tombstone(conn, O2)
    check(restored, "撤销墓碑成功")
    r = post_refresh(client)
    body = r.json()
    check(body["changed"] >= 1, f"撤销后下一次刷新把行插回（changed={body['changed']}）")
    check(row_of(O2) is not None, "O2 已恢复")

    print("\n[7] 并发锁：正在刷新时第二次点击 -> 503")
    got = refresh_api._REFRESH_LOCK.acquire(blocking=False)
    check(got, "测试线程占住刷新锁")
    try:
        r = post_refresh(client)
        check(r.status_code == 503, f"锁被占用 -> 503（实际 {r.status_code}）")
        check("正在刷新" in r.json().get("detail", ""), "503 文案点明正在刷新")
    finally:
        refresh_api._REFRESH_LOCK.release()
    check(post_refresh(client).status_code == 200, "释放后刷新恢复 200")

    print("\n[8] 放错目录名 -> 告警而非 500")
    bad = SRC / "放错目录" / "补单记录.xlsx"
    bad.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SRC / "2026-11" / "补单记录.xlsx", bad)
    r = post_refresh(client)
    body = r.json()
    check(r.status_code == 200 and body["ok"] is True, "坏目录不影响整体成功")
    check(body["warnings"]["error"] >= 1, f"错误落入 warnings（实际 {body['warnings']}）")
    shutil.rmtree(SRC / "放错目录", ignore_errors=True)

    print("\n[9] 刷新后 /meta 与库内一致")
    meta = client.get(f"{BASE}/meta").json()
    check(meta["data_through"] == "2026-11-21", f"/meta data_through 同步（{meta['data_through']}）")
    check(meta["last_ingested_at"] is not None, "/meta 有最后导入时间")
    check(protected_state() == protected0, "全流程结束受保护表指纹仍零变化")

    print(f"\n合计：PASS {_passed} / FAIL {len(_failed)}")
    if _failed:
        for label in _failed:
            print(f"  - {label}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except AssertionError as exc:
        print(f"\n断言中止（端点未按预期响应）：{exc}")
        print(f"已 PASS {_passed} 条，剩余未执行 -> 判定失败")
        code = 1
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)