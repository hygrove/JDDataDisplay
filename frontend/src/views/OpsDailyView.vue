<script setup lang="ts">
// 店铺运营数据页（方案 A+B+C 图表）：B 指标矩阵打底 + A 顶部 6 张 KPI 卡 +
// C 月度销售额趋势（按店铺类型拆解 + 月份之间环比徽章）。
// ⚠️ 表头是双层：第一行六组业务域组名（colspan），第二行指标名；派生公式走中文 title 悬停（D7）。
//    组内列序由 METRIC_GROUPS 配置决定，orderMetricsForDisplay 仍作成员来源（分母锚点），
//    DB sort_order 仍是存储序 SSOT。表头 / 数据行 / 导出共用 groupedCells 的同一份列序。
//
// 三重隔离：独立路由 /ops-daily，不注册 modules/index.ts、不进 manifest v-for、
// 不落入 /module/:moduleId ⇒ 单品明细与库存页 0 改动。
// 列与公式的唯一来源是后端 ops_metric_dict（/meta 下发），本页 0 硬编码列数。
//
// 性能（SPEC §4.1）：服务端每页 50 行锁死 DOM 量；rows / summary 用 shallowRef
// 避免大数组深层 Proxy；v-memo 缓存行渲染；筛选防抖 + AbortController 取消在途请求；
// 导出由后端一次生成 xlsx（ADR-0029），前端只负责下载。
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";
import { useUiStore } from "../stores/ui";
import { AppDateRangePicker, AppSelect } from "../components/ui";
import OpsDailyEditor from "../components/OpsDailyEditor.vue";
import OpsQuickRanges from "../components/OpsQuickRanges.vue";
import {
  fetchOpsDailyData,
  fetchOpsDailyMeta,
  fetchOpsDailyRevision,
  exportOpsDailyXlsx,
  postOpsDailyRefresh,
} from "../api";
import {
  FILTER_DEBOUNCE_MS,
  KPI_CARDS,
  OPS_POLL_MS,
  PAGE_SIZE,
  MONTHLY_CHART,
  buildMonthlyChart,
  buildOpsExportLayout,
  buildShopSelectOptions,
  classifyOpsError,
  defaultMonthRange,
  defaultSelectedKeys,
  flattenGroupedMetrics,
  groupMetricsForDisplay,
  metricTitle,
  opsExportFilename,
  orderMetricsForDisplay,
  shouldReloadForRevision,
  shopTypeLabel,
  dayCountOf,
  formatKpiTrend,
  formatValue,
  isMissing,
  kpiMetric,
  kpiNote,
  kpiTrendClass,
  kpiValue,
  previousMonthRange,
  quickRangeItems,
  matchQuickRange,
  shouldCloseMetricPanel,
  spanMom,
  type OpsDailyMeta,
  type OpsDailyRefreshResult,
  type OpsDailyRow,
  type OpsMetric,
  type OpsMetricGroupView,
  type OpsMonthlyPoint,
  type OpsQuery,
  type OpsQuickRangeItem,
  type OpsWriteResult,
  type MonthlyMomBadge,
} from "../modules/opsDaily";

const ui = useUiStore();

/** 页面四态：加载 / 正常 / 空 / 错误 / 无权限，各有独立文案与出口。 */
type PageState = "loading" | "ok" | "empty" | "error" | "denied";

const state = ref<PageState>("loading");
const errorText = ref("");
const meta = ref<OpsDailyMeta | null>(null);
// shallowRef：一次响应最多 50 行 × 24 值，深层响应式代理是纯开销；整体替换即可。
const rows = shallowRef<OpsDailyRow[]>([]);
const summary = shallowRef<Record<string, number | null>>({});
const prevSummary = shallowRef<Record<string, number | null>>({});
/**
 * D14：本期 / 上期「区间内有数据天数」。后端未重启时响应无 day_count，
 * 由 dayCountOf() 按 UTC 自然日降级（见 opsDaily.ts），页面照常可用。
 */
const dayCount = ref(0);
const prevDayCount = ref(0);
// 方案 C 月度趋势点：只有月份数那么多行（当前 3 行），整体替换即可，翻页不重建。
const monthly = shallowRef<OpsMonthlyPoint[]>([]);
const total = ref(0);
const page = ref(1);

const from = ref("");
const to = ref("");
const shop = ref("");
const shopType = ref("");
const selectedKeys = ref<string[]>([]);

/**
 * D13：用户是否**显式改过**日期区间。
 *
 * @remarks
 * 默认值只在「用户从未主动设过」时生效（SPEC §17.4）：用户在**本页会话内**
 * 手选过区间后，`/meta` 重新加载（重试）不该把他拽回默认值。
 * 先例：`SpuAnalysisView.vue` 的 `rangeSet`。
 *
 * ⚠️ 这是**页面内存态**（`ref`），⛔ 不写 `localStorage` ⇒ **重进页面 = 新会话**，
 * 默认值重新生效是符合预期的，不是 bug。
 *
 * 店铺侧**没有**对应的 `shopTouched`：D13① 曾默认预选「钻芯旗舰店」，需要它来
 * 防止重取 meta 时覆盖用户手选；2026-11-24 D13② 把默认改回「全部店铺」= `shop`
 * 的初始值 `""`，不再存在「默认值会覆盖用户选择」这回事 ⇒ 状态位随之删除，
 * ⛔ 不留永远为 false 的死状态。
 */
const rangeSet = ref(false);

/**
 * 日期区间控件的 v-model 桥接（D7）：EP 用 `[from, to]` 数组，
 * 页面状态与接口查询仍是两个独立的 `from` / `to` ref，避免为换控件
 * 把 baseQuery、previousMonthRange、导出文件名等一整串逻辑改成数组下标。
 * 清空（null）刻意忽略：`clearable=false` 且空区间会让首屏失去数据。
 */
const dateRange = computed<[string, string] | null>({
  // 显式返回类型：否则数组字面量会被推断成 string[]，与二元元组契约不匹配。
  get: (): [string, string] | null =>
    from.value && to.value ? [from.value, to.value] : null,
  set: (v: [string, string] | null) => {
    if (!v) return;
    from.value = v[0];
    to.value = v[1];
    // D13：用户显式选过区间 ⇒ 之后重进页面不再被默认值覆盖。
    rangeSet.value = true;
  },
});
const panelOpen = ref(false);
/**
 * 快捷区间候选项与命中项（2026-11-23 方案 A：分段控件）。
 *
 * @remarks
 * 选中态**不另存状态**：由当前 `from` / `to` 与候选区间精确相等推导出来，
 * 手改过任一日期即全部取消高亮 ⇒ 页面区间仍是唯一事实来源（ai-rules §2），
 * 不会出现「胶囊显示近7天、实际查的是 8 天」这种会说谎的高亮。
 * `data_through` 未就绪（老服务 / meta 还在路上）时候选项为空数组 ⇒ 整组不渲染。
 */
const quickItems = computed(() => quickRangeItems(meta.value?.data_through));
const quickActive = computed(() =>
  matchQuickRange(quickItems.value, from.value, to.value),
);

/**
 * 点胶囊：走 `dateRange` 这**唯一**的区间写入口（顺带置 `rangeSet`），再按既有防抖重查。
 *
 * @remarks
 * ⛔ 不直接给 `from` / `to` 赋值：那样会绕过 `rangeSet` 语义，`/meta` 重试时
 * 用户手选的区间会被默认整月拽回去（D13）。
 * ⛔ 也不指望控件的 change 事件：程序赋值不触发 EP 的 change，重查必须在这里显式发起。
 */
function onQuickSelect(item: OpsQuickRangeItem): void {
  dateRange.value = [item.from, item.to];
  onFilterChange();
}
/**
 * 「指标勾选」浮层的根元素：按钮与浮层**同属一个根**。
 * ⚠️ 不能只把浮层当根——点按钮时会被判定成「外部点击」，刚展开就立刻收起。
 */
const panelWrapRef = ref<HTMLElement | null>(null);
/**
 * D11：吸顶补缝只在真正吸顶时出现。
 * ⚠️ 补缝（::before）为「遮住滚过内容」而向上延伸 24px，但初始 scrollTop=0
 * 时它同样存在，实测盖住 .od-sub 底部 8px ⇒ 副标题只显示上半截（用户截图反馈）。
 */
const filtersStuck = ref(false);
let mainScrollEl: HTMLElement | null = null;

/** 只有 .main 真的滚动过，才需要补缝与悬浮投影。 */
function onMainScroll(): void {
  filtersStuck.value = (mainScrollEl?.scrollTop ?? 0) > 0;
}
const formulaOpen = ref(false);
const exporting = ref(false);
const exportNote = ref("");

/** ===== 手动刷新（参考刷单数据页，ADR-0034） =====
 *  刷新状态四态：idle / running / done / error，与刷单页同一套胶囊语义。
 *  按钮是「重读源文件夹」的模块级动作，⛔ 不加写口令（与刷单页同口径）。 */
const refreshState = ref<"idle" | "running" | "done" | "error">("idle");
const refreshMsg = ref("");
/** 上次刷新时间戳；null = 本会话还没刷过 */
const lastRefreshAt = ref<string | null>(null);
/** 刷新按钮文案：运行中换字，避免「点了没反应」 */
const refreshBtnText = computed<string>(() =>
  refreshState.value === "running" ? "刷新中…" : "刷新数据"
);

