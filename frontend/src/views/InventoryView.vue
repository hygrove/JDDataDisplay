<script setup lang="ts">
// 库存管理主视图：加载 meta → 拉取矩阵明细与 KPI → 渲染筛选栏 + KPI 卡 + 指标配置 + 矩阵表。
//
// 配色：本视图根节点把 --color-brand 等重写为克制蓝（#2563eb），与全站红品牌隔离，
// 严格对齐 preview/inventory_ui 的 StockHub 浅色 SaaS 风格（白底 / 极浅灰 / 弱阴影 / 单一蓝点缀）。
import { computed, onMounted, ref, watch } from "vue";
import {
  fetchInventoryAlerts,
  fetchInventoryDistributions,
  fetchInventoryMeta,
  fetchInventoryRows,
  fetchInventorySlowCities,
  inventoryMatrixExportUrl,
  postInventoryRefresh,
  putAlertThresholds,
} from "../api";
import { useInventoryMetricsStore } from "../stores/inventoryMetrics";
import { useUiStore } from "../stores/ui";
import type {
  InventoryAlertsSummary,
  InventoryDistributions,
  InventoryFilters,
  InventoryFilterOptions,
  InventoryMeta,
  InventoryMetric,
  InventoryPagedRows,
  InventorySlowCity,
} from "../types";
import { refreshSummary, refreshVerifyWarning } from "../modules/inventory";
import { foldPageItems } from "../modules/pager";
import AlertCityStrip from "../components/inventory/AlertCityStrip.vue";
import InventoryDistCards from "../components/inventory/InventoryDistCards.vue";
import InventoryMetricPanel from "../components/inventory/InventoryMetricPanel.vue";
import InventoryMatrixTable from "../components/inventory/InventoryMatrixTable.vue";
import RestockPanel from "../components/inventory/RestockPanel.vue";
import PopInventoryView from "./PopInventoryView.vue";

/** 库存元信息（指标清单 + 城市/店铺/日期）。 */
const meta = ref<InventoryMeta | null>(null);

/**
 * 当前库存系统：自营（self，默认） / POP 店铺（pop）。
 *
 * @remarks
 * 与 POP 单品明细长表（daily_detail 的「POP」）**不是一回事**——那是单品销售明细；
 * 这里指店铺经营类型（self=自营 / pop=POP 店铺）。切换会写 `?sys=pop` 到 URL
 * 用 `history.replaceState`（不触发 router 导航，避免 beforeEach 重新点亮遮罩），
 * 刷新页面后仍停留在所选系统。
 */
const sys = ref<"self" | "pop">(
  new URLSearchParams(window.location.search).get("sys") === "pop" ? "pop" : "self",
);
const isSelf = computed(() => sys.value === "self");
const isPop = computed(() => sys.value === "pop");

/**
 * 切换系统：写 URL 并交给 v-if 重新挂载目标视图（各视图自管数据加载）。
 *
 * @remarks
 * ⚠️ 第二个参数必须传 `window.history.state`，**不能传 null**：
 * null 会把 vue-router 挂在当前历史条目上的状态（back/forward/position/scroll）
 * 抹掉 ⇒ 之后浏览器「前进」时 popstate 拿到 `state === null`，
 * vue-router 的 popStateHandler 会走 `else replace(to)` 分支（而不是正常前进），
 * 路由的 position 计数也失真。vue-router 自己在 push() 里就有这条 dev 警告。
 */
function switchSys(next: "self" | "pop"): void {
  if (sys.value === next) return;
  sys.value = next;
  const url = new URL(window.location.href);
  if (next === "pop") url.searchParams.set("sys", "pop");
  else url.searchParams.delete("sys");
  window.history.replaceState(window.history.state, "", url.toString());
}
/** 明细 + 合计响应。 */
const data = ref<InventoryPagedRows | null>(null);
/** 结构分布（概览卡数据源）。 */
const dist = ref<InventoryDistributions | null>(null);
/** 全城市滞销聚合（不限 8 城，矩阵表列头悬浮展示）。 */
const slowCities = ref<InventorySlowCity[]>([]);
/** 8 城预警汇总（顶部预警条 + 矩阵着色共用；null = 未加载/失败，不着色）。 */
const alerts = ref<InventoryAlertsSummary | null>(null);
/** 阈值保存中（预警条输入禁用态）。 */
const alertsSaving = ref(false);
/** 当前视图 tab：库存矩阵（默认） / 补货工作台（2026-10 新增，变体 B）。 */
const activeTab = ref<"matrix" | "restock">("matrix");

/** 当前是否矩阵视图 / 补货视图（模板按钮高亮用 computed，避免 v-if pane 内
 *  TS 控制流收窄 activeTab 后与其字面量比较报“无重叠”）。 */
const isMatrix = computed<boolean>(() => activeTab.value === "matrix");
const isRestock = computed<boolean>(() => activeTab.value === "restock");
/** 加载中 / 错误。 */
const loading = ref(false);
const error = ref<string | null>(null);

/** 城市码 → 阈值（传给矩阵表做现货列三档着色）。 */
const thresholds = computed<Record<string, number>>(() => {
  const m: Record<string, number> = {};
  for (const c of alerts.value?.cities ?? []) m[c.code] = c.threshold;
  return m;
});

/** 城市码数组（与 meta.cities 同序，取自预警汇总）。 */
const cityCodes = computed<string[]>(() => (alerts.value?.cities ?? []).map((c) => c.code));

/** 筛选条件。 */
const shop = ref("");
/**
 * 关键词（已提交）：防抖后的值，矩阵表与补货清单共用同一份。
 *
 * @remarks
 * ⛔ **没有 date 筛选**：库存按「每店保留自己最新一份」淘汰（ADR-0015），各店
 * 日期可能不同，跨店单一日期会把落后店筛掉。日期以静态标注展示（见 shopDateLabels）。
 */
const keyword = ref("");
/** 关键词输入框的即时值：输入即回显，防抖结束后才提交给后端。 */
const keywordInput = ref("");
const page = ref(1);
const pageSize = ref(50);

/**
 * 矩阵表「信息」列的筛选条件（三级类目 / 销售员 / 上下柜状态，多选）。
 *
 * @remarks
 * 空数组 = 该维度不限。值即后端 inventory_daily 的原始字段值。
 */
const filters = ref<InventoryFilters>({ category: [], seller: [], shelf_status: [] });

