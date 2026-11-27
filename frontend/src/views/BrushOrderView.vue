<script setup lang="ts">
// 刷单数据页（/brush-order）：把散落在 `ResourceData/刷单数据表/yyyy-mm/*.xlsx` 的补单记录
// 展示成「明细优先、可增可删」的单页台账。
//
// 三条已拍板的页面取向（`.scratch/shuadan/prototype/DESIGN.md`，用户 2026-11 定稿）：
//   ① 视觉走库存管理页同款「克制蓝」——只在 `.brush` 作用域内覆盖品牌令牌，
//      全局 `style.css` 仍是品牌红，其它页面 0 变化；
//   ② 「刷单明细」是第一个且默认视图，「数据概览」只展图表、⛔ 不放过写按钮；
//   ③ 新增/删除都收敛在明细表的**操作列**里并列出现。
//
// 三重隔离（与 /ops-daily 同构）：独立路由、不注册 modules/index.ts、不进 manifest v-for，
// ⇒ 单品明细页与库存页 0 改动。
//
// 性能与正确性：
//   - 服务端以「组」为最小分页单位（组不跨页），前端只渲染本页 DOM，⛔ 拉全量；
//   - 序号起点用后端 `page_start_index`，跨页连续，⛔ 前端自己累加；
//   - 判定/几何计算全在 `modules/brushOrder.ts`（node 可断言），本文件只做编排与渲染；
//   - 流式懒加载的定时器**唯一持有、先清后启**，否则快速翻页时旧 timer 会把上一页
//     的行盖进新页（原型 V4 已踩过，见 DESIGN.md 差异 5）。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { useUiStore } from "../stores/ui";
import DateRangePicker from "../components/DateRangePicker.vue";
import BrushOverview from "../components/brush/BrushOverview.vue";
import { AppDialog, AppSelect } from "../components/ui";
import {
  authBrushOrder,
  clearBrushToken,
  createBrushRow,
  deleteBrushRow,
  exportBrushOrderXlsx,
  fetchBrushData,
  fetchBrushMeta,
  fetchBrushShops,
  fetchBrushWarnings,
  fetchBrushWriteStatus,
  getBrushToken,
  getBrushTokenTtl,
  postBrushRefresh,
  restoreBrushTombstone,
  setBrushToken,
} from "../api";
import {
  BRUSH_DEFAULT_PAGE_SIZE,
  BRUSH_PAGE_SIZES,
  FLASH_DELAY_MS,
  STREAM_CHUNK_MS,
  STREAM_FIRST_MS,
  STREAM_SKELETON_MAX,
  TOAST_MS,
  advanceStream,
  alertSummary,
  brushExportFilename,
  brushExportMonthOptions,
  brushExportYearOptions,
  brushPageInfo,
  brushPageItems,
  brushRangeLabel,
  brushTotal,
  buildBrushLines,
  classifyBrushError,
  clampPageSize,
  defaultBrushExportPeriod,
  defaultBrushRange,
  formatMinute,
  formatMoney,
  shopOptions,
  shouldRebaseBrushRange,
  tombstoneFromFields,
  toBrushPayload,
  validateBrushForm,
  warningTone,
  type BrushData,
  type BrushExportKind,
  type BrushField,
  type BrushForm,
  type BrushGroupBy,
  type BrushMeta,
  type BrushRefreshResult,
  type BrushRow,
  type BrushShopAgg,
  type BrushWarning,
} from "../modules/brushOrder";

const ui = useUiStore();

// --------------------------------------------------------------- 只读状态
/** `/meta`：店铺清单 + 数据起止 + 告警计数（驱动控件，⛔ 写死月份）。 */
const meta = shallowRef<BrushMeta | null>(null);
/** `/data`：本页整组数据 + KPI + 分页信息。 */
const data = shallowRef<BrushData | null>(null);
/** `/shops`：概览页两张图的数据源（切到概览页才拉）。 */
const shopsAgg = shallowRef<BrushShopAgg[]>([]);
/** `/warnings`：警示条展开区的明细。 */
const warnings = ref<BrushWarning[]>([]);
/** 首屏 / 刷新中 */
const loading = ref(true);
/** 概览数据单独一位：切视图时只转图表区的骨架 */
const chartLoading = ref(false);
/** 页面级错误（接口失败 / 模块未启用）；写操作错误走弹层，不进这里 */
const pageError = ref("");
/** 警示条是否展开（明细列表较长，默认收起） */
const alertOpen = ref(false);

// --------------------------------------------------------------- 筛选状态
/** 视图：明细（默认）/ 概览 */
const tab = ref<"table" | "chart">("table");
/** 分组维度：按日期 / 按店铺 */
const group = ref<BrushGroupBy>("date");
/** 当前日期区间；空串对 = 未初始化 */
const range = ref<{ start: string; end: string }>({ start: "", end: "" });
/** 店铺筛选；空串 = 全部店铺 */
const shop = ref("");
/** 每页行数（白名单 20/30/50） */
const size = ref<number>(BRUSH_DEFAULT_PAGE_SIZE);
/** 当前页（1 起） */
const page = ref(1);

/** 店铺下拉选项（首项恒为「全部店铺」）。 */
const shopSel = computed(() => shopOptions(meta.value?.shops ?? []));
/** 每页下拉选项 */
const sizeOptions = computed(() => (meta.value?.page_sizes ?? BRUSH_PAGE_SIZES).map((n) => ({ value: n, label: `${n} 条/页` })));
/** 区间文案（重置按钮的确认提示复用同一判定） */
const rangeLabel = computed(() =>
  brushRangeLabel(range.value.start, range.value.end, meta.value)
);
/** 警示条收起态文案 */
const alert = computed(() => alertSummary(meta.value?.warning_counts));
/** 行序（组头 + 明细 + 汇总），序号由后端起点推 */
const lines = computed(() => buildBrushLines(data.value));
/** 页码序列 */
const pageItems = computed(() => brushPageItems(page.value, data.value?.total_pages ?? 1));
/** 分页信息文案 */
const pageInfo = computed(() => brushPageInfo(data.value));

// --------------------------------------------------------------- 写状态
/** 服务端是否配置了写口令：false 时隐藏写入口（后端模型的明确要求） */
const writeEnabled = ref(false);
/** 已有会话令牌（决定弹层要不要重新要口令） */
const hasToken = ref(false);
/** 令牌有效期（秒），仅用于弹层回显 */
const tokenTtl = ref<number | null>(null);
/** 进行中的写请求（禁用按钮，避免重复提交） */
const writing = ref(false);
/** 本次会话删除过的行（提供「撤销墓碑」入口；后端无墓碑列表端点） */
const deletedThisSession = ref<Array<{ order_no: string; date: string; shop: string }>>([]);
const tombPanelOpen = ref(false);

// --------------------------------------------------------------- 手动刷新
/** 刷新状态：idle / running / done / error（与库存页同一套胶囊语义） */
const refreshState = ref<"idle" | "running" | "done" | "error">("idle");
const refreshMsg = ref("");
/** 上次刷新时间戳；null = 本会话还没刷过 */
const lastRefreshAt = ref<string | null>(null);
/** 刷新按钮文案：运行中换字，避免「点了没反应」 */
const refreshBtnText = computed<string>(() =>
  refreshState.value === "running" ? "刷新中…" : "刷新数据"
);
/** 状态胶囊配色类 */
const refreshPillClass = computed<string>(() => `brush-refresh-pill is-${refreshState.value}`);

// --------------------------------------------------------------- 导出
/** 导出弹窗显隐 */
const exportOpen = ref(false);
/** 导出粒度：按月（YYYY-MM）/ 按年（YYYY） */
const exportKind = ref<BrushExportKind>("month");
/** 导出期间；空串 = 无可选期间（库内无数据） */
const exportPeriod = ref("");
/** 导出店铺范围；空串 = 全部店铺（独立于页面筛选，用户 2026-11-26 拍板） */
const exportShop = ref("");
/** 导出请求中（按钮禁用，避免重复下载） */
const exporting = ref(false);
/** 导出失败文案（留在弹窗内，失败不关窗、不清用户选择） */
const exportErr = ref("");
/** 月份选项（最新月在前，复用页面同款 availableMonths 口径） */
const exportMonthOptions = computed(() => brushExportMonthOptions(meta.value));
/** 年份选项 */
const exportYearOptions = computed(() => brushExportYearOptions(meta.value));
/** 当前粒度对应的期间选项 */
const exportPeriodOptions = computed(() =>
  exportKind.value === "month" ? exportMonthOptions.value : exportYearOptions.value
);

/** 打开导出弹窗：每次都从「最新月 · 全部店铺」起手，不沿用上次的选择。 */
function openExport(): void {
  if (!meta.value?.data_through) return;
  exportKind.value = "month";
  exportPeriod.value = defaultBrushExportPeriod("month", meta.value);
  exportShop.value = "";
  exportErr.value = "";
  exportOpen.value = true;
}

/** 切换月/年粒度：期间默认值跟着切到最新月/最新年。 */
function onExportKind(kind: BrushExportKind): void {
  if (exportKind.value === kind) return;
  exportKind.value = kind;
  exportPeriod.value = defaultBrushExportPeriod(kind, meta.value);
  exportErr.value = "";
}

