# -*- coding: utf-8 -*-
"""刷单（补单）记录入库的验证脚本（临时库 + 临时 fixture，⛔ 不碰生产 app.db）。

运行：仓库根 `python -m backend.jobs.verify_brush_order`

⛔ 按 `ai-rules §3`：**不引入 pytest**（requirements.txt 是完整 freeze）。
沿用独立脚本 + 自制断言计数器 + `sys.exit(1)`。

覆盖 11 类断言：
  1. 表结构：4 张 brush_* 表齐备、order_no 唯一、告警 level 有 CHECK
  2. 归一化：Excel 序列号 / datetime / 串日期补年 / 浮点订单号 / 非法值
  3. 解析边界：多段重复表头、合计行、空行、缺订单号、缺店铺、坏日期、文件内重复
  4. 列名别名：「订单号」照常入库并落 info 告警（即需求要的「单独提醒」）
  5. 付款明细交叉核对：吻合不报、缺组不报、组值不等报 error
  6. 非法月份目录：error 告警 + 整体跳过（⛔ 静默错年份）
  7. 幂等：二次导入行数不变、changed=0、全表内容哈希不变、告警不累积
  8. 人工修订保护：is_manual=1 的行不被下次导入覆盖（20:15 夜链口径）
  9. 墓碑：删除后重导入不复活；撤销墓碑后重导入恢复
 10. 受保护表零影响；模拟指纹变化 ⇒ 抛错且整段导入回滚
 11. 真源目录（只读）：8 份文件全部可解析、无 error/warn 告警、金额与佣金合计勾稽

跑法：全程在临时目录建库与坏样本，真源目录**只读**用于回归勾稽。
"""
from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from openpyxl import Workbook  # noqa: E402

from backend.jobs import brush_order as b  # noqa: E402
from backend.jobs import config  # noqa: E402

# ---- 自制断言计数器 ----
_passed = 0
_failed: list[str] = []


def check(condition: bool, label: str) -> None:
    """累加一条断言结果；失败不中断，最后统一汇总。"""
    global _passed
    if condition:
        _passed += 1
        print(f"  PASS  {label}")
    else:
        _failed.append(label)
        print(f"  FAIL  {label}")


# ---- 独立日期换算（刻意不复用被测模块，避免自证） ----

def excel_day(serial: int) -> str:
    """按 Excel 1900 体系（含闰年 bug 偏移）独立换算序列号 → YYYY-MM-DD。"""
    return (date(1899, 12, 30) + timedelta(days=serial)).isoformat()


SERIAL_A = 46327
SERIAL_B = 46328
DATE_A = excel_day(SERIAL_A)
DATE_B = excel_day(SERIAL_B)

DETAIL_HEADER = ["序号", "日期", "店铺", "订单", "金额", "佣金", None]
PAYMENT_HEADER = ["日期", "店铺", "金额", "佣金", "小计", "日期", "店铺", "本金", "佣金", "小计", "备注"]