/**
 * 矩阵表排序状态（指标 key + 方向）。
 *
 * @remarks
 * 排序由后端在**分页之前**执行（作用于全部行，不是当页 50 条），所以状态必须
 * 放在视图层随每次请求下发；翻页 / 改筛选时保持不变。
 * key 为 null = 未排序；顺序 null → desc → asc → desc（由表头点击推进）。
 */
const sort = ref<{ key: string | null; order: "asc" | "desc" | null }>({
  key: null,
  order: null,
});

const metricsStore = useInventoryMetricsStore();
const ui = useUiStore();

/**
 * 传给「指标配置」面板与矩阵表的「已勾选非锁定指标 key」。
 * 未手动勾选过时回落到后端 default_visible（与 store 的语义一致）。
 */
const chosenKeys = computed<string[]>(() => {
  if (!meta.value) return [];
  const saved = metricsStore.keys();
  if (saved) return saved;
  return meta.value.metrics.filter((m) => !m.locked && m.default_visible).map((m) => m.key);
});

/**
 * 矩阵表要渲染的可见「非身份」指标（按 meta 顺序），身份列由表内置。
 */
const visibleMetrics = computed<InventoryMetric[]>(() => {
  if (!meta.value) return [];
  const set = new Set(chosenKeys.value);
  return meta.value.metrics.filter((m) => !m.locked && set.has(m.key));
});

/** 总页数。 */
const totalPages = computed(() =>
  data.value ? Math.max(1, Math.ceil(data.value.total / pageSize.value)) : 1,
);

/**
 * 页码按钮序列：首末页 + 当前页及其左右邻页恒显，中间折叠为省略号。
 *
 * 算法收敛到 `pager.foldPageItems`（与 POP 明细共用，避免三处拷贝漂移）。
 */
const pageItems = computed(() => foldPageItems(page.value, totalPages.value));

/**
 * 信息列筛选项候选：直接复用概览卡的结构分布（三级类目 / 销售员 / 上下柜状态）。
 *
 * @remarks
 * 结构分布本身已按当前店铺/日期/关键词聚合，正好可当筛选项来源，
 * 不必再单独拉一次接口；空值统一显示为「未标注」（与后端过滤口径一致）。
 */
const filterOptions = computed<InventoryFilterOptions>(() => {
  const d = dist.value;
  return {
    categories: (d?.category.items ?? []).map((i) => i.category),
    sellers: (d?.seller.items ?? []).map((i) => i.seller),
    shelf_statuses: Object.keys(d?.shelf.total ?? {}),
  };
});

/** 拉取 8 城预警汇总（顶部预警条 + 矩阵着色共用）。
 *
 * @remarks
 * 与 loadData 同源筛选（shop）；失败不阻断主表（预警条降级为不渲染，
 * 矩阵不着色），由 try/catch 吞掉并在下次筛选变化时重试。
 */
async function loadAlerts(): Promise<void> {
  try {
    alerts.value = await fetchInventoryAlerts(shop.value || undefined);
  } catch {
    alerts.value = null;
  }
}

/**
 * 阈值编辑提交（预警条抛出）：PUT 保存后重拉汇总（刷新徽章计数与矩阵着色）。
 *
 * @param {object} v - { code, threshold }：城市码与新阈值。
 */
async function onThreshold(v: { code: string; threshold: number }): Promise<void> {
  alertsSaving.value = true;
  try {
    await putAlertThresholds({ [v.code]: v.threshold });
    await loadAlerts();
  } catch (e) {
    error.value = String(e);
  } finally {
    alertsSaving.value = false;
  }
}

/** 首次加载 meta。 */
async function loadMeta(): Promise<void> {
  meta.value = await fetchInventoryMeta();
}

/**
 * 各店最新数据日期的静态标注（ADR-0015 per-shop 保留口径）。
 *
 * @remarks
 * 库存按「每店保留自己最新一份」淘汰，**各店日期可能不同**——某店当天漏下载时
 * 它停在上一份。这里按店分别标出日期，让「看的是哪天的数据」始终可见；
 * 若所有店日期一致，只显示一个日期（不重复罗列三个相同的）。
 * 落后于其它店的日期会标成警告色，因为它意味着该店数据偏旧。
 */
const shopDateLabels = computed<{ shop: string; date: string; stale: boolean }[]>(() => {
  const sd = meta.value?.shop_dates ?? {};
  const shops = meta.value?.shops ?? [];
  const items = shops
    .filter((s) => sd[s])
    .map((s) => ({ shop: s, date: sd[s], stale: false }));
  if (!items.length) return [];
  const newest = items.reduce((a, b) => (a.date >= b.date ? a : b));
  for (const it of items) it.stale = it.date < newest.date;
  return items;
});

/**
 * 单行日期标注（所有店日期一致时用，省掉三个重复的日期）。
 *
 * @remarks
 * 绝大多数日子三店同日下载 ⇒ 只显示一个日期；只有落后店存在时才展开成逐店列表。
 */
const singleDateLabel = computed<string>(() => {
  const items = shopDateLabels.value;
  if (!items.length) return "";
  if (items.every((i) => i.date === items[0].date)) return items[0].date;
  return "";
});

/** 拉取明细 + KPI（并行）。筛选/翻页变化时调用。 */
async function loadData(): Promise<void> {
  if (!meta.value) return;
  loading.value = true;
  error.value = null;
  try {
    // ⛔ **不传 date**：库存按「每店保留自己最新一份」淘汰（ADR-0015），各店日期
    // 可能不同；传一个跨店单一日期会把落后店整个筛掉。留空 = 后端按 per-shop 口径
    // 各取各的最新（后端 `_query_rows` 的口径，与这里必须同步）。
    const [rows, distData, slow] = await Promise.all([
      fetchInventoryRows({
        shop: shop.value,
        keyword: keyword.value,
        category: filters.value.category,
        seller: filters.value.seller,
        shelf_status: filters.value.shelf_status,
        sort_by: sort.value.key ?? undefined,
        sort_order: sort.value.order ?? undefined,
        page: page.value,
        page_size: pageSize.value,
      }),
      fetchInventoryDistributions({
        shop: shop.value,
        keyword: keyword.value,
      }),
      fetchInventorySlowCities(shop.value),
    ]);
    data.value = rows;
    dist.value = distData;
    slowCities.value = slow;
    // 预警汇总随筛选联动（不阻塞主表；失败静默，预警条不渲染）
    void loadAlerts();
  } catch (e) {
    error.value = String(e);
  } finally {
    loading.value = false;
  }
}