/** 期间下拉：统一收成字符串（AppSelect 可能回 undefined）。 */
function onExportPeriod(v: number | string | undefined): void {
  exportPeriod.value = String(v ?? "");
}

/** 店铺下拉：空串 = 全部店铺。 */
function onExportShop(v: number | string | undefined): void {
  exportShop.value = String(v ?? "");
}

/**
 * 执行导出：后端生成 xlsx → Blob → `<a download>` 触发浏览器下载。
 *
 * @remarks 失败时**不关弹窗**：用户改个期间就能重试，关掉反而要重选一遍。
 * 文件名由 `brushExportFilename` 与后端同一规则拼（浏览器忽略后端
 * Content-Disposition 的 filename）。
 *
 * @returns {Promise<void>}
 * @example
 * ```ts
 * await runExport(); // 下载 刷单数据_2026-11.xlsx
 * ```
 */
async function runExport(): Promise<void> {
  if (exporting.value || !exportPeriod.value) return;
  exporting.value = true;
  exportErr.value = "";
  const filename = brushExportFilename(exportPeriod.value);
  try {
    const blob = await exportBrushOrderXlsx(exportPeriod.value, exportShop.value);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    exportOpen.value = false;
    toast(`已导出 ${filename}（3 个 sheet）`);
  } catch (e) {
    exportErr.value = `导出失败：${classifyBrushError(e).message}`;
  } finally {
    exporting.value = false;
  }
}

// --------------------------------------------------------------- 弹层状态
const addOpen = ref(false);
const form = ref<BrushForm>({ date: "", shop: "", order_no: "", amount: "", commission: "" });
const formErrs = ref<Partial<Record<BrushField, string>>>({});
/** 422 命中墓碑时记下订单号，在表单里直接给「撤销墓碑并重试」 */
const tombstoneOrder = ref("");
const addSeedTip = ref("");
const delTarget = ref<BrushRow | null>(null);
const pwdOpen = ref(false);
const pwd = ref("");
const pwdErr = ref("");
/** 口令验证通过后要继续做的事（把「先鉴权再执行」串成一条链） */
let pendingAction: (() => Promise<void>) | null = null;

// --------------------------------------------------------------- toast / 流式
const toastText = ref("");
const toastOn = ref(false);
let toastTimer: ReturnType<typeof setTimeout> | null = null;
/** 流式已显示的行序条数 */
const shown = ref(0);
let streamTimer: ReturnType<typeof setTimeout> | null = null;
/** 新增成功后高亮定位的行 id */
const flashId = ref<number | null>(null);
let flashTimer: ReturnType<typeof setTimeout> | null = null;
/** 跳页输入框 */
const jumpText = ref("");

/** 当前流式可见的行序（含骨架占位判定） */
const visibleLines = computed(() => lines.value.slice(0, shown.value));
/** 尾部骨架条数：还有没铺完的行才铺，且不超过上限 */
const skeletonCount = computed(() =>
  shown.value < lines.value.length ? Math.min(STREAM_SKELETON_MAX, lines.value.length - shown.value) : 0
);
/** 流式提示是否显示 */
const streaming = computed(() => skeletonCount.value > 0);

/**
 * 轻提示（与原型一致：底部黑条，2.6s 自动消失）。
 *
 * @param text - 提示文案。
 * @returns {void}
 * @example
 * ```ts
 * toast("已删除 3689435012380001（墓碑已登记）");
 * ```
 */
function toast(text: string): void {
  toastText.value = text;
  toastOn.value = true;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toastOn.value = false;
  }, TOAST_MS);
}

/** 停掉流式定时器（重开一页 / 离开页面前都必须先清）。 */
function stopStream(): void {
  if (streamTimer) {
    clearTimeout(streamTimer);
    streamTimer = null;
  }
}

/**
 * 启动流式追加：先清旧定时器，再按 `advanceStream` 逐批推进可见行。
 *
 * @remarks ⚠️ 唯一持有 + 先清后启（DESIGN.md 差异 5）：快速连点页码时，
 * 上一片的 timer 若还活着，会把旧页的行追加到新页表格尾巴上。
 *
 * @returns {void}
 * @example
 * ```ts
 * startStream(); // shown: 0 -> 8 -> 16 -> lines.length
 * ```
 */
function startStream(): void {
  stopStream();
  shown.value = 0;
  const total = lines.value.length;
  if (!total) return;
  streamTimer = setTimeout(function step() {
    const next = advanceStream(shown.value, total);
    shown.value = next.shown;
    if (next.done) {
      streamTimer = null;
      return;
    }
    streamTimer = setTimeout(step, STREAM_CHUNK_MS);
  }, STREAM_FIRST_MS);
}

// --------------------------------------------------------------- 数据加载
let ctrl: AbortController | null = null;

/**
 * 拉取本页明细（含 KPI）。
 *
 * @remarks 每次重新发起前 `abort()` 上一次在途请求：筛选连点时旧响应可能后到，
 * 把新结果覆盖成旧数据（OpsDailyView 同口径）。
 *
 * @returns {Promise<void>}
 * @example
 * ```ts
 * page.value = 2;
 * await load();
 * ```
 */
async function load(): Promise<void> {
  ctrl?.abort();
  ctrl = new AbortController();
  loading.value = true;
  pageError.value = "";
  try {
    const d = await fetchBrushData(
      {
        start: range.value.start,
        end: range.value.end,
        shop: shop.value,
        group: group.value,
        page: page.value,
        page_size: size.value,
      },
      ctrl.signal
    );
    data.value = d;
    // 后端会把越界页码夹回来（如 total_pages 变小），跟随一次避免空表假象
    if (d.page !== page.value) page.value = d.page;
    startStream();
  } catch (e) {
    const v = classifyBrushError(e);
    if (v.kind !== "offline" || !(e instanceof DOMException)) {
      data.value = null;
      shown.value = 0;
      pageError.value = v.kind === "error" && /404/.test(String(e)) ? `${v.message}（刷单数据尚未入库？先跑 python -m backend.jobs.brush_order ingest）` : v.message;
    }
  } finally {
    loading.value = false;
  }
}

/**
 * 拉取概览页的店铺聚合（只在概览视图需要）。
 *
 * @returns {Promise<void>}
 * @example
 * ```ts
 * await loadShops();
 * ```
 */
async function loadShops(): Promise<void> {
  chartLoading.value = true;
  try {
    shopsAgg.value = await fetchBrushShops({ start: range.value.start, end: range.value.end, shop: shop.value });
  } catch (e) {
    shopsAgg.value = [];
    toast(`概览数据加载失败：${classifyBrushError(e).message}`);
  } finally {
    chartLoading.value = false;
  }
}

/** 筛选变化统一入口：回到第 1 页再拉（分组/区间/店铺变了，旧页码没有意义）。 */
function reload(resetPage = true): void {
  if (resetPage) page.value = 1;
  void load();
  if (tab.value === "chart") void loadShops();
}

/**
 * 首屏装配：meta → 默认区间 → 明细 / 告警 / 写开关 并发。
 *
 * @remarks 默认区间取「数据最近一天」（第 2 轮需求第 4 条）：全库 60+ 条一次性摊开
 * 反而看不出今天补了什么；「全区间」在控件里一键可达。
 * 告警与写开关失败都⛔ 不让整页进错误态——警示条缺一条说明而已，读表不受影响。
 *
 * @returns {Promise<void>}
 * @example
 * ```ts
 * onMounted(boot);
 * ```
 */
async function boot(): Promise<void> {
  try {
    const m = await fetchBrushMeta();
    meta.value = m;
    range.value = defaultBrushRange(m.data_through);
    size.value = clampPageSize(size.value, m.page_sizes);
  } catch (e) {
    const v = classifyBrushError(e);
    pageError.value = v.message;
  }
  void fetchBrushWriteStatus()
    .then((s) => {
      writeEnabled.value = s.write_enabled;
    })
    .catch(() => {
      writeEnabled.value = false;
    });
  void fetchBrushWarnings()
    .then((w) => {
      warnings.value = w;
    })
    .catch(() => {
      warnings.value = [];
    });
  hasToken.value = !!getBrushToken();
  tokenTtl.value = getBrushTokenTtl();
  await load();
  if (tab.value === "chart") void loadShops();
}

/**
 * 手动刷新刷单数据：重读源文件夹 → 重拉 meta / 当前视图 / 告警。
 *
 * @remarks 两条已拍板的规则：
 *   ① 当前区间**只有恰好是旧的「最近一天」**时才跟随新 data_through 重新锚定，
 *      用户手工筛选过的区间一律原样保留（判定在 `shouldRebaseBrushRange`）；
 *   ② 页码只在区间跟随时回到第 1 页，否则保持当前页（后端会把越界页夹回来）。
 *
 * ⚠️ `ok=false` 时**不重拉页面**：数据没更新，重拉只会把旧数据再渲染一遍，
 * 让人误以为「刷新了但没变」。
 *
 * @returns {Promise<void>}
 * @example
 * ```ts
 * await refreshBrushData();
 * ```
 */
