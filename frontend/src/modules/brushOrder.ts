// 刷单数据页的**判定层**（纯函数 + 类型，⛔ 不碰 DOM）：
//   视图只负责把这里的返回值铺进模板，所有「怎么算」的规则集中在本文件，
//   这样 `frontend/verify_brush_order.mjs` 能在 node 里直接断言（ai-rules §3：判定与渲染分离）。
//
// 数据契约来自后端 `backend/app/brush_order_api.py`（只读）与
// `brush_order_write_api.py`（写），字段一一对应，⛔ 前端不自己造字段名。
//
// 主题说明：本页视觉走「克制蓝」（与库存管理页同源），但蓝色是**局部作用域**的
// ——由 `BrushOrderView.vue` 的 `.brush` 类覆盖 --color-brand 等令牌，
// 全局 `style.css` 仍是品牌红。本文件里的图表配色（DONUT_COLORS）是刻意写死的
// 分类色，与品牌色无关，理由见该常量注释。
import { availableMonths, monthBounds, recentDaysRange } from "../utils/month";

// ============================================================
// 常量
// ============================================================

/** 空值占位符：源表金额/佣金列可能没填，展示为破折号而不是 0（0 是真实业务值）。 */
export const BRUSH_EMPTY = "—";

/** 每页行数白名单（第 2 轮需求第 7 条），与后端 `_PAGE_SIZES` 保持一致。 */
export const BRUSH_PAGE_SIZES = [20, 30, 50];

/** 默认每页行数（第 2 轮需求：默认 50 条一页）。 */
export const BRUSH_DEFAULT_PAGE_SIZE = 50;

/**
 * 写令牌在 sessionStorage 里的键。
 *
 * @remarks ⚠️ 必须与店铺运营页的 `jd.ops-write-token.v1` **不同名**：
 * 两个模块的令牌受众独立（密钥派生前缀不同，服务端互不认账），
 * 共用一个键会让「在运营页验过密码」被误当成「刷单页也有权限」，
 * 每次写请求都吃 401。存 sessionStorage 而⛔ 不用 localStorage：关标签页即失效。
 */
export const BRUSH_TOKEN_KEY = "jd.brush-write-token.v1";
/** 令牌有效期（秒）的键，与令牌一起存，用于弹层回显「本会话有效 N 分钟」。 */
export const BRUSH_TOKEN_TTL_KEY = "jd.brush-write-ttl.v1";

/** 流式懒加载：首批骨架停留时长（ms），太短就看不出「逐段长出」的效果。 */
export const STREAM_FIRST_MS = 240;
/** 流式懒加载：后续每批追加的间隔（ms）。 */
export const STREAM_CHUNK_MS = 90;
/** 流式懒加载：每批追加的行数。 */
export const STREAM_CHUNK_ROWS = 8;
/** 流式懒加载：骨架屏最多铺几行（页面太长时铺满反而显得卡）。 */
export const STREAM_SKELETON_MAX = 6;
/** 新增成功后定位并高亮该行的延迟（ms）——等流式追加把这行渲染出来。 */
export const FLASH_DELAY_MS = 600;
/** 新增成功提示的停留时长（ms）。 */
export const TOAST_MS = 2600;

/**
 * 占比环图的分类配色（6 档循环）。
 *
 * @remarks 这组色**刻意不引用 --color-*** 令牌：环图要区分 N 家店铺，
 * 而令牌体系里只有「品牌/功能/文字」语义色，没有「分类色阶」。
 * 用 CSS 变量还得在 style.css 里造一套 `--color-cat-1..6`，改一处即影响全站，
 * 收益不抵风险；且 `conic-gradient` 的色标必须是能静态比对的定值
 * （verify 脚本按 `donutStops()` 的返回值断言，读不到运行时变量）。
 * 首色与本页品牌蓝一致（榜首最醒目），去掉了橙色档（与「佣金」语义色撞车）。
 */
export const DONUT_COLORS = ["#2563eb", "#7c3aed", "#0891b2", "#db2777", "#65a30d", "#1e40af"];

/** 排名横向堆叠柱的几何参数（viewBox 坐标系，随宽度自适应缩放）。 */
export const CHART_GEO = {
  W: 720,
  L: 196,
  R: 108,
  T: 26,
  RH: 40,
  BH: 18,
  GRID: 4,
  PAD_BOTTOM: 12,
};

// ============================================================
// 类型（与后端 response_model 逐字段对应）
// ============================================================

/** 一条刷单明细（`BrushRow`）。 */
export interface BrushRow {
  /** 数据库主键，写端点按它定位行 */
  id: number;
  /** YYYY-MM-DD */
  date: string;
  /** 店铺名 */
  shop: string;
  /** 订单号：本模块的**行身份**（全局唯一） */
  order_no: string;
  /** 金额（本金）；源表未填为 null */
  amount: number | null;
  /** 佣金；源表未填为 null */
  commission: number | null;
  /** 页面手工新增的行，下次导入不会覆盖 */
  is_manual: boolean;
}

/** 一个分组的汇总（`BrushGroupSummary`）。 */
export interface BrushGroupSummary {
  orders: number;
  amount: number | null;
  commission: number | null;
}

/** 一组数据：分组键 + 该组**全量**行 + 全量汇总（`BrushGroup`）。 */
export interface BrushGroup {
  key: string;
  rows: BrushRow[];
  summary: BrushGroupSummary;
}

/** KPI（`BrushKpi`）：区间整体聚合，与明细同源。 */
export interface BrushKpi {
  total_amount: number | null;
  total_commission: number | null;
  order_count: number;
  day_count: number;
  /** 区间内店铺数；后端未重启时响应里没有 ⇒ 脚注留空，⛔ 显示 NaN。 */
  shop_count?: number | null;
}

/** `/data` 响应（`BrushData`）。 */
export interface BrushData {
  groups: BrushGroup[];
  kpi: BrushKpi;
  page: number;
  page_size: number;
  /** 本页首行在筛选结果中的全局序号（**1 起**，与后端 `BrushData` 同口径；空页为 0），供跨页连续编号 */
  page_start_index: number;
  total_rows: number;
  total_pages: number;
  group_by: string;
}