/**
 * 信息列筛选条件变化（矩阵表筛选面板）：回到第一页并重拉。
 *
 * @param {InventoryFilters} v - 新的筛选条件（三级类目 / 销售员 / 上下柜状态）。
 */
function onFilters(v: InventoryFilters): void {
  filters.value = v;
  page.value = 1;
  void loadData();
}

/** 筛选（店铺/日期）变化：回到第一页并重拉。 */
function onFilterChange(): void {
  page.value = 1;
  void loadData();
}

/**
 * 关键词输入：回显立即、提交防抖 300ms。
 *
 * @remarks
 * 输入框的值（keywordInput）即时回显；防抖结束后才写入 keyword 并重拉。
 * keyword 是矩阵表与补货清单**共用**的已提交值——两个视图都只对它做响应，
 * 因此一次输入只发一轮请求（两个视图各一次），不会逐字打接口。
 */
let kwTimer: number | undefined;
function onKeywordInput(e: Event): void {
  keywordInput.value = (e.target as HTMLInputElement).value;
  page.value = 1;
  if (kwTimer) clearTimeout(kwTimer);
  kwTimer = window.setTimeout(() => {
    keyword.value = keywordInput.value;
    void loadData();
  }, 300);
}

/**
 * 跳到指定页并重拉数据（页码按钮 / 上一页 / 下一页 / 跳转选择器共用）。
 *
 * @param {number} p - 目标页码；越界会被夹到 [1, totalPages]，同页则不发请求。
 */
function goPage(p: number): void {
  const np = Math.min(Math.max(1, Math.round(p) || 1), totalPages.value);
  if (np === page.value) return;
  page.value = np;
  void loadData();
}

/** 上一页 / 下一页。 */
function onPageDelta(d: number): void {
  goPage(page.value + d);
}

/** 「跳至 __ 页」选择器：任意页码直达（页码按钮被省略号折叠时的兜底入口）。 */
function onPagePick(e: Event): void {
  goPage(Number((e.target as HTMLSelectElement).value));
}

/**
 * 表头点击排序（矩阵表上报）：回到第一页并按新的排序条件重拉。
 *
 * @remarks
 * 回第一页是必须的——排序一变，「第 1 名」已不在当前页开头，
 * 停在原页码会让人以为排序没生效。
 */
function onSort(v: { key: string | null; order: "asc" | "desc" | null }): void {
  sort.value = { key: v.key, order: v.order };
  page.value = 1;
  void loadData();
}

/** 指标勾选变化：回写 store（自动持久化）；列是同一批行的投影，无需重拉数据。 */
function onKeys(v: string[]): void {
  metricsStore.set(v);
}

/** 导出中 / 导出提示（与补货工作台导出同一套状态机）。 */
const exporting = ref(false);
const exportMsg = ref<string | null>(null);

/**
 * 导出矩阵表格（xlsx，两个 sheet + 商品图）。
 *
 * @remarks
 * 走**浏览器原生下载**（GET + `<a href>`，与补货工作台导出同一套路）：
 * - 文件名由后端 Content-Disposition 决定（前端不必猜最新快照日期）；
 * - 失败时后端也返回附件（错误说明 txt），浏览器只会下载，不会把当前页面导航走，
 *   用户的筛选状态不会丢；
 * - 指标列 = 当前「指标配置」勾选（chosenKeys），筛选 / 排序与页面一致，
 *   导出的是当前筛选下的全量行（不受当页 50 条限制）。
 */
function exportMatrix(): void {
  if (exporting.value) return;
  exporting.value = true;
  exportMsg.value = null;
  try {
    const a = document.createElement("a");
    a.href = inventoryMatrixExportUrl({
      shop: shop.value,
      keyword: keyword.value,
      category: filters.value.category,
      seller: filters.value.seller,
      shelf_status: filters.value.shelf_status,
      sort_by: sort.value.key ?? undefined,
      sort_order: sort.value.order ?? "desc",
      metrics: chosenKeys.value,
    });
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
    exportMsg.value = "已发起导出：浏览器将下载「库存矩阵_*.xlsx」（指标列 = 当前勾选，含「按SKU」与「按城市」两个 sheet）";
  } catch (e) {
    exportMsg.value = "导出失败：" + String(e);
  } finally {
    // 原生下载是异步的（浏览器自己下载），按钮很快恢复；留一小段防连点。
    window.setTimeout(() => (exporting.value = false), 800);
    if (exportMsg.value && exportMsg.value.startsWith("已发起导出")) {
      window.setTimeout(() => (exportMsg.value = null), 4000);
    }
  }
}

/**
 * 概览卡点击店铺 → 联动店铺筛选（只联动店铺这一层）。
 *
 * @param {string} s - 目标店铺名；空串 = 取消筛选。
 */
function onFilterShop(s: string): void {
  shop.value = s;
  onFilterChange();
}

// ---------------- 手动刷新（只刷库存数据，不碰单品数据）----------------

/**
 * 刷新状态：idle（空闲） / running（进行中） / done（成功） / error（失败）。
 *
 * @remarks
 * `done` 与 `error` 都带一句人话（`refreshMsg`），直接显示在按钮旁的胶囊里。
 */
const refreshState = ref<"idle" | "running" | "done" | "error">("idle");
/** 刷新结果提示文案（胶囊内容）。 */
const refreshMsg = ref("");
/** 刷新结果的完整说明（悬停提示）；胶囊有宽度上限，完整信息放这里。 */
const refreshTitle = ref("");
/** 上次刷新的时间戳（按钮左侧展示）；null = 还没在本会话刷新过。 */
const lastRefreshAt = ref<string | null>(null);
/** 补货工作台的组件引用：刷新成功后要让它重拉（它自己管 load()，父级只能通过 ref 调）。 */
const restockRef = ref<InstanceType<typeof RestockPanel> | null>(null);

/**
 * 手动刷新库存数据。
 *
 * @remarks
 * 流程：POST /api/inventory/refresh（后端重跑库存摄入 + 缩略图 + 快照淘汰，
 * **不重跑 POP 单品数据**）→ 成功后重拉本页所有数据。
 *
 * ⚠️ **meta 必须一起重拉**：库存快照日期会随刷新变化（「数据截至」那个标注
 * 读的是 meta.shop_dates），只重拉 rows 的话日期标注会停在旧值。
 *
 * ⚠️ **不重置筛选与分页**：用户是在看某个筛选结果时点的刷新，
 * 突然跳回第一页会让人以为数据被清空了。
 */