async function refreshBrushData(): Promise<void> {
  if (refreshState.value === "running") return;
  refreshState.value = "running";
  refreshMsg.value = "正在读取刷单源文件…";
  let r: BrushRefreshResult;
  try {
    r = await postBrushRefresh();
  } catch (e) {
    refreshState.value = "error";
    refreshMsg.value = classifyBrushError(e).message;
    return;
  }
  if (!r.ok) {
    refreshState.value = "error";
    refreshMsg.value = r.error || r.reason || "刷新失败";
    return;
  }

  try {
    const prevThrough = meta.value?.data_through ?? "";
    const rebase = shouldRebaseBrushRange(
      range.value.start,
      range.value.end,
      prevThrough,
      r.data_through
    );
    const m = await fetchBrushMeta();
    meta.value = m;
    if (rebase) {
      range.value = defaultBrushRange(m.data_through);
      page.value = 1;
    }
    void fetchBrushWarnings()
      .then((w) => {
        warnings.value = w;
      })
      .catch(() => {
        warnings.value = [];
      });
    await load();
    if (tab.value === "chart") void loadShops();
    refreshState.value = "done";
    refreshMsg.value = r.reason;
    lastRefreshAt.value = new Date().toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch (e) {
    refreshState.value = "error";
    refreshMsg.value = `数据已导入，但页面重拉失败：${classifyBrushError(e).message}`;
  }
}

// --------------------------------------------------------------- 事件
/** 区间变化（DateRangePicker 的 change） */
function onRange(v: { start: string; end: string }): void {
  range.value = v;
  reload();
}
/** 店铺变化（AppSelect 的 update:modelValue） */
function onShop(v: number | string | undefined): void {
  shop.value = String(v ?? "");
  reload();
}
/** 分组维度切换 */
function onGroup(g: BrushGroupBy): void {
  if (group.value === g) return;
  group.value = g;
  reload();
}
/** 每页行数变化：装箱变了 ⇒ 页数变了，回到第 1 页 */
function onSize(v: number | string | undefined): void {
  size.value = clampPageSize(v, meta.value?.page_sizes ?? BRUSH_PAGE_SIZES);
  reload();
}
/** 翻页 */
function goPage(p: number): void {
  const total = data.value?.total_pages ?? 1;
  const next = Math.max(1, Math.min(p, total));
  if (next === page.value) return;
  page.value = next;
  void load();
}
/** 跳页输入框回车 / GO */
function onJump(): void {
  const n = Number(jumpText.value);
  if (!Number.isFinite(n) || n < 1) {
    jumpText.value = "";
    return;
  }
  goPage(Math.floor(n));
  jumpText.value = "";
}
/** 切视图 */
function onTab(t: "table" | "chart"): void {
  if (tab.value === t) return;
  tab.value = t;
  if (t === "chart" && !shopsAgg.value.length) void loadShops();
  // 概览视图把表格 display:none 掉，表头高度实测会归零 ⇒ 切回来必须重新量一次
  void nextTick(syncStickyOffsets);
}
/** 重置筛选：回到「最近一天 · 全部店铺 · 按日期分类 · 每页 50」 */
function onReset(): void {
  shop.value = "";
  group.value = "date";
  size.value = BRUSH_DEFAULT_PAGE_SIZE;
  range.value = defaultBrushRange(meta.value?.data_through);
  reload();
  toast(`已重置为：${rangeLabel.value} · 全部店铺 · 按日期分类`);
}
/** 展开/收起警示条明细 */
function toggleAlert(): void {
  alertOpen.value = !alertOpen.value;
}

// --------------------------------------------------------------- 写：鉴权链
/**
 * 确保本会话有写令牌；没有就弹口令层，验证通过后继续执行 `action`。
 *
 * @remarks 口令层是**通用前置**而不是每个按钮各写一份：三个写入口
 * （新增 / 删除 / 撤销墓碑）共用一条链，漏一个就会出现「点了没反应」。
 * 令牌过期由后端判定（401），前端不自己算时间。
 *
 * @param action - 拿到令牌后要执行的写操作。
 * @returns {Promise<void>}
 * @example
 * ```ts
 * await withAuth(() => doDelete(row));
 * ```
 */
async function withAuth(action: () => Promise<void>): Promise<void> {
  if (!writeEnabled.value) {
    toast("服务端未配置 JD_OPS_WRITE_PASSWORD，写入口已关闭");
    return;
  }
  if (getBrushToken()) {
    await action();
    return;
  }
  pendingAction = action;
  pwd.value = "";
  pwdErr.value = "";
  pwdOpen.value = true;
}

/** 口令层「验证」按钮 */
async function onAuth(): Promise<void> {
  if (!pwd.value || writing.value) return;
  writing.value = true;
  pwdErr.value = "";
  try {
    const r = await authBrushOrder(pwd.value);
    setBrushToken(r.token, r.expires_in);
    hasToken.value = true;
    tokenTtl.value = r.expires_in;
    pwdOpen.value = false;
    const act = pendingAction;
    pendingAction = null;
    if (act) await act();
  } catch (e) {
    const v = classifyBrushError(e);
    pwdErr.value = v.kind === "disabled" ? v.message : "口令不正确，请重试";
    clearBrushToken();
    hasToken.value = false;
  } finally {
    writing.value = false;
  }
}

/** 口令层「以后再说」：丢弃待执行动作 */
function onAuthCancel(): void {
  pendingAction = null;
  pwdOpen.value = false;
}

/**
 * 写请求的公共收尾：401 时清令牌并重新弹口令，其它错误交给调用方展示。
 *
 * @param e - catch 到的异常。
 * @returns 分类结果（调用方据此决定红字位置）
 * @example
 * ```ts
 * const v = handleWriteError(e); if (v.kind === "auth") { ... }
 * ```
 */
function handleWriteError(e: unknown): { kind: string; message: string } {
  const v = classifyBrushError(e);
  if (v.kind === "auth") {
    clearBrushToken();
    hasToken.value = false;
    toast("写授权已过期，请重新输入口令");
  }
  return v;
}

// --------------------------------------------------------------- 写：新增
/** 打开新增弹层；`seed` 为所点行（沿用其日期/店铺） */
function openAdd(seed?: BrushRow): void {
  const through = meta.value?.data_through ?? "";
  form.value = {
    date: seed?.date ?? through,
    shop: seed?.shop ?? (meta.value?.shops.length === 1 ? meta.value.shops[0] : ""),
    order_no: "",
    amount: "",
    commission: "",
  };
  formErrs.value = {};
  tombstoneOrder.value = "";
  addSeedTip.value = seed ? `在 ${seed.date} · ${seed.shop} 下追加一条记录` : "新增一条记录";
  addOpen.value = true;
}

/** 提交新增 */
async function onSubmitAdd(): Promise<void> {
  const errs = validateBrushForm(form.value);
  formErrs.value = errs;
  if (Object.keys(errs).length) return;
  await withAuth(async () => {
    writing.value = true;
    try {
      const r = await createBrushRow(toBrushPayload(form.value));
      formErrs.value = {};
      addOpen.value = false;
      await afterWrite(`已新增 ${r.order_no}（人工记录，导入不会覆盖）`, r.row_id);
    } catch (e) {
      const v = classifyBrushError(e);
      if (v.kind === "invalid") {
        formErrs.value = v.fields ?? {};
        const t = tombstoneFromFields(v.fields, form.value.order_no);
        tombstoneOrder.value = t ? t.orderNo : "";
        toast(v.message);
      } else if (v.kind !== "auth") {
        toast(v.message);
      }
    } finally {
      writing.value = false;
    }
  });
}

/** 撤销墓碑并保留表单内容，让用户直接点保存重试 */
async function onRestoreAndRetry(): Promise<void> {
  const orderNo = tombstoneOrder.value;
  if (!orderNo) return;
  await withAuth(async () => {
    writing.value = true;
    try {
      await restoreBrushTombstone(orderNo);
      tombstoneOrder.value = "";
      formErrs.value = {};
      toast("墓碑已撤销：下一次导入会恢复该记录（现在可直接保存补录）");
    } catch (e) {
      const v = handleWriteError(e);
      if (v.kind !== "auth") toast(v.message);
    } finally {
      writing.value = false;
    }
  });
}

// --------------------------------------------------------------- 写：删除 / 撤销墓碑
/** 打开删除确认层 */
function openDel(row: BrushRow): void {
  delTarget.value = row;
}

/** 确认删除 */
async function onConfirmDel(): Promise<void> {
  const row = delTarget.value;
  if (!row) return;
  await withAuth(async () => {
    writing.value = true;
    try {
      const r = await deleteBrushRow(row.id);
      delTarget.value = null;
      deletedThisSession.value = [
        { order_no: r.order_no || row.order_no, date: row.date, shop: row.shop },
        ...deletedThisSession.value,
      ];
      await afterWrite(`已删除 ${r.order_no || row.order_no}（已登记墓碑，下次导入不会复活）`, null);
    } catch (e) {
      const v = handleWriteError(e);
      if (v.kind !== "auth") toast(v.message);
    } finally {
      writing.value = false;
    }
  });
}

/** 撤销某订单号的墓碑 */
async function onRestore(orderNo: string): Promise<void> {
  await withAuth(async () => {
    writing.value = true;
    try {
      await restoreBrushTombstone(orderNo);
      deletedThisSession.value = deletedThisSession.value.filter((x) => x.order_no !== orderNo);
      toast(`已撤销 ${orderNo} 的墓碑：下一次导入会恢复该行`);
    } catch (e) {
      const v = handleWriteError(e);
      if (v.kind !== "auth") toast(v.message);
    } finally {
      writing.value = false;
    }
  });
}

/**
 * 写成功后的收尾：区间可能要外扩（新增的日期落在当前区间外），
 * 于是重拉 meta + 明细，并把 KPI 与表格一起刷新。
 *
 * @param msg - 提示文案
 * @param rowId - 新增行的主键；非空时高亮定位到它
 * @returns {Promise<void>}
 * @example
 * ```ts
 * await afterWrite("已新增 3689…（人工记录）", 128);
 * ```
 */
async function afterWrite(msg: string, rowId: number | null): Promise<void> {
  toast(msg);
  const target = rowId;
  try {
    meta.value = await fetchBrushMeta();
  } catch {
    /* meta 失败不影响刚写完的行，保留旧值 */
  }
  await load();
  if (target === null) return;
  // 等流式把这行铺出来再定位（行可能在第 3 批），否则 scrollIntoView 找不到节点
  await nextTick();
  if (flashTimer) clearTimeout(flashTimer);
  flashTimer = setTimeout(() => {
    flashId.value = target;
    const el = document.querySelector(`[data-row-id="${target}"]`);
    if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
    flashTimer = setTimeout(() => {
      flashId.value = null;
    }, 1600);
  }, FLASH_DELAY_MS);
}

/** 删除确认层的显隐回调（关闭时清空目标行，避免下次打开复述旧数据）。 */
function onDelDialog(v: boolean): void {
  if (!v) delTarget.value = null;
}

// ------------------------------------------------------- 吸顶停靠线实测
/**
 * 表头与组名行要吸在「吸顶工具条」下方，停靠线由工具条的**实测高度**决定。
 * ⛔ 写死这个高度：`.filters` 是 flex-wrap，店铺变多、字号放大、切到概览视图
 * （隐藏「展示形式 / 每页」）都会让工具条换行变高，算错就露缝或压住工具条
 * （ops-daily 的 D11 补缝盖住副标题即同类坑）。
 * 这里只负责「量」，相加的几何留在 CSS，⛔ 同一份数字两处维护。
 */
const toolbarEl = ref<HTMLElement | null>(null);
const headCellEl = ref<HTMLElement | null>(null);
const toolbarH = ref(0);
const headH = ref(0);
const stickPad = ref(0);
let stickyRo: ResizeObserver | null = null;

/** 实测高度下发给 scoped 样式（sticky 的 top 用它做 calc）。 */
const stickyVars = computed(() => ({
  "--brush-toolbar-h": `${toolbarH.value}px`,
  "--brush-head-h": `${headH.value}px`,
  "--brush-stick-pad": `${stickPad.value}px`,
}));

/** 同步一次实测值：工具条或表头任一换行、字号缩放都要重算。 */
function syncStickyOffsets(): void {
  toolbarH.value = toolbarEl.value?.offsetHeight ?? 0;
  headH.value = headCellEl.value?.offsetHeight ?? 0;
  // sticky 的基准是滚动容器的**内容盒**，`.main` 的 padding-top 会把吸附线整体下移，
  // 深滚时最上面露出一条滚过的行（实测 20px）⇒ 一并量出来抵掉。
  const main = document.querySelector<HTMLElement>('[data-testid="app-main"]');
  stickPad.value = main ? Number.parseFloat(getComputedStyle(main).paddingTop) || 0 : 0;
}

// --------------------------------------------------------------- 生命周期
onMounted(() => {
  // 交棒：路由级遮罩由本页首屏骨架接管（router.ts 的 navigating 名单已包含本页）
  ui.setNavigating(false);
  void boot();
  stickyRo = new ResizeObserver(syncStickyOffsets);
  if (toolbarEl.value) stickyRo.observe(toolbarEl.value);
  if (headCellEl.value) stickyRo.observe(headCellEl.value);
  syncStickyOffsets();
});

onBeforeUnmount(() => {
  // ⚠️ 只 stopStream 不够：在途 fetch 的回调会写已卸载组件的 ref，必须一起 abort
  stopStream();
  ctrl?.abort();
  if (toastTimer) clearTimeout(toastTimer);
  if (flashTimer) clearTimeout(flashTimer);
  stickyRo?.disconnect();
  stickyRo = null;
});
</script>

<template>
  <div class="brush" data-testid="brush-view" :style="stickyVars">
    <div class="wrap">
      <!-- 页头：⛔ 不放行级写按钮（新增/删除只在明细表操作列）；「刷新数据」是重放源文件夹的模块级动作，不加口令 -->
      <div class="hd">
        <div class="bar"></div>
        <h1>刷单数据</h1>
        <!-- <div class="chip">业务模块</div> -->
        <div class="sp"></div>
        <div class="meta">
          数据截至 <b>{{ meta?.data_through ?? "—" }}</b> · 最近导入
          <b>{{ formatMinute(meta?.last_ingested_at) }}</b> · 共 <b>{{ meta?.total_rows ?? 0 }}</b> 条
        </div>
        <!-- 手动刷新：两个 Tab 共用（放页头，不参与吸顶工具条的几何计算）。
             描边蓝 = 辅助动作，与明细操作列的实心写按钮区分主次。 -->
        <div class="hd-tools">
          <span v-if="lastRefreshAt" class="brush-refresh-time">上次刷新 {{ lastRefreshAt }}</span>
          <button
            type="button"
            class="brush-refresh-btn"
            :disabled="refreshState === 'running'"
            data-testid="brush-refresh-btn"
            title="重新读取刷单数据表并入库（只刷新刷单数据，不跑 POP / 库存链路）"
            @click="refreshBrushData"
          >
            <span class="brush-refresh-ico" :class="{ spinning: refreshState === 'running' }">
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <polyline points="23 4 23 10 17 10" />
                <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
              </svg>
            </span>
            <span>{{ refreshBtnText }}</span>
          </button>
          <span
            v-if="refreshState !== 'idle'"
            class="brush-refresh-pill"
            :class="refreshPillClass"
            data-testid="brush-refresh-pill"
          >
            {{ refreshMsg }}
          </span>
        </div>
      </div>

      <p v-if="pageError" class="perr" data-testid="brush-error">{{ pageError }}</p>

      <!-- 导入告警警示条：收起态只报计数，展开看逐条明细（列名别名 / 跳行 / 表头异常） -->
      <div
        v-if="alert"
        class="alert"
        :class="{ open: alertOpen, danger: alert.danger }"
        data-testid="brush-alert"
        role="button"
        tabindex="0"
        @click="toggleAlert"
        @keyup.enter="toggleAlert"
      >
        <span class="tw">▶</span>
        <span class="cnt">{{ alert.text }}</span>
        <span class="sp"></span>
        <span class="hint">点按{{ alertOpen ? "收起" : "展开" }}</span>
        <div v-if="alertOpen" class="list" data-testid="brush-alert-list">
          <p v-if="!warnings.length" class="lv-none">明细已清理（告警表只保留最近若干条）</p>
          <div v-for="w in warnings" :key="w.id" class="li">
            <span class="lv" :class="warningTone(w.level).tone">{{ warningTone(w.level).label }}</span>
            <span class="wp">{{ w.rel_path }}</span>
            <span v-if="w.sheet && w.sheet !== '-'" class="sh">「{{ w.sheet }}」</span>
            <span class="wd">{{ w.detail }}</span>
          </div>
        </div>
      </div>

      <div class="tabs-row">
        <div class="view-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            :class="{ on: tab === 'table' }"
            :aria-selected="tab === 'table'"
            data-testid="brush-tab-table"
            @click="onTab('table')"
          >
            刷单明细
          </button>
          <button
            type="button"
            role="tab"
            :class="{ on: tab === 'chart' }"
            :aria-selected="tab === 'chart'"
            data-testid="brush-tab-chart"
            @click="onTab('chart')"
          >
            数据概览
          </button>
        </div>
        <span v-if="tab === 'chart'" class="legend">
          <i class="sw sw-amt"></i>金额 <i class="sw sw-cm"></i>佣金 · 柱长 = 店铺刷单总金额（金额 + 佣金），随筛选实时重算
        </span>
        <span v-else class="legend">
          1.合计 = 金额 + 佣金  2.默认展示最近一天的数据
        </span>
      </div>

      <!-- 工具条：两个视图共享，切视图不丢筛选 -->
      <div class="toolbar" data-testid="brush-toolbar" ref="toolbarEl">
        <div class="filters">
          <!-- ⛔ 用 <label> 包 DateRangePicker：label 会把落在非交互内容上的点击转发给
               它的第一个 labelable 后代（= 选择器触发按钮），面板里每次选日都会被
               openPanel() 重置回 props，实测「日期选不上」。纯展示文案用 div。 -->
          <div class="field">
            日期区间
            <DateRangePicker
              :start="range.start"
              :end="range.end"
              :min="meta?.date_from ?? ''"
              :max="meta?.data_through ?? ''"
              show-last-day
              @change="onRange"
            />
          </div>
          <label class="field">
            店铺
            <AppSelect
              :model-value="shop"
              :options="shopSel"
              :width="150"
              placeholder="全部店铺"
              :empty-values="[undefined, null]"
              data-testid="brush-shop-filter"
              @update:model-value="onShop"
            />
          </label>
          <div v-if="tab === 'table'" class="table-only">
            <div class="sep"></div>
            <div class="pills">
              <span class="pill-lb">展示形式：</span>
              <button
                type="button"
                class="pill"
                :class="{ on: group === 'date' }"
                data-testid="brush-group-date"
                @click="onGroup('date')"
              >
                按日期分类
              </button>
              <button
                type="button"
                class="pill"
                :class="{ on: group === 'shop' }"
                data-testid="brush-group-shop"
                @click="onGroup('shop')"
              >
                按店铺分类
              </button>
            </div>
            <label class="field">
              每页
              <AppSelect
                :model-value="size"
                :options="sizeOptions"
                :width="104"
                data-testid="brush-size"
                @update:model-value="onSize"
              />
            </label>
          </div>
          <button type="button" class="resets" data-testid="brush-reset" @click="onReset">重置筛选</button>
        </div>
      </div>

      <!-- 视图 B：数据概览（纯图表，写入口不在此处） -->
      <div v-show="tab === 'chart'" class="pane" data-testid="brush-pane-chart">
        <BrushOverview :kpi="data?.kpi ?? null" :shops="shopsAgg" :range="range" :loading="chartLoading" />
      </div>

      <!-- 视图 A：刷单明细（默认视图） -->
      <div v-show="tab === 'table'" class="pane" data-testid="brush-pane-table">
        <div class="card">
          <div class="tbl-hd">
            <h3>{{ group === "date" ? "按日期分类" : "按店铺分类" }}</h3>
            <span class="sub">{{ pageInfo }}</span>
            <span class="sp"></span>
            <button
              type="button"
              class="btn brush-export-open"
              :disabled="!meta?.data_through"
              data-testid="brush-export-open"
              title="按月 / 按年导出全部明细（1 个文件，3 个 sheet）"
              @click="openExport"
            >
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <polyline points="7 10 12 15 17 10" />
                <line x1="12" y1="15" x2="12" y2="3" />
              </svg>
              导出
            </button>
            <button
              v-if="deletedThisSession.length"
              type="button"
              class="btn btn-ghost btn-sm"
              data-testid="brush-tombs-open"
              @click="tombPanelOpen = true"
            >
              已删除 {{ deletedThisSession.length }} 条
            </button>
            <button
              v-if="writeEnabled"
              type="button"
              class="btn btn-new btn-sm"
              data-testid="brush-add-open"
              @click="openAdd()"
            >
              ＋ 新增记录
            </button>
          </div>
          <table class="tbl" data-testid="brush-table">
            <thead>
              <tr>
                <th class="c-seq" ref="headCellEl">序号</th>
                <th class="c-date">日期</th>
                <th class="c-shop">店铺</th>
                <th class="c-order">订单号</th>
                <th class="c-amt">金额</th>
                <th class="c-cm">佣金</th>
                <th class="c-total">合计</th>
                <th class="c-ops">操作</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="(ln, i) in visibleLines" :key="ln.kind + '-' + (ln.kind === 'row' ? ln.row.id : i)">
                <tr v-if="ln.kind === 'grp'" class="grp">
                  <td colspan="8">{{ ln.text }}</td>
                </tr>
                <tr
                  v-else-if="ln.kind === 'row'"
                  class="dt"
                  :class="{ flash: flashId === ln.row.id }"
                  :data-row-id="ln.row.id"
                >
                  <td>{{ ln.seq }}</td>
                  <td>{{ ln.row.date }}</td>
                  <td>
                    {{ ln.row.shop }}
                    <span v-if="ln.row.is_manual" class="badge-m" title="页面手工新增，导入不会覆盖">人工</span>
                  </td>
                  <td><span class="mono">{{ ln.row.order_no }}</span></td>
                  <td>{{ formatMoney(ln.row.amount) }}</td>
                  <td>{{ formatMoney(ln.row.commission) }}</td>
                  <td>{{ formatMoney(brushTotal(ln.row.amount, ln.row.commission)) }}</td>
                  <td class="ops">
                    <span v-if="writeEnabled" class="acts">
                      <button type="button" class="btn btn-new btn-sm" @click="openAdd(ln.row)">新增</button>
                      <button
                        type="button"
                        class="btn btn-del btn-sm"
                        :data-testid="'brush-del-' + ln.row.order_no"
                        @click="openDel(ln.row)"
                      >
                        删除
                      </button>
                    </span>
                    <span v-else class="ro">只读</span>
                  </td>
                </tr>
                <tr v-else class="sum">
                  <td></td>
                  <td colspan="2">{{ ln.label }}</td>
                  <td>{{ ln.orders }} 单</td>
                  <td>{{ formatMoney(ln.amount) }}</td>
                  <td>{{ formatMoney(ln.commission) }}</td>
                  <td>{{ formatMoney(brushTotal(ln.amount, ln.commission)) }}</td>
                  <td></td>
                </tr>
              </template>
              <tr v-for="n in skeletonCount" :key="'sk-' + n" class="sk">
                <td colspan="8">
                  <div class="skbar" :style="{ width: 58 + ((n * 7) % 34) + '%' }"></div>
                </td>
              </tr>
              <tr v-if="loading && !lines.length" class="sk">
                <td colspan="8"><div class="skbar" style="width: 80%"></div></td>
              </tr>
              <tr v-if="!loading && !lines.length" class="blank">
                <td colspan="8">
                  当前筛选条件下无数据
                  <button
                    v-if="writeEnabled"
                    type="button"
                    class="lnk"
                    data-testid="brush-add-empty"
                    @click="openAdd()"
                  >
                    新增一条记录
                  </button>
                </td>
              </tr>
            </tbody>
          </table>

          <div class="pager" data-testid="brush-pager">
            <span>{{ pageInfo }}</span>
            <span class="sp"></span>
            <span v-if="streaming" class="stream-tip">流式加载中…</span>
            <button type="button" class="pg" :disabled="page <= 1" data-testid="brush-prev" @click="goPage(page - 1)">
              ‹
            </button>
            <span class="pg-nums">
              <template v-for="(p, i) in pageItems" :key="'pi-' + i">
                <span v-if="p === null" class="pg-el">…</span>
                <button v-else type="button" class="pg" :class="{ on: p === page }" @click="goPage(p)">{{ p }}</button>
              </template>
            </span>
            <button
              type="button"
              class="pg"
              :disabled="page >= (data?.total_pages ?? 1)"
              data-testid="brush-next"
              @click="goPage(page + 1)"
            >
              ›
            </button>
            <span class="jump">
              跳至
              <input
                v-model="jumpText"
                type="number"
                min="1"
                :max="data?.total_pages ?? 1"
                data-testid="brush-jump"
                @keyup.enter="onJump"
              />
              <button type="button" class="pg" data-testid="brush-jump-go" @click="onJump">GO</button>
            </span>
          </div>
        </div>
      </div>

      <p class="foot">
        数据源：<code>ResourceData/刷单数据表/yyyy-mm/*.xlsx</code>，只取日期 / 店铺 / 订单 / 金额 / 佣金五列；
        合计行与空行在入库前已过滤，列名变体（如「订单号」）按别名自动映射并在上方警示条留痕。
      </p>
    </div>

    <!-- 已删除记录（墓碑）弹层：后端没有墓碑列表端点，这里列**本次会话**删过的行 -->
    <AppDialog v-model="tombPanelOpen" title="本次会话已删除的记录" :width="460" close-testid="brush-tomb-close">
      <div class="dlg-brush">
        <p class="tip">
          删除会登记<b>墓碑</b>：下一次导入不会把这些记录写回库。撤销墓碑后，该行会在<b>下一次导入</b>时恢复
          （不是当场回表）。
        </p>
        <ul v-if="deletedThisSession.length" class="tomb-list" data-testid="brush-tomb-list">
          <li v-for="t in deletedThisSession" :key="t.order_no">
            <span class="mono">{{ t.order_no }}</span>
            <span class="tm">{{ t.date }} · {{ t.shop }}</span>
            <button type="button" class="lnk" :disabled="writing" @click="onRestore(t.order_no)">撤销墓碑</button>
          </li>
        </ul>
        <p v-else class="tip">本次会话还没有删除过记录。</p>
      </div>
    </AppDialog>

    <!-- 新增弹层 -->
    <AppDialog v-model="addOpen" title="新增刷单记录" :width="440" close-testid="brush-add-close">
      <div class="dlg-brush">
        <p class="seed">{{ addSeedTip }}</p>
        <div class="row2">
          <label class="fld">
            日期
            <input v-model="form.date" type="date" data-testid="brush-add-date" />
            <span class="fe">{{ formErrs.date }}</span>
          </label>
          <label class="fld">
            店铺
            <input v-model="form.shop" list="brush-shop-list" placeholder="选择或输入新店铺" data-testid="brush-add-shop" />
            <datalist id="brush-shop-list">
              <option v-for="s in meta?.shops ?? []" :key="s" :value="s"></option>
            </datalist>
            <span class="fe">{{ formErrs.shop }}</span>
          </label>
        </div>
        <label class="fld">
          订单号
          <input
            v-model="form.order_no"
            inputmode="numeric"
            placeholder="如 3692406001234567"
            data-testid="brush-add-order"
          />
          <span class="fe">{{ formErrs.order_no }}</span>
          <button
            v-if="tombstoneOrder"
            type="button"
            class="lnk"
            data-testid="brush-restore-tomb"
            :disabled="writing"
            @click="onRestoreAndRetry"
          >
            撤销该订单号的墓碑并重试
          </button>
        </label>
        <div class="row2">
          <label class="fld">
            金额（元）
            <input v-model="form.amount" inputmode="decimal" placeholder="如 64.80" data-testid="brush-add-amount" />
            <span class="fe">{{ formErrs.amount }}</span>
          </label>
          <label class="fld">
            佣金（元）
            <input v-model="form.commission" inputmode="decimal" placeholder="如 9" data-testid="brush-add-commission" />
            <span class="fe">{{ formErrs.commission }}</span>
          </label>
        </div>
        <p class="tip">人工新增的记录标记为 <b>is_manual</b>，下次导入源文件时不会被覆盖。</p>
        <div class="df">
          <button type="button" class="btn btn-ghost" data-testid="brush-add-cancel" @click="addOpen = false">取消</button>
          <button type="button" class="btn" :disabled="writing" data-testid="brush-add-save" @click="onSubmitAdd">
            {{ writing ? "保存中…" : "保存" }}
          </button>
        </div>
      </div>
    </AppDialog>

    <!-- 删除确认 -->
    <AppDialog
      :model-value="!!delTarget"
      title="删除记录"
      :width="380"
      close-testid="brush-del-close"
      @update:model-value="onDelDialog"
    >
      <div class="dlg-brush">
        <p v-if="delTarget" class="del-text" data-testid="brush-del-text">
          确认删除订单 <b class="mono">{{ delTarget.order_no }}</b
          ><br />
          {{ delTarget.date }} · {{ delTarget.shop }} · 金额 {{ formatMoney(delTarget.amount) }} · 佣金
          {{ formatMoney(delTarget.commission) }}
        </p>
        <p class="tip">删除会登记<b>墓碑</b>：下次导入不会把这条记录重新写回库。</p>
        <div class="df">
          <button type="button" class="btn btn-ghost" data-testid="brush-del-cancel" @click="delTarget = null">取消</button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="writing"
            data-testid="brush-del-ok"
            @click="onConfirmDel"
          >
            {{ writing ? "删除中…" : "确认删除" }}
          </button>
        </div>
      </div>
    </AppDialog>

    <!-- 写口令 -->
    <AppDialog v-model="pwdOpen" title="验证写口令" :width="380" close-testid="brush-pwd-close">
      <div class="dlg-brush">
        <p class="tip">
          本次会话首次改动需要验证一次口令<span v-if="tokenTtl">（有效 {{ Math.round(tokenTtl / 60) }} 分钟）</span>，
          之后自动带上写权限。
        </p>
        <label class="fld">
          写操作口令
          <input
            v-model="pwd"
            type="password"
            autocomplete="off"
            placeholder="与运营数据页同一份 .env 口令"
            data-testid="brush-pwd-input"
            @keyup.enter="onAuth"
          />
          <span class="fe">{{ pwdErr }}</span>
        </label>
        <div class="df">
          <button type="button" class="btn btn-ghost" data-testid="brush-pwd-cancel" @click="onAuthCancel">以后再说</button>
          <button type="button" class="btn" :disabled="writing || !pwd" data-testid="brush-pwd-ok" @click="onAuth">
            {{ writing ? "验证中…" : "验证" }}
          </button>
        </div>
      </div>
    </AppDialog>

    <!-- 导出弹窗：粒度（月/年）+ 期间 + 店铺范围；提交后浏览器下载 xlsx -->
    <AppDialog v-model="exportOpen" title="导出刷单数据" :width="440" close-testid="brush-export-close">
      <div class="dlg-brush">
        <div class="fld">
          导出粒度
          <div class="pills" role="group" aria-label="导出粒度">
            <button
              type="button"
              class="pill"
              :class="{ on: exportKind === 'month' }"
              data-testid="brush-export-kind-month"
              @click="onExportKind('month')"
            >
              按月
            </button>
            <button
              type="button"
              class="pill"
              :class="{ on: exportKind === 'year' }"
              data-testid="brush-export-kind-year"
              @click="onExportKind('year')"
            >
              按年
            </button>
          </div>
        </div>
        <label class="fld">
          {{ exportKind === "month" ? "选择月份" : "选择年份" }}
          <AppSelect
            :model-value="exportPeriod"
            :options="exportPeriodOptions"
            :width="368"
            placeholder="暂无可导出期间"
            data-testid="brush-export-period"
            @update:model-value="onExportPeriod"
          />
        </label>
        <label class="fld">
          店铺范围
          <AppSelect
            :model-value="exportShop"
            :options="shopSel"
            :width="368"
            :empty-values="[undefined, null]"
            placeholder="全部店铺"
            data-testid="brush-export-shop"
            @update:model-value="onExportShop"
          />
        </label>
        <p class="tip">
          将生成 1 个 Excel（<b>3 个 sheet</b>）：全部数据 / 按日期分类 / 按店铺分类；
          后两者带组小计与表尾总计。店铺范围由本弹窗决定，不受页面筛选影响。
        </p>
        <p v-if="exportErr" class="fe export-err" data-testid="brush-export-err">{{ exportErr }}</p>
        <div class="df">
          <button type="button" class="btn btn-ghost" data-testid="brush-export-cancel" @click="exportOpen = false">
            取消
          </button>
          <button
            type="button"
            class="btn"
            :disabled="exporting || !exportPeriod"
            data-testid="brush-export-run"
            @click="runExport"
          >
            {{ exporting ? "导出中…" : "导出 xlsx" }}
          </button>
        </div>
      </div>
    </AppDialog>

    <div class="toast" :class="{ on: toastOn }" data-testid="brush-toast">{{ toastText }}</div>
  </div>
</template>

<style scoped>
/* ============================================================
   局部「克制蓝」主题（照 InventoryView.vue:788-811 的覆盖写法）
   ⚠️ 只在 .brush 作用域内改写品牌令牌，全局 style.css 仍是品牌红，
      其它页面 0 变化；EP 组件通过 style.css 的 --el-* 映射层自动跟随，
      所以这里改 --color-brand 即可让弹层里的 EP 控件一起变蓝。
   ⚠️ 弹层（AppDialog）内容 teleport 到 body，脱离 .brush 作用域，
      因此把同一组令牌再挂到 .dlg-brush 上（选择器共用一份声明，⛔ 不复制值）。
   新增的 warn-flash 三个局部色：语义是「警示底/警示软底/新增定位闪」，
   全站没有对应令牌，刻意只在本页定义，不污染全局梯度。
   ============================================================ */
.brush,
.dlg-brush {
  --color-brand: #2563eb;
  --color-brand-dark: #1d4ed8;
  --color-brand-darker: #1e40af;
  --color-brand-tint: #eff6ff;
  --color-brand-tint-2: #f0f6ff;
  --color-brand-tint-3: #f5f8ff;
  --color-brand-tint-4: #f5f8ff;
  /* 外框线三档（2026-11-26 加深）：原 #bfdbfe / #eef2f7 在白底只有 1.1~1.4:1，看不清。
     容器一档（卡片/工具条/页签外壳）、可点控件再深一档（按钮/输入/分页/胶囊）、
     表格行线只提一档（密集表格不能变网格布）。 */
  --color-brand-border: #60a5fa;
  --color-brand-border-2: #dbeafe;
  --color-brand-border-3: #93c5fd;
  --color-surface-head: #dbeafe;
  --color-bg: #f6f8fb;
  --color-border-2: #cbd5e1;
  --color-border-4: #e2e8f0;
  --brush-ctl-line: #94a3b8;
  --brush-warn-bg: #fffbeb;
  --brush-warn-soft: #fef3c7;
  --brush-flash: #fef9c3;
}
.brush {
  background: var(--color-bg);
  border-radius: var(--radius-lg);
  padding: 18px;
  min-height: 100%;
  box-sizing: border-box;
  font-size: calc(14px * var(--font-scale));
  color: var(--color-text);
  /* 吸顶堆叠（工具条 → 表头 → 组名行）的停靠线与层级在此一次定清，组件里只引用。
     工具条高、表头高、.main 的 padding-top 由 syncStickyOffsets() 实测下发（见脚本区块）。 */
  --brush-stick-th: calc(var(--brush-toolbar-h, 0px) - var(--brush-stick-pad, 0px));
  --brush-stick-grp: calc(var(--brush-stick-th) + var(--brush-head-h, 0px));
  /* 层级从上到下：筛选区压住表头，表头压住组名行 */
  --brush-z-bar: 5;
  --brush-z-th: 3;
  --brush-z-grp: 2;
}
.wrap {
  max-width: 1240px;
  margin: 0 auto;
}

/* 页头 */
.hd {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}
.hd .bar {
  width: 4px;
  height: 20px;
  background: var(--color-brand);
  border-radius: 2px;
}
.hd h1 {
  font-size: calc(19px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
}
.hd .chip {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  padding: 2px 8px;
}
.hd .sp {
  flex: 1;
}
.hd .meta {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
/* ---------- 手动刷新（页头右侧） ---------- */
.hd-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.brush-refresh-time {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  white-space: nowrap;
}
/* 描边蓝 = 辅助动作，与明细操作列的实心写按钮区分主次 */
.brush-refresh-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--color-brand-border);
  background: var(--color-surface);
  color: var(--color-brand);
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.brush-refresh-btn svg {
  width: 14px;
  height: 14px;
}
.brush-refresh-btn:hover:not(:disabled) {
  background: var(--color-brand-tint);
  border-color: var(--color-brand);
}
.brush-refresh-btn:disabled {
  background: var(--color-brand-tint);
  color: var(--color-brand);
  cursor: not-allowed;
}
.brush-refresh-ico {
  display: inline-flex;
  align-items: center;
}
.brush-refresh-ico.spinning svg {
  animation: brush-refresh-spin 0.8s linear infinite;
}
@keyframes brush-refresh-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .brush-refresh-ico.spinning svg {
    animation: none;
  }
}
/* 结果胶囊：成功=绿、失败=红、进行中=蓝（只走令牌，⛔ 写魔法色值） */
.brush-refresh-pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: var(--radius-pill);
  font-size: calc(12px * var(--font-scale));
  white-space: nowrap;
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.brush-refresh-pill.is-running {
  background: var(--color-brand-tint);
  color: var(--color-brand);
}
.brush-refresh-pill.is-done {
  background: var(--color-success-tint);
  color: var(--color-success-ink);
}
.brush-refresh-pill.is-error {
  background: var(--color-danger-tint);
  color: var(--color-danger-ink);
}
.perr {
  background: var(--color-danger-tint);
  border: 1px solid var(--color-danger-2);
  color: var(--color-danger-ink);
  border-radius: var(--radius-lg);
  padding: 10px 12px;
  margin-bottom: 14px;
  font-size: calc(13px * var(--font-scale));
}

/* 按钮 */
.btn {
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-brand);
  background: var(--color-brand);
  color: var(--color-surface);
  font-size: calc(13px * var(--font-scale));
  font-weight: 600;
  transition: background 0.15s;
}
.btn:hover {
  background: var(--color-brand-dark);
}
.btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.btn-ghost {
  background: var(--color-surface);
  color: var(--color-text-3);
  border-color: var(--brush-ctl-line);
  font-weight: 400;
}
.btn-ghost:hover {
  color: var(--color-brand);
  border-color: var(--color-brand);
  background: var(--color-surface);
}
.btn-sm {
  height: 26px;
  padding: 0 10px;
  font-size: calc(12px * var(--font-scale));
  font-weight: 400;
}
/* 明细卡片头的导出入口：描边蓝辅助动作，与页头「刷新数据」同一语言
   （实心蓝留给新增/确认类主按钮；比工具条其他次级按钮高 2px 以突出可点） */