/** ===== 编辑与多端同步（ADR-0022） =====
 *  lastRevision 是「前端已知的最新变更号」。自己的写成功后先更新它再重拉，
 *  否则轮询会把自己的写误判成「他人更新」而重复刷新。
 *  editorBaseRevision 是**打开弹层那一刻**的快照，提交时回传做乐观锁；
 *  ⛔ 不用实时 lastRevision，否则弹层开着时别人改一行会让本次提交假冲突。 */
const editorOpen = ref(false);
const editorMode = ref<"edit" | "create">("edit");
const editorRow = shallowRef<OpsDailyRow | null>(null);
const editorBaseRevision = ref(0);
const writeEnabled = ref(false);
const lastRevision = ref(0);
const pendingRemoteChange = ref(false);
const syncNote = ref("");
let pollTimer: ReturnType<typeof setInterval> | null = null;

let controller: AbortController | null = null;
let debounceTimer: ReturnType<typeof setTimeout> | null = null;
/** 请求序号：即使旧请求未被及时 abort，也不允许它覆盖新结果。 */
let requestSeq = 0;
/**
 * 组件存活标志：卸载后置 false，异步收尾不再复位全局路由遮罩。
 *
 * @remarks
 * beforeEach 在导航一开始就为**新页面**点亮遮罩，随后本组件才卸载；
 * 若此处仍无条件 setNavigating(false)，会把新导航刚点亮的遮罩提前掐灭，
 * 新页面加载期间就失去遮罩（2026-11-28 模块页加入遮罩名单后实测暴露）。
 */
let alive = true;

/** 当前筛选条件（不含分页参数）。 */
const baseQuery = computed<OpsQuery>(() => ({
  from: from.value,
  to: to.value,
  shop: shop.value || undefined,
  shop_type: shopType.value || undefined,
}));

const metricsByKey = computed(() => {
  const map = new Map<string, OpsMetric>();
  for (const m of meta.value?.metrics ?? []) map.set(m.metric_key, m);
  return map;
});

/**
 * D14：6 张 KPI 卡的展示数据。取值 / 判定全在纯函数层算完，模板只渲染字符串。
 *
 * @remarks 新增 2 项不在字典里，单位由 kpiMetric() 兜底（否则 13.05% 会显示成 "0.13"）。
 */
const kpiRows = computed(() =>
  KPI_CARDS.map((card) => {
    const cur = kpiValue(card.key, summary.value, dayCount.value);
    const prev = kpiValue(card.key, prevSummary.value, prevDayCount.value);
    return {
      key: card.key,
      label: card.label,
      tag: card.tag,
      valueText: formatValue(cur, kpiMetric(card.key, metricsByKey.value)),
      trendText: formatKpiTrend(card.key, cur, prev) || "暂无上期数据",
      trendCls: kpiTrendClass(card.key, cur, prev),
      noteText: kpiNote(card.note, dayCount.value),
    };
  }),
);

/**
 * 当前勾选的原始列：勾选只决定「有哪些列」，最终列序交给分组投影决定。
 */
const orderedSelected = computed<OpsMetric[]>(() => {
  const picked = new Set(selectedKeys.value);
  return orderMetricsForDisplay(meta.value?.metrics ?? []).filter((m) => picked.has(m.metric_key));
});

/**
 * 表头分组投影（2026-11-09 拍板：六组业务域 + 闭合框线）。
 * ⚠️ 表头、tbody 数据行与导出 layout**共用同一份列序**，否则组名行的 colspan
 * 会与数据列错位（SPEC F-05 的分组版）。
 */
const visibleGroups = computed<OpsMetricGroupView[]>(() =>
  groupMetricsForDisplay(orderedSelected.value),
);
/** 逐列摊平：thead 第二行与 tbody 共用，组首尾判定已在纯函数层，模板零判定。 */
const groupedCells = computed(() => visibleGroups.value.flatMap((g) => g.cells));
/** 扁平列数组：空态判定、导出按钮禁用判定仍消费它。 */
const visibleMetrics = computed<OpsMetric[]>(() => flattenGroupedMetrics(visibleGroups.value));

const derivedAll = computed(() => (meta.value?.metrics ?? []).filter((m) => m.kind === "derived"));
const maxPage = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)));
/**
 * 已有表格数据时，重查（翻页 / 换筛选）期间保留旧表格 DOM。
 * ⚠️ 曾把 .od-scroll（max-height: 62vh）整块换成 95px 的 loading 占位，
 * 页面高度骤降 ~440px ⇒ .main 的 scrollTop 被浏览器夹紧，图表重新进入视口、
 * 表格被顶下去；能否弹回只靠浏览器滚动锚定，实测不保证（用户截图即失效场景）。
 */
const hasRenderedRows = computed(() => rows.value.length > 0);

/**
 * 方案 C 图表几何全部由纯函数算好，模板只渲染（判定层 0 计算、便于 node 断言）。
 * `monthly` 不受分页影响 ⇒ 翻页时值不变，computed 不会重算，图表不闪。
 */
const chart = computed(() => buildMonthlyChart(monthly.value));
const chartHasMoms = computed(() => monthly.value.length >= 2);
const monthXs = computed(() =>
  chart.value.months.map((_, i) =>
    MONTHLY_CHART.left +
    ((MONTHLY_CHART.right - MONTHLY_CHART.left) * i) /
      Math.max(1, chart.value.months.length - 1),
  ),
);
/** 右侧 mini 卡：每条折线的「首月 → 末月」区间涨跌。 */
const typeSpan = computed(() =>
  chart.value.lines.map((line) => ({
    label: line.label,
    mom: spanMom(line.points.map((p) => p.value)),
  })),
);
const totalSpan = computed(() => spanMom(monthly.value.map((m) => m.sales_amount)));
/**
 * 图例条里的徽章样例：取每条线第一个真实环比，⛔ 不造数。
 * 只有 1 个月时 badges 为空 ⇒ 样例自动消失，图例条其余部分仍完整。
 */
const legendDemos = computed<MonthlyMomBadge[]>(() =>
  chart.value.lines
    .slice(0, 2)
    .map((line) => line.badges[0])
    .filter((b): b is MonthlyMomBadge => Boolean(b)),
);

/**
 * 勾选面板分组：复用表头同一份业务域配置，避免两处分类口径不一致。
 * 原本「原子 / 派生」的信息改由每个派生项后的「计算」小标签承载。
 */
const metricGroups = computed(() =>
  groupMetricsForDisplay(meta.value?.metrics ?? []).map((g) => ({
    title: g.title,
    items: g.cells.map((c) => c.metric),
  })),
);

/**
 * 把接口异常映射到页面状态（视图只做赋值，判定在 opsDaily.ts 纯函数层）。
 *
 * @remarks 401 / 403 走「无权限」态；纯函数 `classifyOpsError` 有独立 node 断言。
 */
function applyError(e: unknown): void {
  const verdict = classifyOpsError(e);
  state.value = verdict.state;
  if (verdict.state === "error") errorText.value = verdict.message;
}

/**
 * 拉取字典并初始化默认区间 / 默认勾选列。
 *
 * @remarks
 * 默认**店铺**是「全部店铺」：`shop` 的初始值 `""` 就是本页「不按店铺过滤」的约定值
 * （D13②，2026-11-24 用户拍板撤销 D13① 的「预选钻芯旗舰店」）。因此本函数
 * ⛔ 不再碰 `shop`——重取 meta（网络重试）也就不会覆盖用户手选的店铺。
 */
async function loadMeta(): Promise<boolean> {
  try {
    const m = await fetchOpsDailyMeta();
    meta.value = m;
    if (!selectedKeys.value.length) {
      // D7：默认全选 24 列，首屏即可看到全部指标与派生重算值。
      selectedKeys.value = defaultSelectedKeys(m.metrics);
    }
    // D13②：默认店铺 = 「全部店铺」= `shop` 初始值 ""，本函数不写 `shop`。
    // D13：默认区间 = 整月自然段（⛔ 不再是滚动 30 天）。
    // ⚠️ 用户在本页会话内手动改过区间后不再覆盖（`rangeSet` 是内存态，
    // ⛔ 不跨会话 ⇒ 重进页面仍会回到默认整月，那是预期行为）。
    if (m.data_through && !rangeSet.value) {
      const r = defaultMonthRange(m.data_through);
      from.value = r.from;
      to.value = r.to;
    }
    return true;
  } catch (e) {
    applyError(e);
    return false;
  }
}

/**
 * 拉取当前页数据 + 上一期聚合。
 *
 * @remarks
 * 上期请求刻意 `page_size=1`：summary 是整段聚合、与分页无关，
 * 把 rows 压到 1 行可避免为 4 个环比数字白拉 50 行。
 */
async function loadData(): Promise<void> {
  if (!meta.value || !from.value || !to.value) return;
  controller?.abort();
  controller = new AbortController();
  const signal = controller.signal;
  const mySeq = ++requestSeq;
  state.value = "loading";

  const q = baseQuery.value;
  // D13：上期跟月份走（上一个自然月的整月），⛔ 不再是「等长 N 天」。
  const prev = previousMonthRange(q.from, q.to);
  try {
    const [cur, prevData] = await Promise.all([
      fetchOpsDailyData({ ...q, page: page.value, page_size: PAGE_SIZE }, signal),
      fetchOpsDailyData(
        { ...prev, shop: q.shop, shop_type: q.shop_type, page: 1, page_size: 1 },
        signal,
      ),
    ]);
    // 旧响应 / 已取消请求一律丢弃，不渲染（防快速改日期时的结果倒灌）。
    if (mySeq !== requestSeq || signal.aborted) return;
    rows.value = cur.rows;
    summary.value = cur.summary;
    prevSummary.value = prevData.summary;
    dayCount.value = dayCountOf(cur, q.from, q.to);
    prevDayCount.value = dayCountOf(prevData, prev.from, prev.to);
    total.value = cur.total;
    // 月度点只取本期请求的：上期请求带的是上一段区间的 monthly，用它会画错趋势。
    monthly.value = cur.monthly ?? [];
    // /data 与变更号同连接读取，两者同处一个时刻；老服务没有该字段时保持原值。
    if (cur.revision !== undefined) lastRevision.value = cur.revision;
    state.value = cur.rows.length ? "ok" : "empty";
  } catch (e) {
    if (signal.aborted || (e instanceof Error && e.name === "AbortError")) return;
    if (mySeq !== requestSeq) return;
    applyError(e);
  } finally {
    // 路由守卫点亮的全局遮罩，在这里交棒收起（含失败 / 取消场景，不能卡住）。
    // ⛔ 已卸载（用户切走、新导航已接管遮罩）时不得复位，见 alive 注释。
    if (alive) ui.setNavigating(false);
  }
}