/** `/meta` 响应（`BrushMeta`）。 */
export interface BrushMeta {
  shops: string[];
  date_from: string | null;
  data_through: string | null;
  total_rows: number;
  last_ingested_at: string | null;
  warning_counts: Record<string, number>;
  page_sizes: number[];
}

/** `/shops` 的单店聚合（`BrushShopAgg`），已按 total 倒序。 */
export interface BrushShopAgg {
  shop: string;
  amount: number | null;
  commission: number | null;
  orders: number;
  /** 刷单总金额 = 金额 + 佣金（排名柱的柱长） */
  total: number | null;
}

/** `/warnings` 的一条导入告警（`BrushWarning`）。 */
export interface BrushWarning {
  id: number;
  rel_path: string;
  sheet: string;
  level: string;
  category: string;
  detail: string;
  created_at: string;
}

/** `/write-status` 响应（`BrushWriteStatus`）。 */
export interface BrushWriteStatus {
  write_enabled: boolean;
}

/** `/refresh` 响应（`BrushRefreshResult`）：手动重读文件夹后的摘要。 */
export interface BrushRefreshResult {
  ok: boolean;
  reason: string;
  files: number;
  rows: number;
  changed: number;
  skipped: number;
  warnings: Record<string, number>;
  data_through: string | null;
  last_ingested_at: string | null;
  duration_seconds: number;
  error: string;
}

/** 写操作统一响应（`BrushWriteOut`）。 */
export interface BrushWriteResult {
  ok: boolean;
  row_id: number | null;
  order_no: string;
  message: string;
}

/** `/auth` 响应（与运营数据页同形状 `AuthOut`）。 */
export interface BrushAuthResult {
  token: string;
  expires_in: number;
}

/** 新增一行的请求体（`BrushRowCreateIn`）；金额/佣金留空传 null，⛔ 传 0。 */
export interface BrushRowCreatePayload {
  order_no: string;
  date: string;
  shop: string;
  amount: number | null;
  commission: number | null;
}

/** 分页维度：按日期分类 / 按店铺分类（第 2 轮需求第 3 条）。 */
export type BrushGroupBy = "date" | "shop";

/** `/data` 与 `/shops` 的查询参数。 */
export interface BrushQuery {
  start?: string;
  end?: string;
  shop?: string;
  group?: BrushGroupBy;
  page?: number;
  page_size?: number;
}

// ============================================================
// 请求构造
// ============================================================

/**
 * 拼查询串：跳过空值，数字转字符串，键名用下划线原样输出。
 *
 * @remarks 不复用 `opsDaily.queryString`：那份按运营页的字段白名单
 * （from/to/metrics/keyword）写，字段名与本模块（start/end/group）不同。
 * 入参用宽松的键值对（而非某一个查询类型），因为 `/warnings` 用的是
 * level/limit 另一套参数名——⛔ 为此再造一个几乎相同的拼接函数。
 *
 * @param q - 查询参数对象；`undefined` / `null` / 空串的键会被略过。
 * @returns URL 查询串（不含前导 `?`）。
 * @example
 * ```ts
 * buildBrushQuery({ start: "2026-11-23", shop: "", page: 2, page_size: 20 });
 * // "start=2026-11-23&page=2&page_size=20"
 * buildBrushQuery({ level: "warn", limit: 200 });
 * // "level=warn&limit=200"
 * ```
 */