.brush-export-open {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 12px;
  border-radius: 8px;
  border: 1px solid var(--color-brand-border);
  background: var(--color-surface);
  color: var(--color-brand);
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.brush-export-open svg {
  width: 14px;
  height: 14px;
}
.brush-export-open:hover:not(:disabled) {
  background: var(--color-brand-tint);
  border-color: var(--color-brand);
}
.btn-del {
  background: transparent;
  border-color: var(--brush-ctl-line);
  color: var(--color-text-5);
}
.btn-del:hover {
  color: var(--color-danger);
  border-color: var(--color-danger);
  background: var(--color-danger-tint);
}
.btn-danger {
  background: var(--color-danger);
  border-color: var(--color-danger);
  color: var(--color-surface);
}
.btn-danger:hover {
  background: var(--color-danger-2);
  border-color: var(--color-danger-2);
}
.btn-new {
  background: transparent;
  border-color: var(--color-brand-border);
  color: var(--color-brand-darker);
}
.btn-new:hover {
  background: var(--color-brand-tint);
  border-color: var(--color-brand);
}
.acts {
  display: flex;
  gap: 6px;
  align-items: center;
  /* flex 容器不吃 text-align，按钮要靠这个才和「操作」表头同侧 */
  justify-content: center;
  white-space: nowrap;
  /* 窄屏时操作列被压到一个按钮宽，两颗按钮竖排比把它们挤到换行/溢出更可读 */
  flex-wrap: wrap;
}
.lnk {
  background: none;
  border: none;
  color: var(--color-brand);
  font-size: calc(12px * var(--font-scale));
  cursor: pointer;
  padding: 2px 4px;
  text-decoration: underline;
}
.lnk:hover {
  color: var(--color-brand-dark);
}
.lnk:disabled {
  color: var(--color-text-6);
  cursor: not-allowed;
}
.ro {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-6);
}