/** 首次进入 / 重试：meta → data 两段式；写开关独立探测，失败不影响只读页面。 */
async function bootstrap(): Promise<void> {
  void loadWriteState();
  const ok = await loadMeta();
  if (alive) ui.setNavigating(false);
  if (ok && from.value && to.value) await loadData();
  else if (ok) state.value = "empty";
}

/**
 * 探测服务端是否开放写操作。
 *
 * @remarks 老服务没有 /revision 端点（404）或未配置密码时，静默降级为
 * 「只读 + 隐藏编辑入口」，⛔ 不把「不能编辑」当成整页错误。
 */
async function loadWriteState(): Promise<void> {
  try {
    const r = await fetchOpsDailyRevision();
    writeEnabled.value = r.write_enabled;
    if (r.revision > lastRevision.value) lastRevision.value = r.revision;
  } catch {
    writeEnabled.value = false;
  }
}

/**
 * 手动刷新运营数据：重读月报 + 日报目录 → 重拉 meta / 当前视图。
 *
 * @remarks 两条与刷单页对齐的规则：
 *   ① `loadMeta()` 只在 `!rangeSet` 时重新锚定默认整月区间——用户手选过区间
 *      就原样保留，只有「数据截至」随新 `data_through` 更新（D13 语义，见 loadMeta）；
 *   ② `ok=false` 时**不重拉页面**：数据没更新，重拉只会把旧数据再渲染一遍。
 *
 * @returns {Promise<void>}
 * @example
 * ```ts
 * await refreshOpsDaily();
 * ```
 */
async function refreshOpsDaily(): Promise<void> {
  if (refreshState.value === "running") return;
  refreshState.value = "running";
  refreshMsg.value = "正在读取运营数据源文件…";
  let r: OpsDailyRefreshResult;
  try {
    r = await postOpsDailyRefresh();
  } catch (e) {
    refreshState.value = "error";
    refreshMsg.value = e instanceof Error ? e.message : "刷新请求失败";
    return;
  }
  if (!r.ok) {
    refreshState.value = "error";
    refreshMsg.value = r.error || r.reason || "刷新失败";
    return;
  }
  const ok = await loadMeta();
  if (ok && from.value && to.value) {
    await loadData();
    refreshState.value = "done";
    refreshMsg.value = r.reason;
    lastRefreshAt.value = new Date().toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } else {
    refreshState.value = "error";
    refreshMsg.value = "数据已导入，但页面重拉失败";
  }
}

function openEditor(row: OpsDailyRow): void {
  if (!writeEnabled.value) return;
  editorMode.value = "edit";
  editorRow.value = row;
  editorBaseRevision.value = lastRevision.value;
  editorOpen.value = true;
}

function openCreate(): void {
  if (!writeEnabled.value) return;
  editorMode.value = "create";
  editorRow.value = null;
  editorBaseRevision.value = lastRevision.value;
  editorOpen.value = true;
}

/** 关闭弹层时，把「弹层期间别人改过」的欠账补上（⛔ 不在填写中途重拉）。 */
function onEditorVisible(v: boolean): void {
  editorOpen.value = v;
  if (!v && pendingRemoteChange.value) {
    pendingRemoteChange.value = false;
    syncNote.value = "数据已被他人更新，已自动刷新";
    void loadData();
  }
}

/** 自己的写成功：先吃掉新变更号，再整页重拉（表格 / KPI / 趋势同源）。 */
async function onWriteSuccess(result: OpsWriteResult, action: string): Promise<void> {
  lastRevision.value = result.revision;
  editorBaseRevision.value = result.revision;
  syncNote.value = action;
  await loadData();
}

/**
 * 409 乐观锁冲突：拉最新变更号并刷新数据，让弹层里的输入不丢失、
 * 用户可直接再点一次保存（此时 base_revision 已是最新）。
 */
function onWriteConflict(): void {
  void (async () => {
    try {
      const r = await fetchOpsDailyRevision();
      lastRevision.value = r.revision;
      editorBaseRevision.value = r.revision;
      await loadData();
    } catch {
      /* 静默：弹层里已有错误文案，不叠加整页错误态 */
    }
  })();
}

/**
 * 轮询别人的改动。
 *
 * @remarks 只拉一个整数，网络抖动一律静默重试；加载中不发，避免与
 * loadData 的 AbortController 竞态。弹层打开时只记标记，由 onEditorVisible 补做。
 */
async function pollRevision(): Promise<void> {
  if (!meta.value || state.value === "loading") return;
  try {
    const r = await fetchOpsDailyRevision();
    // 每次都同步写开关：首屏探测若遇网络抖动而误判「不可编辑」，这里能自愈，
    // ⛔ 不把一次临时失败固化成整个会话的只读状态。
    writeEnabled.value = r.write_enabled;
    const verdict = shouldReloadForRevision(lastRevision.value, r.revision, editorOpen.value);
    if (verdict.defer) pendingRemoteChange.value = true;
    if (verdict.reload) {
      lastRevision.value = r.revision;
      syncNote.value = "数据已被他人更新，已自动刷新";
      await loadData();
    }
  } catch {
    /* 静默重试：轮询失败不该把只读页面打成错误态 */
  }
}

/**
 * 店铺下拉选项（D9）：分组 / 徽章 / 色调全部由 `/meta` 字典驱动。
 * ⚠️ 老服务没有 `shop_type_by_shop` 时，纯函数降级为扁平列表（页面不白屏）。
 */
const shopSelectOptions = computed(() =>
  buildShopSelectOptions(
    meta.value?.shops ?? [],
    meta.value?.shop_types ?? [],
    meta.value?.shop_type_by_shop,
  ),
);

/**
 * AppSelect 的值类型比 `shop` 宽（number|string|undefined），统一收敛成 string。
 *
 * @remarks
 * 清空 / 选「全部店铺」都归一成 `""`：本页「不按店铺过滤」的约定值就是空串，
 * `/data` 的 `shop` 参数为空即不过滤（D13② 起这也是首屏默认态）。
 */
function onShopChange(v: number | string | undefined): void {
  shop.value = v == null ? "" : String(v);
  onFilterChange();
}

/** 筛选变化：250ms 防抖后回到第 1 页重新查询。 */
function onFilterChange(): void {
  if (debounceTimer) clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => {
    page.value = 1;
    void loadData();
  }, FILTER_DEBOUNCE_MS);
}

/** 切到全区间（数据起止日由 /meta 下发，前端不硬编码日期）。 */
function useAllRange(): void {
  if (meta.value?.data_from && meta.value.data_through) {
    from.value = meta.value.data_from;
    to.value = meta.value.data_through;
    rangeSet.value = true;
    onFilterChange();
  }
}

/** 翻页。 */
function goPage(next: number): void {
  if (next < 1 || next > maxPage.value || state.value === "loading") return;
  page.value = next;
  void loadData();
}

/** 勾选 / 取消一列；列序始终按字典，避免勾选顺序造成表格与导出列序抖动。 */
function toggleKey(key: string): void {
  const picked = new Set(selectedKeys.value);
  if (picked.has(key)) picked.delete(key);
  else picked.add(key);
  selectedKeys.value = (meta.value?.metrics ?? [])
    .filter((m) => picked.has(m.metric_key))
    .map((m) => m.metric_key);
}

/**
 * 导出 Excel：后端一次生成与页面同构的 xlsx → Blob → `<a download>` 下载。
 *
 * @remarks
 * 表头结构 / 列序 / 勾选列由 `buildOpsExportLayout(visibleGroups)` 下发给后端，
 * 后端按 `ops_metric_dict` 补单位与公式（ADR-0029）。导出是**筛选区间全量**，
 * 与当前页 / 每页行数无关。文件名与后端 `filename_for` 同一规则。
 */