def make_xlsx(path: Path, sheets: dict[str, list[list[Any]]]) -> Path:
    """按「sheet 名 → 行列表」写一个 xlsx fixture。"""
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(title=name)
        for row in rows:
            ws.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def build_src(root: Path) -> None:
    """在 root 下铺 6 份 fixture：正常 / 别名 / 不平 / 缺组 / 无付款明细 / 非法目录。"""
    good_rows = [
        DETAIL_HEADER,
        [1, SERIAL_A, "甲店", "1001", 100, 10, 110],
        [2, SERIAL_A, "甲店", "1002", 200.0, 20, 220],
        [None, None, None, "合计", 300, 30, 330],   # 合计行必须被过滤
        [None] * 7,                                  # 空行必须被过滤
        DETAIL_HEADER,                               # 第二段重复表头
        [1, SERIAL_B, "甲店", "1003", 50, 5, 55],
        [2, "11月21日", "乙店", "1004", 60, 6, 66],  # 串日期 → 年份取目录名
        [3, SERIAL_B, "乙店", 1005.0, 70, 7, 77],   # 数字订单号 → ⓵ 不得带 .0
        [4, "乱写", "乙店", "1006", 10, 1, 11],      # 坏日期 → warn + 跳过
        [5, SERIAL_B, "", "1007", 10, 1, 11],       # 缺店铺 → warn + 跳过
        [6, SERIAL_B, "乙店", "", 10, 1, 11],       # 缺订单号 → warn + 跳过
        [7, SERIAL_B, "乙店", "1003", 999, 99, 999],  # 文件内重复订单号 → warn + 跳过
    ]
    make_xlsx(root / "2026-11" / "正常表.xlsx", {
        "补单": good_rows,
        # 付款明细按 (日期, 店铺) 汇总，与补单侧完全吻合 ⇒ 不该报 error。
        # 补单侧的四个组：甲店@DATE_A 300/30、甲店@DATE_B 50/5、
        # 乙店@DATE_B 70/7、乙店@11-21（串日期补出来的那天）60/6。
        # 注意右侧「本金/佣金」是同表头重名列，必须取首列那组。
        "付款明细": [
            ["补单付款申请单"],
            ["部 门", "京东运营部", None, None, None, None, None, "日期", "2026年"],
            ["日 期", "店 铺", "金额", "佣金", "小计"],          # 带空格的干扰行，不算表头
            PAYMENT_HEADER,
            [SERIAL_A, "甲店", 300, 30, 330],
            [SERIAL_B, "甲店", 50, 5, 55],
            [SERIAL_B, "乙店", 70, 7, 77],
            ["11月21日", "乙店", 60, 6, 66],
            [],
            ["本金合计：", 480, "佣金合计：", None, 48],
        ],
    })

    make_xlsx(root / "2026-11" / "别名列.xlsx", {
        "补单": [
            ["序号", "日期", "店铺", "订单号", "金额", "佣金"],
            [1, SERIAL_A, "丙店", "2001", 10, 1, None],
            [None, None, None, "总计", 10, 1, None],
        ],
    })

    make_xlsx(root / "2026-11" / "金额不平.xlsx", {
        "补单": [DETAIL_HEADER, [1, SERIAL_A, "丁店", "3001", 100, 10, 110]],
        "付款明细": [PAYMENT_HEADER, [SERIAL_A, "丁店", 88, 10, 98], ["本金合计：", 88]],
    })

    make_xlsx(root / "2026-11" / "付款缺组.xlsx", {
        # 付款明细少了 戊店@DATE_B 这一组：缺组不算错（不是所有补单都走付款申请）
        "补单": [
            DETAIL_HEADER,
            [1, SERIAL_A, "戊店", "4001", 100, 10, 110],
            [2, SERIAL_B, "戊店", "4002", 200, 20, 220],
        ],
        "付款明细": [PAYMENT_HEADER, [SERIAL_A, "戊店", 100, 10, 110]],
    })

    make_xlsx(root / "2026-12" / "反向缺组.xlsx", {
        # 付款明细多出补单没有的组 ⇒ error（有人改了明细没改申请单）
        "补单": [DETAIL_HEADER, [1, "12月1日", "己店", "5001", 100, 10, 110]],
        "付款明细": [PAYMENT_HEADER, ["12月1日", "己店", 100, 10, 110], ["12月2日", "己店", 55, 5, 60]],
    })

    make_xlsx(root / "刷单备份" / "目录名非法.xlsx", {
        "补单": [DETAIL_HEADER, [1, "11月21日", "庚店", "6001", 10, 1, 11]],
    })


def table_hash(conn: sqlite3.Connection) -> str:
    """全表内容哈希，用于证明「二次导入没有偷偷改任何东西」。"""
    rows = conn.execute("SELECT * FROM brush_order ORDER BY order_no").fetchall()
    return hashlib.sha256(repr([tuple(r) for r in rows]).encode("utf-8")).hexdigest()


# ---- 1. 表结构 ----

def test_schema(conn: sqlite3.Connection) -> None:
    print("\n[1] 表结构")
    names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    check({"brush_order", "brush_row_tombstone", "brush_ingest_log", "brush_ingest_warning"} <= names,
          "4 张 brush_* 表齐备")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(brush_order)")}
    check({"order_no", "date", "shop", "amount", "commission", "source_file",
           "content_hash", "is_manual", "imported_at"} <= cols, "brush_order 列齐备（无小计列）")
    conn.execute("INSERT INTO brush_order(order_no, date, shop, source_file, content_hash, imported_at) "
                 "VALUES ('x','2026-11-01','店','a','h','t')")
    try:
        conn.execute("INSERT INTO brush_order(order_no, date, shop, source_file, content_hash, imported_at) "
                     "VALUES ('x','2026-11-02','店','a','h','t')")
        dup_blocked = False
    except sqlite3.IntegrityError:
        dup_blocked = True
    check(dup_blocked, "order_no 唯一约束生效（行身份 = 订单号）")
    conn.rollback()
    try:
        conn.execute("INSERT INTO brush_ingest_warning(rel_path, sheet, level, category, detail, created_at) "
                     "VALUES ('r','s','fatal','c','d','t')")
        level_checked = False
    except sqlite3.IntegrityError:
        level_checked = True
    check(level_checked, "告警 level 受 CHECK 约束（只允许 info/warn/error）")
    conn.rollback()


