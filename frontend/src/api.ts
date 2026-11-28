// 后端接口封装：统一走 /api 前缀，所有请求失败都转成 Error 抛出，由调用方捕获展示。
//
// ⚠️ BASE 用相对路径 "/api" 而不是写死 http://127.0.0.1:8000：
//    生产是单端口 8000 同源部署，开发时由 vite 的 proxy 转发，
//    写死域名会让「换端口部署」或「走 https」时全部请求失败。
import { splitSseFrames, parseSseFrame } from "./modules/chat";
import { queryString, PAGE_SIZE, OPS_TOKEN_KEY, OPS_TOKEN_TTL_KEY } from "./modules/opsDaily";
import {
  BRUSH_TOKEN_KEY,
  BRUSH_TOKEN_TTL_KEY,
  buildBrushQuery,
} from "./modules/brushOrder";
import type {
  BrushAuthResult,
  BrushData,
  BrushMeta,
  BrushQuery,
  BrushRefreshResult,
  BrushRowCreatePayload,
  BrushShopAgg,
  BrushWarning,
  BrushWriteResult,
  BrushWriteStatus,
} from "./modules/brushOrder";
import type {
  OpsAuthResult,
  OpsDailyData,
  OpsDailyMeta,
  OpsDailyRefreshResult,
  OpsQuery,
  OpsRevision,
  OpsWritePayload,
  OpsWriteResult,
} from "./modules/opsDaily";
import type {
  BatchStatus,
  InventoryAlertsSummary,
  InventoryDistributions,
  InventoryMeta,
  InventoryPagedRows,
  InventoryRefreshResult,
  InventoryRowsQuery,
  InventorySlowCity,
  InventorySummary,
  Manifest,
  ModuleAggregate,
  ModuleSummary,
  PagedRows,
  PopAlertsSummary,
  PopInventoryMeta,
  PopInventoryRefreshResult,
  PopInventorySummary,
  PopRowsResponse,
  RestockListResponse,
  RestockParams,
  SpuAnalysis,
} from "./types";

/** 接口统一前缀（配合 vite dev server 的 proxy 转发到 8000）。 */
const BASE = "/api";

/**
 * 通用 GET 请求：非 2xx 响应统一抛 Error（错误体带上状态码与后端返回的详情文本）。
 *
 * @template T 期望的响应数据类型。
 * @param {string} url - 以 "/" 开头的接口路径（不含 /api 前缀），如 "/manifest"。
 * @returns {Promise<T>} 解析后的响应 JSON。
 * @throws {Error} 响应非 2xx 时抛出，message 形如 `404 数据文件不存在：xxx`；
 *      网络中断时 fetch 自身也会 reject。
 * @example
 * ```ts
 * const manifest = await get<Manifest>("/manifest");
 * ```
 */