async function exportExcel(): Promise<void> {
  if (exporting.value || !meta.value || !visibleGroups.value.length) return;
  exporting.value = true;
  exportNote.value = "";
  try {
    const file = await exportOpsDailyXlsx({
      from: from.value,
      to: to.value,
      layout: buildOpsExportLayout(visibleGroups.value),
      shop: shop.value || undefined,
      shop_type: shopType.value || undefined,
    });
    const url = URL.createObjectURL(file.blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = opsExportFilename(from.value, to.value);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
    exportNote.value = `已导出 ${file.rows} 行 / ${file.columns} 列`;
  } catch (e) {
    exportNote.value = e instanceof Error ? `导出失败：${e.message}` : "导出失败";
  } finally {
    exporting.value = false;
  }
}

/**
 * 点击浮层外部时收起「指标勾选」。
 *
 * @remarks
 * 用 `pointerdown` 而不是 `click`：①按下即判定，早于按钮自身的 `@click` toggle，
 * 不存在「刚点开就被同一次点击关掉」的时序竞态；②部分组件（含 EP 浮层）会在
 * `click` 上 `stopPropagation`，用 click 会让「点别处」根本收不到事件；
 * ③同时覆盖鼠标与触屏。是否收起交给纯函数判定，视图只传 `contains` 的结果。
 *
 * @param e - 文档上的指针按下事件。
 * @returns 无返回值。
 * @example
 * ```ts
 * // 由 document 的 pointerdown 监听触发；点面板内部时保持展开
 * ```
 */
function onDocPointerDown(e: PointerEvent): void {
  const root = panelWrapRef.value;
  const targetInside = !!root && root.contains(e.target as Node);
  if (shouldCloseMetricPanel(panelOpen.value, targetInside)) panelOpen.value = false;
}

/**
 * 按 Esc 收起浮层（键盘习惯，与 MetricConfigPanel 的既有行为一致）。
 *
 * @param e - 键盘事件。
 * @returns 无返回值。
 * @example
 * ```ts
 * // 由 document 的 keydown 监听触发
 * ```
 */
function onEsc(e: KeyboardEvent): void {
  if (e.key === "Escape" && panelOpen.value) panelOpen.value = false;
}

onMounted(() => {
  document.addEventListener("pointerdown", onDocPointerDown);
  document.addEventListener("keydown", onEsc);
  mainScrollEl = document.querySelector<HTMLElement>('[data-testid="app-main"]');
  mainScrollEl?.addEventListener("scroll", onMainScroll, { passive: true });
  // 浏览器可能恢复上次的滚动位置，挂载时先同步一次状态。
  onMainScroll();
  void bootstrap();
  // 多端同步：轻量轮询变更号（无状态、抗服务重启，见 ADR-0022）。
  pollTimer = setInterval(() => void pollRevision(), OPS_POLL_MS);
});

onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocPointerDown);
  document.removeEventListener("keydown", onEsc);
  mainScrollEl?.removeEventListener("scroll", onMainScroll);
  mainScrollEl = null;
  controller?.abort();
  if (debounceTimer) clearTimeout(debounceTimer);
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  // ⛔ 这里**不复位**全局路由遮罩：走到本钩子时 beforeEach 已经为「新页面」
  //    点亮了遮罩，复位会把它提前掐灭。遮罩的收起由新页面自己负责——
  //    router.ts 的点亮名单覆盖了本页所有可能跳去的路由（module /
  //    spu-analysis / inventory / brush-order），/login 走整页刷新天然归零，
  //    所以不存在「点亮了却无人复位」的死角。
  alive = false;
});
</script>

