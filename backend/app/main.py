# -*- coding: utf-8 -*-
"""FastAPI 应用入口：单端口同时托管「前端页面 + 数据 API + SPU 图片 + 缩略图」。

启动方式（仓库根目录执行）：
  uvicorn backend.app.main:app --host 0.0.0.0 --port 8000

开发模式说明：
  前端用 vite dev server（端口 5173），通过 vite 的 proxy 把 /api 与 /images 转发到 8000，
  因此这里额外放开了 5173 的 CORS；生产是同源部署，CORS 中间件不会生效也无害。

⚠️ 挂载顺序是硬约束：
  SPA 回退路由 `/{full_path:path}` 会吞掉**一切**未匹配的 GET 请求，
  所以 `/images`、`/thumbs`、`/inv-pics`、`/assets` 这些静态挂载**必须**写在它之前，
  否则图片请求会被回退成 index.html（表现为「页面能开、图片全 404」）。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..jobs import config
from .api import router as api_router
from .auth_api import SessionMiddleware, router as auth_router
from .brush_order_api import router as brush_order_router
from .brush_order_refresh import router as brush_order_refresh_router
from .brush_order_write_api import router as brush_order_write_router
from .chat_api import router as chat_router
from .inventory_api import router as inventory_router
from .inventory_refresh import router as inventory_refresh_router
from .ops_daily_api import router as ops_daily_router
from .ops_daily_refresh import router as ops_daily_refresh_router
from .ops_daily_write_api import router as ops_daily_write_router
from .pop_inventory_api import router as pop_inventory_router
from .pop_inventory_refresh import router as pop_inventory_refresh_router

# FRONTEND_DIST：前端 npm run build 的产物目录，生产模式下页面全部由这里提供
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

app = FastAPI(title="JD 数据平台", version="0.1.0")

# CORS：仅开发期 vite dev server（5173）需要；生产同源，保留不影响
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# GZip 压缩：API JSON 响应的重复列名极多（库存矩阵 50 行 × 184 列实测
# 181KB → 11KB，16:1）。带内容 hash 的 /assets 静态文件顺带受益；
# xlsx 导出本身是 zip 容器压不动但无害；minimum_size=1024 跳过小响应。
app.add_middleware(GZipMiddleware, minimum_size=1024)

# 整站登录门：未配登录口令时完全放行（needs_session 返回 False），
# 配了口令则所有 /api/* 数据端点要求 X-Session-Token。放行 /api/auth/* 自身。
app.add_middleware(SessionMiddleware)

# 业务 API 路由（/api/manifest、/api/module/...、/api/refresh 等）
app.include_router(api_router)
# 登录门自身（/api/auth/status、/api/auth/login）：公开，必须挂在 SPA 回退之前
app.include_router(auth_router)
# 库存管理 API（/api/inventory/...）
app.include_router(inventory_router)
# 库存手动刷新（/api/inventory/refresh）：**写库**端点，与上面的纯查询路由分开注册，
# 便于一眼看清「哪些库存端点会写库」。它与 /api/refresh 的区别：只跑库存链路，不碰 POP 单品数据。
app.include_router(inventory_refresh_router)
# POP 店铺库存（/api/inventory-pop/{meta,summary,matrix,rows}）：只读，独立于自营链路。
app.include_router(pop_inventory_router)
# POP 库存手动刷新（/api/inventory-pop/refresh）：写库端点，与只读分开注册。
app.include_router(pop_inventory_refresh_router)
# AI 对话（/api/chat/...：config / completions SSE / 报告导出）。
# 与业务路由平行注册；chat 链路对数据库只读（spec：.scratch/ai-chat/spec.md）。
app.include_router(chat_router)
# 店铺运营数据（/api/ops-daily/meta、/data）：只读 ops_* 表，独立页面专用。
# 必须挂在 SPA 回退路由 /{full_path:path} 之前，否则会被吞成 index.html。
app.include_router(ops_daily_router)
# 店铺运营数据**写库**端点（ADR-0022：认证 / 增删改 / 变更号）：与上面的只读路由
# 分开注册，一眼看清「哪些 ops 端点会写库」（同 ADR-0021 的库存刷新边界）。
# ⚠️ 同样必须挂在 SPA 回退路由之前，否则 POST 之外的 GET /revision 会被吞成 index.html。
app.include_router(ops_daily_write_router)
# 店铺运营数据手动刷新（/api/ops-daily/refresh）：重读月报 + 日报目录并幂等导入，
# 与 /api/refresh 的全量批处理分开（不碰 POP / 库存链路，与 ADR-0033 夜链日报共用导入函数）。
app.include_router(ops_daily_refresh_router)
# 刷单数据（/api/brush-order/{meta,data,shops,warnings}）：只读 brush_* 表，
# 与 ops-daily / 库存是三条独立链路。⚠️ 同样必须挂在 SPA 回退路由之前。
app.include_router(brush_order_router)
# 刷单数据**写库**端点（/api/brush-order/{auth,rows,tombstones}）：与上面的只读路由
# 分开注册，一眼看清「哪些刷单端点会写库」（同 ADR-0021/0022 的边界）。
# 令牌受众是 "jd-brush-write|"，ops 那套令牌在这里一律 401。
app.include_router(brush_order_write_router)
# 刷单手动刷新（/api/brush-order/refresh）：重读刷单文件夹并幂等导入，
# 与 /api/refresh 的全量批处理分开（不碰 POP / 库存链路）。
app.include_router(brush_order_refresh_router)


# 启动钩子：确保 SQLite 表已存在（幂等）。
# 真正的「摄入」由 run_batch / /api/refresh 完成；这里只建表，
# 避免「服务起来了但还没跑过批处理」时查询报「表不存在」。建表失败不阻断启动
# （页面照常可开，只是暂时无数据），仅打印告警便于排查
@app.on_event("startup")
def _init_db_schema() -> None:
    """应用启动时幂等建表，保证 daily_detail / processed_file / inventory_daily 存在。"""
    from ..jobs.db import (
        ensure_erp_map_schema,
        ensure_inventory_schema,
        ensure_pop_inventory_schema,
        ensure_schema,
    )

    try:
        ensure_schema()
        ensure_inventory_schema()
        ensure_erp_map_schema()
        ensure_pop_inventory_schema()
    except Exception as e:  # noqa: BLE001
        print(f"[db] 启动建表失败（不影响页面）：{type(e).__name__}: {e}")

    # 刷单表单独一段：openpyxl 由 brush_order 模块带进来，放函数内 import
    # 才不会拖慢服务启动；建表失败也只让刷单页暂时空着，⛔ 连带影响既有页面。
    try:
        from contextlib import closing

        from ..jobs import brush_order

        with closing(brush_order.get_conn()) as conn:
            brush_order.ensure_schema(conn)
    except Exception as e:  # noqa: BLE001
        print(f"[brush_order] 启动建表失败（不影响页面）：{type(e).__name__}: {e}")

# SPU 原图：目录可能尚不存在（首次跑批处理前），先建目录避免 StaticFiles 启动即报错
config.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/images", StaticFiles(directory=config.IMAGES_DIR), name="images")

# 缩略图：多尺寸（96/120/180）AVIF + WebP，由批处理 make_thumbs 生成；
# 前端按展示框实际尺寸引用对应目录，避免为了 96px 的框去下载 MB 级原图
config.THUMBS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/thumbs", StaticFiles(directory=config.THUMBS_DIR), name="thumbs")

# 库存 SKU 商品原图：ResourceData/inventory_sku_pic/<业务线>/<SKU>.jpg
# 只挂这一个子目录，**不暴露整个 ResourceData**（数据源目录语义上只读）。
# 缩略图不需要另挂：它们落在 config.THUMBS_DIR/inv 下，已被上面的 /thumbs 覆盖。
# ⚠️ 同样必须写在 SPA 回退路由之前，否则图片请求会被回退成 index.html。
#
# 数据源目录可能尚未就位（首次部署还没拷图），而 StaticFiles 在目录不存在时会启动即报错。
# 这里不 mkdir 造目录（数据源根目录不该被程序凭空造出来），
# 改为挂一个空占位目录：图片请求得到 404，而不是被 SPA 回退成 index.html。
if config.INV_PIC_DIR.is_dir():
    INV_PIC_MOUNT_DIR = config.INV_PIC_DIR
else:
    INV_PIC_MOUNT_DIR = config.DATA_DIR / "_inv_pics_missing"
    print(f"[inv_pics] 图片目录不存在，已挂空占位（图片将 404）：{config.INV_PIC_DIR}")
INV_PIC_MOUNT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/inv-pics", StaticFiles(directory=INV_PIC_MOUNT_DIR), name="inv-pics")

# 前端静态资源与 SPA 回退：仅在 dist 存在时挂载，
# 否则纯后端启动（如只跑 API 调试）不会因为找不到 dist 而崩
# SPA 回退响应头：index.html 必须禁止缓存。
# 为什么：/assets 下的 JS/CSS 文件名带内容 hash（改了内容文件名就变），可以安全长缓存；
# 但 index.html 文件名固定，是「指向当前该用哪个 hash 资源」的入口。
# 若让它被浏览器缓存，改完前端重新 build 后用户刷新仍会拿到旧 index.html →
# 继续加载旧 hash 的 JS/CSS → 表现为「代码改了、dist 也更新了、页面却完全没变化」，
# 且极难自查（看 dist 是新的、看源码也是新的）。故显式 no-store，每次回源校验。
# 带 hash 的 /assets 由下方 StaticFiles 提供，仍走其默认缓存策略，不受影响。
NO_STORE_HEADERS = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}


if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str) -> FileResponse:
        """SPA history 模式路由回退：非静态资源的路径一律返回 index.html。

        Vue Router 用的是 history 模式，直接访问 /module/xxx 这类前端路由时，
        后端并没有对应的物理文件，必须回退到 index.html 交给前端路由接管，
        否则刷新页面会 404。

        Args:
            full_path: 请求的路径（不含开头的斜杠语义，由 FastAPI path 转换器给出）；
                可能为空（访问根路径 /）。

        Returns:
            FileResponse: 若该路径在 dist 下确实存在同名文件（如 favicon.ico）则直接返回该文件，
                否则返回 dist/index.html 交给前端路由。回退的 index.html 强制 no-store，
                避免浏览器缓存旧入口导致「改了前端却看不到变化」。

        Example:
            GET /module/pop_spu_detail  ->  dist/index.html（前端路由接管，no-store）
            GET /favicon.ico            ->  dist/favicon.ico（真实文件直接返回，走默认缓存）
        """
        target = FRONTEND_DIST / full_path
        # 真实存在的文件优先直接返回，避免把静态小文件也回退成 HTML
        if full_path and target.is_file():
            return FileResponse(target)
        return FileResponse(FRONTEND_DIST / "index.html", headers=NO_STORE_HEADERS)