async function refreshInventory(): Promise<void> {
  // 运行中再点：直接忽略（后端也有 503 闸门，这里先挡一层少一次无谓请求）
  if (refreshState.value === "running") return;
  refreshState.value = "running";
  refreshMsg.value = "正在读取最新库存源表…";
  refreshTitle.value = "";
  try {
    // ⚠️ 显式传 true：这个按钮的语义是「读最新数据 + 清掉过期快照」。
    //    不可逆授权不藏在默认值里（api.ts 的默认是 false）。
    const r = await postInventoryRefresh(true);
    if (!r.ok) {
      // 后端摄入失败：HTTP 200 但 ok=false。数据没更新，此时**不要**重拉页面
      // （重拉只会把同一份旧数据再渲染一遍，让人误以为"刷新了但没变"）。
      refreshState.value = "error";
      refreshMsg.value = r.error || "刷新失败";
      return;
    }
    // 刷新成功：重拉全部数据（meta + 明细 + 分布 + 滞销城 + 预警）
    await loadMeta();
    await loadData();
    // 补货工作台：它自己管 load()，父级通过 ref 触发重拉
    void restockRef.value?.reload?.();
    // 胶囊优先显示删除概要（用户要知道旧快照真被清掉了多少）；
    // 完整 reason 放 title —— 胶囊有 420px 上限，直接拼会被截断。
    const summary = refreshSummary(r);
    const warn = refreshVerifyWarning(r);
    // ⚠️ 核对未通过 = 删除后状态与预期不一致 ⇒ 走 error 态，别让用户以为一切正常。
    refreshState.value = warn ? "error" : "done";
    refreshMsg.value = warn || summary || r.reason;
    refreshTitle.value = [r.reason, summary, warn].filter(Boolean).join(" ｜ ");
    lastRefreshAt.value = new Date().toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch (e) {
    // 网络异常 / 503（并发刷新）/ 服务未重启（端点 404）
    refreshState.value = "error";
    refreshMsg.value = String(e);
    refreshTitle.value = String(e);
  }
}

/** 刷新按钮的文案：运行中显示「刷新中…」，其余显示固定文案。 */
const refreshBtnText = computed<string>(() =>
  refreshState.value === "running" ? "刷新中…" : "刷新库存数据",
);

/** 状态胶囊的样式类：按状态取对配色。 */
const refreshPillClass = computed<string>(() => `inv-refresh-pill is-${refreshState.value}`);

/**
 * 加载自营库存数据（meta → 明细）。
 *
 * @remarks
 * ⛔ **不能只挂在 onMounted 上**：自营内容是本组件**内联**渲染的，切换系统只是换
 * `v-if` 分支，父组件本身不会卸载重挂 ⇒ onMounted 不会二次触发。
 * 后果：以 `?sys=pop` 直入时（onMounted 里 isSelf=false，自营数据根本没拉），
 * 再切回自营 ⇒ meta/data 恒为 null ⇒ 页面永远停在骨架屏（用户截图即此症状）。
 * POP 侧不受此影响：它是独立组件，`v-else` 切换会真的卸载重挂 → 自带 onMounted。
 */
async function loadSelf(): Promise<void> {
  try {
    await loadMeta();
    await loadData();
  } catch (e) {
    error.value = String(e);
  }
}

onMounted(async () => {
  // 路由级遮罩交棒（与 SpuAnalysisView 同一套约定）：chunk 已下载解析、
  // 组件挂载完毕，撤掉全屏遮罩；数据等待期由下方骨架屏（v-if="!data"）接管。
  ui.setNavigating(false);
  // POP 模式下不拉自营数据：由 PopInventoryView 自管加载，这里只做遮罩交棒。
  if (!isSelf.value) return;
  await loadSelf();
});

/**
 * 切到自营时补拉数据（POP → 自营）。
 *
 * @remarks
 * 每次切回自营都重新拉，与 POP 侧语义对称（POP 每次进入都重新加载），避免自营数据
 * 在停留期间变旧。已有数据不会闪空：loadData 期间 `data` 保持旧值，表格继续渲染，
 * 只在「共 N 条」那一行显示「加载中…」。
 */
watch(isSelf, (nowSelf) => {
  if (!nowSelf) return;
  void loadSelf();
});
</script>

<template>
  <div class="inv" :class="{ 'is-pop': isPop }" data-testid="inv-view">
    <!-- 顶部系统切换器（居中）：自营库存 / POP 店铺（与 POP 单品明细长表的「POP」无关，此处指店铺经营类型） -->
    <div class="inv-sys-switch" data-testid="inv-sys-switch" role="tablist" aria-label="库存系统切换">
      <button :class="{ on: isSelf }" data-testid="inv-sys-self" @click="switchSys('self')">自营库存</button>
      <button :class="{ on: isPop }" data-testid="inv-sys-pop" @click="switchSys('pop')">POP 库存</button>
    </div>

    <template v-if="isSelf">
      <header class="inv-head">
      <div>
        <h1 class="inv-title">自营库存</h1>
        <p class="inv-sub">多门店 · 多城市现货 / 周转 / 出库矩阵 · 库存预警</p>
      </div>
      <!-- 手动刷新（2026-10-31 新增）：只重跑库存链路（摄入 + 缩略图 + 快照淘汰），
           **不重跑 POP 单品数据**，故耗时秒级。
           放标题栏而非工具栏：补货工作台那个 pane 没有 .inv-tools 区，
           放这里才能「写一次、两个 Tab 都生效」。
           描边蓝（而非实心蓝）——旁边的「导出表格」才是实心蓝，刷新是辅助动作。 -->
      <div class="inv-head-tools">
        <span v-if="lastRefreshAt" class="inv-refresh-time">上次刷新 {{ lastRefreshAt }}</span>
        <button
          class="inv-refresh-btn"
          :disabled="refreshState === 'running'"
          data-testid="inv-refresh-btn"
          title="重新读取库存源表并入库（含快照淘汰）。只刷新库存数据，不影响单品数据。"
          @click="refreshInventory"
        >
          <!-- 刷新图标：spinning 类跟随刷新状态，进行中持续旋转（纯 CSS，不改 store） -->
          <span class="inv-refresh-ico" :class="{ spinning: refreshState === 'running' }">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.2"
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
        <!-- 结果胶囊：成功/失败各一种配色，运行中显示进度文案 -->
        <span
          v-if="refreshState !== 'idle'"
          class="inv-refresh-pill"
          :class="refreshPillClass"
          :title="refreshTitle"
          data-testid="inv-refresh-pill"
        >
          {{ refreshMsg }}
        </span>
      </div>
    </header>

    <!-- 筛选条不再放在这里：矩阵 / 补货两个 pane 各渲染一份，位置随模式不同
         （矩阵在阈值条下方、补货在模式切换条下方），筛选状态 shop/keyword（⛔ 无 date 筛选：各店日期可能不同）
         仍由本组件持有，切 Tab 不丢选择。 -->

    <template v-if="activeTab === 'matrix'">
      <!-- 首屏骨架·上（概览卡区占位）：chunk 挂载后到首批数据返回前显示。
           原先的反馈只有页面最底部一行「加载中…」小字，位于视口外看不见，
           用户感知就是「点了没反应」。骨架拆成卡/表两段、插在真实布局的
           对应位置，中间夹真实的筛选条与 tab 条——骨架严格模拟最终版式。 -->
      <div v-if="!data && !error" class="skel-cards" data-testid="inv-skeleton" aria-label="库存数据加载中">
        <div v-for="i in 4" :key="'skc' + i" class="skel-card">
          <div class="skel-line w40"></div>
          <div class="skel-line w70"></div>
          <div class="skel-line w55"></div>
        </div>
      </div>

      <!-- 概览：4 张结构分布卡（点击店铺名/店铺列头 → 联动下方表格按该店铺过滤） -->
      <InventoryDistCards
        v-if="dist"
        :dist="dist"
        :activeShop="shop"
        @filter-shop="onFilterShop"
      />

      <!-- 8 城预警条（2026-10 调整至概览卡下方）：红/黄徽章 + 城市级阈值编辑 + 建议补货合计。
           阈值 PUT 后自动刷新计数与矩阵着色；alerts 未就绪时不渲染（不影响主表）。 -->
      <AlertCityStrip
        v-if="alerts"
        :cities="alerts.cities"
        :saving="alertsSaving"
        @update:threshold="onThreshold"
      />

      <!-- 筛选条（2026-10 调整至阈值条下方）：店铺 / 日期 / 搜索 + 指标配置。
           「指标配置」只对矩阵表有意义，故仅在矩阵 pane 渲染；筛选状态由父级共享。
           v-if="meta"：meta 未返回前隐藏（下拉还没有选项，渲染空壳不如让位给骨架）。 -->
      <div v-if="meta" class="inv-toolbar">
        <div class="inv-filters">
          <label class="inv-field">
            <span>店铺</span>
            <select v-model="shop" data-testid="inv-shop" @change="onFilterChange">
              <option value="">全部店铺</option>
              <option v-for="s in meta?.shops ?? []" :key="s" :value="s">{{ s }}</option>
            </select>
          </label>
          <div class="inv-field inv-dates" data-testid="inv-dates">
            <span>数据截至</span>
            <!-- 各店日期一致时只显示一个日期；不一致时逐店列出（落后店标警告色） -->
            <span v-if="singleDateLabel" class="inv-date-single" data-testid="inv-date-single">
              {{ singleDateLabel }}
            </span>
            <ul v-else class="inv-date-list" data-testid="inv-date-list">
              <li v-for="it in shopDateLabels" :key="it.shop" :class="{ stale: it.stale }">
                {{ it.shop }} <b>{{ it.date }}</b>
              </li>
            </ul>
          </div>
          <label class="inv-field inv-search">
            <span>搜索</span>
            <input
              :value="keywordInput"
              data-testid="inv-keyword"
              type="text"
              placeholder="SKU / 商品名称 / SPU"
              @input="onKeywordInput"
            />
          </label>
        </div>
        <div v-if="meta" class="inv-tools">
          <InventoryMetricPanel
            :metrics="meta.metrics"
            :keys="chosenKeys"
            @update:keys="onKeys"
          />
          <span v-if="exportMsg" class="inv-export-msg" data-testid="matrix-export-msg">{{ exportMsg }}</span>
          <button
            class="inv-export-btn"
            :disabled="!data || !data.total || exporting"
            data-testid="matrix-export-btn"
            title="导出当前筛选下的全量矩阵（指标列 = 指标配置勾选）"
            @click="exportMatrix"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5"/><path d="M12 15V3"/></svg>
            {{ exporting ? "导出中…" : "导出表格" }}
          </button>
        </div>
      </div>

      <!-- 视图切换（2026-10 新增，原型变体 B）：库存矩阵 / 补货工作台 -->
      <div class="inv-viewtabs">
        <div class="view-tabs">
          <button :class="{ on: isMatrix }" data-testid="inv-tab-matrix" @click="activeTab = 'matrix'">库存矩阵</button>
          <button :class="{ on: isRestock }" data-testid="inv-tab-restock" @click="activeTab = 'restock'">补货工作台</button>
        </div>
        <span v-if="activeTab === 'matrix'" class="viewtabs-legend">
          <i class="sw sw-y"></i>在途（现货不足，在途可补足）
          <i class="sw sw-r"></i>预警（现货+在途 &lt; 阈值）
          <i class="sw sw-off"></i>下柜（不计入预警与补货）
        </span>
        <span v-else class="viewtabs-legend">
          按「有效日均销速 × 期望库存覆盖天数 × (1+安全系数) − 现货库存 − 在途库存」生成每周采购建议，下柜 SKU 已排除。
        </span>
      </div>

    <div v-if="error" class="inv-error" data-testid="inv-error">{{ error }}</div>

    <!-- 首屏骨架·下（矩阵表行占位）：与上方卡骨架同条件，插在表格的真实位置，
         中间的筛选条 / tab 条 meta 一到就真实渲染。 -->
    <div v-if="!data && !error" class="skel-table" aria-hidden="true">
      <div v-for="i in 8" :key="'skr' + i" class="skel-row">
        <div class="skel-thumb"></div>
        <div class="skel-line w30"></div>
        <div class="skel-line w45"></div>
        <div class="skel-line w15"></div>
        <div class="skel-line w12"></div>
      </div>
    </div>

    <div v-if="data" class="inv-table-meta" data-testid="inv-table-meta">
      <!-- 后续加载（翻页/筛选/排序/搜索）的反馈：与页码同行、恒在视口内。
           首屏等待由上方骨架屏负责，这里只在已有数据刷新时出现。 -->
      <span v-if="loading" class="inv-loading-pill" data-testid="inv-loading">加载中…</span>
      <span class="inv-count">共 <b>{{ data.total }}</b> 条</span>
      <span class="inv-pagesize" data-testid="inv-page-size-hint">每页 <b>{{ pageSize }}</b> 条</span>
      <span class="inv-pageinfo">第 {{ page }} / {{ totalPages }} 页</span>
      <div class="inv-pager" data-testid="inv-pager">
        <button data-testid="inv-prev" :disabled="page <= 1" title="上一页" @click="onPageDelta(-1)">上一页</button>
        <!-- 页码按钮：首末页 + 当前页邻页恒显，其余折叠为省略号 -->
        <template v-for="(it, i) in pageItems" :key="'pg-' + i">
          <span v-if="it === 'gap'" class="inv-page-gap" aria-hidden="true">…</span>
          <button
            v-else
            class="inv-page"
            :class="{ on: it === page }"
            data-testid="inv-page-btn"
            :data-page="it"
            :aria-current="it === page ? 'page' : undefined"
            :title="'第 ' + it + ' 页'"
            @click="goPage(it)"
          >
            {{ it }}
          </button>
        </template>
        <button data-testid="inv-next" :disabled="page >= totalPages" title="下一页" @click="onPageDelta(1)">下一页</button>
        <!-- 跳转选择器：页码按钮被省略号折叠时，仍可直达任意页 -->
        <label class="inv-jump">
          跳至
          <select data-testid="inv-page-select" :value="page" @change="onPagePick">
            <option v-for="p in totalPages" :key="p" :value="p">第 {{ p }} 页</option>
          </select>
        </label>
      </div>
    </div>

    <!-- v-if 含 data：meta 先到 / rows 未到的空窗期不渲染空表（由骨架屏占位）；
         翻页时 data 保持旧值，表格平滑换页不闪空。 -->
    <InventoryMatrixTable
      v-if="meta && data"
      :visibleMetrics="visibleMetrics"
      :cities="meta.cities"
      :rows="data?.rows ?? []"
      :totals="data?.totals ?? {}"
      :cityTotals="data?.city_totals ?? {}"
      :slowCities="slowCities"
      :filters="filters"
      :filterOptions="filterOptions"
      :sortKey="sort.key"
      :sortOrder="sort.order"
      :thresholds="thresholds"
      :cityCodes="cityCodes"
      @update:filters="onFilters"
      @update:sort="onSort"
    />
      </template>

      <!-- 补货工作台：参数可调的采购清单（单 sheet Excel 导出）。
           顶部同样渲染预警条 + 视图切换 + 筛选条（与矩阵 pane 同构、共享 activeTab 绑定），
           保证 Tab 可达、预警信息常驻；两个 pane 一次仅渲染一个，DOM 中只存在一份。 -->
      <template v-else>
        <AlertCityStrip
          v-if="alerts"
          :cities="alerts.cities"
          :saving="alertsSaving"
          @update:threshold="onThreshold"
        />
        <div class="inv-viewtabs">
          <div class="view-tabs">
            <button :class="{ on: isMatrix }" data-testid="inv-tab-matrix" @click="activeTab = 'matrix'">库存矩阵</button>
            <button :class="{ on: isRestock }" data-testid="inv-tab-restock" @click="activeTab = 'restock'">补货工作台</button>
          </div>
          <span class="viewtabs-legend">
            按「有效日均销速 × 期望库存覆盖天数 × (1+安全系数) − 现货库存 − 在途库存」生成每周采购建议，下柜 SKU 已排除。
          </span>
        </div>
        <!-- 筛选条（2026-10 调整至模式切换条下方）：店铺 / 日期 / 搜索。
             补货视图无「指标配置」；筛选状态与矩阵 pane 共用父级的 shop/keyword（⛔ 无 date 筛选）。 -->
        <div class="inv-toolbar">
          <div class="inv-filters">
            <label class="inv-field">
              <span>店铺</span>
              <select v-model="shop" data-testid="inv-shop" @change="onFilterChange">
                <option value="">全部店铺</option>
                <option v-for="s in meta?.shops ?? []" :key="s" :value="s">{{ s }}</option>
              </select>
            </label>
            <div class="inv-field inv-dates" data-testid="inv-dates">
              <span>数据截至</span>
              <span v-if="singleDateLabel" class="inv-date-single" data-testid="inv-date-single">
                {{ singleDateLabel }}
              </span>
              <ul v-else class="inv-date-list" data-testid="inv-date-list">
                <li v-for="it in shopDateLabels" :key="it.shop" :class="{ stale: it.stale }">
                  {{ it.shop }} <b>{{ it.date }}</b>
                </li>
              </ul>
            </div>
            <label class="inv-field inv-search">
              <span>搜索</span>
              <input
                :value="keywordInput"
                data-testid="inv-keyword"
                type="text"
                placeholder="SKU / 商品名称 / SPU"
                @input="onKeywordInput"
              />
            </label>
          </div>
        </div>
        <RestockPanel ref="restockRef" :shop="shop" :keyword="keyword" />
      </template>
    </template>
    <PopInventoryView v-else />
    </div>
</template>

<style scoped>
/* 库存视图局部覆盖设计为「克制蓝」主题，与全站红品牌隔离 */
.inv {
  --color-brand: #2563eb;
  --color-brand-dark: #1d4ed8;
  --color-brand-darker: #1e40af;
  --color-brand-tint: #eff6ff;
  --color-brand-tint-2: #f0f6ff;
  --color-brand-tint-3: #f5f8ff;
  --color-brand-tint-4: #f5f8ff;
  --color-brand-border: #bfdbfe;
  --color-brand-border-2: #dbeafe;
  /* 矩阵表表头底色：品牌蓝强档 (#dbeafe, blue-100)，比数据区纯白高一档半。
     表头文字本身是品牌蓝，铺同族浅蓝底属于「同色系分层」；强档下第一眼即能读出列名，
     与页面容器底色 (#f6f8fb) 的区分靠表头下方 1px 硬边线，不靠底色。 */
  --color-surface-head: #dbeafe;
  --color-bg: #f6f8fb;
  --color-surface: #ffffff;
  --color-surface-2: #f8fafc;
  --color-surface-3: #fafbfc;
  --color-border: #e5e7eb;
  --color-border-2: #eef2f7;
  --color-border-4: #f1f5f9;

  background: var(--color-bg);
  border-radius: var(--radius-lg);
  padding: 18px;
  /* 高度：内容驱动（随矩阵表的高度预算一起长高），min-height 只做兜底，
     保证内容少时也铺满主区；纵向滚动由 .main 承担，
     滚轮下拉可完整看到概览卡 → 筛选条 → 矩阵表底部（合计行）。 */
  min-height: 100%;
  box-sizing: border-box;
}
/* POP 模式下，把 .inv 根节点的品牌族切到淡绿：此时自营内容不渲染（v-if="isSelf"），
   只剩顶部切换器可见，切色让它与下方淡绿的 PopInventoryView 视觉一致。
   PopInventoryView 的 .pop 也定义同族淡绿（自包含），两处同值、不冲突。 */
.inv.is-pop {
  --color-brand: #3f9d4f;
  --color-brand-dark: #359043;
  --color-brand-darker: #2b7a38;
  --color-brand-tint: #eaf7ee;
  --color-brand-tint-2: #f0f9f2;
  --color-brand-border: #bfe7c9;
  --color-brand-border-2: #d7f0de;
  --color-bg: #f7fbf8;
}
/* ---------- 顶部系统切换器（自营 / POP，居中） ---------- */
.inv-sys-switch {
  display: flex;
  justify-content: center;
  margin-bottom: 16px;
}
.inv-sys-switch button {
  border: 1px solid var(--color-border-2);
  background: var(--color-surface);
  padding: 8px 24px;
  font-size: calc(13.5px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-3);
  cursor: pointer;
  transition: background 0.15s, color 0.15s, border-color 0.15s;
}
.inv-sys-switch button:first-child {
  border-radius: var(--radius-lg) 0 0 var(--radius-lg);
  border-right: none;
}
.inv-sys-switch button:last-child {
  border-radius: 0 var(--radius-lg) var(--radius-lg) 0;
  border-left: none;
}
.inv-sys-switch button:hover {
  color: var(--color-brand);
}
.inv-sys-switch button.on {
  background: var(--color-brand);
  border-color: var(--color-brand);
  color: #fff;
}
.inv-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  margin-bottom: 16px;
}
.inv-title {
  font-size: calc(20px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
  letter-spacing: 0.5px;
}
.inv-sub {
  margin-top: 4px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-5);
}
/* ---------- 手动刷新（标题栏右侧）---------- */
/* 标题栏右侧的工具区：上次刷新时间 + 刷新按钮 + 结果胶囊 */
.inv-head-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.inv-refresh-time {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  white-space: nowrap;
}
/* 刷新按钮：描边蓝（白底蓝字蓝框）——与工具栏里实心蓝的「导出表格」形成主次之分，
   刷新是辅助动作，不该抢主操作的视觉位。禁用态只降透明度，不改配色。 */