<template>
  <div class="ops-daily" data-testid="ops-daily-view">
    <header class="od-head">
      <div>
        <h1 class="od-title">店铺运营数据</h1>
        <p class="od-sub">
          店铺日粒度指标 · 指标以数据库字典为基准 ·
          数据截至 <strong>{{ meta?.data_through || "--" }}</strong>
        </p>
      </div>
      <!-- 手动刷新：重读月报 + 日报目录并入库（模块级动作，⛔ 不加写口令）。
           描边蓝 = 辅助动作，与右下角实心蓝导出按钮区分主次。 -->
      <div class="od-head-tools">
        <span v-if="lastRefreshAt" class="od-refresh-time">上次刷新 {{ lastRefreshAt }}</span>
        <button
          type="button"
          class="od-refresh-btn"
          :disabled="refreshState === 'running'"
          data-testid="ops-refresh-btn"
          title="重新读取运营数据源文件（月报 + 日报）并入库，不跑 POP / 库存链路"
          @click="refreshOpsDaily"
        >
          <span class="od-refresh-ico" :class="{ spinning: refreshState === 'running' }">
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
        <button class="od-btn-ghost" type="button" @click="useAllRange">全区间</button>
        <span
          v-if="refreshState !== 'idle'"
          class="od-refresh-pill"
          :class="`is-${refreshState}`"
          data-testid="ops-refresh-pill"
        >
          {{ refreshMsg }}
        </span>
      </div>
    </header>

    <!-- 错误 / 无权限：独立状态卡，带明确出口 -->
    <section v-if="state === 'error' || state === 'denied'" class="od-state" data-testid="ops-state-error">
      <div class="od-state-title">
        {{ state === "denied" ? "无权限访问店铺运营数据" : "数据加载失败" }}
      </div>
      <p class="od-state-desc">
        {{ state === "denied"
          ? "请联系管理员开通该页面的访问权限，或稍后重试。"
          : (errorText || "接口暂时不可用，请检查网络或服务状态后重试。") }}
      </p>
      <button class="od-btn-primary" type="button" @click="bootstrap">重试</button>
    </section>

    <template v-else>
      <section class="od-filters" :class="{ 'is-stuck': filtersStuck }" aria-label="筛选条件">
        <label class="od-field">
          <span>日期区间</span>
          <div class="od-date-row">
            <!-- D7：一个控件框选起止，值桥接见 dateRange computed。
                 起 ≤ 止由 EP 保证；上限用收敛层的 disabledDate 挡住 data_through 之后。 -->
            <AppDateRangePicker
              v-model="dateRange"
              :max="meta?.data_through || undefined"
              @change="onFilterChange"
            />
            <!-- 快捷区间：只负责一次把起止填好，选中态由区间本身推导（见 quickActive）。 -->
            <OpsQuickRanges
              :items="quickItems"
              :active="quickActive"
              @select="onQuickSelect"
            />
          </div>
        </label>
        <label class="od-field">
          <span>店铺</span>
          <!-- D9：收敛层下拉（搜索 + 按类型分组 + 文字徽章 + 明显底色）。
               映射缺失时由纯函数降级为扁平列表，不影响筛选功能。
               D13②：默认「全部店铺」= `shop` 空串。EP 默认把空串算**空值** ⇒ 只显
               placeholder，用户会以为「还没选店铺」。这里用两个口把它补圆：
               `:empty-values` 摘掉空串 ⇒ 稳态按正常已选项渲染 label「全部店铺」（实色，
               与右侧原生「全部类型」观感一致）；`placeholder` 兜住选项列表还没到的瞬间。
               ⛔ 不改 `shop` 的约定值（空串 = 不过滤是查询契约，见 queryString / SPEC §17.5）。 -->
          <AppSelect
            :model-value="shop"
            :options="shopSelectOptions"
            :width="190"
            filterable
            placeholder="全部店铺"
            :empty-values="[undefined, null]"
            no-match-text="没有匹配的店铺"
            data-testid="ops-shop-select"
            @update:model-value="onShopChange"
          />
        </label>
        <label class="od-field">
          <span>类型</span>
          <!-- 选项来自 /meta.shop_types（库内 DISTINCT shop_type）：新增第 3 类时
               前端 0 改码自动多一项；显示名走 shopTypeLabel 纯函数，未知类型原样显示。 -->
          <select v-model="shopType" @change="onFilterChange">
            <option value="">全部类型</option>
            <option v-for="t in meta?.shop_types ?? []" :key="t" :value="t">
              {{ shopTypeLabel(t) }}
            </option>
          </select>
        </label>
        <!-- D9 实时结果条：换条件走既有防抖重查，total 更新后这里自动刷新。 -->
        <div class="od-result-bar" data-testid="ops-result-bar">
          <span class="orb-chip">筛选结果</span>
          <!-- 翻页同样会进 loading，文案用两种重查都成立的说法。 -->
          <span v-if="state === 'loading'" class="orb-note">正在加载…</span>
          <template v-else>
            <span>共 <b>{{ total }}</b> 行</span>
            <span class="orb-sep">·</span>
            <span>{{ from }} ~ {{ to }}</span>
            <span class="orb-sep">·</span>
            <span>{{ shop || "全部店铺" }} / {{ shopType ? shopTypeLabel(shopType) : "全部类型" }}</span>
            <span class="orb-sep">·</span>
            <span>数据截至 <b>{{ meta?.data_through || "--" }}</b></span>
          </template>
        </div>
      </section>

      <section class="od-kpi-section" aria-label="核心指标">
        <div class="od-kpi-cap">
          <span class="od-kpi-cap-t">核心指标</span>
          <span class="od-kpi-range">{{ from }} ~ {{ to }}</span>
          <span class="od-kpi-cap-d">
            全部 {{ kpiRows.length }} 项均按当前筛选区间计算 · 前 4 项为区间合计（转化率 / ROI 先求和再相除），后 2 项为区间日均 / 区间加权占比 · 共 {{ dayCount }} 天
          </span>
        </div>
        <div class="od-kpis">
          <div v-for="card in kpiRows" :key="card.key" class="od-kpi" :data-testid="`ops-kpi-${card.key}`">
            <div class="od-kpi-label">
              {{ card.label }}
              <span class="od-tag">{{ card.tag }}</span>
            </div>
            <div class="od-kpi-value">{{ card.valueText }}</div>
            <div class="od-kpi-trend" :class="`trend-${card.trendCls}`">
              <span>{{ card.trendText }}</span>
              <span class="od-kpi-note">{{ card.noteText }}</span>
            </div>
          </div>
        </div>
      </section>

      <!-- 方案 C：月度销售额趋势（按店铺类型拆解）+ 月份之间的环比徽章。
           数据来自 /data 的 monthly 数组（不新增端点、不受分页影响），
           几何由 opsDaily.ts 的 buildMonthlyChart 算好，这里只渲染。 -->
      <section class="od-chart" aria-label="月度销售额趋势" data-testid="ops-monthly-chart">
        <div class="od-chart-head">
          <div>
            <div class="od-chart-title">月度销售额趋势 · 按店铺类型拆解</div>
            <div class="od-chart-sub">
               按当前店铺筛选展示<strong>全部月份</strong>（不随日期筛选变化）；<strong>不受「类型」筛选影响</strong>
            </div>
          </div>
          <div class="od-chart-asof">{{ chart.months.length }} 个月</div>
        </div>

        <!-- 图例上移：读图前的元信息放在标题与图表之间，而不是图后当注释。
             线型样例与徽章样例都取自同一份 chart 数据，⛔ 零造数。 -->
        <div class="od-legend-bar" data-testid="ops-legend-bar">
          <span class="od-legend-title">图例</span>
          <span v-for="line in chart.lines" :key="`lg-${line.key}`" class="od-legend-item">
            <svg class="od-legend-sample" width="26" height="10" viewBox="0 0 26 10" aria-hidden="true">
              <line
                x1="1"
                y1="5"
                x2="25"
                y2="5"
                :stroke="line.color"
                stroke-width="2"
                :stroke-dasharray="line.dash || undefined"
              />
              <circle
                cx="13"
                cy="5"
                r="2.6"
                :fill="line.hollow ? 'var(--color-surface)' : line.color"
                :stroke="line.hollow ? line.color : 'none'"
                stroke-width="1.5"
              />
            </svg>
            {{ line.label }} · {{ line.dash ? "虚线 / 空心点" : "实线 / 实心点" }}
          </span>
          <span class="od-legend-sep"></span>
          <span v-if="legendDemos.length" class="od-legend-item od-legend-demo">
            <span
              v-for="b in legendDemos"
              :key="`demo-${b.title}`"
              :class="`trend-${b.cls}`"
            >{{ b.symbol }} {{ b.text }}</span>
          </span>
          <!-- D7：删掉「徽章 = 相对上一个月的环比，绿涨红跌」说明行。
               语义不蒸发：真实环比样例自带 ▲/▼ 与涨跌色，完整口径并入下方 SVG 的 aria-label。 -->
        </div>

        <div v-if="!chartHasMoms" class="od-chart-empty" data-testid="ops-chart-empty">
          数据不足 2 个月，无法计算月份间环比（图表展示全部月份，不随日期区间收窄）。
        </div>
        <div v-else class="od-chart-body">
          <div class="od-chart-split">
            <svg
              class="od-svg"
              :viewBox="`0 0 ${MONTHLY_CHART.width} ${MONTHLY_CHART.height}`"
              role="img"
              aria-label="自营实线与 POP 虚线的月度销售额双折线图，折线上方标注月份之间的环比（相对上一个月），绿涨红跌"
            >
              <!-- 单位统一放这里：刻度改 1 位小数并去掉「万」后缀后不会再顶出画布 -->
              <text x="14" y="18" class="od-axis-title">单位：万元</text>
              <line
                v-for="t in chart.ticks"
                :key="`grid-${t.y}`"
                :x1="MONTHLY_CHART.left"
                :y1="t.y"
                :x2="MONTHLY_CHART.right"
                :y2="t.y"
                class="od-grid"
              />
              <text
                v-for="t in chart.ticks"
                :key="`tick-${t.y}`"
                :x="MONTHLY_CHART.left - 12"
                :y="t.y + 4"
                text-anchor="end"
                class="od-tick"
              >{{ t.label }}</text>

              <g v-for="line in chart.lines" :key="line.key">
                <path
                  :d="line.path"
                  fill="none"
                  :stroke="line.color"
                  stroke-width="2"
                  stroke-linejoin="round"
                  stroke-linecap="round"
                  :stroke-dasharray="line.dash || undefined"
                />
                <template v-for="(p, i) in line.points" :key="`p-${line.key}-${i}`">
                  <circle
                    v-if="p.value !== null"
                    :cx="p.x"
                    :cy="p.y"
                    :r="i === line.points.length - 1 ? 4.2 : 3"
                    :fill="line.hollow ? 'var(--color-surface)' : line.color"
                    :stroke="line.hollow ? line.color : 'none'"
                    stroke-width="1.5"
                  />
                  <text
                    v-if="p.value !== null"
                    :x="p.x"
                    :y="p.y - 10"
                    text-anchor="middle"
                    class="od-point-label"
                  >{{ p.label }}</text>
                </template>
                <!-- 方案 1 环比徽章：纯文字「▲ +5.92%」，⛔ 无胶囊容器。
                     y 由 badgeDy = -13 算好，统一落在折线上方（用户 2026-11-06 追加）；
                     徽章 X 在两月之间的线段中点，与月份点上的数值标签天然错开。 -->
                <g
                  v-for="(b, i) in line.badges"
                  :key="`b-${line.key}-${i}`"
                  class="od-mom"
                  :class="`mom-${b.cls}`"
                  :data-testid="`ops-mom-${line.key}-${i}`"
                >
                  <title>{{ b.title }}</title>
                  <text :x="b.x" :y="b.y + 3.5" text-anchor="middle">{{ b.symbol }} {{ b.text }}</text>
                </g>
              </g>

              <text
                v-for="(m, i) in chart.months"
                :key="`m-${m}`"
                :x="monthXs[i]"
                :y="MONTHLY_CHART.bottom + 30"
                text-anchor="middle"
                class="od-month"
              >{{ m }}</text>
            </svg>

            <div class="od-minis">
              <div v-for="s in typeSpan" :key="s.label" class="od-mini">
                <div class="od-mini-t">
                  {{ s.label }} · {{ chart.months[0] }} → {{ chart.months[chart.months.length - 1] }}
                </div>
                <div class="od-mini-v" :class="`trend-${s.mom.cls}`">{{ s.mom.text }}</div>
              </div>
              <div class="od-mini">
                <div class="od-mini-t">合计销售额 · 逐月环比（相对上月）</div>
                <div class="od-mom-list">
                  <div v-for="(t, i) in chart.totalMoms" :key="t.month">
                    <span>{{ t.month }} 比 {{ chart.months[i].slice(5, 7) }} 月</span>
                    <b :class="`trend-${t.mom.cls}`">{{ t.mom.text }}</b>
                  </div>
                </div>
                <div class="od-mini-d">
                  {{ chart.months[0] }} 是首月，没有上月可比 · 区间涨跌
                  <span :class="`trend-${totalSpan.cls}`">{{ totalSpan.text }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      <section class="od-tools">
        <div class="od-panel-wrap" ref="panelWrapRef">
          <button
            class="od-btn-ghost"
            type="button"
            :aria-expanded="panelOpen"
            data-testid="ops-metric-panel-btn"
            @click="panelOpen = !panelOpen"
          >
            指标勾选（{{ selectedKeys.length }}/{{ meta?.metrics.length ?? 0 }}）
          </button>
          <div v-if="panelOpen" class="od-panel" data-testid="ops-metric-panel">
            <div v-for="g in metricGroups" :key="g.title" class="od-group">
              <div class="od-group-title">{{ g.title }}</div>
              <label v-for="m in g.items" :key="m.metric_key" class="od-check">
                <input
                  type="checkbox"
                  :checked="selectedKeys.includes(m.metric_key)"
                  @change="toggleKey(m.metric_key)"
                />
                <span>{{ m.cn_name }}</span>
                <small v-if="m.kind === 'derived'" class="od-check-derived">计算</small>
              </label>
            </div>
          </div>
        </div>
        <div class="od-export">
          <span v-if="syncNote" class="od-note" role="status" data-testid="ops-sync-note">{{ syncNote }}</span>
          <span v-if="exportNote" class="od-note" role="status">{{ exportNote }}</span>
          <!-- 写开关由 /revision 下发；未配置密码时明确说明，避免用户以为按钮坏了 -->
          <span v-if="writeEnabled" class="od-edit-hint">点击表格行可编辑</span>
          <span v-else class="od-edit-hint">服务端未启用编辑</span>
          <button
            v-if="writeEnabled"
            class="od-btn-ghost"
            type="button"
            data-testid="ops-add-row"
            @click="openCreate"
          >
            新增行
          </button>
          <button
            class="od-btn-primary"
            type="button"
            :disabled="exporting || !visibleMetrics.length"
            data-testid="ops-export"
            @click="exportExcel"
          >
            {{ exporting ? "导出中…" : "导出 Excel" }}
          </button>
        </div>
      </section>

      <section class="od-table-wrap" aria-label="指标矩阵">
        <div v-if="state === 'loading' && !hasRenderedRows" class="od-loading" data-testid="ops-state-loading">
          正在加载数据…
        </div>
        <template v-else>
          <div v-if="state === 'empty'" class="od-state od-state-inline" data-testid="ops-state-empty">
            <div class="od-state-title">当前筛选条件下没有数据</div>
            <p class="od-state-desc">试试放宽日期区间，或点击右上角「全区间」。</p>
            <button class="od-btn-ghost" type="button" @click="useAllRange">切到全区间</button>
          </div>
          <div v-if="!visibleMetrics.length" class="od-state od-state-inline">
            <div class="od-state-title">未勾选任何指标</div>
            <p class="od-state-desc">在「指标勾选」里至少选择一列后再导出。</p>
          </div>
          <div v-else class="od-scroll" :class="{ 'is-refreshing': state === 'loading' }">
            <table class="od-table">
              <!-- 双层表头（2026-11-09 拍板：六组业务域 + 闭合框线）。
                   组名行用 colspan 横跨本组全部列；指标行与 tbody 共用 groupedCells
                   ⇒ 表头、数据、导出三者列序恒一致。组首/组尾由纯函数给出
                   groupStart / groupEnd，⛔ 不用 :nth-child（勾选改变列数即错位）。 -->
              <thead>
                <tr class="od-row-groups">
                  <th class="od-sticky od-col-date od-dim-l" rowspan="2" scope="col">日期</th>
                  <th class="od-sticky od-sticky-2 od-col-shop" rowspan="2" scope="col">店铺</th>
                  <th class="od-sticky od-sticky-3 od-col-type od-dim-r" rowspan="2" scope="col">类型</th>
                  <th
                    v-for="g in visibleGroups"
                    :key="g.key"
                    class="od-group-th"
                    :colspan="g.span"
                    scope="colgroup"
                  ><span class="od-group-label">{{ g.title }}</span></th>
                </tr>
                <tr class="od-row-metrics">
                  <th
                    v-for="cell in groupedCells"
                    :key="cell.metric.metric_key"
                    :title="metricTitle(cell.metric, meta?.metrics ?? [])"
                    :class="{
                      'od-th-derived': cell.metric.kind === 'derived',
                      'od-box-l': cell.groupStart,
                      'od-box-r': cell.groupEnd,
                    }"
                    scope="col"
                  >
                    {{ cell.metric.cn_name }}<small v-if="cell.metric.unit" class="od-unit">{{ cell.metric.unit }}</small>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(row, i) in rows"
                  :key="`${row.date}|${row.shop}|${row.shop_type}`"
                  v-memo="[row, groupedCells, i === rows.length - 1, writeEnabled]"
                  :class="{ 'od-last-row': i === rows.length - 1, 'is-editable': writeEnabled }"
                  :title="writeEnabled ? '点击编辑这一行' : undefined"
                  @click="openEditor(row)"
                >
                  <td class="od-sticky od-col-date od-dim-l">{{ row.date }}</td>
                  <td class="od-sticky od-sticky-2 od-col-shop" :title="row.shop">{{ row.shop }}</td>
                  <td class="od-sticky od-sticky-3 od-col-type od-dim-r">{{ shopTypeLabel(row.shop_type) }}</td>
                  <td
                    v-for="cell in groupedCells"
                    :key="cell.metric.metric_key"
                    :class="{
                      'is-missing': isMissing(row.values[cell.metric.metric_key]),
                      'od-box-l': cell.groupStart,
                      'od-box-r': cell.groupEnd,
                    }"
                  >
                    {{ formatValue(row.values[cell.metric.metric_key], cell.metric) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>

      <footer class="od-pager">
        <span>共 {{ total }} 行 · 第 {{ page }} / {{ maxPage }} 页 · 每页 {{ PAGE_SIZE }} 行</span>
        <div class="od-pager-btns">
          <button class="od-btn-ghost" type="button" :disabled="page <= 1 || state === 'loading'" @click="goPage(page - 1)">
            上一页
          </button>
          <button class="od-btn-ghost" type="button" :disabled="page >= maxPage || state === 'loading'" @click="goPage(page + 1)">
            下一页
          </button>
        </div>
      </footer>

      <section class="od-formula">
        <button class="od-link" type="button" :aria-expanded="formulaOpen" @click="formulaOpen = !formulaOpen">
          派生口径说明 {{ formulaOpen ? "▲" : "▼" }}
        </button>
        <div v-if="formulaOpen" class="od-formula-body" data-testid="ops-formula">
          <div v-for="m in derivedAll" :key="m.metric_key" class="od-formula-row">
            <strong>{{ m.cn_name }}</strong><span> = {{ m.formula }}</span>
          </div>
          <p class="od-formula-note">
            公式读自指标字典（改字典即改文案）。KPI 卡 = 当前筛选范围整体「先求和再相除」，
            矩阵行 = 单行 (date, shop)；两者粒度不同，验收时禁止互相比对数值。
            真实 0 显示 0，仅缺失或分母为 0 显示 --。
          </p>
        </div>
      </section>
    </template>

    <!-- 编辑弹层挂在 v-else 之外：错误态也能挂载（editorOpen=false 时不显示）。
         父组件只负责「写成功后更新变更号 + 重拉」，表单与令牌由组件自己持有。 -->
    <OpsDailyEditor
      :model-value="editorOpen"
      :mode="editorMode"
      :row="editorRow"
      :metrics="meta?.metrics ?? []"
      :shops="meta?.shops ?? []"
      :shop-types="meta?.shop_types ?? []"
      :base-revision="editorBaseRevision"
      @update:model-value="onEditorVisible"
      @success="onWriteSuccess"
      @conflict="onWriteConflict"
    />
  </div>
</template>

<style scoped>
/* 局部令牌覆盖：只在本页根容器作用域生效，⛔ 不改 :root（全站品牌红不变）。
   照抄 InventoryView.vue 的 .inv，保持库存模块「克制蓝」的观感。 */
.ops-daily {
  --color-brand: #2563eb;
  --color-brand-dark: #1d4ed8;
  --color-brand-darker: #1e40af;
  --color-brand-tint: #eff6ff;
  --color-brand-tint-2: #f0f6ff;
  --color-brand-tint-3: #f5f8ff;
  --color-brand-tint-4: #f5f8ff;
  --color-brand-border: #bfdbfe;
  --color-brand-border-2: #dbeafe;
  --color-surface-head: #dbeafe;
  --color-bg: #f6f8fb;
  --color-surface: #ffffff;
  --color-surface-2: #f8fafc;
  --color-surface-3: #fafbfc;
  --color-border: #e5e7eb;
  --color-border-2: #eef2f7;
  --color-border-4: #f1f5f9;
  min-height: 100%;
  padding: 22px 24px 32px;
  background: var(--color-bg);
  color: var(--color-text);
  /* flex item 必须显式 min-width:0，否则宽表会把容器撑破（ai-rules §5） */
  min-width: 0;
}

.od-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}
.od-title {
  margin: 0;
  font-size: calc(20px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
  letter-spacing: 0.5px;
}
.od-sub {
  margin: 5px 0 0;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-5);
}
.od-sub strong { color: var(--color-text-3); font-weight: 600; }

/* ---------- 手动刷新（页头右侧，参考刷单页 .brush-refresh-*） ---------- */
.od-head-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.od-refresh-time {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  white-space: nowrap;
}
/* 描边蓝 = 辅助动作，与右下角实心蓝导出按钮区分主次 */
.od-refresh-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--color-brand-border);
  background: var(--color-surface);
  color: var(--color-brand);
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.od-refresh-btn svg {
  width: 14px;
  height: 14px;
}
.od-refresh-btn:hover:not(:disabled) {
  background: var(--color-brand-tint);
  border-color: var(--color-brand);
}
.od-refresh-btn:disabled {
  background: var(--color-brand-tint);
  color: var(--color-brand);
  cursor: not-allowed;
}
.od-refresh-ico {
  display: inline-flex;
  align-items: center;
}
.od-refresh-ico.spinning svg {
  animation: od-refresh-spin 0.8s linear infinite;
}
@keyframes od-refresh-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .od-refresh-ico.spinning svg {
    animation: none;
  }
}
/* 结果胶囊：成功=绿、失败=红、进行中=蓝（只走全局令牌，⛔ 写魔法色值） */
.od-refresh-pill {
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
.od-refresh-pill.is-running {
  background: var(--color-brand-tint);
  color: var(--color-brand);
}
.od-refresh-pill.is-done {
  background: var(--color-success-tint);
  color: var(--color-success-ink);
}
.od-refresh-pill.is-error {
  background: var(--color-danger-tint);
  color: var(--color-danger-ink);
}

/* D9 吸顶筛选栏：sticky 相对 .main（页面滚动容器），与 .od-scroll 内
   表格表头的 sticky 分属两个滚动容器，互不冲突。
   ⚠️ z-index 必须低于指标浮层 .od-panel(20)，否则会盖住下拉。 */
.od-filters {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 14px;
  margin-bottom: 14px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  /* D11：投影只在真正吸顶时出现 —— 初始状态它不是浮动层，见下方 .is-stuck。 */
}
/* 补缝：.main 20px + .ops-daily 22px padding，吸顶后上方会露出滚过的内容，
   用一条向上延伸的同底色遮挡盖住（真浏览器实测过）。
   ⚠️ D11：scrollTop=0 时这条 26px 补缝实测盖住 .od-sub 底部 8px（副标题
   只显示一半）⇒ 改为只在 .is-stuck 时可见。⛔ 用 opacity 而非 display:none：
   D9 的 CDP 断言依赖 getComputedStyle(::before).height === '26px'。 */
.od-filters::before {
  content: "";
  position: absolute;
  top: -24px;
  left: -26px;
  right: -26px;
  height: 26px;
  background: var(--color-bg);
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.12s ease;
}
/* D11：只有 .main 真的滚动过，才补缝 + 投影。 */
.od-filters.is-stuck::before { opacity: 1; }
.od-filters.is-stuck { box-shadow: var(--shadow-sticky); }
/* D9 实时结果条：随筛选重查自动刷新，不新增端点 */
.od-result-bar {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 2px;
  padding-top: 9px;
  border-top: 1px dashed var(--color-brand-border-2);
  font-size: calc(11.5px * var(--font-scale));
  color: var(--color-text-3);
}
.od-result-bar b {
  color: var(--color-text-strong);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.orb-chip {
  background: var(--color-brand-tint);
  color: var(--color-brand-darker);
  border: 1px solid var(--color-brand-border-2);
  border-radius: 5px;
  padding: 1px 7px;
  font-weight: 600;
}
.orb-sep { color: var(--color-border-2); }
.orb-note { color: var(--color-text-5); }
.od-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  min-width: 0;
}
/* 日期选择器与快捷区间胶囊同行（2026-11-23 方案 A）。
   ⛔ align-items: flex-end：EP 区间框与自研胶囊轨道高度不同，底对齐会看出错位；
   center 让两者视觉居中，窄屏靠 flex-wrap 让胶囊组整组换行，不被挤成半截。 */
.od-date-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.od-field input,
.od-field select {
  min-width: 140px;
  padding: 6px 9px;
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text);
  background: var(--color-surface);
  border: 1px solid var(--color-border-3);
  border-radius: var(--radius-sm);
  outline: none;
}
.od-field input:focus-visible,
.od-field select:focus-visible,
.od-btn-ghost:focus-visible,
.od-btn-primary:focus-visible,
.od-refresh-btn:focus-visible,
.od-link:focus-visible,
.od-check input:focus-visible {
  outline: 2px solid var(--color-brand);
  outline-offset: 2px;
}