# ---- 2. 归一化 ----

def test_normalize() -> None:
    print("\n[2] 归一化")
    check(b.normalize_date(SERIAL_A, "2026-11") == DATE_A, f"Excel 序列号 {SERIAL_A} → {DATE_A}")
    check(b.normalize_date(date(2026, 11, 5), "2026-11") == "2026-11-05", "date 对象直取")
    check(b.normalize_date("11月21日", "2026-11") == "2026-11-21", "串日期年份取目录名")
    check(b.normalize_date("1月5日", "2027-01") == "2027-01-05", "跨年串日期不被系统年污染")
    check(b.normalize_date("2026-11-03", "2026-11") == "2026-11-03", "ISO 文本原样收")
    check(b.normalize_date("13月1日", "2026-11") is None, "非法月份 → None")
    check(b.normalize_date("2月30日", "2026-11") is None, "非法日 → None")
    check(b.normalize_date(70000, "2026-11") is None, "序列号越出合理区间 → None（不折成 2091 年）")
    check(b.normalize_date("乱写", "2026-11") is None, "不可解析文本 → None")
    check(b.normalize_order_no(1005.0) == "1005", "浮点订单号不带 .0 尾巴")
    check(b.normalize_order_no(" 3689435012388655 ") == "3689435012388655", "文本订单号去空白")
    check(b.normalize_order_no(3689435012388655) == "3689435012388655", "整型订单号原样")
    check(b.normalize_order_no("/") == "" and b.normalize_order_no(None) == "", "占位符 → 空串")


# ---- 3~6. 解析边界与告警分级 ----

def test_parse(src: Path) -> None:
    print("\n[3] 解析边界")
    rows, warnings = b.parse_workbook(src / "2026-11" / "正常表.xlsx", "2026-11")
    got = {r["order_no"]: r for r in rows}
    check(len(rows) == 5, f"有效行 = 5（实得 {len(rows)}）：合计/空行/坏日期/缺店/缺单/重复全被过滤")
    check("1006" not in got and "1007" not in got, "缺店铺 / 坏日期的行不入库")
    check(got.get("1005", {}).get("order_no") == "1005", "数字订单号入库为纯整数字符串")
    check(got.get("1004", {}).get("date") == "2026-11-21", "串日期按目录名补年入库")
    check(all(r["source_file"] == "2026-11/正常表.xlsx" for r in rows), "source_file 记含月份目录的相对路径")
    check(got.get("1002", {}).get("amount") == 200.0, "浮点金额原样入库")
    cats = {(w["level"], w["category"]) for w in warnings}
    check(("warn", "date_parse") in cats, "坏日期落 warn 级 date_parse 告警")
    check(sum(1 for w in warnings if w["category"] == "row_skipped") == 2, "缺店铺 / 缺订单号各一条 row_skipped")
    check(("warn", "duplicate") in cats, "文件内重复订单号落 warn 告警")
    check(("error", "cross_check") not in cats, "付款明细吻合 ⇒ 不报 error")

    print("\n[4] 列名别名")
    rows, warnings = b.parse_workbook(src / "2026-11" / "别名列.xlsx", "2026-11")
    check([r["order_no"] for r in rows] == ["2001"], "「订单号」列名照常入库（幂等 key 仍是订单号）")
    alias = [w for w in warnings if w["category"] == "alias"]
    check(len(alias) == 1 and alias[0]["level"] == "info" and "订单号" in alias[0]["detail"],
          "列名变体落一条 info 告警（即需求要求的「单独提醒」）")

    print("\n[5] 付款明细交叉核对")
    _, warnings = b.parse_workbook(src / "2026-11" / "金额不平.xlsx", "2026-11")
    errs = [w for w in warnings if w["level"] == "error"]
    check(len(errs) == 1 and "金额" in errs[0]["detail"], "组值不等 ⇒ 一条 error 且点名金额")
    _, warnings = b.parse_workbook(src / "2026-11" / "付款缺组.xlsx", "2026-11")
    check(not [w for w in warnings if w["level"] == "error"], "付款明细缺组 ⇒ 不算错（0 条 error）")
    _, warnings = b.parse_workbook(src / "2026-12" / "反向缺组.xlsx", "2026-12")
    errs = [w for w in warnings if w["level"] == "error"]
    check(len(errs) == 1 and "无对应记录" in errs[0]["detail"], "补单缺组 ⇒ error 提醒")
    rows, warnings = b.parse_workbook(src / "2026-11" / "别名列.xlsx", "2026-11")
    check(any(w["category"] == "cross_check" and w["level"] == "info" for w in warnings),
          "无付款明细 sheet ⇒ info 提示未核对（⛔ 静默假装核对过）")

    print("\n[6] 非法月份目录")
    rows, warnings = b.parse_workbook(src / "刷单备份" / "目录名非法.xlsx", "刷单备份")
    check(rows == [], "目录名非 yyyy-mm ⇒ 整文件不产出行")
    check(any(w["level"] == "error" and w["category"] == "month_dir" for w in warnings),
          "非法目录名落 error 告警（串日期无从补年）")


