# -*- coding: utf-8 -*-
"""POP 店铺库存指标配置（唯一事实来源）。

与自营 inventory_metrics 并列：自营是 184 列宽表 + 8 城白名单 + 销速/库龄/出库，
POP 是 15 列窄表 + 7 城（数据驱动、固定展示顺序）+ 仅「库存/预占/组套占用」三个数值。

ETL（pop_inventory.py）与建表（db.ensure_pop_inventory_schema）共用本模块，
绝不手写列清单，避免漂移（与 inventory_metrics 同一约定）。

城市 = warehouse_name 前两字；当前 7 城恰好全为 2 字地名。展示顺序固定（拼音序），
缺货格由查询层按 POP_CITIES 补 0。⛔ 不套用自营 CITIES 8 城白名单（缺绍兴/肇庆）。
"""
from __future__ import annotations

# 表名：独立于自营 inventory_daily。
TABLE_NAME = "inv_pop_inventory"

# 门控表名：独立于自营 inventory_processed_file（两套链路各记各的哈希）。
PROCESSED_TABLE = "inv_pop_processed_file"

# 城市级预警阈值表：独立于自营 alert_thresholds（两套库存系统、两套城市集，物理隔离）。
TABLE_THRESHOLDS = "alert_thresholds_pop"

# 城市固定展示顺序（拼音序）。城市是「数据」而非 schema：源表新增城市列无需改表，
# 但展示列头按此顺序固定，缺货补 0。
POP_CITIES = ["北京", "成都", "绍兴", "沈阳", "武汉", "西安", "肇庆"]

# 城市码（与自营 inventory_metrics.CITY_CODES 同风格）：阈值表主键 / 前端 testid 用。
POP_CITY_CODES = {
    "北京": "bj", "成都": "cd", "绍兴": "sx", "沈阳": "sy",
    "武汉": "wh", "西安": "xa", "肇庆": "zq",
}

# 全部 DB 列：(db_field, source_header, col_type)。col_type ∈ {"text", "real"}。
# source_header 为 None 的列（date / city）不来自源表头，由 ETL 解析/派生。
COLUMNS: list[tuple[str, str | None, str]] = [
    ("date", None, "text"),
    ("division_code", "事业部编码", "text"),
    ("division_name", "事业部名称", "text"),
    ("shop_code", "店铺编码", "text"),
    ("shop", "店铺名称", "text"),
    ("shop_mgmt_mode", "店铺管理方式", "text"),
    ("warehouse_code", "仓库编码", "text"),
    ("warehouse_name", "仓库名称", "text"),
    ("city", None, "text"),
    ("product_name", "店铺商品名称", "text"),
    ("division_sku", "事业部商品编码", "text"),
    ("sku", "商家商品编码", "text"),
    ("stock_qty", "库存数量", "real"),
    ("shop_prestore", "店铺库存预占", "real"),
    ("combo_occupy", "组套占用量", "real"),
]


def source_to_field() -> dict[str, str]:
    """源表头名 → DB 字段名 的映射（ETL 投影用）。"""
    return {src: fld for fld, src, _t in COLUMNS if src}


def numeric_fields() -> list[str]:
    """全部数值（REAL）字段名，用于「缺失/空值写 0」。"""
    return [fld for fld, _s, t in COLUMNS if t == "real"]


def all_field_names() -> list[str]:
    """全部 DB 字段名（建表 / 插值列序共用）。"""
    return [fld for fld, _s, _t in COLUMNS]


def schema_sql() -> str:
    """生成 inv_pop_inventory + inv_pop_processed_file 建表 SQL（幂等）。

    主键 (date, shop_code, warehouse_code, sku)：一份快照里「某店某仓某 SKU」唯一。
    快照表语义：按 date 先删后插（见 ADR-0030）。
    """
    return f"""
CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
    date            TEXT NOT NULL,
    division_code   TEXT,
    division_name   TEXT,
    shop_code       TEXT NOT NULL,
    shop            TEXT NOT NULL,
    shop_mgmt_mode  TEXT,
    warehouse_code  TEXT NOT NULL,
    warehouse_name  TEXT,
    city            TEXT NOT NULL,
    product_name    TEXT,
    division_sku    TEXT,
    sku             TEXT NOT NULL,
    stock_qty       REAL NOT NULL DEFAULT 0,
    shop_prestore   REAL NOT NULL DEFAULT 0,
    combo_occupy    REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (date, shop_code, warehouse_code, sku)
);
CREATE INDEX IF NOT EXISTS idx_pop_inv_date ON {TABLE_NAME}(date);
CREATE INDEX IF NOT EXISTS idx_pop_inv_sku ON {TABLE_NAME}(sku);

CREATE TABLE IF NOT EXISTS {PROCESSED_TABLE} (
    rel_path TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    processed_at TEXT NOT NULL
);
"""


def pop_alert_threshold_schema_sql() -> str:
    """生成 alert_thresholds_pop 建表 SQL（幂等，由 db.ensure_pop_inventory_schema 执行）。

    city 存城市码（bj/cd/...，与 POP_CITY_CODES 同源）；默认阈值复用自营 DEFAULT_THRESHOLD。
    """
    from .alert_rules import DEFAULT_THRESHOLD

    return f"""
CREATE TABLE IF NOT EXISTS {TABLE_THRESHOLDS} (
    city TEXT PRIMARY KEY,
    threshold REAL NOT NULL DEFAULT {DEFAULT_THRESHOLD},
    updated_at TEXT NOT NULL
);
"""


def pop_alert_threshold_seed_sql() -> str:
    """7 城默认阈值 seed SQL（INSERT OR IGNORE，老库补行 / 新库首灌都安全）。"""
    from datetime import datetime, timezone

    from .alert_rules import DEFAULT_THRESHOLD

    now = datetime.now(timezone.utc).isoformat()
    values = ",\n".join(
        f"('{code}', {DEFAULT_THRESHOLD}, '{now}')" for code in POP_CITY_CODES.values()
    )
    return f"INSERT OR IGNORE INTO {TABLE_THRESHOLDS} (city, threshold, updated_at) VALUES\n{values};"
