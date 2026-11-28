# -*- coding: utf-8 -*-
"""批处理全局配置常量。

本模块只放**常量**，不放逻辑：所有路径与开关都支持环境变量覆盖，
便于把项目整体搬到别的目录 / 服务器时无需改代码。

环境变量一览：
  JD_DATA_DIR            批处理产出目录，默认 backend/app/data
  POP_SOURCE_DIR         数据源根目录，默认项目下 ResourceData
  PG_DSN                 PostgreSQL 连接串，留空则跳过数据库源
  BATCH_RETRY_ENABLED    是否启用重试（默认关闭）
  BATCH_RETRY_MAX_ATTEMPTS / BATCH_RETRY_BASE_DELAY  重试次数与退避基数
  JD_ORGANIZE            源表整理器执行模式 off | dry-run（默认）| on
  JD_OPS_DAILY_DIR       店铺日常运营数据（月报 JSON）目录，默认 ResourceData/店铺日常运营数据
  JD_BRUSH_ORDER_DIR     刷单（补单）记录 Excel 目录，默认 ResourceData/刷单数据表
  JD_OPS_WRITE_PASSWORD  运营数据写口令（ADR-0022）；主路径是仓库根 auth.json，环境变量可覆盖
  JD_OPS_TOKEN_TTL       写操作令牌有效期秒数，默认 18000（5 小时），下限 60；
                         主路径是仓库根 auth.json，环境变量可覆盖，改文件无需重启

示例：
    >>> from backend.jobs import config
    >>> str(config.DATA_DIR.name)          # 产出目录名
    'data'
    >>> config.POP_TABLE_DIR_NAME          # 数据源里的固定子目录名
    '数据源表目录'
"""
from __future__ import annotations

import os
from pathlib import Path

# ---- 路径 ----
# BACKEND_DIR：backend/ 目录本身，作为其它默认路径的基准锚点
BACKEND_DIR = Path(__file__).resolve().parent.parent

# DATA_DIR：批处理产物（SPU 图片 / 缩略图 / status.json）与 SQLite 数据库都放这里，
# 由 FastAPI 静态托管后供前端读取（ADR-0012：JSON 中间产物已废除）
DATA_DIR = Path(os.getenv("JD_DATA_DIR", BACKEND_DIR / "app" / "data"))

# DB_PATH：SQLite 数据库文件位置（单文件嵌入式数据库）。
# 落在 DATA_DIR（已被 .gitignore 忽略），所以数据库**不进 git**，
# 由 run_batch 从 Excel/CSV 增量重建；原生 sqlite3，零新依赖。
DB_PATH = Path(os.getenv("JD_DB_PATH", DATA_DIR / "app.db"))

# IMAGES_DIR：SPU 原图目录，前端 /images 直接指向这里
IMAGES_DIR = DATA_DIR / "images"

# THUMBS_DIR：多尺寸缩略图根目录（AVIF + WebP 双格式），由 make_thumbs.build_thumbnails 幂等生成；
# 之所以单独出一份缩略图，是因为卡片展示只有 96/120/180px，直接下原图（PNG 常 0.9~3MB）会拖慢首屏
THUMBS_DIR = IMAGES_DIR / "thumbs"

# POP_SOURCE_DIR：POP 单品明细的数据源根目录（项目内的 ResourceData）
POP_SOURCE_DIR = Path(os.getenv("POP_SOURCE_DIR", BACKEND_DIR.parent / "ResourceData"))

# POP_TABLE_DIR_NAME：数据源里存放各店铺「明细 xlsx / 推广 csv」的固定子目录名。
# 注意：早期实现会遍历「最新日期文件夹」，导致换一天的数据就换目录、极不稳定；
# 现在刻意改成读固定文件夹，牺牲一点「自动找最新」的便利换取可预期性
POP_TABLE_DIR_NAME = "数据源表目录"

# POP_IMAGE_DIR_NAME：数据源根目录下存放 SPU 图片的目录名
POP_IMAGE_DIR_NAME = "单品spu图片"

# INVENTORY_SOURCE_DIR：库存明细的数据源目录（独立于 POP 的「数据源表目录」）。
# 库存表（家配/医拜/卡求自营库存明细）放在 ResourceData/库存数据表/ 下
INVENTORY_SOURCE_DIR = Path(os.getenv("JD_INVENTORY_DIR", BACKEND_DIR.parent / "ResourceData" / "库存数据表"))

# OPS_DAILY_SOURCE_DIR：店铺日常运营数据（月报 JSON）目录，供 ops_daily 读取。
# 与 POP 单品明细、库存快照是三条独立链路：各有自己的源目录与库表，互不写入对方的表。
OPS_DAILY_SOURCE_DIR = Path(os.getenv("JD_OPS_DAILY_DIR", POP_SOURCE_DIR / "店铺日常运营数据"))

# OPS_DAILY_DAILY_DIR：店铺日常运营数据（日报 JSON，单日快照）目录，供 ops_daily_daily 读取。
# 与月报目录区分：月报在子目录「店铺日常运营数据」，日报当前落在 ResourceData 根。
# 日报是月报的「单日切片」，字段为子集（POP 换「推广总*」「*分数」名），见 ADR-0033。
OPS_DAILY_DAILY_DIR = Path(os.getenv("JD_OPS_DAILY_DAILY_DIR", POP_SOURCE_DIR))