/* ===== D14：6 张 KPI 卡 + 统一「区间」标签 =====
   ⛔ 用固定 6 列而非 auto-fit：auto-fit 的列数由容器宽度算出，1366 宽时只排 5 列，
   第 6 张会孤零零掉到第二行第一列、右侧留大片空白（Edge 真浏览器实测）。
   固定列数 + 视口断点降级 ⇒ 窄屏是整齐的 3+3 / 2+2+2。 */
.od-kpi-section { margin-bottom: 14px; }
.od-kpi-cap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 7px;
  font-size: calc(11.5px * var(--font-scale));
  color: var(--color-text-5);
}
.od-kpi-cap-t { font-weight: 700; color: var(--color-text-strong); letter-spacing: 0.5px; }
.od-kpi-range {
  font-size: calc(11px * var(--font-scale));
  font-weight: 700;
  color: var(--color-brand-dark);
  background: var(--color-brand-tint);
  border: 1px solid var(--color-brand-border-2);
  border-radius: var(--radius-xs);
  padding: 1px 7px;
  font-variant-numeric: tabular-nums;
}
.od-kpi-cap-d { color: var(--color-text-5); }
.od-kpis {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 10px;
}
.od-kpi {
  /* KPI 卡用中性底：主蓝每页 ≤1 处，留给导出按钮 */
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: 10px 12px;
  box-shadow: 0 1px 2px rgb(15 23 42 / 4%);
  /* grid item 必须显式 min-width:0，否则带千分位的宽数字会把列撑破（ai-rules §5） */
  min-width: 0;
}
.od-kpi-label {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  display: flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}
.od-tag {
  font-size: calc(9.5px * var(--font-scale));
  padding: 0 5px;
  color: var(--color-brand-dark);
  background: var(--color-brand-tint);
  border: 1px solid var(--color-brand-border-2);
  border-radius: var(--radius-xs);
}
.od-kpi-value {
  margin-top: 6px;
  font-size: calc(20px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.od-kpi-trend {
  margin-top: 4px;
  font-size: calc(11.5px * var(--font-scale));
  color: var(--color-text-5);
  font-variant-numeric: tabular-nums;
  display: flex;
  justify-content: space-between;
  gap: 6px;
  white-space: nowrap;
}
.od-kpi-note {
  font-size: calc(10.5px * var(--font-scale));
  color: var(--color-text-5);
  font-weight: 400;
  overflow: hidden;
  text-overflow: ellipsis;
}
/* D3 绿涨红跌：沿用全局 --color-up / --color-down，零新增令牌 */
.od-kpi-trend.trend-up { color: var(--color-up); }
.od-kpi-trend.trend-down { color: var(--color-down); }
.od-kpi-trend.trend-flat { color: var(--color-text-5); }
/* D14：成本率上涨不是利好 ⇒ 中性色；口径小字始终用弱化令牌 */
.od-kpi-trend.trend-neutral { color: var(--color-text-5); }
.od-kpi-trend .od-kpi-note { color: var(--color-text-5); }
@media (max-width: 1200px) { .od-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 900px) { .od-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }

/* ===== 方案 C：月度销售额趋势 + 月份之间环比徽章 =====
   颜色只用页面局部已有的蓝令牌与全局 --color-up / --color-down，
   ⛔ 零新增 hex、零改动 :root。
   2026-11-06 视觉优化：图例上移、徽章去胶囊改纯文字并上移到折线上方、
   实线/虚线 + 实心/空心点区分两条线、Y 轴刻度 1 位小数去「万」、
   灰字 --color-text-6 → --color-text-3（白底对比度 4.32:1 → 7.58:1）。 */
.od-chart {
  margin-bottom: 14px;
  padding: 14px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.od-chart-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 10px; }
.od-chart-title { font-size: calc(14px * var(--font-scale)); font-weight: 600; color: var(--color-text-strong); }
.od-chart-sub { margin-top: 4px; font-size: calc(12.5px * var(--font-scale)); font-weight: 600; color: var(--color-text-3); line-height: 1.7; }
.od-chart-sub strong { color: var(--color-brand-dark); font-weight: 700; }
.od-chart-asof {
  flex: none;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-3);
  background: var(--color-surface-2);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  padding: 5px 9px;
}

/* 图例条：读图前的元信息放在标题与图表之间，而不是图后当注释。 */
.od-legend-bar {
  display: flex; align-items: center; flex-wrap: wrap; gap: 12px;
  background: var(--color-bg);
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-md);
  padding: 9px 12px; margin-bottom: 12px;
  font-size: calc(12.5px * var(--font-scale)); font-weight: 600;
  color: var(--color-text-3);
}
.od-legend-title {
  flex: none;
  font-size: calc(11px * var(--font-scale)); font-weight: 700; letter-spacing: 1px;
  color: var(--color-brand-darker);
  background: var(--color-brand-tint);
  border-radius: var(--radius-sm); padding: 2px 7px;
}
.od-legend-item { display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; }
.od-legend-sample { flex: none; display: block; }
.od-legend-sep { flex: none; width: 1px; height: 16px; background: var(--color-brand-border); }
.od-legend-demo { gap: 8px; font-weight: 700; }
.od-legend-demo .trend-up { color: var(--color-up); }
.od-legend-demo .trend-down { color: var(--color-down); }
.od-legend-demo .trend-flat { color: var(--color-text-5); }

