# -*- coding: utf-8 -*-
"""ops_daily_daily（日报增量导入）的独立验证脚本。

全程临时目录建库 + 临时源目录造 fixture，⛔ 不碰生产 ``app.db`` 与真实源目录。

覆盖：
  1. 字段映射（POP 15 字段 / 自营 10 字段 → 19 原子列，逐格断言）；
  2. 按列合并：日报缺的赔付/补单列不被抹成 NULL（先种一行月报值再导日报）；
  3. 幂等：同文件二次导入跳过、表内容哈希不变；
  4. 缺文件容错：只有自营无 POP 不报错；
  5. 异常记录：未知字段 / 脏值 / 顶层键日期不符 → 告警且不中断；
  6. 人工行不被覆盖、墓碑行跳过；
  7. 受保护表（daily_detail）指纹前后一致；
  8. 文件名过滤：只认 YYYY-MM-DD，月报与杂项 json 被排除。

运行（仓库根）：
  python -m backend.jobs.verify_ops_daily_daily
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.jobs.ops_daily import ensure_schema, protected_fingerprint  # noqa: E402
from backend.jobs.ops_daily_daily import (  # noqa: E402
    discover_daily_files,
    import_daily,
    parse_daily_file,
)

passed = 0
failed = 0


def check(desc: str, condition: bool) -> None:
    """断言并计数；写反参数（把条件当说明）会在运行期直接抛 TypeError，防假绿。"""
    global passed, failed
    if not isinstance(condition, bool):
        raise TypeError(f"check() 第二个参数必须是 bool，实为 {type(condition).__name__}（说明: {desc}）")
    if condition:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}")


def approx(a, b, eps=1e-6) -> bool:
    """浮点近似相等（含两侧都是 None 的情况）。"""
    if a is None or b is None:
        return a is b
    return abs(a - b) < eps


POP_DAILY = {
    "2026-11-26钻芯旗舰店": {
        "销售额": "9878.17",
        "成交人数": "89.00",
        "访客数": "1129.00",
        "退款金额": "814.86",
        "退款时长": "21.78",
        "搜索流量": "315",
        "推广总花费": "1202.6",
        "推广总订单金额": "5509.2",
        "推广总点击数": "1085",
        "付款佣金金额": "30.63",
        "完成订单金额": "594.42",
        "客服分数": 10.0,
        "物流分数": 9.2,
        "售后分数": 9.4,
        "商品体验分数": 9.3,
    }
}

SELF_DAILY = {
    "2026-11-26家配自营": {
        "销售额": "31124.44",
        "访客数": "2707",
        "成交人数": "305",
        "搜索流量": "1313.00",
        "点击量": "2804.00",
        "花费": "2757.77",
        "成交额": "19547.18",
        "成交金额": "1911.45",
        "佣金": "104.26",
        "退款金额": "1158.60",
    }
}


def write_json(src: Path, name: str, payload: dict) -> Path:
    """在源目录写一个日报 JSON（UTF-8，无 BOM）。"""
    path = src / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def seed_row(conn: sqlite3.Connection, date: str, shop: str, shop_type: str, **metrics: float) -> None:
    """直接种一行（模拟月报已导入），原子列缺省 NULL。"""
    cols = ["date", "shop", "shop_type", "source_file", "content_hash", "created_at", "updated_at"]
    vals: list = [date, shop, shop_type, "seed", "seed", "t", "t"]
    from backend.jobs.ops_daily import ATOMIC_KEYS
    for k in ATOMIC_KEYS:
        cols.append(k)
        vals.append(metrics.get(k))
    ph = ", ".join("?" for _ in cols)
    conn.execute(f"INSERT OR REPLACE INTO ops_shop_daily ({', '.join(cols)}) VALUES ({ph})", vals)


def _row(conn: sqlite3.Connection, date: str, shop: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM ops_shop_daily WHERE date=? AND shop=?", (date, shop)
    ).fetchone()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="verify_ops_daily_daily_"))
    src = tmp / "src"
    src.mkdir()
    db_path = tmp / "test.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_schema(conn)

    # ---- 1. 字段映射：POP ----
    write_json(src, "2026-11-26POP店铺日常运营数据.json", POP_DAILY)
    r = import_daily(conn, src)
    check("POP 日报识别 1 个文件", r["files"] == ["2026-11-26POP店铺日常运营数据.json"])
    check("POP 日报写入 1 行", r["rows"] == 1)
    check("POP 日报无失败文件", r["failed"] == 0)
    check("POP 日报无告警", len(r["warnings"]) == 0)
    row = _row(conn, "2026-11-26", "钻芯旗舰店")
    check("POP 有行", row is not None)
    if row:
        check("sales_amount 直映", approx(row["sales_amount"], 9878.17))
        check("buyers 直映", approx(row["buyers"], 89.0))
        check("visitors 直映", approx(row["visitors"], 1129.0))
        check("refund_amount 直映", approx(row["refund_amount"], 814.86))
        check("refund_duration 直映", approx(row["refund_duration"], 21.78))
        check("search_traffic 直映", approx(row["search_traffic"], 315.0))
        check("推广总花费→promo_cost", approx(row["promo_cost"], 1202.6))
        check("推广总订单金额→promo_order_amount", approx(row["promo_order_amount"], 5509.2))
        check("推广总点击数→promo_clicks", approx(row["promo_clicks"], 1085.0))
        check("付款佣金金额→jd_union_commission", approx(row["jd_union_commission"], 30.63))
        check("完成订单金额→jd_union_order_amount", approx(row["jd_union_order_amount"], 594.42))
        check("客服分数→service_consult_score", approx(row["service_consult_score"], 10.0))
        check("物流分数→logistics_score", approx(row["logistics_score"], 9.2))
        check("售后分数→aftersale_score", approx(row["aftersale_score"], 9.4))
        check("商品体验分数→product_experience_score", approx(row["product_experience_score"], 9.3))
        # 日报缺的 4 列应保持 NULL（首次导入本就无值）
        check("赔付金额缺列为 NULL", row["compensation_amount"] is None)
        check("补单本金缺列为 NULL", row["supplement_principal"] is None)
        check("补单佣金缺列为 NULL", row["supplement_commission"] is None)
        check("补单量缺列为 NULL", row["supplement_orders"] is None)
        check("shop_type = pop", row["shop_type"] == "pop")

    # ---- 2. 字段映射：自营 ----
    write_json(src, "2026-11-26自营店铺日常运营数据.json", SELF_DAILY)
    r2 = import_daily(conn, src)
    check("自营日报写入 1 行", r2["rows"] == 1)
    srow = _row(conn, "2026-11-26", "家配自营")
    check("自营有行", srow is not None)
    if srow:
        check("自营 sales_amount", approx(srow["sales_amount"], 31124.44))
        check("自营 visitors", approx(srow["visitors"], 2707.0))
        check("自营 buyers", approx(srow["buyers"], 305.0))
        check("自营 search_traffic", approx(srow["search_traffic"], 1313.0))
        check("自营 点击量→promo_clicks", approx(srow["promo_clicks"], 2804.0))
        check("自营 花费→promo_cost", approx(srow["promo_cost"], 2757.77))
        check("自营 成交额→promo_order_amount", approx(srow["promo_order_amount"], 19547.18))
        check("自营 成交金额→jd_union_order_amount", approx(srow["jd_union_order_amount"], 1911.45))
        check("自营 佣金→jd_union_commission", approx(srow["jd_union_commission"], 104.26))
        check("自营 refund_amount", approx(srow["refund_amount"], 1158.60))
        check("自营退款时长缺列为 NULL", srow["refund_duration"] is None)
        check("自营 shop_type = self", srow["shop_type"] == "self")

    # ---- 3. 按列合并：不抹月报已写的赔付/补单 ----
    # 先种一行「月报已导入」的钻芯旗舰店（带赔付/补单），再用日报覆盖同日
    seed_row(
        conn, "2026-11-26", "钻芯旗舰店", "pop",
        sales_amount=999.0, compensation_amount=100.0,
        supplement_principal=200.0, supplement_commission=30.0, supplement_orders=5.0,
    )
    import_daily(conn, src)  # 重新导入（同文件，但上一行被 seed 改写 content_hash 已不匹配不了 ingest_log，仍会重跑）

    # 上面 seed 用 INSERT OR REPLACE 覆盖了行，ingest_log 里 content_hash 仍是旧文件哈希 → 不会 skip，
    # 但为了确定性，直接清掉 ingest_log 强制重跑一次
    conn.execute("DELETE FROM ops_ingest_log")
    import_daily(conn, src)
    row = _row(conn, "2026-11-26", "钻芯旗舰店")
    check("合并后 sales_amount 被日报更新", approx(row["sales_amount"], 9878.17))
    check("合并后赔付金额保留原值 100", approx(row["compensation_amount"], 100.0))
    check("合并后补单本金保留原值 200", approx(row["supplement_principal"], 200.0))
    check("合并后补单佣金保留原值 30", approx(row["supplement_commission"], 30.0))
    check("合并后补单量保留原值 5", approx(row["supplement_orders"], 5.0))

    # ---- 4. 幂等：同文件二次导入跳过 ----
    before_rows = conn.execute("SELECT COUNT(*) c FROM ops_shop_daily").fetchone()["c"]
    import_daily(conn, src)
    r3 = import_daily(conn, src)
    check("二次导入跳过 2 个文件", r3["skipped"] == 2)
    check("二次导入写入 0 行", r3["rows"] == 0)
    after_rows = conn.execute("SELECT COUNT(*) c FROM ops_shop_daily").fetchone()["c"]
    check("二次导入行数不变", before_rows == after_rows)

    # ---- 5. 人工行不被覆盖 ----
    seed_row(conn, "2026-11-26", "卡求旗舰店", "pop", sales_amount=1.0)
    conn.execute("UPDATE ops_shop_daily SET is_manual=1 WHERE shop='卡求旗舰店' AND date='2026-11-26'")
    write_json(src, "2026-11-26POP店铺日常运营数据.json", {
        "2026-11-26卡求旗舰店": {"销售额": "1756.21", "访客数": "223"}
    })
    conn.execute("DELETE FROM ops_ingest_log")
    import_daily(conn, src)
    krow = _row(conn, "2026-11-26", "卡求旗舰店")
    check("人工行 sales_amount 不被覆盖", approx(krow["sales_amount"], 1.0))
    check("人工行 is_manual 仍为 1", krow["is_manual"] == 1)

    # ---- 6. 墓碑跳过 ----
    conn.execute("INSERT INTO ops_row_tombstone(date, shop, shop_type, deleted_at) VALUES (?,?,?,?)",
                 ("2026-11-26", "医拜旗舰店", "pop", "t"))
    write_json(src, "2026-11-26POP店铺日常运营数据.json", {
        "2026-11-26医拜旗舰店": {"销售额": "68.00"}
    })
    conn.execute("DELETE FROM ops_ingest_log")
    import_daily(conn, src)
    check("墓碑行不被导入", _row(conn, "2026-11-26", "医拜旗舰店") is None)

    # ---- 7. 异常记录：未知字段 + 脏值不覆盖已有值 ----
    # 先种一行已有 sales_amount=888，再导日报（销售额脏值 + 未知字段）
    seed_row(conn, "2026-11-26", "芯卫士旗舰店", "pop", sales_amount=888.0)
    write_json(src, "2026-11-26POP店铺日常运营数据.json", {
        "2026-11-26芯卫士旗舰店": {
            "销售额": "abc",          # 脏值 → 告警 + 保留原值
            "神秘新字段": "999",       # 未知字段 → 告警 + 忽略
            "访客数": "184.00",
        }
    })
    conn.execute("DELETE FROM ops_ingest_log")
    r4 = import_daily(conn, src)
    wtext = "\n".join(r4["warnings"])
    check("脏值产生告警", "无法解析" in wtext)
    check("未知字段产生告警", "未知字段" in wtext and "神秘新字段" in wtext)
    check("失败文件仍为 0（脏值不致命）", r4["failed"] == 0)
    cw = _row(conn, "2026-11-26", "芯卫士旗舰店")
    check("脏值不覆盖已有值 888", cw is not None and approx(cw["sales_amount"], 888.0))
    check("脏值行其余字段照常入库", cw is not None and approx(cw["visitors"], 184.0))

    # ---- 7b. 空值/占位符不覆盖已有值 ----
    seed_row(conn, "2026-11-26", "芯卫士净水滤芯旗舰店", "pop", search_traffic=66.0)
    write_json(src, "2026-11-26POP店铺日常运营数据.json", {
        "2026-11-26芯卫士净水滤芯旗舰店": {
            "销售额": "2478.57",
            "搜索流量": "",          # 空值 → 不覆盖已有的 66
        }
    })
    conn.execute("DELETE FROM ops_ingest_log")
    import_daily(conn, src)
    lrow = _row(conn, "2026-11-26", "芯卫士净水滤芯旗舰店")
    check("空值不覆盖已有 search_traffic 66", approx(lrow["search_traffic"], 66.0))
    check("空值行其余字段照常入库", approx(lrow["sales_amount"], 2478.57))

    # ---- 8. 顶层键日期不符 → 告警 + 跳过 ----
    src5 = tmp / "src5"
    src5.mkdir()
    write_json(src5, "2026-11-26POP店铺日常运营数据.json", {
        "2026-11-25钻芯水饮电器旗舰店": {"销售额": "1.0"},
    })
    r5 = import_daily(conn, src5)
    check("键日期不符产生告警", any("不以 2026-11-26 开头" in w for w in r5["warnings"]))
    check("键日期不符不落库", _row(conn, "2026-11-25", "钻芯水饮电器旗舰店") is None)
    check("键日期不符不写行", r5["rows"] == 0)

    # ---- 9. 缺文件容错：只有自营无 POP ----
    src2 = tmp / "src2"
    src2.mkdir()
    write_json(src2, "2026-11-27自营店铺日常运营数据.json", {
        "2026-11-27慧采自营": {"销售额": "1887.70", "访客数": "67", "成交人数": "8"}
    })
    r6 = import_daily(conn, src2)
    check("缺 POP 文件不报错（failed=0）", r6["failed"] == 0)
    check("缺 POP 文件自营照常导入", r6["rows"] == 1)
    check("缺 POP 文件 shop_type=self", _row(conn, "2026-11-27", "慧采自营")["shop_type"] == "self")

    # ---- 10. 受保护表指纹一致 ----
    conn.execute("CREATE TABLE daily_detail (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO daily_detail(v) VALUES ('x')")
    before_fp = protected_fingerprint(conn)
    src3 = tmp / "src3"
    src3.mkdir()
    write_json(src3, "2026-11-28POP店铺日常运营数据.json", {
        "2026-11-28钻芯旗舰店": {"销售额": "10.0"}
    })
    r7 = import_daily(conn, src3, guard=True)
    after_fp = protected_fingerprint(conn)
    check("受保护表指纹前后一致", before_fp == after_fp)
    check("报告标记受保护表零影响", r7["protected_tables_unchanged"] is True)

    # ---- 11. 文件名过滤：只认 YYYY-MM-DD ----
    src4 = tmp / "src4"
    src4.mkdir()
    write_json(src4, "2026-11POP店铺日常运营数据.json", {"x": {}})   # 月报，应排除
    write_json(src4, "2026-11-26POP店铺日常运营数据.json", POP_DAILY)  # 日报，应命中
    write_json(src4, "随机文件.json", {"x": {}})                      # 杂项，应排除
    found = discover_daily_files(src4)
    check("只认日报文件", [p.name for p in found] == ["2026-11-26POP店铺日常运营数据.json"])

    # ---- 12. parse_daily_file 拒绝月报文件名 ----
    bad = write_json(src4, "2026-11POP店铺日常运营数据.json", {"x": {}})
    try:
        parse_daily_file(bad)
        check("parse_daily_file 拒绝月报文件名", False)
    except ValueError:
        check("parse_daily_file 拒绝月报文件名", True)

    conn.close()
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