# BRUSH_ORDER_SOURCE_DIR：刷单（补单）记录 Excel 目录，供 brush_order 读取。
# 下面按 yyyy-mm 月份子目录分类，目录名是「串日期」补年份的唯一依据（见 ADR-0025）。
BRUSH_ORDER_SOURCE_DIR = Path(os.getenv("JD_BRUSH_ORDER_DIR", POP_SOURCE_DIR / "刷单数据表"))

# INV_PIC_DIR：库存 SKU 商品图目录（数据源，**只读**）。
# 下面是 4 个业务线子目录：jpzy(家配) / kqzy(卡求) / ybzy(医拜) / pop(POP 模块)，
# 文件名主干即 SKU，与 inventory_daily.sku 逐字符相等。
# ⚠️ 与 POP 模块的分工别搞混：POP 单品明细按 **SPU** 取图（单品spu图片/ 目录），
#    库存矩阵表按 **SKU** 取图（本目录），两条链路彼此独立。
INV_PIC_DIR = Path(os.getenv("JD_INV_PIC_DIR", POP_SOURCE_DIR / "inventory_sku_pic"))

# INV_THUMBS_DIR：库存 SKU 商品图的缩略图根目录。
# 刻意落在既有 THUMBS_DIR（= IMAGES_DIR/"thumbs"）之下，这样缩略图直接被已有的
# /thumbs 静态挂载托管，**无需新增静态挂载、也无需在 vite proxy 里加新前缀**；
# 前端访问路径形如 /thumbs/inv/<sub>/<size>/<sku>.avif。
# 数据源目录只读，缩略图产物一律写进 DATA_DIR。
INV_THUMBS_DIR = THUMBS_DIR / "inv"

# PG_DSN：PostgreSQL 连接串。留空表示不启用数据库源（db_source.PostgresSource 会自动跳过）
PG_DSN = os.getenv("PG_DSN", "")

# ---- 重试机制（功能保留，但默认不启用）----
# RETRY_ENABLED：批处理失败是否自动重试。默认 false，因为上游数据出错时重试多半也是同样的错，
# 不如让失败显式暴露出来由人排查；需要无人值守时再打开
RETRY_ENABLED = os.getenv("BATCH_RETRY_ENABLED", "false").lower() == "true"

# RETRY_MAX_ATTEMPTS：单个任务最多重试次数（含首次执行）
RETRY_MAX_ATTEMPTS = int(os.getenv("BATCH_RETRY_MAX_ATTEMPTS", "3"))

# RETRY_BASE_DELAY：指数退避的基数秒数，实际等待 = BASE_DELAY * 2^(n-1)，避免把下游系统打垮
RETRY_BASE_DELAY = float(os.getenv("BATCH_RETRY_BASE_DELAY", "2.0"))

# ---- 批处理参数 ----
# SUMMARY_TOP_N：模块汇总 summary 里「TOP SPU」榜单保留的条数
SUMMARY_TOP_N = 10

# ORGANIZE_MODE：源表整理器的执行模式，取值 off | dry-run | on。
# ⚠️ 默认 **dry-run**：真实目录上「什么都不搬」必须是默认行为——首次归档是整个设计里
#    规模最大的一次不可逆动作，必须先由人工过目再转全自动（ADR-0002 / Q13）。
#    只有显式设成 on 才会真搬文件。语义与校验见 organize.resolve_mode。
ORGANIZE_MODE = os.getenv("JD_ORGANIZE", "dry-run")

# ---- 工作区清理（workspace_cleanup，ADR-0026）----
# CLEANUP_MODE：工作区清理的执行模式，取值 off | dry-run（默认）| on。
# ⚠️ 默认 dry-run：删调试产物是不可逆动作（`.scratch` 被 gitignore，删了无 git 兜底），
# 必须先出报告人工过目再转 on。语义与校验见 workspace_cleanup.resolve_mode。
CLEANUP_MODE = os.getenv("JD_CLEANUP", "dry-run")

# ---- 库存快照淘汰（ADR-0015）----
# INVENTORY_RETENTION_MODE：库存快照淘汰的执行模式，取值 off | dry-run | on。
# ⚠️ 默认 **dry-run**：这是**不可逆**动作（删源文件 + 删入库行），与 organize 归档
#    不同——库存快照是商家后台当前时点的导出，历史某天导不出来，删了不可再生。
#    真删必须显式开启。语义与校验见 inventory_retention.resolve_mode。
INVENTORY_RETENTION_MODE = os.getenv("JD_INVENTORY_RETENTION", "dry-run")

# INVENTORY_KEEP_DAYS：每店保留最近几天的库存快照。默认 1（= 只保留最新一天）。
# ⚠️ 解析必须容错：这行是**导入期**求值，写 `int(os.getenv(...))` 遇到非数字
# 会抛 ValueError ⇒ **整个批处理与 FastAPI 服务在 import 阶段就挂掉**
# （比"保留天数配错"严重得多）。非法值一律回退 1。
try:
    INVENTORY_KEEP_DAYS = int(os.getenv("JD_INVENTORY_KEEP_DAYS", "1"))
except (TypeError, ValueError):
    INVENTORY_KEEP_DAYS = 1
if INVENTORY_KEEP_DAYS < 1:
    INVENTORY_KEEP_DAYS = 1