async function get<T>(url: string, signal?: AbortSignal): Promise<T> {
  // signal 可选：店铺运营页筛选变化时要取消在途请求，避免旧响应覆盖新结果。
  // 不传时行为与原来完全一致，现有调用方无需改动。
  const res = await fetch(BASE + url, signal ? { signal } : undefined);
  // 把状态码 + 后端详情文本一并塞进错误，便于直接把 message 显示在页面上定位问题
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

/**
 * 通用 PUT 请求：与 get 相同的错误约定（非 2xx 抛 Error，message 带状态码与详情）。
 * ``token`` 可选，供运营数据写端点带 ``X-Ops-Token``（ADR-0022）；
 * 既有调用方不传时行为完全不变。
 *
 * @template T 期望的响应数据类型。
 * @param {string} url - 以 "/" 开头的接口路径（不含 /api 前缀）。
 * @param {unknown} body - 请求体（JSON 序列化）。
 * @param {string} token - 可选的写操作令牌。
 * @returns {Promise<T>} 解析后的响应 JSON。
 */
async function put<T>(url: string, body: unknown, token?: string): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers["X-Ops-Token"] = token;
  const res = await fetch(BASE + url, {
    method: "PUT",
    headers,
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

/**
 * 通用 POST 请求；错误约定与 put 一致。
 *
 * @template T 期望的响应数据类型。
 * @param {string} url - 以 "/" 开头的接口路径（不含 /api 前缀）。
 * @param {unknown} body - 请求体（JSON 序列化）。
 * @param {string} token - 可选的写操作令牌。
 * @returns {Promise<T>} 解析后的响应 JSON。
 */
async function post<T>(url: string, body: unknown, token?: string): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers["X-Ops-Token"] = token;
  const res = await fetch(BASE + url, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

/**
 * 通用 DELETE 请求；错误约定与 put 一致。
 *
 * @template T 期望的响应数据类型。
 * @param {string} url - 以 "/" 开头的接口路径（不含 /api 前缀）。
 * @param {string} token - 可选的写操作令牌。
 * @returns {Promise<T>} 解析后的响应 JSON。
 */
async function del<T>(url: string, token?: string): Promise<T> {
  const res = await fetch(BASE + url, {
    method: "DELETE",
    headers: token ? { "X-Ops-Token": token } : undefined,
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

/**
 * 拉取模块清单 manifest（含各模块的店铺、日期区间、SPU 数）。
 *
 * @returns {Promise<Manifest>} 模块清单。
 * @throws {Error} 接口非 2xx（常见于「还没跑过批处理」返回 404）。
 * @example
 * ```ts
 * const manifest = await fetchManifest();
 * manifest.modules[0]?.module_id; // "pop_spu_detail"
 * ```
 */
export function fetchManifest() {
  return get<Manifest>("/manifest");
}

/**
 * 模块分页明细的查询参数。
 */
export interface RowsQuery {
  /** 店铺名过滤；留空 = 全部店铺 */
  shop?: string;
  /** 区间起点 YYYY-MM-DD（与 end 构成范围） */
  start?: string;
  /** 区间终点 YYYY-MM-DD */
  end?: string;
  /** SPU 号 / 商品名称的模糊搜索词 */
  keyword?: string;
  /** 排序字段：指标 key 或 "spu" / "shop" */
  sort_by?: string;
  /** 排序方向 */
  sort_order?: "asc" | "desc";
  /** 页码，从 1 开始 */
  page: number;
  /** 每页条数，最大 500 */
  page_size: number;
}

/**
 * 拉取模块分页明细（店铺过滤 / 日期区间 / 关键词 / 排序 / 分页）。
 *
 * @param {string} moduleId - 模块标识，如 "pop_spu_detail"。
 * @param {RowsQuery} q - 查询参数；shop/start/end/keyword/sort_* 为可选，
 *      page 与 page_size 必填。
 * @returns {Promise<PagedRows>} 含 total 与当页 rows 的分页结果。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const paged = await fetchRows("pop_spu_detail", {
 *   start: "2026-09-18", end: "2026-09-24", sort_by: "amount", page: 1, page_size: 300,
 * });
 * paged.total; // 过滤后的总条数
 * ```
 */
export function fetchRows(moduleId: string, q: RowsQuery) {
  const params = new URLSearchParams();
  // 只把「有值」的可选参数拼进 query：空值拼进去会让后端把它当空字符串处理
  if (q.shop) params.set("shop", q.shop);
  if (q.start) params.set("start", q.start);
  if (q.end) params.set("end", q.end);
  if (q.keyword) params.set("keyword", q.keyword);
  if (q.sort_by) params.set("sort_by", q.sort_by);
  if (q.sort_order) params.set("sort_order", q.sort_order);
  params.set("page", String(q.page));
  params.set("page_size", String(q.page_size));
  return get<PagedRows>(`/module/${moduleId}/rows?${params.toString()}`);
}

/**
 * 区间汇总的查询参数（与 RowsQuery 的过滤子集同语义，无排序分页）。
 */
export interface AggregateQuery {
  /** 店铺名过滤；留空 = 全部店铺 */
  shop?: string;
  /** 区间起点 YYYY-MM-DD */
  start?: string;
  /** 区间终点 YYYY-MM-DD */
  end?: string;
  /** SPU 号 / 商品名称的模糊搜索词 */
  keyword?: string;
}

/**
 * 拉取区间汇总（模块页汇总面板：与 /rows 同过滤链，后端现算）。
 *
 * @param {string} moduleId - 模块标识，如 "pop_spu_detail"。
 * @param {AggregateQuery} q - 过滤参数；空值不拼进 URL（与 fetchRows 同约定）。
 * @returns {Promise<ModuleAggregate>} 区间汇总（total / days / counts / series / prev）。
 * @throws {Error} 接口非 2xx（空库 404 等）。
 * @example
 * ```ts
 * const agg = await fetchAggregate("pop_spu_detail", { start: "2026-09-18", end: "2026-09-30" });
 * agg.total.amount; // 区间成交金额总和
 * ```
 */
export function fetchAggregate(moduleId: string, q: AggregateQuery) {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.start) params.set("start", q.start);
  if (q.end) params.set("end", q.end);
  if (q.keyword) params.set("keyword", q.keyword);
  const qs = params.toString();
  return get<ModuleAggregate>(`/module/${moduleId}/aggregate${qs ? `?${qs}` : ""}`);
}

/**
 * 拉取模块汇总（图表用：店铺×日期趋势、TOP SPU、店铺汇总）。
 *
 * @param {string} moduleId - 模块标识。
 * @returns {Promise<ModuleSummary>} 模块汇总数据。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const summary = await fetchSummary("pop_spu_detail");
 * ```
 */
export function fetchSummary(moduleId: string) {
  return get<ModuleSummary>(`/module/${moduleId}/summary`);
}

/**
 * 拉取上次批处理运行状态（页面顶部「上次更新 / 是否成功」展示）。
 *
 * @returns {Promise<BatchStatus>} 批处理状态；从未跑过时 success 为 false。
 * @throws {Error} 接口非 2xx（正常情况下 /status 不会 404，缺文件会返回默认结构）。
 * @example
 * ```ts
 * const st = await fetchStatus();
 * st.success; // true / false
 * ```
 */
export function fetchStatus() {
  return get<BatchStatus>("/status");
}

/**
 * 单品分析的查询参数（均可选）。
 */
export interface SpuAnalysisQuery {
  /** 店铺名；留空 = 该 SPU 跨全部店铺合计 */
  shop?: string;
  /** 起始日期 YYYY-MM-DD；留空 = 数据最早日期 */
  start?: string;
  /** 截止日期 YYYY-MM-DD；留空 = 数据最新日期 */
  end?: string;
}

/**
 * 拉取单个 SPU 的分析数据（逐日指标 + 工作日/节假日对比 + 综合分析文案）。
 *
 * @param {string} moduleId - 模块标识。
 * @param {string} spu - SPU 编号。
 * @param {SpuAnalysisQuery} [q={}] - 可选的店铺与日期区间；留空表示全店铺全区间。
 * @returns {Promise<SpuAnalysis>} 单品分析结果。
 * @throws {Error} 接口非 2xx（常见于该 SPU 在所选区间内没有数据 -> 404）。
 * @example
 * ```ts
 * const a = await fetchSpuAnalysis("pop_spu_detail", "100123", {
 *   shop: "钻芯旗舰店", start: "2026-09-18", end: "2026-09-24",
 * });
 * a.daily.length; // 区间天数
 * ```
 */
export function fetchSpuAnalysis(moduleId: string, spu: string, q: SpuAnalysisQuery = {}) {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.start) params.set("start", q.start);
  if (q.end) params.set("end", q.end);
  const qs = params.toString();
  // 无查询参数时不要留下多余的 "?"，避免后端路由匹配出意外
  return get<SpuAnalysis>(`/module/${moduleId}/spu/${spu}/analysis${qs ? "?" + qs : ""}`);
}

/**
 * 手动触发后端重跑批处理（同步执行，耗时可能数十秒，完成后后端会清缓存）。
 *
 * @returns {Promise<BatchStatus>} 本次批处理结果（success / message / 耗时）。
 * @throws {Error} 接口非 2xx；注意批处理本身失败时返回的是 success=false 的
 *      BatchStatus（HTTP 仍为 200），只有网络/服务异常才会走这里。
 * @example
 * ```ts
 * const st = await postRefresh();
 * if (!st.success) alert(st.message);
 * ```
 */
export async function postRefresh(): Promise<BatchStatus> {
  const res = await fetch(`${BASE}/refresh`, { method: "POST" });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as BatchStatus;
}

/**
 * 手动触发**库存数据**刷新（重跑库存摄入 + 缩略图 + 快照淘汰）。
 *
 * @remarks
 * 与 {@link postRefresh} 的区别：后者重跑整条批处理（含 POP 明细摄入，数十秒）；
 * 本接口只跑库存链路那四步，耗时秒级，**不碰单品数据**。
 * 同步执行——调用方需自己处理等待期（按钮禁用 + 状态提示）。
 *
 * @param apply - 是否请求**真删**旧快照（true → 后端第 4 步可真删；false → 恒
 *   dry-run 只出清单）。⚠️ 默认 **false**：不可逆授权不该藏在默认值里，调用方必须
 *   显式传 true 才生效（ADR-0028）。后端还有第二道闸门：环境变量
 *   `JD_INVENTORY_RETENTION` 不是 dry-run/on 时（如 off 或拼错），整个淘汰步骤跳过。
 * @returns {Promise<InventoryRefreshResult>} 刷新结果（是否更新 / 行数 / 耗时 / 逐步骤明细）。
 * @throws {Error} 接口非 2xx。**503** 表示已有刷新在执行中（重复点击）；
 *      摄入失败时后端返回 HTTP 200 + `ok:false` + `error`，由调用方判断。
 * @example
 * ```ts
 * const r = await postInventoryRefresh(true);
 * if (!r.ok) showError(r.error);
 * ```
 */
export async function postInventoryRefresh(
  apply: boolean = false,
): Promise<InventoryRefreshResult> {
  const res = await fetch(`${BASE}/inventory/refresh?apply=${apply}`, {
    method: "POST",
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as InventoryRefreshResult;
}

/**
 * 导出 xlsx 时单个指标的口径描述（与后端 ExportMetricSpec 对齐）。
 */
export interface ExportMetricAgg {
  /** "sum" 直接求和；"ratio" 先分别累加分子分母再相除 */
  kind: "sum" | "ratio";
  /** ratio 类型的分子指标 key */
  num?: string;
  /** ratio 类型的分母指标 key */
  den?: string;
}

/**
 * 导出 xlsx 时单个指标的定义（key + 中文标题 + 口径）。
 */
export interface ExportMetricSpec {
  /** 指标 key，需与后端 MetricRecord 字段名一致 */
  key: string;
  /** 中文展示名（导出表头） */
  title: string;
  /** 区间汇总口径 */
  agg: ExportMetricAgg;
}

/**
 * 导出 xlsx 的请求体：过滤条件 + 要导出的指标清单。
 */
export interface ExportPayload {
  /** 店铺名过滤；留空 = 全部店铺 */
  shop?: string;
  /** 区间起点 YYYY-MM-DD；留空 = 不限 */
  start?: string;
  /** 区间终点 YYYY-MM-DD；留空 = 不限 */
  end?: string;
  /** SPU 号 / 商品名称模糊搜索词；留空 = 不搜索 */
  keyword?: string;
  /** 排序字段：指标 key 或 "spu" / "shop" */
  sort_by?: string;
  /** 排序方向 */
  sort_order?: "asc" | "desc";
  /** 有序指标清单（来自 METRICS 唯一事实来源） */
  metrics: ExportMetricSpec[];
}

/**
 * 触发后端导出当前筛选条件的数据为 xlsx，返回文件 Blob。
 *
 * 后端按「后端全量」生成（不受前端无限滚动分页影响），返回 xlsx 二进制流；
 * 前端拿 Blob 后用 <a download> 触发下载（文件名在前端拼，见调用方）。
 *
 * @param {string} moduleId - 模块标识。
 * @param {ExportPayload} body - 过滤条件 + 指标清单。
 * @returns {Promise<Blob>} xlsx 文件 Blob。
 * @throws {Error} 接口非 2xx（如所选范围无数据 -> 404）。
 * @example
 * ```ts
 * const blob = await exportModuleXlsx("pop_spu_detail", { metrics: [...] });
 * ```
 */
export async function exportModuleXlsx(moduleId: string, body: ExportPayload): Promise<Blob> {
  const res = await fetch(`${BASE}/module/${moduleId}/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.blob();
}

// ====================== 库存管理模块 ======================

/**
 * 拉取库存模块元信息（指标清单 + 城市/店铺/日期列表）。
 *
 * @returns {Promise<InventoryMeta>} 首屏元信息；指标清单驱动矩阵列与勾选面板。
 * @throws {Error} 接口非 2xx（库存库尚未摄入时可能 500）。
 * @example
 * ```ts
 * const meta = await fetchInventoryMeta();
 * meta.cities; // ["北京", "武汉", ...]
 * ```
 */
export function fetchInventoryMeta(): Promise<InventoryMeta> {
  return get<InventoryMeta>("/inventory/meta");
}

/**
 * 拉取库存分页明细（店铺 / 日期 / 关键词 / 信息列筛选 / 排序 / 分页）。后端返回全列 dict，前端投影成矩阵。
 *
 * @remarks
 * 排序参数作用于**全部行**（后端先排序再分页），传 sort_by 即可跨页排序，
 * 而不是在当页 50 条内部排。
 *
 * @param {InventoryRowsQuery} q - 查询参数；shop/date/keyword/category/seller/shelf_status/sort_by/sort_order 可选，page/page_size 必填。
 * @returns {Promise<InventoryPagedRows>} 含 total、当页 rows、totals（指标合计）、city_totals（每城合计）。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const p = await fetchInventoryRows({ shop: "家配", date: "2026-10-18", page: 1, page_size: 50 });
 * p.total;          // 过滤后总行数
 * p.city_totals["city_stock"]; // 8 城现货库存合计数组
 * // 按现货库存合计降序取第 2 页（排序跨全量数据）
 * const q = await fetchInventoryRows({ sort_by: "city_stock", sort_order: "desc", page: 2, page_size: 50 });
 * ```
 */
export function fetchInventoryRows(q: InventoryRowsQuery): Promise<InventoryPagedRows> {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.date) params.set("date", q.date);
  if (q.keyword) params.set("keyword", q.keyword);
  // 多选筛选：后端按逗号分隔解析（category / seller / shelf_status）
  if (q.category?.length) params.set("category", q.category.join(","));
  if (q.seller?.length) params.set("seller", q.seller.join(","));
  if (q.shelf_status?.length) params.set("shelf_status", q.shelf_status.join(","));
  // 排序：指标 key + 方向，缺省 desc
  if (q.sort_by) {
    params.set("sort_by", q.sort_by);
    params.set("sort_order", q.sort_order ?? "desc");
  }
  params.set("page", String(q.page));
  params.set("page_size", String(q.page_size));
  return get<InventoryPagedRows>(`/inventory/rows?${params.toString()}`);
}

/**
 * 构建库存矩阵导出的 URL（GET，供 `<a href>` 浏览器原生下载，与补货导出同一套路）。
 *
 * @remarks
 * - 筛选 / 排序参数与 `fetchInventoryRows` 同口径，导出的是当前筛选下的**全量**行
 *   （不受分页影响）；`metrics` 即「指标配置」勾选的指标 key，决定导出的指标列。
 * - 文件名由后端 `Content-Disposition` 决定（前端不必猜最新快照日期）；
 *   失败时后端也返回附件（错误说明 txt），浏览器只会下载、不会导航走页面。
 *
 * @param {object} q - 查询参数；metrics 必填（空数组 = 只用后端默认勾选）。
 * @returns {string} 完整的导出 URL（含 /api 前缀与查询串）。
 * @example
 * ```ts
 * const url = inventoryMatrixExportUrl({
 *   shop: "家配", date: "2026-10-18", keyword: "滤芯",
 *   sort_by: "city_stock", sort_order: "desc",
 *   metrics: ["city_stock", "nat_slow"],
 * });
 * const a = document.createElement("a");
 * a.href = url; a.click(); // 触发原生下载
 * ```
 */
export function inventoryMatrixExportUrl(q: {
  shop?: string;
  date?: string;
  keyword?: string;
  category?: string[];
  seller?: string[];
  shelf_status?: string[];
  sort_by?: string;
  sort_order?: "asc" | "desc";
  metrics: string[];
}): string {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.date) params.set("date", q.date);
  if (q.keyword) params.set("keyword", q.keyword);
  // 多选筛选：后端按逗号分隔解析（与 fetchInventoryRows 一致）
  if (q.category?.length) params.set("category", q.category.join(","));
  if (q.seller?.length) params.set("seller", q.seller.join(","));
  if (q.shelf_status?.length) params.set("shelf_status", q.shelf_status.join(","));
  if (q.sort_by) {
    params.set("sort_by", q.sort_by);
    params.set("sort_order", q.sort_order ?? "desc");
  }
  if (q.metrics.length) params.set("metrics", q.metrics.join(","));
  return `${BASE}/inventory/matrix/export?${params.toString()}`;
}

/**
 * 拉取库存 KPI 聚合（供顶部卡片）。
 *
 * @param {string} [shop] - 店铺过滤；留空 = 全部店铺。
 * @param {string} [date] - 快照日期；留空 = 每店各自最新（ADR-0015 per-shop 口径）。
 * @returns {Promise<InventorySummary>} KPI 聚合。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const s = await fetchInventorySummary("家配", "2026-10-18");
 * s.stock; // 现货库存总量
 * ```
 */
export function fetchInventorySummary(shop?: string, date?: string): Promise<InventorySummary> {
  const params = new URLSearchParams();
  if (shop) params.set("shop", shop);
  if (date) params.set("date", date);
  return get<InventorySummary>(`/inventory/summary?${params.toString()}`);
}

/**
 * 拉取全城市滞销聚合（不限于 8 城）：城市 → 滞销件数，降序。
 *
 * @param {string} [shop] - 店铺过滤；留空 = 全部店铺。
 * @param {string} [date] - 快照日期；留空 = 每店各自最新（ADR-0015 per-shop 口径）。
 * @returns {Promise<InventorySlowCity[]>} 每城一项，core=true 为 8 城白名单。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const cities = await fetchInventorySlowCities("家配", "2026-10-18");
 * cities[0]; // { city: "上海", units: 1424, core: true }
 * ```
 */
export function fetchInventorySlowCities(
  shop?: string,
  date?: string,
): Promise<InventorySlowCity[]> {
  const params = new URLSearchParams();
  if (shop) params.set("shop", shop);
  if (date) params.set("date", date);
  return get<{ cities: InventorySlowCity[] }>(`/inventory/slow-cities?${params.toString()}`)
    .then((r) => r.cities);
}

/**
 * 拉取结构分布（概览卡数据源）：SKU 覆盖 / 上下柜 / 三级类目 / 销售员四维度。
 *
 * @param {InventoryRowsQuery} [q] - 与明细一致的筛选条件（shop / date / keyword）。
 * @returns {Promise<InventoryDistributions>} 四维度 + 店铺拆分。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const d = await fetchInventoryDistributions({ shop: "家配", date: "2026-10-19" });
 * d.sku.total;            // 201
 * d.category.items[0].by_shop; // { 家配: 89, 医拜: 0, 卡求: 0 }
 * ```
 */
export function fetchInventoryDistributions(
  q: Pick<InventoryRowsQuery, "shop" | "date" | "keyword"> = {},
): Promise<InventoryDistributions> {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.date) params.set("date", q.date);
  if (q.keyword) params.set("keyword", q.keyword);
  return get<InventoryDistributions>(`/inventory/distributions?${params.toString()}`);
}

/**
 * 拉取 8 城预警汇总（每城阈值、红/黄/绿计数、建议补货合计）。
 *
 * @param {string} [shop] - 店铺过滤；留空 = 全部店铺。
 * @param {string} [date] - 快照日期；留空 = 每店各自最新（ADR-0015 per-shop 口径）。
 * @returns {Promise<InventoryAlertsSummary>} 8 城汇总（cities 顺序与 meta.cities 一致）。
 * @throws {Error} 接口非 2xx。
 */
export function fetchInventoryAlerts(shop?: string, date?: string): Promise<InventoryAlertsSummary> {
  const params = new URLSearchParams();
  if (shop) params.set("shop", shop);
  if (date) params.set("date", date);
  return get<InventoryAlertsSummary>(`/inventory/alerts/summary?${params.toString()}`);
}

/**
 * 批量保存城市阈值（UPSERT，持久化到 SQLite；负数按 0 = 不检测）。
 *
 * @param {Record<string, number>} thresholds - 城市码 → 阈值，只提交要改的城市即可。
 * @returns {Promise<{ ok: boolean; thresholds: Record<string, number> }>} 规范化后的全量阈值。
 * @throws {Error} 接口非 2xx（422 = 未包含任何合法城市码）。
 */
export function putAlertThresholds(
  thresholds: Record<string, number>,
): Promise<{ ok: boolean; thresholds: Record<string, number> }> {
  return put("/inventory/alerts/thresholds", { thresholds });
}

/**
 * 拉取补货建议清单（一次返回两种装配：平铺长表 rows + 城市分组 groups）。
 *
 * @remarks
 * 城市视图与 SKU 视图是**同一份计算**的两种装配（后端 `_restock_payload`），
 * 一次取全后前端本地切换视图，不再为切换重发请求
 * （2026-10-28 方案 A：实测重算占整请求耗时 100%，切一次白等 ~228ms）。
 *
 * @param {object} [q] - 查询与算法参数。
 * @param {string} [q.shop] - 店铺过滤；留空 = 全部店铺。
 * @param {string} [q.date] - 快照日期；留空 = 每店各自最新（ADR-0015 per-shop 口径）。
 * @param {string} [q.keyword] - 关键词（SKU / 商品名称 / SPU）；留空 = 不过滤。口径与矩阵表一致。
 * @param {RestockParams} [q.params] - 算法参数（days/safety/window）；非法值由后端夹回默认。
 * @returns {Promise<RestockListResponse>} 长表 + 城市分组 + 参数回显 + 总计。
 * @throws {Error} 接口非 2xx。
 */
export function fetchRestockList(
  q: {
    shop?: string;
    date?: string;
    keyword?: string;
    params?: Partial<RestockParams>;
  } = {},
): Promise<RestockListResponse> {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.date) params.set("date", q.date);
  if (q.keyword) params.set("keyword", q.keyword);
  const p = q.params ?? {};
  if (p.days !== undefined) params.set("days", String(p.days));
  if (p.safety !== undefined) params.set("safety", String(p.safety));
  if (p.window !== undefined) params.set("window", String(p.window));
  return get<RestockListResponse>(`/inventory/restock?${params.toString()}`);
}

// ====================== POP 店铺库存模块 ======================

/**
 * 拉取 POP 库存元信息（固定 7 城 + 店铺/日期列表 + data_through）。
 *
 * @returns {Promise<PopInventoryMeta>} 首屏元信息。
 * @throws {Error} 接口非 2xx（POP 库尚未摄入时可能 500）。
 * @example
 * ```ts
 * const meta = await fetchPopInventoryMeta();
 * meta.cities; // ["北京", "成都", "绍兴", "沈阳", "武汉", "西安", "肇庆"]
 * ```
 */
export function fetchPopInventoryMeta(): Promise<PopInventoryMeta> {
  return get<PopInventoryMeta>("/inventory-pop/meta");
}

/**
 * 拉取 POP 库存 KPI 聚合（供顶部卡片）。
 *
 * @returns {Promise<PopInventorySummary>} KPI 聚合。
 * @throws {Error} 接口非 2xx。
 */
export function fetchPopInventorySummary(): Promise<PopInventorySummary> {
  return get<PopInventorySummary>("/inventory-pop/summary");
}

/**
 * 拉取 POP 覆盖矩阵（SKU × 7 城，缺货补 0；数据量小、一次全量，不分页）。
 *
 * @param {string} [shop] - 店铺过滤；留空 = 全部店铺。
 * @param {string} [keyword] - SKU / 商品名称 / 店铺 模糊搜索。
 * @returns {Promise<PopRowsResponse>} 全量 SKU 行（固定 7 城）。
 * @throws {Error} 接口非 2xx。
 */
export function fetchPopInventoryMatrix(shop?: string, keyword?: string): Promise<PopRowsResponse> {
  const params = new URLSearchParams();
  if (shop) params.set("shop", shop);
  if (keyword) params.set("keyword", keyword);
  return get<PopRowsResponse>(`/inventory-pop/matrix?${params.toString()}`);
}

/**
 * 拉取 POP SKU 明细（以 SKU 为单位分页；每行携带固定 7 城库存与图片）。
 *
 * @param {object} q - 查询参数；shop/keyword/sort_by/sort_order 可选，page/page_size 必填。
 * @returns {Promise<PopRowsResponse>} 当页 SKU 行。
 * @throws {Error} 接口非 2xx。
 */
export function fetchPopInventoryRows(q: {
  shop?: string;
  keyword?: string;
  sort_by?: "stock" | "available";
  sort_order?: "asc" | "desc";
  page: number;
  page_size: number;
}): Promise<PopRowsResponse> {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.keyword) params.set("keyword", q.keyword);
  if (q.sort_by) {
    params.set("sort_by", q.sort_by);
    params.set("sort_order", q.sort_order ?? "desc");
  }
  params.set("page", String(q.page));
  params.set("page_size", String(q.page_size));
  return get<PopRowsResponse>(`/inventory-pop/rows?${params.toString()}`);
}

/**
 * 手动刷新 POP 库存（重跑 POP 摄入 + SKU 缩略图；不碰自营、无删除语义）。
 *
 * @returns {Promise<PopInventoryRefreshResult>} 刷新结果。
 * @throws {Error} 接口非 2xx。**503** 表示已有刷新在执行中（重复点击）；
 *      摄入失败时后端返回 HTTP 200 + `ok:false` + `error`，由调用方判断。
 */
export async function postPopInventoryRefresh(): Promise<PopInventoryRefreshResult> {
  const res = await fetch(`${BASE}/inventory-pop/refresh`, { method: "POST" });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return (await res.json()) as PopInventoryRefreshResult;
}

/**
 * 导出 POP 库存为 xlsx（两个 sheet：「按SKU」与「按城市」+ 商品图嵌入）。
 *
 * 导出**与页面当前筛选/排序同口径、但不分页**（是当前筛选下的全量 SKU）。
 * 表格结构与自营库存矩阵导出一致（表头/字段/列序/数据格式同款），见 ADR-0032。
 *
 * @param {object} q - 查询参数；shop/keyword/sort_by/sort_order 可选，date 省略=最新快照。
 * @returns {Promise<Blob>} xlsx 文件 Blob。
 * @throws {Error} 非 2xx。**404** = 无可导出数据（库内无快照，或当前筛选无匹配）；
 *      400 = date 格式非法；500 = 服务端生成失败。message 形如
 *      `404 {"detail":"..."}`，由 `popExportErrorMessage` 反解析成可读文案。
 * @example
 * ```ts
 * const blob = await exportPopInventoryXlsx({ shop: "钻芯旗舰店" });
 * ```
 */
export async function exportPopInventoryXlsx(q: {
  shop?: string;
  date?: string;
  keyword?: string;
  sort_by?: "stock" | "available";
  sort_order?: "asc" | "desc";
}): Promise<Blob> {
  const params = new URLSearchParams();
  if (q.shop) params.set("shop", q.shop);
  if (q.date) params.set("date", q.date);
  if (q.keyword) params.set("keyword", q.keyword);
  if (q.sort_by) {
    params.set("sort_by", q.sort_by);
    params.set("sort_order", q.sort_order ?? "desc");
  }
  const res = await fetch(`${BASE}/inventory-pop/export?${params.toString()}`);
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.blob();
}

/**
 * 拉取 POP 7 城阈值汇总（每城阈值；POP 无销速/在途，故无红黄绿计数与补货合计）。
 *
 * @returns {Promise<PopAlertsSummary>} 7 城阈值（cities 顺序与 meta.cities 一致）。
 * @throws {Error} 接口非 2xx。
 */
export function fetchPopInventoryAlerts(): Promise<PopAlertsSummary> {
  return get<PopAlertsSummary>("/inventory-pop/alerts/summary");
}

/**
 * 批量保存 POP 城市阈值（UPSERT，持久化到 SQLite；负数按 0 = 不检测）。
 *
 * @param {Record<string, number>} thresholds - 城市码 → 阈值，只提交要改的城市即可。
 * @returns {Promise<{ ok: boolean; thresholds: Record<string, number> }>} 规范化后的全量阈值。
 * @throws {Error} 接口非 2xx（422 = 未包含任何合法城市码）。
 */
export function putPopAlertThresholds(
  thresholds: Record<string, number>,
): Promise<{ ok: boolean; thresholds: Record<string, number> }> {
  return put("/inventory-pop/alerts/thresholds", { thresholds });
}

// ====================== AI 对话（/api/chat）======================

/** AI 配置视图（后端只回掩码，明文 key 永不出服务端——ADR-0017）。 */
export interface ChatConfig {
  /** 是否已配置可用的 API Key */
  configured: boolean;
  /** key 掩码（形如 tk-a1b2…c3d4）；未配置为 null */
  key_mask: string | null;
  /** 生效的 DeepSeek 兼容端点（迁移性：云端可换网关） */
  base_url: string;
  /** 默认模型（deepseek-chat / deepseek-reasoner） */
  model: string;
  /** 模型目录（事实来源：后端 chat_service.MODEL_CATALOG，驱动切换器与降级提示） */
  models: ChatModelInfo[];
}

/** 模型目录条目：id / 展示名 / 是否支持查询工具（不支持时 UI 显示"不查库"提示）。 */
export interface ChatModelInfo {
  id: string;
  label: string;
  tools_supported: boolean;
}

/** 对话消息（多轮上下文；system 由后端注入，前端只传 user / assistant）。 */
export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

/** 溯源记录：AI 回答依据的一次查询工具调用（CONTEXT.md「溯源」）。 */
export interface ProvenanceCall {
  /** 查询工具名（如 pop_rows / inventory_restock） */
  tool: string;
  /** 模型传的参数 */
  args: unknown;
  /** 工具返回结果的截断预览（300 字） */
  result_preview: string;
}

/**
 * 拉取 AI 配置（掩码视图）。
 *
 * @returns {Promise<ChatConfig>} 当前生效配置。
 * @throws {Error} 接口非 2xx。
 */
export function fetchChatConfig(): Promise<ChatConfig> {
  return get<ChatConfig>("/chat/config");
}

/**
 * 保存 AI 配置（面板设置弹层调用）。
 *
 * @remarks
 * 约定与后端一致：省略的键不改；空串 = 清除该键（回退环境变量）。
 *
 * @param {object} body 只提交要改的键。
 * @returns {Promise<ChatConfig>} 保存后的生效配置（掩码视图）。
 * @throws {Error} 接口非 2xx。
 */
export function putChatConfig(body: {
  api_key?: string;
  base_url?: string;
  model?: string;
}): Promise<ChatConfig> {
  return put<ChatConfig>("/chat/config", body);
}

/**
 * AI 对话 SSE 流式请求：边收边回调，不抛业务错误（错误统一走 onError）。
 *
 * @remarks
 * 帧协议：tool_call（模型决定查数，UI 显示"正在查询…"）→ delta（文本增量）
 * → done（markdown 原文 + 渲染后 HTML + 溯源 provenance）；
 * 未配 key / 非法模型等请求级错误由 HTTP 状态码给出（400/422），本函数
 * 解析 detail 后转 onError；上游错误在流内以 error 帧到达，同样转 onError。
 * 流结束但既无 done 也无 error（网络中断）时补一条 onError。
 *
 * @param {object} body 请求体：当前对话的最近若干轮消息 + 可选模型。
 * @param {object} cb 回调集合。
 * @param {(name: string, args: unknown) => void} [cb.onToolCall] 模型发起一次查询工具调用。
 * @param {(text: string) => void} cb.onDelta 收到一段文本增量。
 * @param {(markdown: string, html: string, provenance: ProvenanceCall[]) => void} cb.onDone 回答完成。
 * @param {(message: string) => void} cb.onError 面向用户的错误信息。
 * @param {AbortSignal} [signal] 取消信号（「停止」按钮）：abort 后断开 SSE 连接
 *   （后端随之感知断连、终止上游生成），本函数静默 resolve，不走 onError。
 * @returns {Promise<void>} 流结束时 resolve（结果已通过回调交付）。
 */
export async function streamChat(
  body: { messages: ChatMessage[]; model?: string },
  cb: {
    onToolCall?: (name: string, args: unknown) => void;
    onDelta: (text: string) => void;
    onDone: (markdown: string, html: string, provenance: ProvenanceCall[]) => void;
    onError: (message: string) => void;
  },
  signal?: AbortSignal,
): Promise<void> {
  // 用户主动停止（AbortError）与网络故障分开：前者静默返回，半截文本由调用方处置
  const isAbort = (e: unknown): boolean =>
    e instanceof DOMException && e.name === "AbortError";
  let res: Response;
  try {
    res = await fetch(`${BASE}/chat/completions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  } catch (e) {
    if (isAbort(e)) return;
    throw e;
  }
  if (!res.ok) {
    // 400/422 的 detail 是后端写好的用户引导文案，优先展示
    const text = await res.text();
    try {
      const detail = JSON.parse(text)?.detail;
      if (typeof detail === "string") {
        cb.onError(detail);
        return;
      }
    } catch {
      /* 非 JSON 错误体，走原始文本 */
    }
    cb.onError(`${res.status} ${text}`);
    return;
  }
  const reader = res.body?.getReader();
  if (!reader) {
    cb.onError("当前浏览器不支持流式读取");
    return;
  }
  const decoder = new TextDecoder();
  let buffer = "";
  let sawDone = false;
  let sawError = false;
  for (;;) {
    let chunk: { done: boolean; value?: Uint8Array };
    try {
      chunk = await reader.read();
    } catch (e) {
      if (isAbort(e)) return;
      throw e;
    }
    if (chunk.done) break;
    const value = chunk.value;
    // stream: true —— 多字节 UTF-8 字符可能被网络分块劈开，解码器跨段拼接
    buffer += decoder.decode(value, { stream: true });
    const { frames, rest } = splitSseFrames(buffer);
    buffer = rest;
    for (const f of frames) {
      const payload = parseSseFrame(f);
      if (!payload) continue;
      if (payload.type === "tool_call") {
        cb.onToolCall?.(String(payload.name ?? ""), payload.args ?? {});
      } else if (payload.type === "delta" && typeof payload.text === "string") {
        cb.onDelta(payload.text);
      } else if (payload.type === "done") {
        sawDone = true;
        const provenance = Array.isArray(payload.provenance)
          ? (payload.provenance as ProvenanceCall[])
          : [];
        cb.onDone(String(payload.markdown ?? ""), String(payload.html ?? ""), provenance);
      } else if (payload.type === "error") {
        sawError = true;
        cb.onError(String(payload.message ?? "未知错误"));
      }
    }
  }
  // 兜底：abort 竞态下流"正常结束"但无 done/error 帧，也不算连接中断
  if (!sawDone && !sawError && !signal?.aborted) {
    cb.onError("连接中断，请重试");
  }
}

/**
 * 导出一条 AI 回答为报告文件（HTML 内嵌样式 / Word 真 docx，ADR-0018）。
 *
 * @remarks
 * 与现有 xlsx 导出同款交互：返回 Blob 由调用方用 `<a download>` 触发下载；
 * 每条 AI 回答都可导出，不做"是否报告"的判断（spec Q11）。
 *
 * @param {"html" | "docx"} format 目标格式。
 * @param {string} markdown AI 回答的 markdown 原文。
 * @param {string} title 文档标题（同时用作下载文件名主干）。
 * @returns {Promise<Blob>} 文件内容。
 * @throws {Error} 接口非 2xx。
 * @example
 * ```ts
 * const blob = await exportChatReport("docx", md, "周销售分析");
 * ```
 */
export async function exportChatReport(
  format: "html" | "docx",
  markdown: string,
  title: string,
): Promise<Blob> {
  const res = await fetch(`${BASE}/chat/export/${format}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ markdown, title }),
  });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.blob();
}

/**
 * 拉取店铺运营指标字典（/api/ops-daily/meta）。
 *
 * @remarks
 * 字典是列与公式的唯一来源；前端不写死列数。signal 用于路由离开时取消请求。
 *
 * @param signal - 可选的取消信号。
 * @returns 指标字典、数据起止日期与可筛选项。
 * @throws {Error} 接口非 2xx 或网络中断。
 * @example
 * ```ts
 * const meta = await fetchOpsDailyMeta();
 * meta.metrics.length; // 24
 * ```
 */
export function fetchOpsDailyMeta(signal?: AbortSignal): Promise<OpsDailyMeta> {
  return get<OpsDailyMeta>("/ops-daily/meta", signal);
}

/**
 * 拉取店铺运营数据（/api/ops-daily/data）。
 *
 * @remarks
 * 默认每页 PAGE_SIZE 行（性能契约 §4.1）。导出时由调用方指定
 * page / page_size 分批拉取，⛔ 不用 all=true 一次性拉全量 JSON。
 *
 * @param q - 查询参数（from / to 必填）。
 * @param signal - 可选的取消信号，筛选变化时用于丢弃旧请求。
 * @returns 当页行 + 整体聚合（KPI 卡）+ 月度趋势点（方案 C 图表）+ 总数。
 * @throws {Error} 接口非 2xx 或网络中断。
 * @example
 * ```ts
 * const d = await fetchOpsDailyData({ from: "2026-08-01", to: "2026-10-31" });
 * d.rows.length; // 50
 * ```
 */
export function fetchOpsDailyData(q: OpsQuery, signal?: AbortSignal): Promise<OpsDailyData> {
  const params = queryString({ ...q, page_size: q.page_size ?? PAGE_SIZE });
  return get<OpsDailyData>(`/ops-daily/data?${params}`, signal);
}

/** 运营数据导出结果：xlsx 内容 + 后端回显的导出规模。 */
export interface OpsExportFile {
  blob: Blob;
  /** 导出行数（后端筛选全量，不受分页影响）。 */
  rows: number;
  /** 导出指标列数（不含日期 / 店铺 / 类型三列）。 */
  columns: number;
}

/**
 * 导出运营数据为与页面指标矩阵同构的 xlsx（/api/ops-daily/export）。
 *
 * @remarks
 * 服务端 openpyxl 生成（ADR-0029）：双层分组表头 + 单位 + 千分位数字格式，
 * 与页面表格同一份列序。`layout` 是 `visibleGroups` 的序列化结果
 * （见 `buildOpsExportLayout`）；返回 Blob 由调用方 `<a download>` 触发下载。
 *
 * @param q - 日期闭区间、分组布局 JSON、可选店铺 / 类型筛选。
 * @returns xlsx Blob 与后端回显的行数 / 列数。
 * @throws {Error} 非 2xx（400 日期或 layout 非法 / 503 表不可用）。
 * @example
 * ```ts
 * const file = await exportOpsDailyXlsx({
 *   from: "2026-10-01", to: "2026-10-31",
 *   layout: buildOpsExportLayout(visibleGroups.value),
 * });
 * file.blob; file.rows; file.columns;
 * ```
 */
export async function exportOpsDailyXlsx(q: {
  from: string;
  to: string;
  layout: string;
  shop?: string;
  shop_type?: string;
}): Promise<OpsExportFile> {
  const params = new URLSearchParams({ from: q.from, to: q.to, layout: q.layout });
  if (q.shop) params.set("shop", q.shop);
  if (q.shop_type) params.set("shop_type", q.shop_type);
  const res = await fetch(`${BASE}/ops-daily/export?${params.toString()}`);
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return {
    blob: await res.blob(),
    rows: Number(res.headers.get("X-Export-Rows") ?? 0),
    columns: Number(res.headers.get("X-Export-Columns") ?? 0),
  };
}

/**
 * 手动刷新运营数据（`POST /api/ops-daily/refresh`）。
 *
 * @remarks 后端重读月报目录（`ResourceData/店铺日常运营数据/*.json`）与日报目录
 * （`ResourceData/*-*-*店铺日常运营数据.json`）并幂等导入，**不跑 POP / 库存链路**。
 * 前端拿到结果后必须重拉 `/meta` 与当前视图数据（数据上界、行数都会变）。
 * ⚠️ 并发刷新时后端回 503（"正在刷新中"），由调用方按错误提示处理。
 *
 * @returns 刷新摘要（ok / reason / changed / data_through 等）。
 * @example
 * ```ts
 * const r = await postOpsDailyRefresh();
 * if (!r.ok) showError(r.error);
 * ```
 */
export function postOpsDailyRefresh(): Promise<OpsDailyRefreshResult> {
  return post<OpsDailyRefreshResult>("/ops-daily/refresh", {});
}

// ============================================================
// 运营数据写操作（ADR-0022）：一次密码 + 原子列增删改 + 变更号轮询
// ============================================================

/**
 * 读取本会话的写操作令牌。
 *
 * @remarks 存 sessionStorage（⛔ 不用 localStorage）：关标签页即失效，
 * 符合「验证一次密码」；隐私模式下 sessionStorage 可能抛异常，降级为空串。
 */
export function getOpsToken(): string {
  try {
    return sessionStorage.getItem(OPS_TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

/**
 * 保存写操作令牌与服务端签发的有效期；存储不可用时静默降级
 * （随后写请求会收到 401 并重新弹密码）。
 *
 * @remarks TTL 与令牌一起存：下次打开弹层不用重新认证也能回显「有效 5 小时」，
 * 且 ⛔ 不在前端写死时长（它由服务端 `.env` 配置，随时可改）。
 */
export function setOpsToken(token: string, ttlSeconds?: number): void {
  try {
    sessionStorage.setItem(OPS_TOKEN_KEY, token);
    if (Number.isFinite(ttlSeconds) && (ttlSeconds ?? 0) > 0) {
      sessionStorage.setItem(OPS_TOKEN_TTL_KEY, String(Math.floor(ttlSeconds as number)));
    }
  } catch {
    /* 隐私模式：不阻断页面，写操作会要求重新输入 */
  }
}

/** 读取本会话令牌的有效期（秒）；没有或值非法返回 null。 */
export function getOpsTokenTtl(): number | null {
  try {
    const raw = sessionStorage.getItem(OPS_TOKEN_TTL_KEY);
    const n = Number(raw);
    return Number.isFinite(n) && n > 0 ? Math.floor(n) : null;
  } catch {
    return null;
  }
}

/** 清除写操作令牌与其有效期（401 / 用户主动退出编辑时调用）。 */
export function clearOpsToken(): void {
  try {
    sessionStorage.removeItem(OPS_TOKEN_KEY);
    sessionStorage.removeItem(OPS_TOKEN_TTL_KEY);
  } catch {
    /* 同上 */
  }
}

/** 用密码换短期签名令牌（POST /api/ops-daily/auth）。 */
export function authOpsDaily(password: string): Promise<OpsAuthResult> {
  return post<OpsAuthResult>("/ops-daily/auth", { password });
}

/**
 * 拉取全局变更号（GET /api/ops-daily/revision，公开）。
 *
 * @remarks 前端每 OPS_POLL_MS 轮询它；变大说明「别人改过」，触发重拉。
 * 失败时调用方应静默重试，⛔ 不要把网络抖动变成整页错误态。
 */
export function fetchOpsDailyRevision(signal?: AbortSignal): Promise<OpsRevision> {
  return get<OpsRevision>("/ops-daily/revision", signal);
}

/** 新增一行（只提交变化的原子指标 + 打开弹层时的变更号）。 */
export function createOpsDailyRow(payload: OpsWritePayload): Promise<OpsWriteResult> {
  return post<OpsWriteResult>("/ops-daily/rows", payload, getOpsToken());
}

/** 修改一行的原子指标。 */
export function updateOpsDailyRow(
  id: number,
  payload: OpsWritePayload,
): Promise<OpsWriteResult> {
  return put<OpsWriteResult>(`/ops-daily/rows/${id}`, payload, getOpsToken());
}

/** 删除一行（后端会写墓碑，防止下次导入复活）。 */
export function deleteOpsDailyRow(
  id: number,
  baseRevision: number,
): Promise<OpsWriteResult> {
  return del<OpsWriteResult>(
    `/ops-daily/rows/${id}?base_revision=${baseRevision}`,
    getOpsToken(),
  );
}

// ============================================================
// 刷单数据（/brush-order）：只读四端点 + 写三端点（工单 02 / 05 的前端侧）
// ============================================================


/**
 * 只读接段的公共参数串（含默认每页行数）。
 *
 * @remarks `page_size` 缺省时补 50：后端也会补，但前端补一次，
 * `/data` 的 URL 与实际生效值一致，便于把链接直接发给同事复现同一屏。
 *
 * @param q - 查询参数。
 * @returns URL 查询串。
 * @example
 * ```ts
 * brushQuery({ start: "2026-11-23", group: "date", page: 1 }); // "start=2026-11-23&group=date&page=1&page_size=50"
 * ```
 */
function brushQuery(q: BrushQuery): string {
  return buildBrushQuery({ ...q, page_size: q.page_size ?? 50 });
}

/**
 * 拉取刷单元信息（`/api/brush-order/meta`）：店铺清单、数据起止、告警计数。
 *
 * @remarks 本页日期控件的 min/max、店铺下拉、警示条计数全部由它驱动，
 * ⛔ 不写死月份清单（新月份入库后自动出现）。
 *
 * @param signal - 可选取消信号（路由离开 / 筛选变化时丢弃旧请求）。
 * @returns 元信息。
 * @throws {Error} 非 2xx 或网络中断。
 * @example
 * ```ts
 * const meta = await fetchBrushMeta();
 * meta.data_through; // "2026-11-23"
 * ```
 */
export function fetchBrushMeta(signal?: AbortSignal): Promise<BrushMeta> {
  return get<BrushMeta>("/brush-order/meta", signal);
}

/**
 * 拉取刷单明细（`/api/brush-order/data`）：以「组」为最小分页单位的整组数据。
 *
 * @remarks 汇总行合计的是**整组**（后端保证组不跨页），不是本页可见部分；
 * `page_start_index` 由后端下发，供序号跨页连续（工单 02 契约）。
 *
 * @param q - 查询参数（start/end/shop/group/page）。
 * @param signal - 可选取消信号。
 * @returns 本页整组数据 + KPI + 分页信息。
 * @throws {Error} 非 2xx 或网络中断。
 * @example
 * ```ts
 * const d = await fetchBrushData({ start: "2026-11-23", end: "2026-11-23", group: "date", page: 1 });
 * d.groups.length; // 1
 * ```
 */
export function fetchBrushData(q: BrushQuery, signal?: AbortSignal): Promise<BrushData> {
  return get<BrushData>(`/brush-order/data?${brushQuery(q)}`, signal);
}

/**
 * 拉取店铺聚合（`/api/brush-order/shops`）：概览页排名柱与占比环的数据源。
 *
 * @remarks 聚合在后端做（受筛选区间约束），⛔ 前端用当前页明细自行累加——
 * 那会把「本页合计」当成「区间合计」展示。
 *
 * @param q - 查询参数（start/end/shop）。
 * @param signal - 可选取消信号。
 * @returns 按刷单总金额倒序的店铺聚合列表。
 * @throws {Error} 非 2xx 或网络中断。
 * @example
 * ```ts
 * const shops = await fetchBrushShops({ start: "2026-11-01", end: "2026-11-23" });
 * shops[0].total; // 榜首的「金额 + 佣金」
 * ```
 */
export function fetchBrushShops(q: BrushQuery, signal?: AbortSignal): Promise<BrushShopAgg[]> {
  return get<BrushShopAgg[]>(`/brush-order/shops?${buildBrushQuery({ ...q })}`, signal);
}

/**
 * 拉取导入告警明细（`/api/brush-order/warnings`）：警示条展开区的内容。
 *
 * @param level - 可选级别过滤（info / warn / error）。
 * @param limit - 条数上限，默认 200（与后端默认一致）。
 * @param signal - 可选取消信号。
 * @returns 由新到旧的告警列表。
 * @throws {Error} 非 2xx 或网络中断。
 * @example
 * ```ts
 * const ws = await fetchBrushWarnings();
 * ws.filter((w) => w.category === "alias").length; // 列名别名映射次数
 * ```
 */
export function fetchBrushWarnings(
  level?: string,
  limit = 200,
  signal?: AbortSignal
): Promise<BrushWarning[]> {
  const params = buildBrushQuery({ level, limit });
  return get<BrushWarning[]>(`/brush-order/warnings?${params}`, signal);
}

/**
 * 导出刷单数据为 xlsx（三个 sheet：全部数据 / 按日期分类 / 按店铺分类）。
 *
 * 后端全量生成（不受分页影响），返回 Blob 由调用方用 `<a download>` 触发下载；
 * 导出范围由 `period` / `shop` 决定，**与页面当前筛选解耦**（ADR-0027）。
 *
 * @param period - 期间：`2026-11`（按月）或 `2026`（按年）。
 * @param shop - 店铺名精确匹配；空串 / 省略 = 全部店铺。
 * @returns {Promise<Blob>} xlsx 文件 Blob。
 * @throws {Error} 非 2xx（404 该期间无数据 / 400 非法期间），
 *      message 形如 `404 {"detail":"2026-11 没有刷单数据"}`，
 *      由 `classifyBrushError` 反解析成可读文案。
 * @example
 * ```ts
 * const blob = await exportBrushOrderXlsx("2026-11", "甲店");
 * ```
 */
export async function exportBrushOrderXlsx(period: string, shop?: string): Promise<Blob> {
  const params = new URLSearchParams({ period });
  if (shop) params.set("shop", shop);
  const res = await fetch(`${BASE}/brush-order/export?${params.toString()}`);
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.blob();
}

/**
 * 读取本会话的刷单写令牌。
 *
 * @remarks 与运营数据页的 `getOpsToken` **各自独立**（密钥受众不同，令牌互不通用），
 * 存储不可用时静默返回空串，随后写请求会收到 401 并重新弹口令。
 *
 * @returns 令牌；没有则空串。
 * @example
 * ```ts
 * const t = getBrushToken(); // "" 或 "eyJ1aWQ..."
 * ```
 */
export function getBrushToken(): string {
  try {
    return sessionStorage.getItem(BRUSH_TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

/**
 * 保存写令牌与服务端签发的有效期（一起存，弹层才能回显「本会话有效 N 分钟」）。
 *
 * @param token - `/auth` 返回的令牌。
 * @param ttlSeconds - 有效期秒数；非正数时不落盘。
 * @returns {void}
 * @example
 * ```ts
 * setBrushToken(res.token, res.expires_in);
 * ```
 */
export function setBrushToken(token: string, ttlSeconds?: number): void {
  try {
    sessionStorage.setItem(BRUSH_TOKEN_KEY, token);
    if (Number.isFinite(ttlSeconds) && (ttlSeconds ?? 0) > 0) {
      sessionStorage.setItem(BRUSH_TOKEN_TTL_KEY, String(Math.floor(ttlSeconds as number)));
    }
  } catch {
    /* 隐私模式：不阻断页面，写操作会要求重新输入 */
  }
}

/**
 * 读取本会话令牌的有效期（秒）。
 *
 * @returns 秒数；缺失或非法返回 null（⛔ 前端不写死默认时长，它由服务端 `.env` 决定）。
 * @example
 * ```ts
 * getBrushTokenTtl(); // 18000
 * ```
 */
export function getBrushTokenTtl(): number | null {
  try {
    const n = Number(sessionStorage.getItem(BRUSH_TOKEN_TTL_KEY));
    return Number.isFinite(n) && n > 0 ? Math.floor(n) : null;
  } catch {
    return null;
  }
}

/**
 * 清除写令牌与其有效期（401 / 用户主动退出时调用）。
 *
 * @returns {void}
 * @example
 * ```ts
 * clearBrushToken();
 * ```
 */
export function clearBrushToken(): void {
  try {
    sessionStorage.removeItem(BRUSH_TOKEN_KEY);
    sessionStorage.removeItem(BRUSH_TOKEN_TTL_KEY);
  } catch {
    /* 同上 */
  }
}

/** 用口令换短期签名令牌（`POST /api/brush-order/auth`）。 */
export function authBrushOrder(password: string): Promise<BrushAuthResult> {
  return post<BrushAuthResult>("/brush-order/auth", { password });
}

/**
 * 服务端是否开放写入口（`GET /api/brush-order/write-status`）。
 *
 * @remarks 公开无鉴权：前端据此**隐藏**新增/删除按钮，
 * 而不是让用户点了才被告知「未配置写口令」（后端模型注释的明确要求）。
 *
 * @param signal - 可选取消信号。
 * @returns `{ write_enabled }`。
 * @example
 * ```ts
 * (await fetchBrushWriteStatus()).write_enabled; // true
 * ```
 */
export function fetchBrushWriteStatus(signal?: AbortSignal): Promise<BrushWriteStatus> {
  return get<BrushWriteStatus>("/brush-order/write-status", signal);
}

/**
 * 手动刷新刷单数据（`POST /api/brush-order/refresh`）。
 *
 * @remarks 后端重读 `ResourceData/刷单数据表/yyyy-mm/*.xlsx` 并幂等导入，
 * **不跑 POP / 库存链路**。前端拿到结果后必须重拉 `/meta` 与当前视图数据
 * （数据上界、最近导入时间、告警计数都会变）。
 * ⚠️ 并发刷新时后端回 503（"正在刷新中"），由调用方按错误提示处理。
 *
 * @returns 刷新摘要（ok / reason / changed / data_through 等）。
 * @example
 * ```ts
 * const r = await postBrushRefresh();
 * if (!r.ok) showError(r.error);
 * ```
 */
export function postBrushRefresh(): Promise<BrushRefreshResult> {
  return post<BrushRefreshResult>("/brush-order/refresh", {});
}

/** 新增一条刷单记录（`POST /rows`，落库标记 is_manual，下次导入不覆盖）。 */
export function createBrushRow(payload: BrushRowCreatePayload): Promise<BrushWriteResult> {
  return post<BrushWriteResult>("/brush-order/rows", payload, getBrushToken());
}

/** 删除一行（`DELETE /rows/{id}`，后端同事务登记墓碑）。 */
export function deleteBrushRow(rowId: number): Promise<BrushWriteResult> {
  return del<BrushWriteResult>(`/brush-order/rows/${rowId}`, getBrushToken());
}

/**
 * 撤销删除墓碑（`DELETE /tombstones/{order_no}`）。
 *
 * @remarks 只清墓碑、不当场插数据行：恢复走已验证的幂等导入路径，
 * 下一次 20:15 夜链（或手动 CLI）会把该行重新写回库。前端提示要照这个口径说，
 * ⛔ 别说成「已恢复」。订单号可能含中文店名以外的字符，必须 encodeURIComponent。
 *
 * @param orderNo - 订单号。
 * @returns 后端结果文案。
 * @example
 * ```ts
 * await restoreBrushTombstone("3689435012380077");
 * ```
 */
export function restoreBrushTombstone(orderNo: string): Promise<BrushWriteResult> {
  return del<BrushWriteResult>(`/brush-order/tombstones/${encodeURIComponent(orderNo)}`, getBrushToken());
}