.inv-refresh-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--color-brand);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-brand);
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.inv-refresh-btn svg {
  width: 14px;
  height: 14px;
}
.inv-refresh-btn:hover:not(:disabled) {
  background: var(--color-brand-tint);
}
/* 进行中：浅蓝底 + 蓝字，仍是品牌蓝系，只是"退到背景里"表达"正在忙" */
.inv-refresh-btn:disabled {
  background: var(--color-brand-tint);
  color: var(--color-brand);
  cursor: not-allowed;
}
/* 刷新图标旋转：只在刷新中转；尊重系统减动效偏好 */
.inv-refresh-ico {
  display: inline-flex;
  align-items: center;
}
.inv-refresh-ico.spinning svg {
  animation: inv-refresh-spin 0.8s linear infinite;
}
@keyframes inv-refresh-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .inv-refresh-ico.spinning svg {
    animation: none;
  }
}
/* 结果胶囊：成功=绿、失败=红、进行中=蓝。⛔ 走令牌不写魔法色值
   （浅底 + 深字成对取自 style.css 的 success/danger 配套色）。 */
.inv-refresh-pill {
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
.inv-refresh-pill.is-running {
  background: var(--color-brand-tint);
  color: var(--color-brand);
}
.inv-refresh-pill.is-done {
  background: var(--color-success-tint);
  color: var(--color-success-ink);
}
.inv-refresh-pill.is-error {
  background: var(--color-danger-tint);
  color: var(--color-danger-ink);
}
/* 视图切换（库存矩阵 / 补货工作台）+ 图例（2026-10 新增） */
.inv-viewtabs {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.view-tabs {
  display: flex;
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: 10px;
  padding: 3px;
  gap: 2px;
}
.view-tabs button {
  border: none;
  background: transparent;
  padding: 7px 16px;
  border-radius: 8px;
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-3);
  white-space: nowrap;
  transition: background 0.15s, color 0.15s;
}
.view-tabs button:hover {
  color: var(--color-brand);
}
.view-tabs button.on {
  background: var(--color-brand);
  color: #fff;
  font-weight: 600;
}
.viewtabs-legend {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.viewtabs-legend .sw {
  display: inline-block;
  width: 13px;
  height: 13px;
  border-radius: 3px;
  margin-left: 8px;
  border: 1px solid var(--color-border-2);
}
/* 图例色块（2026-10-22 加深）：原色过淡（#fef2f2/#fffbeb）几乎看不出边界，
   一律提到 red-300/amber-300 填充 + red-500/amber-500 描边（描边与矩阵表
   单元格左侧色条同色系），灰纹改用 slate-200/slate-300 拉开条纹对比。 */
.viewtabs-legend .sw-r {
  background: #fca5a5;
  border-color: #ef4444;
}
.viewtabs-legend .sw-y {
  background: #fcd34d;
  border-color: #f59e0b;
}
.viewtabs-legend .sw-off {
  background: repeating-linear-gradient(45deg, #e5e7eb, #e5e7eb 4px, #cbd5e1 4px, #cbd5e1 8px);
  border-color: #94a3b8;
}
.inv-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.inv-filters {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}
.inv-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.inv-field select,
.inv-field input {
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-2);
  font-size: calc(13px * var(--font-scale));
  outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.inv-field select:focus,
.inv-field input:focus {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.1);
}
.inv-search input {
  width: 220px;
}

/* 数据截至标注（ADR-0015 per-shop 口径）：
   各店日期一致 → 单个日期；不一致 → 逐店列出，落后店标警告色。 */
.inv-dates {
  gap: 6px;
}
.inv-date-single {
  height: 34px;
  display: flex;
  align-items: center;
  padding: 0 10px;
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-2);
  font-size: calc(13px * var(--font-scale));
  white-space: nowrap;
}
.inv-date-list {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  padding: 0 10px;
  height: 34px;
  list-style: none;
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-2);
  font-size: calc(13px * var(--font-scale));
  white-space: nowrap;
  /* flex item 必须显式 min-width:0（默认 auto=min-content 会撑开定宽列） */
  min-width: 0;
}
.inv-date-list li {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
/* 落后店：它的快照日期比其它店旧 → 标成琥珀色（--color-warn，与图例的"预警"色
   .sw-y 同色系），让"数据偏旧"这件事一眼可见。⚠️ 走令牌不写魔法色值。 */
.inv-date-list li.stale {
  color: var(--color-warn);
}
.inv-date-list li.stale b {
  color: inherit;
}
.inv-tools {
  display: flex;
  align-items: center;
  gap: 10px;
}
/* 矩阵导出按钮：与筛选控件同高（34px），主色蓝实心（与视图切换 .on 同一套蓝色语言），
   图标用内联 SVG（禁用 emoji 当图标，与补货工作台导出按钮同款下载图标）。 */
.inv-export-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--color-brand);
  border-radius: var(--radius-md);
  background: var(--color-brand);
  color: #fff;
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.inv-export-btn svg {
  width: 14px;
  height: 14px;
}
.inv-export-btn:hover:not(:disabled) {
  background: var(--color-brand-dark);
  border-color: var(--color-brand-dark);
}
.inv-export-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
/* 导出提示：与按钮同行的轻量反馈，4 秒后自动消失（逻辑见 exportMatrix） */
.inv-export-msg {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-3);
  max-width: 320px;
}
.inv-table-meta {
  display: flex;
  align-items: center;
  gap: 14px;
  /* 页码按钮变多后窄屏要能换行，避免把右侧的跳转选择器挤出容器 */
  flex-wrap: wrap;
  margin-bottom: 10px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-4);
}
.inv-count b {
  color: var(--color-text-strong);
}
/* 每页条数提示：与「共 N 条」同一视觉层级，弱化到 text-4 不抢主信息 */
.inv-pagesize {
  color: var(--color-text-4);
}
.inv-pagesize b {
  color: var(--color-text-3);
  font-variant-numeric: tabular-nums;
}
.inv-pager {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
  flex-wrap: wrap;
}
.inv-pager button {
  min-width: 30px;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-2);
  font-size: calc(12.5px * var(--font-scale));
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s, background 0.15s;
}
/* 上一页 / 下一页：文字较宽，给足横向内边距 */
.inv-pager button[data-testid="inv-prev"],
.inv-pager button[data-testid="inv-next"] {
  padding: 0 12px;
}
.inv-pager button:hover:not(:disabled) {
  border-color: var(--color-brand);
  color: var(--color-brand);
}
.inv-pager button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
/* 当前页：品牌蓝实心 + 白字，与表头蓝保持同一套蓝色语言 */
.inv-pager button.inv-page.on,
.inv-pager button.inv-page.on:hover:not(:disabled) {
  background: var(--color-brand);
  border-color: var(--color-brand);
  color: #fff;
  font-weight: 600;
}
/* 省略号占位：只占位不可点 */
.inv-page-gap {
  padding: 0 2px;
  color: var(--color-text-5);
  user-select: none;
}
/* 跳转选择器：与页码按钮同一高度，圆角 / 边框一致 */
.inv-jump {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: 4px;
  color: var(--color-text-4);
  white-space: nowrap;
}
.inv-jump select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-2);
  font-size: calc(12.5px * var(--font-scale));
  outline: none;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.inv-jump select:hover {
  border-color: var(--color-brand);
}
.inv-jump select:focus {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px rgba(37, 99, 233, 0.1);
}
.inv-error {
  background: #fef2f2;
  color: #dc2626;
  border: 1px solid #fecaca;
  border-radius: var(--radius-md);
  padding: 10px 12px;
  font-size: calc(13px * var(--font-scale));
  margin-bottom: 12px;
}
/* ---------- 首层骨架（meta/rows 未就绪时的结构占位）---------- */
/* 灰条只用令牌：surface-2 当灰条底、border-2 当容器描边，不手写魔法灰值。 */
.skel-cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
/* 窄屏降级：4 张卡放不下就折行（与真实概览卡同思路） */
@media (max-width: 1080px) {
  .skel-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.skel-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-lg);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.skel-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.skel-row {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 8px 14px;
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
}
.skel-thumb {
  width: 44px;
  height: 44px;
  flex: none;
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  animation: skel-pulse 1.2s ease-in-out infinite;
}
.skel-line {
  height: 12px;
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  animation: skel-pulse 1.2s ease-in-out infinite;
}
.skel-line.w70 { width: 70%; }
.skel-line.w55 { width: 55%; }
.skel-line.w45 { width: 45%; }
.skel-line.w40 { width: 40%; }
.skel-line.w30 { width: 30%; }
.skel-line.w15 { width: 15%; }
.skel-line.w12 { width: 12%; }
/* 呼吸感：只动 opacity（不动布局属性），且尊重系统减动效偏好 */
@keyframes skel-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.45; }
}
@media (prefers-reduced-motion: reduce) {
  .skel-line,
  .skel-thumb {
    animation: none;
  }
}
/* ---------- 后续加载反馈（与页码同行，恒在视口内）---------- */
.inv-loading-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: var(--radius-pill);
  background: var(--color-brand-tint);
  color: var(--color-brand);
  font-size: calc(12px * var(--font-scale));
  white-space: nowrap;
}
.inv-loading-pill::before {
  content: "";
  width: 10px;
  height: 10px;
  border: 2px solid var(--color-brand-border);
  border-top-color: var(--color-brand);
  border-radius: 50%;
  animation: pill-spin 0.8s linear infinite;
}
@keyframes pill-spin {
  to { transform: rotate(360deg); }
}
</style>