/* 告警警示条 */
.alert {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  background: var(--brush-warn-bg);
  border: 1px solid var(--color-warn-2);
  border-radius: var(--radius-lg);
  padding: 9px 12px;
  margin-bottom: 14px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-warn);
  cursor: pointer;
}
.alert.danger {
  border-color: var(--color-danger);
}
.alert .cnt {
  font-weight: 600;
}
.alert .sp {
  flex: 1;
}
.alert .hint {
  opacity: 0.75;
}
.alert .tw {
  transition: transform 0.15s;
  font-size: calc(11px * var(--font-scale));
}
.alert.open .tw {
  transform: rotate(90deg);
}
.alert .list {
  display: flex;
  width: 100%;
  flex-direction: column;
  gap: 5px;
  margin-top: 6px;
  padding-top: 7px;
  border-top: 1px dashed var(--color-warn-2);
  cursor: default;
}
.alert .li {
  display: flex;
  gap: 6px;
  align-items: baseline;
  flex-wrap: wrap;
}
.alert .lv {
  display: inline-block;
  min-width: 38px;
  text-align: center;
  background: var(--brush-warn-soft);
  border-radius: var(--radius-sm);
  padding: 1px 5px;
  font-size: calc(11px * var(--font-scale));
}
.alert .lv.info {
  background: var(--color-brand-tint);
  color: var(--color-brand-dark);
}
.alert .lv.error {
  background: var(--color-danger-tint);
  color: var(--color-danger-ink);
}
.alert .wp {
  color: var(--color-text-3);
}
.alert .sh {
  color: var(--color-text-4);
}
.alert .wd {
  color: var(--color-text-2);
}
.alert .lv-none {
  color: var(--color-text-5);
}