# ---- 7~10. 入库 / 幂等 / 人工修订 / 墓碑 / 受保护表 ----

def test_import(conn: sqlite3.Connection, src: Path) -> None:
    print("\n[7] 幂等重导入")
    first = b.import_all(conn, src, guard=False)
    check(first["rows"] == 10, f"首次导入 10 行（实得 {first['rows']}）")
    check(first["changed"] == 10, "首次导入 changed = 10")
    err_cats = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT category, COUNT(*) FROM brush_ingest_warning WHERE level='error' GROUP BY category"
        )
    }
    check(err_cats == {"cross_check": 2, "month_dir": 1},
          f"error 告警按类计数 = 交叉核对 2 + 非法目录 1（实得 {err_cats}）")
    first_hash = table_hash(conn)
    log_count = conn.execute("SELECT COUNT(*) FROM brush_ingest_log").fetchone()[0]
    warn_count = conn.execute("SELECT COUNT(*) FROM brush_ingest_warning").fetchone()[0]
    second = b.import_all(conn, src, guard=False)
    check(second["changed"] == 0, "二次导入 changed = 0（无实质变化）")
    check(table_hash(conn) == first_hash, "二次导入全表内容哈希不变")
    check(conn.execute("SELECT COUNT(*) FROM brush_ingest_log").fetchone()[0] == log_count,
          "ingest_log 按 rel_path upsert，不累积")
    check(conn.execute("SELECT COUNT(*) FROM brush_ingest_warning").fetchone()[0] == warn_count,
          "告警按文件先删后插，重复导入不累积成 N 份")
    only = b.import_all(conn, src, months=["2026-11"], guard=False)
    check(all(f.startswith("2026-11/") for f in only["files"]), "--months 只导入指定月份")

    print("\n[8] 人工修订保护")
    conn.execute("UPDATE brush_order SET is_manual = 1, amount = 1.5 WHERE order_no = '1001'")
    conn.commit()
    b.import_all(conn, src, guard=False)
    row = b.find_by_order_no(conn, "1001")
    check(row["amount"] == 1.5 and row["is_manual"] == 1,
          "is_manual=1 的行改过金额后，重导入不被源表冲回 100")

    print("\n[9] 删除墓碑")
    check(b.delete_row(conn, order_no="1002") is True, "delete_row 命中并删除")
    check(b.find_by_order_no(conn, "1002") is None, "数据行已硬删")
    tomb = conn.execute("SELECT 1 FROM brush_row_tombstone WHERE order_no = '1002'").fetchone()
    check(tomb is not None, "墓碑已登记")
    result = b.import_all(conn, src, guard=False)
    check(result["skipped"] == 1, "重导入命中墓碑：skipped = 1")
    check(b.find_by_order_no(conn, "1002") is None, "墓碑挡住复活（行仍不存在）")
    check(b.delete_row(conn, order_no="不存在的单号") is False, "删不存在的行返回 False")
    check(b.restore_tombstone(conn, "1002") is True, "撤销墓碑成功")
    check(b.restore_tombstone(conn, "1002") is False, "重复撤销返回 False")
    b.import_all(conn, src, guard=False)
    check(b.find_by_order_no(conn, "1002") is not None, "撤销墓碑后下一次导入恢复该行")

    print("\n[10] 受保护表零影响")
    sentinel = hashlib.sha256(b"keep-me").hexdigest()[:16]
    conn.execute("CREATE TABLE daily_detail (rowid_key TEXT, payload TEXT)")
    conn.execute("INSERT INTO daily_detail VALUES (?, ?)", ("k", sentinel))
    conn.execute("CREATE TABLE inventory_daily (sku TEXT)")
    conn.execute("INSERT INTO inventory_daily VALUES ('S1')")
    conn.commit()
    before = b.protected_fingerprint(conn)
    b.import_all(conn, src, guard=True)
    check(before == b.protected_fingerprint(conn), "导入后受保护表指纹逐表相等")
    check(conn.execute("SELECT payload FROM daily_detail").fetchone()[0] == sentinel,
          "daily_detail 内容未被触碰（铁律 1）")

    # 模拟「导入偷偷改了受保护表」：第二次取指纹前篡改，必须抛错并整体回滚
    rows_before = conn.execute("SELECT COUNT(*) FROM brush_order").fetchone()[0]
    real_fp = b.protected_fingerprint
    calls = {"n": 0}

    def tampered(cnx: sqlite3.Connection) -> dict[str, str | None]:
        calls["n"] += 1
        if calls["n"] == 2:
            cnx.execute("UPDATE daily_detail SET payload = 'tampered'")
        return real_fp(cnx)

    b.protected_fingerprint = tampered  # type: ignore[method-assign]
    try:
        b.import_all(conn, src, guard=True)
        raised = False
    except RuntimeError:
        raised = True
    finally:
        b.protected_fingerprint = real_fp  # type: ignore[method-assign]
    check(raised, "受保护表指纹变化 ⇒ 抛 RuntimeError")
    check(conn.execute("SELECT payload FROM daily_detail").fetchone()[0] == sentinel,
          "抛错后事务回滚，篡改被撤销")
    check(conn.execute("SELECT COUNT(*) FROM brush_order").fetchone()[0] == rows_before,
          "抛错后 brush_order 行数不变（整段导入回滚）")