.od-chart-empty { padding: 28px 12px; text-align: center; font-size: calc(12.5px * var(--font-scale)); color: var(--color-text-3); }
.od-chart-split { display: grid; grid-template-columns: minmax(0, 2.2fr) minmax(0, 1fr); gap: 14px; align-items: start; }
.od-svg { width: 100%; height: auto; display: block; }
.od-grid { stroke: var(--color-border-2); stroke-width: 1; }
/* 2026-11-06 17:37 用户反馈「图表字体和线条都太粗太大」⇒ 统一收细一档。
   只缩字号 / 字重 / 线宽 / 端点，⛔ 不动 --color-text-3 深色（7.58:1 保持不变），
   否则会退回上一轮「浅灰字看不清」的问题。图例条与 mini 卡是 HTML 文本，不在本次范围。 */
.od-axis-title { font-size: calc(10.5px * var(--font-scale)); font-weight: 500; fill: var(--color-text-3); }
.od-tick, .od-month { font-size: calc(10.5px * var(--font-scale)); font-weight: 500; fill: var(--color-text-3); }
.od-point-label { font-size: calc(10.5px * var(--font-scale)); font-weight: 600; fill: var(--color-brand-darker); }

/* 方案 1 徽章：删掉白底描边胶囊，只留彩色「涨跌符号 + 百分比」。
   paint-order 让画布色描边先画，压在折线 / 网格上仍清楚；零遮挡、零新增色值。
   描边宽度随字号一起收细，避免细字挂一圈粗白边。 */
.od-mom text {
  font-size: calc(10.5px * var(--font-scale));
  font-weight: 600;
  paint-order: stroke fill;
  stroke: var(--color-surface);
  stroke-width: 2.5px;
  stroke-linejoin: round;
}
.od-mom.mom-up text { fill: var(--color-up); }
.od-mom.mom-down text { fill: var(--color-down); }
.od-mom.mom-flat text { fill: var(--color-text-5); }

.od-minis { display: flex; flex-direction: column; gap: 9px; }
.od-mini {
  background: var(--color-brand-tint-3);
  border: 1px solid var(--color-brand-border-2);
  border-radius: var(--radius-md);
  padding: 10px 11px;
}
.od-mini-t { font-size: calc(12px * var(--font-scale)); font-weight: 600; color: var(--color-text-3); }
.od-mini-v {
  margin-top: 4px;
  font-size: calc(16px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-strong);
  font-variant-numeric: tabular-nums;
}
.od-mini-v.trend-up, .od-mini-d .trend-up, .od-mom-list .trend-up { color: var(--color-up); }
.od-mini-v.trend-down, .od-mini-d .trend-down, .od-mom-list .trend-down { color: var(--color-down); }
.od-mini-v.trend-flat, .od-mini-d .trend-flat, .od-mom-list .trend-flat { color: var(--color-text-5); }
/* 合计月环比：按行写清「哪个月比哪个月」，不再把两个数字挤成一团 */
.od-mom-list { margin-top: 5px; display: flex; flex-direction: column; gap: 2px; font-size: calc(12px * var(--font-scale)); }
.od-mom-list div { display: flex; justify-content: space-between; gap: 8px; color: var(--color-text-3); }
.od-mom-list b { font-weight: 700; font-variant-numeric: tabular-nums; }
.od-mini-d { margin-top: 4px; font-size: calc(11.5px * var(--font-scale)); color: var(--color-text-5); }
@media (max-width: 900px) { .od-chart-split { grid-template-columns: 1fr; } }