/* 视图切换 */
.tabs-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.view-tabs {
  display: inline-flex;
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-xl);
  padding: 3px;
  gap: 2px;
}
.view-tabs button {
  border: none;
  background: transparent;
  padding: 7px 16px;
  border-radius: var(--radius-lg);
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-3);
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.view-tabs button:hover {
  color: var(--color-brand);
}
.view-tabs button.on {
  background: var(--color-brand);
  color: var(--color-surface);
  font-weight: 600;
}
.legend {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.sw {
  display: inline-block;
  width: 12px;
  height: 12px;
  border-radius: 3px;
}
.sw-amt {
  background: var(--color-brand);
}
.sw-cm {
  background: var(--color-warn-2);
}

/* 工具条：整条吸顶，阴影走令牌（同一份几何 + 颜色，⛔ 散在组件里） */
.toolbar {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-xl);
  padding: 12px 14px;
  margin-bottom: 14px;
  position: sticky;
  /* 抵掉实测的 .main padding-top，让工具条贴住滚动区上沿（缘由见 syncStickyOffsets） */
  top: calc(-1 * var(--brush-stick-pad, 0px));
  z-index: var(--brush-z-bar);
  box-shadow: var(--shadow-sticky);
}
.filters {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}
/* 子组件的可点控件跟到控件档（--brush-ctl-line）：日期触发框 / 快捷胶囊组、店铺与每页下拉。
   样式分别住在 DateRangePicker.vue / AppSelect.vue（读全局令牌），只能在本页用 :deep 加深。
   ⚠️ 日期触发框的悬停 / 聚焦态由组件自己染品牌蓝，这里用 :not() 让位，避免同权重抢样式；
   EP 的 select 边框是 inset 阴影而不是 border，必须覆盖 box-shadow。 */