def test_cli(src: Path, db_path: Path) -> None:
    print("\n[11] CLI 冒烟")
    code = b.main(["--db", str(db_path), "--src", str(src), "ensure"])
    check(code == 0, "ensure 子命令退出码 0")
    code = b.main(["--db", str(db_path), "--src", str(src), "guard"])
    check(code == 0, "guard 子命令退出码 0")


# ---- 12. 真源目录回归勾稽（只读） ----

def test_real_source() -> None:
    print("\n[12] 真源目录（只读）")
    src = config.BRUSH_ORDER_SOURCE_DIR
    if not src.is_dir():
        check(False, f"刷单源目录缺失：{src}")
        return
    with tempfile.TemporaryDirectory() as tmp:
        conn = b.get_conn(Path(tmp) / "real.db")
        try:
            result = b.import_all(conn, src, guard=False)
            check(len(result["files"]) >= 3, f"发现 {len(result['files'])} 份补单文件")
            check(result["warnings"]["error"] == 0, "真源数据零 error 告警（付款明细交叉核对全通过）")
            check(result["warnings"]["warn"] == 0, "真源数据零 warn 告警（无脏行）")
            rows = result["rows"]
            db_rows = conn.execute("SELECT COUNT(*) FROM brush_order").fetchone()[0]
            check(db_rows == rows, f"入库行数 == 解析行数（{db_rows}）")
            # 勾稽：SQL 聚合的总金额/佣金 == Python 逐行累加（防聚合口径漂移）
            by_shop = conn.execute(
                "SELECT ROUND(SUM(amount), 2), ROUND(SUM(commission), 2) FROM brush_order"
            ).fetchone()
            manual_sum = [
                round(sum((r[0] or 0.0) for r in conn.execute(
                    "SELECT amount FROM brush_order").fetchall()), 2),
                round(sum((r[0] or 0.0) for r in conn.execute(
                    "SELECT commission FROM brush_order").fetchall()), 2),
            ]
            check(list(by_shop) == manual_sum, f"SQL 聚合与逐行累加一致：{list(by_shop)}")
            check(db_rows > 0 and by_shop[0] and by_shop[0] > 0, "真源金额合计 > 0")
            ids = conn.execute("SELECT COUNT(DISTINCT order_no) FROM brush_order").fetchone()[0]
            check(ids == db_rows, "订单号在库内全局唯一（行身份成立）")
        finally:
            conn.close()


def main() -> int:
    """建临时库与 fixture 跑全量断言。

    Returns:
        int: 0 全绿；1 存在失败。
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "src"
        build_src(src)
        db_path = root / "verify.db"
        check(excel_day(SERIAL_A) != excel_day(SERIAL_B), "fixture 的两个序列号确实是两天")

        conn = b.get_conn(db_path)
        try:
            b.ensure_schema(conn)
            b.ensure_schema(conn)
            check(True, "ensure_schema 可重复调用（幂等 DDL）")
            test_schema(conn)
            conn.rollback()
            test_normalize()
            test_parse(src)
            test_import(conn, src)
        finally:
            conn.close()
        test_cli(src, db_path)
        test_real_source()

    print(f"\n合计：PASS {_passed} / FAIL {len(_failed)}")
    for item in _failed:
        print(f"  FAIL  {item}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