.od-tools {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.od-panel-wrap { position: relative; }
.od-panel {
  position: absolute;
  z-index: 20;
  top: calc(100% + 6px);
  left: 0;
  width: 420px;
  max-height: 340px;
  overflow: auto;
  padding: 12px;
  background: var(--color-surface);
  border: 1px solid var(--color-brand-border-2);
  border-radius: var(--radius-md);
  box-shadow: 0 10px 28px rgb(15 23 42 / 12%);
}
.od-group + .od-group { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--color-border-2); }
.od-group-title {
  font-size: calc(12px * var(--font-scale));
  font-weight: 600;
  color: var(--color-brand-dark);
  margin-bottom: 6px;
}
.od-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  width: 48%;
  margin-bottom: 5px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-2);
  cursor: pointer;
}
.od-check input { accent-color: var(--color-brand); cursor: pointer; }
/* 勾选面板改按业务域分组后，「派生 / 查询时重算」的信息改由小标签承载。 */
.od-check-derived {
  font-size: calc(11px * var(--font-scale));
  color: var(--color-text-5);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-xs);
  padding: 0 3px;
  line-height: 1.4;
}
.od-export { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; justify-content: flex-end; }
.od-note { font-size: calc(12px * var(--font-scale)); color: var(--color-text-5); }
.od-edit-hint { font-size: calc(11.5px * var(--font-scale)); color: var(--color-text-5); white-space: nowrap; }

.od-btn-ghost,
.od-btn-primary {
  padding: 7px 13px;
  font-size: calc(12.5px * var(--font-scale));
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
}
.od-btn-ghost {
  color: var(--color-text-2);
  background: var(--color-surface);
  border: 1px solid var(--color-border-3);
}
.od-btn-ghost:hover:not(:disabled) { background: var(--color-surface-2); }
/* 唯一一处主蓝：导出按钮 */
.od-btn-primary {
  color: #fff;
  background: var(--color-brand);
  border: 1px solid var(--color-brand);
}
.od-btn-primary:hover:not(:disabled) { background: var(--color-brand-dark); }
.od-btn-ghost:disabled,
.od-btn-primary:disabled { opacity: 0.5; cursor: not-allowed; }

.od-table-wrap {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  min-width: 0;
  /* L 形锁定：三个维度列定宽，sticky 的 left 才算得准（内容自适应会错位）。
     组名行高度同时是指标行 sticky 的 top 偏移，两者共用同一个变量。 */
  --od-col-date: 112px;
  --od-col-shop: 128px;
  --od-col-type: 64px;
  --od-group-head-h: 30px;
}
/* 高度恒定：满页由 max-height 限高，末页行数少时由 min-height 撑住。
   ⚠️ 少了 min-height，最后一页（如 10 行）会比满页矮 ~144px ⇒ 页面变矮、
   .main 的 scrollTop 被夹紧，表格视角一样会被带走（真浏览器实测）。 */
.od-scroll { overflow-x: auto; overflow-y: auto; min-height: 62vh; max-height: 62vh; }
/* 重查期间的局部指示：只降透明度，DOM 与高度不变 ⇒ 滚动位置不会被夹紧。 */
.od-scroll.is-refreshing { opacity: .6; }
.od-table { border-collapse: separate; border-spacing: 0; width: 100%; font-size: calc(12.5px * var(--font-scale)); }
.od-table th,
.od-table td {
  padding: 7px 10px;
  text-align: right;
  white-space: nowrap;
  /* 闭合框线：组内每列都有竖线，比原来只留行线更清晰。
     ⛔ 边框只用边框令牌，不拿文字令牌凑（ai-rules §3）。 */
  border-right: 1px solid var(--color-border-2);
  border-bottom: 1px solid var(--color-border-2);
  font-variant-numeric: tabular-nums;
}
.od-table thead th {
  position: sticky;
  z-index: 3;
  background: var(--color-surface-head);
  color: var(--color-brand-darker);
  font-weight: 600;
  border-bottom: 1px solid var(--color-brand-border);
}
/* 双行表头吸顶：组名行贴顶，指标行贴在组名行之下 ⇒ L 形的横边。 */
.od-table thead .od-row-groups th { top: 0; z-index: 4; }
.od-table thead .od-row-metrics th { top: var(--od-group-head-h); z-index: 3; }
/* 组名条 = 每组矩形框的顶边：灰底 + 深色边框 + 上圆角。 */
.od-table thead .od-group-th {
  height: var(--od-group-head-h);
  line-height: 18px;
  padding: 5px 10px;
  text-align: left;
  background: var(--color-surface-2);
  color: var(--color-text-2);
  border: 1px solid var(--color-divider-strong);
  border-radius: var(--radius-md) var(--radius-md) 0 0;
}
/* 组名文字横向吸左：宽表滚到组中间时，组名条本体已滑出视野，
   文字仍贴在三个固定维度列右边界 ⇒ 看得到当前列属于哪一组。
   sticky 只在所属 th 的范围内生效，不会串到隔壁组。 */
.od-table thead .od-group-label {
  position: sticky;
  left: calc(var(--od-col-date) + var(--od-col-shop) + var(--od-col-type) + 10px);
  display: inline-block;
}
.od-th-derived { color: var(--color-brand-dark) !important; }
.od-unit { margin-left: 3px; font-weight: 400; color: var(--color-text-5); }
/* 组框左右两条边：由纯函数给的 groupStart / groupEnd 标记驱动，
   ⛔ 不用 :nth-child（勾选改变列数时按位置选列必然错位）。 */
.od-table .od-box-l { border-left: 1px solid var(--color-divider-strong); }
.od-table .od-box-r { border-right: 1px solid var(--color-divider-strong); }
.od-table .od-dim-l { border-left: 1px solid var(--color-divider-strong); }
.od-table .od-dim-r { border-right: 1px solid var(--color-divider-strong); }
/* 末行封底：六个矩形框各自闭合。用行 class 而非 :last-child，
   与「不依赖结构位置」的约定保持一致。 */
.od-table tbody tr.od-last-row td { border-bottom: 1px solid var(--color-divider-strong); }
/* ⛔ 不用 :nth-child（ai-rules §5：依赖「每行列数相同」这个隐藏前提，
   勾选指标改变列数时极易错位）。三个维度列本来就有 od-sticky 类，直接按类选中。 */
.od-table td.od-sticky,
.od-table th.od-sticky { text-align: left; }
/* 三个维度列定宽：宽度与 sticky 的 left 同源，横滚时严丝合缝。
   长店名省略显示，完整名称走 td 的 title 属性。 */
.od-col-date { width: var(--od-col-date); min-width: var(--od-col-date); max-width: var(--od-col-date); overflow: hidden; text-overflow: ellipsis; }
.od-col-shop { width: var(--od-col-shop); min-width: var(--od-col-shop); max-width: var(--od-col-shop); overflow: hidden; text-overflow: ellipsis; }
.od-col-type { width: var(--od-col-type); min-width: var(--od-col-type); max-width: var(--od-col-type); overflow: hidden; text-overflow: ellipsis; }
.od-sticky { position: sticky; left: 0; z-index: 2; background: var(--color-surface); }
.od-sticky-2 { left: var(--od-col-date); }
.od-sticky-3 { left: calc(var(--od-col-date) + var(--od-col-shop)); }
/* 交叉格（rowspan=2 的维度表头）必须盖住两行表头，否则横滚时会露缝。 */
.od-table thead .od-sticky {
  background: var(--color-surface-2);
  color: var(--color-text-2);
  border-bottom: 1px solid var(--color-divider-strong);
}
/* 交叉格须压过组名行（z-index:4），否则横滚到边界会露缝；
   选择器带上 .od-row-groups 才能赢过那条更高特异性的规则。 */
.od-table thead .od-row-groups th.od-sticky { z-index: 5; }
.od-table tbody tr.is-editable { cursor: pointer; }
.od-table tbody tr:hover td { background: var(--color-surface-2); }
.od-table tbody tr:hover .od-sticky { background: var(--color-surface-2); }
.od-table .is-missing { color: var(--color-text-6); }
.od-loading { padding: 36px; text-align: center; color: var(--color-text-5); }

.od-state {
  padding: 40px 24px;
  text-align: center;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.od-state-inline { margin: 12px; padding: 22px; border: 1px dashed var(--color-brand-border); }
.od-state-title { font-size: calc(15px * var(--font-scale)); font-weight: 600; color: var(--color-text-2); }
.od-state-desc { margin: 8px 0 16px; font-size: calc(12.5px * var(--font-scale)); color: var(--color-text-5); }

.od-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 12px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-5);
}
.od-pager-btns { display: flex; gap: 8px; }

.od-formula { margin-top: 16px; }
.od-link {
  padding: 0;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-brand-dark);
  background: none;
  border: none;
  cursor: pointer;
}
.od-formula-body {
  margin-top: 8px;
  padding: 12px 14px;
  background: var(--color-surface);
  border: 1px solid var(--color-brand-border-2);
  border-radius: var(--radius-md);
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-2);
}
.od-formula-row { padding: 2px 0; }
.od-formula-row strong { color: var(--color-text-3); }
.od-formula-note { margin: 10px 0 0; color: var(--color-text-5); line-height: 1.7; }

@media (prefers-reduced-motion: reduce) {
  .od-btn-ghost, .od-btn-primary, .od-kpi { transition: none; }
}
</style>