.brush :deep(.drp-trigger:not(:hover):not(:focus)),
.brush :deep(.drp-quick) {
  border-color: var(--brush-ctl-line);
}
.brush :deep(.el-select__wrapper),
.dlg-brush :deep(.el-select__wrapper) {
  box-shadow: 0 0 0 1px var(--brush-ctl-line) inset;
}
.brush :deep(.el-select__wrapper:hover),
.dlg-brush :deep(.el-select__wrapper:hover) {
  box-shadow: 0 0 0 1px var(--color-border-3) inset;
}
.brush :deep(.el-select__wrapper.is-focused),
.dlg-brush :deep(.el-select__wrapper.is-focused) {
  box-shadow: 0 0 0 1px var(--color-brand) inset;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.table-only {
  display: flex;
  align-items: flex-end;
  gap: 12px;
}
.pills {
  display: flex;
  gap: 6px;
  align-items: center;
}
.pill {
  font-size: calc(12px * var(--font-scale));
  border: 1px solid var(--brush-ctl-line);
  border-radius: var(--radius-pill);
  padding: 6px 13px;
  color: var(--color-text-4);
  background: var(--color-surface);
  cursor: pointer;
  transition: color 0.15s, border-color 0.15s, background 0.15s;
}
.pill:hover {
  color: var(--color-brand);
  border-color: var(--color-brand);
  background: var(--color-brand-tint);
}
.pill.on {
  background: var(--color-brand);
  border-color: var(--color-brand);
  color: var(--color-surface);
  font-weight: 600;
}
.pill-lb {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  margin-right: 2px;
}
.sep {
  width: 1px;
  height: 20px;
  background: var(--color-border);
  margin: 0 2px;
}
.resets {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-brand);
  background: transparent;
  border: none;
  padding: 8px 2px;
  cursor: pointer;
}
.resets:hover {
  text-decoration: underline;
}