export function buildBrushQuery(q: Record<string, unknown>): string {
  const parts: string[] = [];
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === "") continue;
    parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`);
  }
  return parts.join("&");
}

/**
 * 归一化每页行数：不在白名单内的值（老链接手改 URL、后端将来收紧）退回默认 50。
 *
 * @param raw - 用户选中的值（可能来自 `<select>` 的字符串）。
 * @param sizes - 白名单，默认 `BRUSH_PAGE_SIZES`。
 * @returns 命中的白名单值，否则 `BRUSH_DEFAULT_PAGE_SIZE`。
 * @example
 * ```ts
 * clampPageSize("30");  // 30
 * clampPageSize(999);   // 50
 * ```
 */
export function clampPageSize(raw: unknown, sizes: number[] = BRUSH_PAGE_SIZES): number {
  const n = Number(raw);
  return sizes.includes(n) ? n : BRUSH_DEFAULT_PAGE_SIZE;
}

// ============================================================
// 格式化
// ============================================================

/**
 * 金额格式化：千分位 + 固定两位小数；null/undefined 显示破折号。
 *
 * @remarks 用 `toLocaleString("zh-CN")` 而不是手写正则：分组规则交给运行时，
 * 且 `minimumFractionDigits` 保证同一列的小数位对齐（表格可读性的关键）。
 *
 * @param v - 金额；可为 null（源表未填）。
 * @param digits - 小数位数，默认 2。
 * @returns 已分组的数字文本，如 "1,234.50"；空值返回 `BRUSH_EMPTY`。
 * @example
 * ```ts
 * formatMoney(1234.5); // "1,234.50"
 * formatMoney(null);   // "—"
 * ```
 */
export function formatMoney(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return BRUSH_EMPTY;
  return v.toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/**
 * 带货币符号的金额（图表标注用）。
 *
 * @param v - 金额；空值显示破折号且不带 ¥。
 * @param digits - 小数位数，默认 2。
 * @returns 形如 "¥1,234.50"，空值为 "—"。
 * @example
 * ```ts
 * formatYuan(0);    // "¥0.00"（0 是真实值，⛔ 显示成破折号）
 * formatYuan(null); // "—"
 * ```
 */
export function formatYuan(v: number | null | undefined, digits = 2): string {
  const s = formatMoney(v, digits);
  return s === BRUSH_EMPTY ? s : `¥${s}`;
}

/**
 * 刷单实际支出 = 金额 + 佣金（明细列与组汇总列共用同一个口径）。
 *
 * @remarks 与 `/shops` 返回的 `BrushShopAgg.total` 同口径，⛔ 在视图里另写一套
 * 空值处理，否则明细列与概览排名会给出两个不同的「合计」。
 * 两值皆空（源表整行没填）返回 null → 显示破折号，与 0 刻意区分；
 * 只缺一个时按 0 计（未填佣金 ≠ 没有支出）。
 * 这是**同一行两个已入库数字的四则运算**，⛔ 用它在前端累加本页行当区间合计（架构手册 §6.2）。
 *
 * @param amount - 订单金额；可为 null（源表未填）。
 * @param commission - 佣金；可为 null。
 * @returns 两者之和；均为空时 null。
 * @example
 * ```ts
 * brushTotal(128, 10);   // 138
 * brushTotal(128, null); // 128（未填佣金按 0 计）
 * brushTotal(null, null); // null → formatMoney 显示 "—"
 * ```
 */
export function brushTotal(
  amount: number | null | undefined,
  commission: number | null | undefined
): number | null {
  if (amount === null || amount === undefined) {
    return commission === null || commission === undefined ? null : commission;
  }
  if (commission === null || commission === undefined) return amount;
  return amount + commission;
}

/**
 * 把 ISO 时间戳裁成「到分钟」的本地可读文本。
 *
 * @remarks 后端 `last_ingested_at` 是 UTC ISO 串，原样展示会出现
 * 「数据截至 11-23 · 最近导入 11-24T03:15Z」这种两个时区混排，页头读不顺。
 *
 * @param iso - ISO 时间字符串；空值返回破折号。
 * @returns 形如 "2026-11-24 11:15"；无法解析时原样返回入参。
 * @example
 * ```ts
 * formatMinute("2026-11-24T03:15:22+00:00"); // "2026-11-24 11:15"（东八区）
 * formatMinute(null);                        // "—"
 * ```
 */
export function formatMinute(iso: string | null | undefined): string {
  if (!iso) return BRUSH_EMPTY;
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

// ============================================================
// 默认区间 / 区间状态
// ============================================================

/**
 * 进页默认区间：数据最近一天（第 2 轮需求第 4 条）。
 *
 * @remarks 锚定 `data_through`（数据最新日）而不是系统今天——刷单表由人工维护、
 * 夜链 20:15 导入，「今天」通常还没有数据，默认今天会让首屏直接是空表。
 *
 * @param dataThrough - `/meta.data_through`；为空表示库里还没数据。
 * @returns 单日区间；无数据时返回空串对（交给视图按「无数据」态处理）。
 * @example
 * ```ts
 * defaultBrushRange("2026-11-23"); // { start: "2026-11-23", end: "2026-11-23" }
 * defaultBrushRange(null);         // { start: "", end: "" }
 * ```
 */
export function defaultBrushRange(dataThrough: string | null | undefined): { start: string; end: string } {
  if (!dataThrough) return { start: "", end: "" };
  return recentDaysRange(1, undefined, dataThrough);
}

/**
 * 刷新成功后是否要把当前区间重新锚定到新的「最近一天」。
 *
 * @remarks 只在**刷新前区间恰好是旧 data_through 的单日**（即用户没改过默认的
 * 「最近一天」）且数据上界真的前移/变化时才跟随。用户手工筛选过的区间一律保留原样，
 * 避免刷新把他正在看的结果换掉。这是纯判定，视图只负责执行。
 *
 * @param start - 刷新前的区间起点。
 * @param end - 刷新前的区间终点。
 * @param previousThrough - 刷新前 `/meta.data_through`。
 * @param nextThrough - 刷新后 `/meta.data_through`。
 * @returns 需要跟随新的最近一天时为 true。
 * @example
 * ```ts
 * shouldRebaseBrushRange("2026-11-23", "2026-11-23", "2026-11-23", "2026-11-25"); // true
 * shouldRebaseBrushRange("2026-11-01", "2026-11-23", "2026-11-23", "2026-11-25"); // false
 * ```
 */
export function shouldRebaseBrushRange(
  start: string,
  end: string,
  previousThrough: string | null | undefined,
  nextThrough: string | null | undefined
): boolean {
  if (!previousThrough || !nextThrough || previousThrough === nextThrough) return false;
  return start === previousThrough && end === previousThrough;
}

/**
 * 区间是否为「全区间」（未筛选）。
 *
 * @param start - 当前起点。
 * @param end - 当前终点。
 * @param meta - `/meta`；用 date_from / data_through 两端比对。
 * @returns 两端都等于数据边界时为 true（此时控件显示「全区间」）。
 * @example
 * ```ts
 * isFullBrushRange("2026-10-01", "2026-11-23", { date_from: "2026-10-01", data_through: "2026-11-23" } as BrushMeta); // true
 * ```
 */
export function isFullBrushRange(
  start: string,
  end: string,
  meta: Pick<BrushMeta, "date_from" | "data_through"> | null
): boolean {
  if (!meta || !meta.date_from || !meta.data_through) return false;
  return start === meta.date_from && end === meta.data_through;
}

/**
 * 区间状态文案（控件触发器 + 重置提示共用一份判定）。
 *
 * @param start - 当前起点。
 * @param end - 当前终点。
 * @param meta - `/meta`；用于识别「全区间」「最近一天」。
 * @returns 展示文案，如 "最近一天 · 2026-11-23"。
 * @example
 * ```ts
 * brushRangeLabel("2026-11-23", "2026-11-23", { date_from: "2026-10-01", data_through: "2026-11-23" });
 * // "最近一天 · 2026-11-23"
 * ```
 */
export function brushRangeLabel(
  start: string,
  end: string,
  meta: Pick<BrushMeta, "date_from" | "data_through"> | null
): string {
  if (!start && !end) return "全区间";
  if (isFullBrushRange(start, end, meta)) return "全区间";
  if (meta && meta.data_through && start === meta.data_through && end === meta.data_through) {
    return `最近一天 · ${end}`;
  }
  return start === end ? start : `${start} ~ ${end}`;
}

// ============================================================
// 表格行序（判定与渲染分离）
// ============================================================

/** 明细表的一行：组头 / 明细 / 汇总三种形态，视图按 kind 选模板。 */
export type BrushLine =
  | { kind: "grp"; key: string; text: string; count: number }
  | { kind: "row"; seq: number; row: BrushRow }
  | {
      kind: "sum";
      label: string;
      orders: number;
      amount: number | null;
      commission: number | null;
    };

/**
 * 组头文案：按日期分类显示「日期 2026-11-23 · 9 单」，按店铺分类显示「甲店 · 12 单」。
 *
 * @param key - 分组键（日期或店名）。
 * @param count - 该组行数（= 订单数）。
 * @param groupBy - 分组维度。
 * @returns 组头文本。
 * @example
 * ```ts
 * brushGroupTitle("2026-11-23", 9, "date"); // "日期 2026-11-23 · 9 单"
 * brushGroupTitle("甲店", 12, "shop");      // "甲店 · 12 单"
 * ```
 */
export function brushGroupTitle(key: string, count: number, groupBy: BrushGroupBy): string {
  const label = groupBy === "date" ? `日期 ${key}` : key;
  return `${label} · ${count} 单`;
}

/**
 * 汇总行的主语：按日期分类是「本日汇总」，按店铺分类是「本店汇总」。
 *
 * @param groupBy - 分组维度。
 * @returns 汇总行文案。
 * @example
 * ```ts
 * brushSummaryLabel("shop"); // "本店汇总"
 * ```
 */
export function brushSummaryLabel(groupBy: BrushGroupBy): string {
  return groupBy === "date" ? "本日汇总" : "本店汇总";
}

/**
 * 把 `/data` 的整组数据摊平成带序号的行序（供表格渲染与流式追加计数）。
 *
 * @remarks 序号起点用后端下发的 `page_start_index`，⛔ 前端自己累加——
 * 「整组不跨页」的装箱算法在服务端，前端重算就会与后端页数错位。
 * ⚠️ `page_start_index` 是 **1 起**的全局序号（后端 `verify_brush_order_api.py` 锁死
 * 「第 1 页 = 1」，越界空页才是 0），所以累加基数要减 1；直接拿它当基数会让
 * 整页序号凭空 +1（实测过：首行显示成 2、分页信息写成「本页 2–10」）。
 * 汇总行不占序号（序号列留空），因为它不是明细。
 *
 * @param data - `/data` 响应。
 * @returns 行序数组，长度 = 本页明细数 + 组数 × 2。
 * @example
 * ```ts
 * const lines = buildBrushLines(data);   // data.page_start_index = 1
 * lines[0].kind;                         // "grp"
 * (lines[1] as any).seq;                 // 1（首行序号 == page_start_index）
 * ```
 */
export function buildBrushLines(data: BrushData | null): BrushLine[] {
  if (!data) return [];
  const groupBy = data.group_by === "shop" ? "shop" : "date";
  const out: BrushLine[] = [];
  let seq = Math.max(0, data.page_start_index - 1);
  for (const g of data.groups) {
    out.push({ kind: "grp", key: g.key, text: brushGroupTitle(g.key, g.rows.length, groupBy), count: g.rows.length });
    for (const row of g.rows) {
      seq += 1;
      out.push({ kind: "row", seq, row });
    }
    out.push({
      kind: "sum",
      label: brushSummaryLabel(groupBy),
      orders: g.summary.orders,
      amount: g.summary.amount,
      commission: g.summary.commission,
    });
  }
  return out;
}

/**
 * 流式追加的进度推进：下一次 tick 应显示到第几行。
 *
 * @remarks 单独抽出来是为了能断言「单调递增 + 收敛于 total」，
 * 视图里的定时器只负责按时钟调用它（工单 03 的流式懒加载要求）。
 *
 * @param current - 当前已显示行数。
 * @param total - 本次要显示的总行数。
 * @param chunk - 每批追加行数，默认 `STREAM_CHUNK_ROWS`。
 * @returns `{ shown, done }`：`done` 为 true 时视图应停掉定时器。
 * @example
 * ```ts
 * advanceStream(0, 20);  // { shown: 8, done: false }
 * advanceStream(16, 20); // { shown: 20, done: true }
 * ```
 */
export function advanceStream(
  current: number,
  total: number,
  chunk = STREAM_CHUNK_ROWS
): { shown: number; done: boolean } {
  const shown = Math.max(0, Math.min(total, current + chunk));
  return { shown, done: shown >= total };
}

/**
 * 本页明细行数（骨架屏数量以此为上界）。
 *
 * @param data - `/data` 响应。
 * @returns 各 group 行数之和。
 * @example
 * ```ts
 * brushRowCount(data); // 20
 * ```
 */
export function brushRowCount(data: BrushData | null): number {
  if (!data) return 0;
  return data.groups.reduce((acc, g) => acc + g.rows.length, 0);
}

/**
 * 分页信息文案：把「组不跨页」这一非直觉行为显式说清。
 *
 * @param data - `/data` 响应。
 * @returns 形如 "共 63 条 · 4 页 · 每页 ≤20 行（整组不拆分） · 本页 1–19"。
 * @example
 * ```ts
 * brushPageInfo(data); // "共 63 条 · 5 页 · 每页 ≤20 行（整组不拆分） · 本页 1–4"
 * ```
 */
export function brushPageInfo(data: BrushData | null): string {
  if (!data) return "—";
  const n = brushRowCount(data);
  // page_start_index 本身就是「本页首行的全局序号（1 起）」，⛔ 再 +1（会把「本页 1–19」写成「本页 2–20」）
  const start = n ? data.page_start_index : 0;
  const span = n ? `${start}–${start + n - 1}` : "0";
  return `共 ${data.total_rows} 条 · ${data.total_pages} 页 · 每页 ≤${data.page_size} 行（整组不拆分） · 本页 ${span}`;
}

/**
 * 页码按钮序列：首尾恒显，当前页左右各 1 页，中间折叠为省略号。
 *
 * @param page - 当前页（越界会被夹到 [1, total]）。
 * @param total - 总页数。
 * @returns 数字与 `null`（省略号占位）交替的数组。
 * @example
 * ```ts
 * brushPageItems(3, 9); // [1, null, 2, 3, 4, null, 9]
 * brushPageItems(1, 1); // [1]
 * ```
 */
export function brushPageItems(page: number, total: number): Array<number | null> {
  const cur = Math.max(1, Math.min(page, Math.max(1, total)));
  const out: Array<number | null> = [];
  for (let p = 1; p <= total; p++) {
    if (p === 1 || p === total || Math.abs(p - cur) <= 1) out.push(p);
    else if (out[out.length - 1] !== null) out.push(null);
  }
  return out;
}

// ============================================================
// 概览图表（几何/序列计算，视图只做渲染）
// ============================================================

/** 排名柱状图的一根柱（已算好像素宽度）。 */
export interface BrushRankBar {
  shop: string;
  amount: number;
  commission: number;
  total: number;
  orders: number;
  rank: number;
  /** 金额段宽度（viewBox 单位） */
  wAmount: number;
  /** 佣金段宽度；无佣金为 0 */
  wCommission: number;
  /** 店名（超长已截断） */
  name: string;
}

/** 排名图的整体绘制数据。 */
export interface BrushRankChart {
  bars: BrushRankBar[];
  width: number;
  height: number;
  /** 内区左边界（店名区右侧） */
  left: number;
  /** 内区宽度（柱长上限） */
  innerWidth: number;
  /** 横轴刻度线 */
  ticks: Array<{ x: number; text: string }>;
}

/**
 * 取整到「好看」的上界：1/2/5 × 10^k，用于横轴最大值。
 *
 * @remarks 刻意只允许 1/2/5 三档：横轴固定切 4 格（`CHART_GEO.GRID`），
 * 只有这三种上界能被 4 整除成整齐刻度。若按「就近向上取整」得到 9000，
 * 刻度就成了 2.3k / 4.5k / 6.8k——数字对不上任何一根参考线，读图人无法估值。
 *
 * @param v - 原始最大值（<=0 时返回 1，避免除零）。
 * @returns 向上取整后的刻度上界。
 * @example
 * ```ts
 * niceMax(8734); // 10000 → 刻度 0 / 2.5k / 5k / 7.5k / 10k
 * niceMax(0);    // 1
 * ```
 */
export function niceMax(v: number): number {
  if (!Number.isFinite(v) || v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const r = v / p; // 归一到 1..10（log10 的浮点误差由 r<=10 分支兜住）
  const step = r <= 1 ? 1 : r <= 2 ? 2 : r <= 5 ? 5 : 10;
  return step * p;
}

/**
 * 由 `/shops` 构建排名横向堆叠柱的绘制数据。
 *
 * @remarks 后端已按 `total = 金额 + 佣金` 倒序返回，本函数只**保序编号**，
 * ⛔ 再排一次（换排序口径是后端的契约，前端偷排会让 KPI 与图表对不上）。
 * 空 total 视作 0 参与堆叠（源表未填佣金时柱长只由金额决定）。
 *
 * @param shops - `/shops` 响应。
 * @param geo - 几何参数，默认 `CHART_GEO`。
 * @returns 绘制数据；无店铺时 `bars` 为空数组（视图显示空态文案）。
 * @example
 * ```ts
 * const c = rankingChart(shops);
 * c.bars[0].total;  // 榜首的「金额 + 佣金」
 * c.bars[0].wAmount + c.bars[0].wCommission <= c.innerWidth; // 柱不溢出
 * ```
 */
export function rankingChart(
  shops: BrushShopAgg[],
  geo = CHART_GEO
): BrushRankChart {
  const rows = shops.map((s) => ({
    shop: s.shop,
    amount: s.amount ?? 0,
    commission: s.commission ?? 0,
    total: s.total ?? (s.amount ?? 0) + (s.commission ?? 0),
    orders: s.orders,
  }));
  const innerWidth = geo.W - geo.L - geo.R;
  const xMax = niceMax(Math.max(1, ...rows.map((r) => r.total)));
  const bars: BrushRankBar[] = rows.map((r, i) => ({
    ...r,
    rank: i + 1,
    wAmount: (r.amount / xMax) * innerWidth,
    wCommission: r.commission > 0 ? Math.max(2, (r.commission / xMax) * innerWidth) : 0,
    name: r.shop.length > 13 ? `${r.shop.slice(0, 13)}…` : r.shop,
  }));
  const height = geo.T + Math.max(1, bars.length) * geo.RH + geo.PAD_BOTTOM;
  const ticks = Array.from({ length: geo.GRID + 1 }, (_, i) => {
    const v = (xMax * i) / geo.GRID;
    return {
      x: geo.L + (v / xMax) * innerWidth,
      text: v >= 1000 ? `${(v / 1000).toFixed(v % 1000 ? 1 : 0)}k` : String(Math.round(v)),
    };
  });
  return { bars, width: geo.W, height, left: geo.L, innerWidth, ticks };
}

/** 占比环的一段。 */
export interface BrushDonutSeg {
  shop: string;
  amount: number;
  /** 百分比（0–100） */
  pct: number;
  color: string;
}

/** 占比环（conic-gradient）的绘制结果。 */
export interface BrushDonut {
  segs: BrushDonutSeg[];
  /** 直接塞进 `background` 的值；无数据时为中性色 */
  background: string;
  /** 中心主数字：榜首占比，如 "38.2%" */
  topPct: string;
  /** 中心副文字：榜首店名（裁短） */
  topName: string;
  /** 脚注 */
  note: string;
}

/**
 * 由 `/shops` 构建「店铺金额占比」环图数据。
 *
 * @remarks 分母是**金额**合计（不是金额+佣金）：占比环回答「谁的单多」，
 * 佣金是成本项，混进分母会让两图的口径互相看不懂。
 *
 * @param shops - `/shops` 响应。
 * @returns 环图绘制数据；无数据时 segs 为空、中心显示破折号。
 * @example
 * ```ts
 * donut(shops).segs.reduce((a, s) => a + s.pct, 0); // ≈ 100
 * ```
 */
export function donut(shops: BrushShopAgg[]): BrushDonut {
  const rows = shops.map((s) => ({ shop: s.shop, amount: s.amount ?? 0 }));
  const total = rows.reduce((a, r) => a + r.amount, 0);
  if (!rows.length || total <= 0) {
    return {
      segs: [],
      background: "var(--color-surface-2)",
      topPct: BRUSH_EMPTY,
      topName: "无数据",
      note: "当前筛选无数据",
    };
  }
  let acc = 0;
  const segs: BrushDonutSeg[] = rows.map((r, i) => ({
    shop: r.shop,
    amount: r.amount,
    pct: (r.amount / total) * 100,
    color: DONUT_COLORS[i % DONUT_COLORS.length],
  }));
  const stops = segs
    .map((s) => {
      const from = acc;
      acc += s.pct;
      return `${s.color} ${from.toFixed(2)}% ${acc.toFixed(2)}%`;
    })
    .join(",");
  const top = segs[0];
  return {
    segs,
    background: `conic-gradient(${stops})`,
    topPct: `${top.pct.toFixed(1)}%`,
    topName: top.shop.length > 7 ? top.shop.slice(0, 7) : top.shop,
    note: `共 ${segs.length} 家店铺 · 榜首 ${top.shop}`,
  };
}

// ============================================================
// KPI 卡（第 3 轮需求第 5 条：佣金率已去掉）
// ============================================================

/** 一张 KPI 卡。 */
export interface BrushKpiCard {
  label: string;
  value: string;
  note: string;
}

/**
 * 概览页四张 KPI 卡。
 *
 * @remarks 数字一律取后端的 `kpi`（区间整体聚合），⛔ 前端用本页 50 行自行累加——
 * 服务端每页最多装几十行，累加出来的是「本页合计」却被标成「区间合计」，
 * 这是同类页面最典型的数据口径事故（架构手册 §6.2）。
 * 「日均金额」是四则运算，按拍板例外允许在前端算（SPEC §4.1）。
 *
 * @param kpi - `/data` 响应里的 kpi。
 * @param range - 当前区间 `{ start, end }`，用于第一张卡的脚注。
 * @returns 四张卡；kpi 缺失时返回空数组。
 * @example
 * ```ts
 * kpiCards(data.kpi, { start: "2026-11-23", end: "2026-11-23" }).map(c => c.label);
 * // ["区间总金额", "区间总佣金", "订单数", "覆盖天数"]
 * ```
 */
export function kpiCards(
  kpi: BrushKpi | null | undefined,
  range: { start: string; end: string }
): BrushKpiCard[] {
  if (!kpi) return [];
  const days = Math.max(1, kpi.day_count);
  const avg = (kpi.total_amount ?? 0) / days;
  // 后端未重启时响应里没有 shop_count ⇒ 脚注留空（托盘服务不热重载是既有事实）
  const nShops = kpi.shop_count;
  const shops = typeof nShops === "number" && nShops > 0 ? `${nShops} 家店铺` : "";
  return [
    { label: "区间总金额", value: formatYuan(kpi.total_amount), note: `${range.start} ~ ${range.end}` },
    { label: "区间总佣金", value: formatYuan(kpi.total_commission), note: "" },
    { label: "订单数", value: `${kpi.order_count} 单`, note: shops },
    { label: "覆盖天数", value: `${kpi.day_count} 天`, note: `日均金额 ${formatYuan(avg)}` },
  ];
}

// ============================================================
// 告警警示条
// ============================================================

/** 警示条收起态文案。 */
export interface BrushAlertSummary {
  text: string;
  /** 有 error 级告警时页面顶部标红，否则标琥珀 */
  danger: boolean;
}

/**
 * 由 `/meta.warning_counts` 生成警示条文案。
 *
 * @remarks 收起态只报「几条 + 分级计数」，明细在展开区（`/warnings` 拉前 200 条）。
 * 计数全为 0 时视图直接不渲染警示条，本函数返回 null 而不是空文案。
 *
 * @param counts - `/meta.warning_counts`，形如 `{ info: 2, warn: 1 }`。
 * @returns 文案与是否含 error 级；无告警时返回 null。
 * @example
 * ```ts
 * alertSummary({ info: 2, warn: 1 }); // { text: "上次导入发现 3 条提醒（2 信息 · 1 警告）", danger: false }
 * alertSummary({});                   // null
 * ```
 */
export function alertSummary(counts: Record<string, number> | null | undefined): BrushAlertSummary | null {
  if (!counts) return null;
  const info = counts.info ?? 0;
  const warn = counts.warn ?? 0;
  const error = counts.error ?? 0;
  const total = info + warn + error;
  if (!total) return null;
  const parts: string[] = [];
  if (info) parts.push(`${info} 信息`);
  if (warn) parts.push(`${warn} 警告`);
  if (error) parts.push(`${error} 错误`);
  return { text: `上次导入发现 ${total} 条提醒（${parts.join(" · ")}）`, danger: error > 0 };
}

/**
 * 告警级别 -> 展示档位（未知级别按 info 处理，⛔ 因新类别整条不显示）。
 *
 * @param level - 库内 level 原始值。
 * @returns `tone` 决定底色，`label` 是徽章文案。
 * @example
 * ```ts
 * warningTone("error"); // { tone: "error", label: "error" }
 * warningTone("debug"); // { tone: "info",  label: "debug" }
 * ```
 */
export function warningTone(level: string): { tone: "info" | "warn" | "error"; label: string } {
  const tone = level === "warn" || level === "error" ? level : "info";
  return { tone, label: level };
}

// ============================================================
// 写操作：表单校验 + 错误分类
// ============================================================

/** 新增表单的四个字段（视图直接 v-model 到这里）。 */
export interface BrushForm {
  date: string;
  shop: string;
  order_no: string;
  amount: string;
  commission: string;
}

/** 表单字段的键（与后端 422 的 `fields` 键名一致）。 */
export type BrushField = "date" | "shop" | "order_no" | "amount" | "commission";

/**
 * 前端预校验：与后端 `_validate_create` 同口径，让用户少跑一个来回。
 *
 * @remarks ⚠️ 这只是「提前给红字」，⛔ 不替代服务端判定：订单号是否重复、
 * 是否有墓碑只有库里的答案（`check_order_free`）。「已存在」由 422 回传。
 *
 * @param form - 表单值。
 * @returns 字段 -> 错误文案；全通过时为空对象。
 * @example
 * ```ts
 * validateBrushForm({ date: "2026-11-23", shop: "甲店", order_no: "368943501238", amount: "", commission: "" });
 * // {}
 * validateBrushForm({ date: "", shop: " ", order_no: "123", amount: "abc", commission: "" });
 * // { date: "日期必填", shop: "店铺必填", order_no: "订单号需为 6–20 位数字", amount: "金额需为数字" }
 * ```
 */
export function validateBrushForm(form: BrushForm): Partial<Record<BrushField, string>> {
  const errs: Partial<Record<BrushField, string>> = {};
  if (!form.date) errs.date = "日期必填";
  if (!form.shop.trim()) errs.shop = "店铺必填";
  if (!/^\d{6,20}$/.test(form.order_no.trim().replace(/\s/g, ""))) {
    errs.order_no = "订单号需为 6–20 位数字";
  }
  const num = (v: string) => v.trim() !== "" && (!Number.isFinite(Number(v)) || Math.abs(Number(v)) === Infinity);
  if (num(form.amount)) errs.amount = "金额需为数字";
  if (num(form.commission)) errs.commission = "佣金需为数字";
  return errs;
}

/**
 * 表单 -> 请求体：留空的金额/佣金转 null（源表未填的语义，⛔ 转 0）。
 *
 * @param form - 已通过 `validateBrushForm` 的表单。
 * @returns 提交给 `POST /rows` 的载荷。
 * @example
 * ```ts
 * toBrushPayload({ date: "2026-11-23", shop: "甲店", order_no: " 368943501238 ", amount: "64.8", commission: " " });
 * // { date: "2026-11-23", shop: "甲店", order_no: "368943501238", amount: 64.8, commission: null }
 * ```
 */
export function toBrushPayload(form: BrushForm): BrushRowCreatePayload {
  const num = (v: string): number | null => (v.trim() === "" ? null : Number(v));
  return {
    date: form.date,
    shop: form.shop.trim(),
    order_no: form.order_no.trim().replace(/\s/g, ""),
    amount: num(form.amount),
    commission: num(form.commission),
  };
}

/** 后端 422 的错误体形状（`detail = { message, fields }`）。 */
export interface BrushErrorBody {
  message: string;
  fields: Partial<Record<BrushField, string>>;
}

/** 写操作异常的判定结果。 */
export interface BrushErrorVerdict {
  /**
   * - `offline`：网络中断，稍后重试即可；
   * - `auth`：令牌缺失/过期，需要重新输入口令；
   * - `invalid`：业务校验失败，逐字段红字；
   * - `disabled`：服务端未配置写口令，写入口应隐藏；
   * - `error`：其它服务端错误，直接展示原文。
   */
  kind: "offline" | "auth" | "invalid" | "disabled" | "error";
  message: string;
  /** 仅 `invalid` 时有值：字段 -> 错误文案 */
  fields?: Partial<Record<BrushField, string>>;
}

/**
 * 从异常里解析 FastAPI 的错误体。
 *
 * @remarks `api.ts` 的 get/post/del 把错误统一抛成 `"${status} ${bodyText}"`，
 * bodyText 就是 FastAPI 的 JSON（`{"detail":...}`）。这里把它反解析回来，
 * 视图才能拿到逐字段错误，而不是把一坨 JSON 甩给用户看。
 *
 * @param e - catch 到的值。
 * @returns `{ status, body }`：无法判定时 status 为 0、body 为 null。
 * @example
 * ```ts
 * parseBrushError(new Error('422 {"detail":{"message":"请修正表单中的红色提示","fields":{"order_no":"该订单号已存在（同一条补单不重复记账）"}}}'));
 * // { status: 422, body: { message: "请修正表单中的红色提示", fields: { order_no: "该订单号已存在（同一条补单不重复记账）" } } }
 * ```
 */
export function parseBrushError(e: unknown): { status: number; body: BrushErrorBody | null } {
  const raw = e instanceof Error ? e.message : String(e);
  const m = raw.match(/^(\d{3})\s([\s\S]*)$/);
  if (!m) return { status: 0, body: null };
  const status = Number(m[1]);
  let detail: unknown;
  try {
    detail = JSON.parse(m[2]).detail;
  } catch {
    return { status, body: null };
  }
  if (typeof detail === "string") return { status, body: { message: detail, fields: {} } };
  if (detail && typeof detail === "object") {
    const d = detail as Partial<BrushErrorBody>;
    return { status, body: { message: d.message ?? "操作未完成", fields: d.fields ?? {} } };
  }
  return { status, body: null };
}

/**
 * 把写操作异常映射成页面状态（判定与渲染分离，ai-rules §3）。
 *
 * @remarks 状态码只匹配行首（`api.ts` 的抛错格式保证），⛔ 用 `includes("401")`：
 * 订单号里就可能出现「401」，会把业务错误误判成需要重新输口令。
 * 503 单独走 `disabled`：未配 `JD_OPS_WRITE_PASSWORD` 时提示「写入口已关闭」，
 * 用户看到 401 会以为自己密码输错、反复试，那是误导。
 *
 * @param e - catch 到的任意值。
 * @returns 分类结果与可直接展示的文案。
 * @example
 * ```ts
 * classifyBrushError(new Error("401 {\"detail\":\"写操作令牌无效，请重新输入密码\"}")).kind; // "auth"
 * classifyBrushError(new Error("TypeError: Failed to fetch")).kind;                          // "offline"
 * ```
 */
export function classifyBrushError(e: unknown): BrushErrorVerdict {
  const raw = e instanceof Error ? e.message : String(e);
  if (e instanceof TypeError || /Failed to fetch|NetworkError|ERR_/i.test(raw)) {
    return { kind: "offline", message: "网络中断，请稍后重试" };
  }
  const { status, body } = parseBrushError(e);
  const text = body?.message ?? raw;
  if (status === 401) return { kind: "auth", message: text };
  if (status === 503) return { kind: "disabled", message: text };
  if (status === 422 && body) return { kind: "invalid", message: body.message, fields: body.fields };
  return { kind: "error", message: text };
}

/**
 * 422 的字段错误是否指向「墓碑挡路」，以及挡路的订单号。
 *
 * @remarks 后端对墓碑场景给的文案是「该订单号已被删除并登记墓碑（时间）」，
 * 修法与普通重复完全不同（要撤销墓碑），所以视图需要一个**判定**而不是文案匹配
 * 给用户看：命中就在该字段下方渲染「撤销墓碑并重试」按钮（工单 05 的
 * `DELETE /tombstones/{order_no}` 就靠这个入口触达，无需新增列表端点）。
 *
 * @param fields - 422 回传的逐字段错误。
 * @param fallbackOrderNo - 表单里填的订单号（服务端已清洗，回传可能为空）。
 * @returns `{ orderNo }` 或 null。
 * @example
 * ```ts
 * tombstoneFromFields({ order_no: "该订单号已被删除并登记墓碑（2026-11-24T02:00:00+00:00）" }, "");
 * // "该订单号已被删除…" 命中，orderNo 取表单值
 * ```
 */
export function tombstoneFromFields(
  fields: Partial<Record<BrushField, string>> | undefined,
  fallbackOrderNo: string
): { orderNo: string; detail: string } | null {
  const detail = fields?.order_no ?? "";
  if (!/墓碑/.test(detail)) return null;
  return { orderNo: fallbackOrderNo.trim().replace(/\s/g, ""), detail };
}

/**
 * 店铺下拉选项（含「全部店铺」首项）。
 *
 * @param shops - `/meta.shops`，后端已按字典序返回。
 * @returns `AppSelect` 可直接消费的选项数组。
 * @example
 * ```ts
 * shopOptions(["甲店", "乙店"]);
 * // [{ value: "", label: "全部店铺" }, { value: "甲店", label: "甲店" }, ...]
 * ```
 */
export function shopOptions(shops: string[]): Array<{ value: string; label: string }> {
  return [{ value: "", label: "全部店铺" }, ...shops.map((s) => ({ value: s, label: s }))];
}

/**
 * 重置筛选时要落到的默认区间（与「最近一天」快捷按钮同一条算法）。
 *
 * @param dataThrough - `/meta.data_through`。
 * @returns 单日区间；无数据时空串对。
 * @example
 * ```ts
 * resetBrushRange("2026-11-23"); // { start: "2026-11-23", end: "2026-11-23" }
 * ```
 */
export function resetBrushRange(dataThrough: string | null | undefined): { start: string; end: string } {
  return defaultBrushRange(dataThrough);
}

/**
 * 「当月」区间（重置与快捷按钮共用，避免视图里再算月份）。
 *
 * @param meta - `/meta`；用 date_from / data_through 裁剪整月。
 * @returns 与数据区间取交集后的当月区间。
 * @example
 * ```ts
 * currentMonthRange({ date_from: "2026-10-01", data_through: "2026-11-23" });
 * // { start: "2026-11-01", end: "2026-11-23" }
 * ```
 */
export function currentMonthRange(meta: Pick<BrushMeta, "date_from" | "data_through"> | null): {
  start: string;
  end: string;
} {
  return monthBounds(0, meta?.date_from ?? undefined, meta?.data_through ?? undefined);
}

// ============================================================
// 导出（按月 / 按年，三 sheet xlsx 的弹窗状态）
// ============================================================

/** 导出粒度：按月（YYYY-MM）或按年（YYYY）。 */
export type BrushExportKind = "month" | "year";

/** 导出弹窗的期间下拉选项。 */
export interface BrushExportOption {
  /** 选项值：`2026-11` 或 `2026` */
  value: string;
  /** 显示文本 */
  label: string;
}

/**
 * 月份下拉：由 `/meta` 的数据跨度反推，**最新月在前**。
 *
 * @remarks 复用 `utils/month.ts:availableMonths`，与页面月份选择器同一套口径
 * （含跨度中间无数据的月份——它们能选中，但后端会返回 404，
 * 前端把「没有数据」如实提示，⛔ 这里偷偷过滤掉，否则用户会以为选错了）。
 *
 * @param meta - `/meta`；无数据时返回空数组。
 * @returns 月份选项，`2026-11` 形式。
 * @example
 * ```ts
 * brushExportMonthOptions({ date_from: "2026-09-20", data_through: "2026-11-23" });
 * // [{ value: "2026-11", label: "2026-11" }, { value: "2026-10", label: "2026-10" }, ...]
 * ```
 */
export function brushExportMonthOptions(
  meta: Pick<BrushMeta, "date_from" | "data_through"> | null,
): BrushExportOption[] {
  return availableMonths(meta?.date_from ?? undefined, meta?.data_through ?? undefined).map(
    (cell) => ({ value: cell.key, label: cell.key }),
  );
}

/**
 * 年份下拉：取月份清单里出现过的年份，**最新年在前**。
 *
 * @param meta - `/meta`。
 * @returns 年份选项，如 `{ value: "2026", label: "2026 年" }`。
 * @example
 * ```ts
 * brushExportYearOptions({ date_from: "2025-12-01", data_through: "2026-11-23" });
 * // [{ value: "2026", label: "2026 年" }, { value: "2025", label: "2025 年" }]
 * ```
 */
export function brushExportYearOptions(
  meta: Pick<BrushMeta, "date_from" | "data_through"> | null,
): BrushExportOption[] {
  const years = [...new Set(brushExportMonthOptions(meta).map((opt) => opt.value.slice(0, 4)))];
  return years.map((year) => ({ value: year, label: `${year} 年` }));
}

/**
 * 弹窗打开 / 切换粒度时的默认期间 = 数据最新日所在的月或年。
 *
 * @param kind - 导出粒度。
 * @param meta - `/meta`；无数据返回空串（导出按钮应被禁用）。
 * @returns `2026-11` / `2026` / 空串。
 * @example
 * ```ts
 * defaultBrushExportPeriod("month", { data_through: "2026-11-23" }); // "2026-11"
 * defaultBrushExportPeriod("year", { data_through: "2026-11-23" });  // "2026"
 * ```
 */
export function defaultBrushExportPeriod(
  kind: BrushExportKind,
  meta: Pick<BrushMeta, "date_from" | "data_through"> | null,
): string {
  const through = meta?.data_through ?? "";
  if (!through) return "";
  return kind === "year" ? through.slice(0, 4) : through.slice(0, 7);
}

/**
 * 导出文件名：与后端 `brush_order_export.filename_for` 同一命名规则。
 *
 * @param period - `2026-11`（月）或 `2026`（年）。
 * @returns 带 xlsx 后缀的文件名；期间为空时给一个兜底名。
 * @example
 * ```ts
 * brushExportFilename("2026-11"); // "刷单数据_2026-11.xlsx"
 * brushExportFilename("2026");    // "刷单数据_2026年.xlsx"
 * ```
 */
export function brushExportFilename(period: string): string {
  if (!period) return "刷单数据.xlsx";
  return period.includes("-") ? `刷单数据_${period}.xlsx` : `刷单数据_${period}年.xlsx`;
}