/* 卡片与表格 */
.card {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-xl);
  padding: 14px 16px;
}
.card h3 {
  font-size: calc(14px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-strong);
}
.card .sub {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
.tbl-hd {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.tbl-hd .sp {
  flex: 1;
}
.tbl {
  width: 100%;
  /* ⚠️ 表头要 sticky，边框模型必须是 separate：collapse 模型下边框由表格整体绘制，
     表头吸顶后 1px 底线会留在原位（ops-daily 的 .od-table 同样写法）。
     border-spacing:0 让单元格边框仍紧贴，视觉与原 collapse 一致。 */
  border-collapse: separate;
  border-spacing: 0;
  font-size: calc(13px * var(--font-scale));
  font-variant-numeric: tabular-nums;
}
.tbl th {
  /* 表头与单元格共用居中：金额列放弃了小数点纵向对齐，换来「表头压在哪、内容就在哪」。
     数值列不再单独右对齐——汇总行的单数/金额此前右对齐落在左对齐列里，视觉上像错列。 */
  text-align: center;
  padding: 9px 10px;
  background: var(--color-surface-head);
  color: var(--color-brand-darker);
  font-weight: 600;
  border-bottom: 1px solid var(--color-brand-border);
  white-space: nowrap;
  /* 吸顶第一层：停在工具条下沿（停靠线与层级见 .brush） */
  position: sticky;
  top: var(--brush-stick-th);
  z-index: var(--brush-z-th);
}
.tbl td {
  text-align: center;
  padding: 8px 10px;
  border-bottom: 1px solid var(--color-border-4);
  color: var(--color-text);
}
.tbl tbody tr.dt:hover {
  background: var(--color-brand-tint-3);
}
/* 列宽：⛔ 留下任意一列不设宽度。auto 布局会把表格的富余空间整份塞给没定宽的列
   （原先「店铺」列独吞 ≈528px 富余，店名只要 190px ⇒ 与订单号之间一片空白）；
   逐列定宽后富余按各列比例分摊，窄屏再靠 nowrap 的订单号撑开、可断行的店名让位。 */
.tbl .c-seq {
  width: 52px;
}
.tbl .c-date {
  width: 100px;
}
.tbl .c-shop {
  width: 190px;
}
.tbl .c-order {
  width: 160px;
}
.tbl .c-amt {
  width: 100px;
}
.tbl .c-cm {
  width: 90px;
}
.tbl .c-total {
  width: 108px;
}
.tbl .c-ops {
  width: 120px;
}
/* 窄屏（侧栏挤掉卡片宽度后，840 视口只剩 ≈536px 可用）：8 列里 6 列的内容不可断行
   （16 位订单号、日期、数值、按钮），富余一没剩就把留白让给数据。这里省下的每一像素
   都换来「操作列不被卡片右缘裁掉」，代价是店名折行。
   ⛔ 改用横向滚动容器兜底——那会把 sticky 的滚动基准变成这个小容器，表头吸顶当场
   失效（verify_brush_sticky 的 A2/A5 会红）。 */
@media (max-width: 900px) {
  .brush {
    padding: 8px;
  }
  .card {
    padding: 8px;
  }
  .tbl th,
  .tbl td {
    padding-left: 4px;
    padding-right: 4px;
  }
}
.tbl tr.grp td {
  /* 整行通栏的分段标题（不是某一列的值），左贴边才像「这一组的起点」；
     居中会和下面汇总行的组名撞在一起。 */
  text-align: left;
  background: var(--color-surface-2);
  color: var(--color-text-3);
  font-weight: 600;
  font-size: calc(12px * var(--font-scale));
  border-bottom: 1px solid var(--color-border);
  /* 吸顶第二层：贴在表头下沿，滚过长组时仍认得这批行属于哪一天 / 哪家店。
     同一条线上叠了多个组名时，DOM 靠后的组名会盖住靠前的 ⇒ 只剩当前组可见。 */
  position: sticky;
  top: var(--brush-stick-grp);
  z-index: var(--brush-z-grp);
}
.tbl tr.sum td {
  background: var(--color-brand-tint);
  color: var(--color-brand-darker);
  font-weight: 600;
  border-bottom: 1px solid var(--color-brand-border);
}
.tbl tr.blank td {
  text-align: center;
  padding: 34px 10px;
  color: var(--color-text-6);
}
.tbl .mono {
  font-family: Consolas, "SF Mono", monospace;
  /* 订单号是本表最需要看清的字段（16 位、逐位核对），比正文更大且不降灰度；
     nowrap 保证任何字号档下都不在数字中间断开。 */
  font-size: calc(13.5px * var(--font-scale));
  color: var(--color-text);
  white-space: nowrap;
}
.badge-m {
  display: inline-block;
  font-size: calc(11px * var(--font-scale));
  background: var(--color-success-tint);
  color: var(--color-success-ink);
  border-radius: var(--radius-sm);
  padding: 1px 5px;
  margin-left: 6px;
}
.tbl tr.flash td {
  animation: brush-fl 1.5s ease-out;
}
@keyframes brush-fl {
  0% {
    background: var(--brush-flash);
  }
  100% {
    background: transparent;
  }
}
/* 流式骨架：先铺 shimmer 行，再逐批换成真行（可见行数由 modules 的 advanceStream 推进） */
.tbl tr.sk td {
  border-bottom: 1px solid var(--color-border-4);
}
.skbar {
  height: 11px;
  border-radius: 3px;
  background: linear-gradient(90deg, var(--color-surface-2), var(--color-border-2), var(--color-surface-2));
  background-size: 200% 100%;
  animation: brush-sh 1s linear infinite;
}
@keyframes brush-sh {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}

/* 分页 */
.pager {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
  flex-wrap: wrap;
}
.pager .sp {
  flex: 1;
}
.pg {
  min-width: 30px;
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--brush-ctl-line);
  background: var(--color-surface);
  border-radius: var(--radius-md);
  color: var(--color-text-3);
  font-size: calc(12px * var(--font-scale));
  cursor: pointer;
}
.pg:hover:not(:disabled) {
  color: var(--color-brand);
  border-color: var(--color-brand);
}
.pg.on {
  background: var(--color-brand);
  border-color: var(--color-brand);
  color: var(--color-surface);
  font-weight: 600;
}
.pg:disabled {
  color: var(--color-text-6);
  cursor: not-allowed;
}
.pg-nums {
  display: flex;
  gap: 6px;
}
.pg-el {
  padding: 0 4px;
  color: var(--color-text-6);
}
.jump {
  display: flex;
  align-items: center;
  gap: 5px;
}
.jump input {
  width: 52px;
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--brush-ctl-line);
  border-radius: var(--radius-md);
  font-size: calc(12px * var(--font-scale));
  font-family: inherit;
}
.jump input:focus {
  outline: none;
  border-color: var(--color-brand);
}
.stream-tip {
  color: var(--color-brand);
}

/* 弹层内容（teleport 到 body，靠 .dlg-brush 拿回本页令牌） */
.dlg-brush {
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-2);
}
.seed {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.fld {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.fld input {
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--brush-ctl-line);
  border-radius: var(--radius-md);
  font-size: calc(13px * var(--font-scale));
  font-family: inherit;
  color: var(--color-text);
}
.fld input:focus {
  outline: none;
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-brand-tint);
}
.fe {
  color: var(--color-danger);
  font-size: calc(12px * var(--font-scale));
  min-height: 16px;
}
.tip {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  background: var(--color-brand-tint-3);
  border: 1px solid var(--color-brand-border-3);
  border-radius: var(--radius-md);
  padding: 8px 10px;
  line-height: 1.6;
}
.del-text {
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-2);
  line-height: 1.7;
}
.df {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 4px;
}
.tomb-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 260px;
  overflow: auto;
}
.tomb-list li {
  display: flex;
  align-items: center;
  gap: 10px;
  border-bottom: 1px dashed var(--color-border-2);
  padding-bottom: 6px;
  font-size: calc(12px * var(--font-scale));
}
.tomb-list .tm {
  color: var(--color-text-5);
  flex: 1;
}
.fld + .fld,
.row2 + .row2,
.seed + .row2,
.row2 + .fld,
.fld + .row2,
.fld + .tip,
.tip + .df,
.del-text + .tip,
.tomb-list + .tip {
  margin-top: 12px;
}
.export-err {
  margin-top: 10px;
}

.foot {
  margin-top: 14px;
  font-size: calc(11px * var(--font-scale));
  color: var(--color-text-5);
  line-height: 1.7;
}
.foot code {
  font-family: Consolas, "SF Mono", monospace;
}
.toast {
  position: fixed;
  left: 50%;
  bottom: 34px;
  transform: translate(-50%, 20px);
  background: var(--color-text-strong);
  color: var(--color-surface);
  padding: 10px 16px;
  border-radius: var(--radius-lg);
  font-size: calc(13px * var(--font-scale));
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.25s, transform 0.25s;
  z-index: 300;
  max-width: 80vw;
}
.toast.on {
  opacity: 0.96;
  transform: translate(-50%, 0);
}
</style>
