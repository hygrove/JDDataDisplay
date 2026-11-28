<script setup lang="ts">
// POP 店铺库存视图：覆盖矩阵（SKU × 7 城）+ SKU 明细表（以 SKU 为单位）。
//
// 与自营 InventoryView 平行：POP 是窄表（15 列）+ 固定 7 城（缺货补 0），
// 仅「库存 / 预占 / 组套占用」三个数值；图片复用 inv_pics（/inv-pics/pop/<sku>.jpg）。
// 配色：本视图根节点把 --color-brand 重写为淡绿，与全站红品牌隔离（ADR-0030）。
import { computed, onMounted, ref } from "vue";
import {
  exportPopInventoryXlsx,
  fetchPopInventoryAlerts,
  fetchPopInventoryMatrix,
  fetchPopInventoryMeta,
  fetchPopInventoryRows,
  fetchPopInventorySummary,
  postPopInventoryRefresh,
  putPopAlertThresholds,
} from "../api";
import type {
  PopAlertsSummary,
  PopCityCell,
  PopInventoryMeta,
  PopInventoryRefreshResult,
  PopInventorySummary,
  PopSkuRow,
  PopRowsResponse,
} from "../types";
import { fmtNumber } from "../modules/index";
import { invThumb, THUMB_SIZE } from "../modules/inventory";
import { foldPageItems } from "../modules/pager";
import {
  popBelowThreshold,
  popExportDisabled,
  popExportErrorMessage,
  popExportFilename,
  popExportHint,
} from "../modules/popInventory";
import AlertCityStrip from "../components/inventory/AlertCityStrip.vue";

/** 元信息（7 城 / 店铺 / 日期 / data_through）。 */
const meta = ref<PopInventoryMeta | null>(null);
/** KPI 聚合（顶部卡片）。 */
const summary = ref<PopInventorySummary | null>(null);
/** 覆盖矩阵数据源（全量，不分页）。 */
const matrix = ref<PopRowsResponse | null>(null);
/** SKU 明细（分页）。 */
const detail = ref<PopRowsResponse | null>(null);
/** 7 城阈值汇总（顶部阈值条 + 明细/矩阵着色共用；null = 未加载/失败，不着色）。 */
const alerts = ref<PopAlertsSummary | null>(null);
/** 阈值保存中（阈值条输入禁用态）。 */
const alertsSaving = ref(false);

/** 当前 tab：SKU 明细（默认） / 覆盖矩阵。 */
const activeTab = ref<"matrix" | "detail">("detail");
const isMatrix = computed(() => activeTab.value === "matrix");
const isDetail = computed(() => activeTab.value === "detail");

/** 加载中 / 错误。 */
const loading = ref(false);
const error = ref<string | null>(null);

/** 筛选条件（店铺 / 关键词；矩阵与明细共用）。 */
const shop = ref("");
const keyword = ref("");
/** 关键词输入框即时值：输入即回显，防抖后提交。 */
const keywordInput = ref("");
let kwTimer: number | undefined;

/** 明细分页与排序。 */
const page = ref(1);
const pageSize = ref(50);
const sort = ref<{ key: "stock" | "available" | null; order: "asc" | "desc" }>({
  key: null,
  order: "desc",
});

const totalPages = computed(() =>
  detail.value ? Math.max(1, Math.ceil(detail.value.total / pageSize.value)) : 1,
);

/** 页码按钮序列（首末页 + 当前页邻页恒显，中间折叠为省略号；见 pager.foldPageItems）。 */
const pageItems = computed(() => foldPageItems(page.value, totalPages.value));

/** 城市名 → 阈值（明细/矩阵着色用；阈值条加载前为空 = 不着色）。 */
const thresholdByCity = computed<Record<string, number>>(() => {
  const m: Record<string, number> = {};
  for (const c of alerts.value?.cities ?? []) m[c.city] = c.threshold;
  return m;
});

/** 某城市格是否预警：可售 < 该城阈值（阈值 ≤ 0 = 不检测，恒不预警）。 */
function belowThreshold(c: PopCityCell): boolean {
  return popBelowThreshold(c.available, thresholdByCity.value[c.city] ?? 0);
}

/** 覆盖矩阵格样式：预警（可售 < 阈值）> 断货（库存 ≤ 0）> 有货。 */
function matrixCellClass(c: PopCityCell): string {
  if (belowThreshold(c)) return "alert";
  return c.stock_qty > 0 ? "has" : "out";
}

/**
 * 图片降级档位（key = SKU）：avif → webp → 原图 → 占位。
 *
 * @remarks
 * 缩略图由刷新链路生成（/thumbs/inv/pop/120/<sku>.avif|webp）；若尚未生成，
 * 逐级落到原图（/inv-pics/pop/<sku>.jpg），全部失败露出「暂无图片」占位。
 */
const picStage = ref<Record<string, number>>({});
function stageOf(sku: string): number {
  return picStage.value[sku] ?? 0;
}
function picSrc(row: PopSkuRow): string | null {
  const pic = row.pic;
  if (!pic) return null;
  const stage = stageOf(row.sku);
  if (stage === 0) return invThumb(pic, THUMB_SIZE, "avif") || invThumb(pic, THUMB_SIZE, "webp") || pic;
  if (stage === 1) return invThumb(pic, THUMB_SIZE, "webp") || pic;
  if (stage === 2) return pic;
  return null;
}
function onPicError(row: PopSkuRow): void {
  const s = stageOf(row.sku);
  picStage.value[row.sku] = s >= 2 ? 3 : s + 1;
}

/** 首次加载元信息。 */
async function loadMeta(): Promise<void> {
  meta.value = await fetchPopInventoryMeta();
}

/** 拉取 KPI。 */
async function loadSummary(): Promise<void> {
  summary.value = await fetchPopInventorySummary();
}

/** 拉取 7 城阈值汇总（阈值条 + 着色共用；失败静默，不着色不阻断主表）。 */
async function loadAlerts(): Promise<void> {
  try {
    alerts.value = await fetchPopInventoryAlerts();
  } catch {
    alerts.value = null;
  }
}

/** 阈值编辑提交（阈值条抛出）：PUT 保存后重拉汇总刷新着色。 */
async function onThreshold(v: { code: string; threshold: number }): Promise<void> {
  alertsSaving.value = true;
  try {
    await putPopAlertThresholds({ [v.code]: v.threshold });
    await loadAlerts();
  } catch (e) {
    error.value = String(e);
  } finally {
    alertsSaving.value = false;
  }
}

/** 拉取覆盖矩阵（全量）。 */
async function loadMatrix(): Promise<void> {
  picStage.value = {};
  matrix.value = await fetchPopInventoryMatrix(shop.value || undefined, keyword.value || undefined);
}

/** 拉取 SKU 明细（分页 + 排序）。 */
async function loadDetail(): Promise<void> {
  picStage.value = {};
  detail.value = await fetchPopInventoryRows({
    shop: shop.value || undefined,
    keyword: keyword.value || undefined,
    sort_by: sort.value.key ?? undefined,
    sort_order: sort.value.key ? sort.value.order : undefined,
    page: page.value,
    page_size: pageSize.value,
  });
}

/** 筛选/分页/排序变化后，按当前 tab 重拉对应数据。 */
async function reload(): Promise<void> {
  if (!meta.value) return;
  loading.value = true;
  error.value = null;
  try {
    if (isMatrix.value) await loadMatrix();
    else await loadDetail();
  } catch (e) {
    error.value = String(e);
  } finally {
    loading.value = false;
  }
}

/** 店铺筛选变化：回第一页重拉。 */
function onFilterChange(): void {
  page.value = 1;
  void reload();
}

/** 关键词输入：即时回显 + 防抖提交。 */
function onKeywordInput(e: Event): void {
  keywordInput.value = (e.target as HTMLInputElement).value;
  page.value = 1;
  if (kwTimer) clearTimeout(kwTimer);
  kwTimer = window.setTimeout(() => {
    keyword.value = keywordInput.value;
    void reload();
  }, 300);
}

/** 切换 tab：清错误并按目标 tab 拉数据。 */
function onTab(tab: "matrix" | "detail"): void {
  if (activeTab.value === tab) return;
  activeTab.value = tab;
  page.value = 1;
  void reload();
}

/** 跳到指定页并重拉（页码按钮 / 上一页 / 下一页 / 跳转选择器共用）。 */
function goPage(p: number): void {
  const np = Math.min(Math.max(1, Math.round(p) || 1), totalPages.value);
  if (np === page.value) return;
  page.value = np;
  void loadDetail();
}

/** 上一页 / 下一页。 */
function onPageDelta(d: number): void {
  goPage(page.value + d);
}

/** 「跳至 __ 页」选择器：任意页码直达（页码按钮被省略号折叠时的兜底入口）。 */
function onPagePick(e: Event): void {
  goPage(Number((e.target as HTMLSelectElement).value));
}

/** 明细表头点击排序：回第一页重拉。 */
function onSort(key: "stock" | "available"): void {
  if (sort.value.key === key) {
    sort.value.order = sort.value.order === "desc" ? "asc" : "desc";
  } else {
    sort.value = { key, order: "desc" };
  }
  page.value = 1;
  void loadDetail();
}

/** 复制反馈：key = `<sku>:division|sku`，ok 区分成功与降级失败。 */
const copyState = ref<{ key: string; ok: boolean } | null>(null);
let copyTimer: number | undefined;

/**
 * 复制编码到剪贴板。
 * @remarks 新版接口只在 localhost / HTTPS 可用；内网 HTTP 降级到 execCommand，失败时给出可见提示。
 */
async function copyCode(key: string, value: string): Promise<void> {
  if (!value || value === "—") return;
  let ok = false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      ok = true;
    }
  } catch { /* 权限拒绝或非安全上下文 → 走下面的老办法 */ }
  if (!ok) {
    const ta = document.createElement("textarea");
    ta.value = value;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove();
  }
  copyState.value = { key, ok };
  if (copyTimer) clearTimeout(copyTimer);
  copyTimer = window.setTimeout(() => { copyState.value = null; }, 1500);
}

// ---------------- 手动刷新 ----------------
const refreshState = ref<"idle" | "running" | "done" | "error">("idle");
const refreshMsg = ref("");
const refreshTitle = ref("");
const lastRefreshAt = ref<string | null>(null);

/** 手动刷新 POP 库存（重跑摄入 + 缩略图，无删除语义）。 */
async function refreshPop(): Promise<void> {
  if (refreshState.value === "running") return;
  refreshState.value = "running";
  refreshMsg.value = "正在读取最新 POP 库存源表…";
  refreshTitle.value = "";
  try {
    const r: PopInventoryRefreshResult = await postPopInventoryRefresh();
    if (!r.ok) {
      refreshState.value = "error";
      refreshMsg.value = r.error || r.reason || "刷新失败";
      refreshTitle.value = r.error || r.reason;
      return;
    }
    // 成功：重拉全部数据（meta + KPI + 阈值 + 当前 tab）
    await loadMeta();
    await loadSummary();
    await loadAlerts();
    await reload();
    refreshState.value = "done";
    refreshMsg.value = r.reason;
    refreshTitle.value = r.reason;
    lastRefreshAt.value = new Date().toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch (e) {
    refreshState.value = "error";
    refreshMsg.value = String(e);
    refreshTitle.value = String(e);
  }
}

const refreshBtnText = computed(() =>
  refreshState.value === "running" ? "刷新中…" : "刷新 POP 库存",
);

// ---------------- 导出 XLSX ----------------
/** 导出进行中（防连点）。 */
const exporting = ref(false);
/** 导出结果提示（成功 / 失败），null = 无提示。 */
const exportMsg = ref<string | null>(null);
/** 导出提示是否为错误态（决定配色）。 */
const exportFailed = ref(false);

/**
 * 当前筛选下的 SKU 总数（导出与明细列表同一口径）。
 *
 * 矩阵视图不分页，明细视图分页但 total 是筛选后的全量数 —— 两者一致，
 * 所以任何一个视图下算出的「有没有数据」都相同。
 */
const skuTotal = computed(() =>
  isMatrix.value ? (matrix.value?.total ?? 0) : (detail.value?.total ?? 0),
);

/** 导出按钮是否禁用（判定在纯函数里，见 modules/popInventory.ts）。 */
const exportDisabled = computed(() =>
  popExportDisabled(skuTotal.value, loading.value, exporting.value),
);

/**
 * 导出按钮旁的原因提示（无数据时告诉用户该做什么）。
 *
 * @remarks
 * 与 `exportMsg` 分开：exportMsg 是**操作结果**（成功/失败后浮现），
 * 这里是**前置状态说明**（还没点就告诉用户为什么点不了）。
 */
const exportHint = computed(() =>
  popExportHint(skuTotal.value, !!meta.value?.data_through),
);

/**
 * 导出当前筛选下的 POP 库存为 xlsx。
 *
 * @remarks
 * - 表格结构与自营库存矩阵导出一致（「按SKU」+「按城市」两个 sheet + 商品图嵌入），
 *   见 ADR-0032；导出的是**当前筛选下的全量 SKU**，不受分页限制。
 * - 失败（无数据 / 网络 / 服务端错误）都在页面上给出可读提示，不弹裸 alert。
 */
async function exportXlsx(): Promise<void> {
  if (exportDisabled.value) return;
  exporting.value = true;
  exportMsg.value = null;
  exportFailed.value = false;
  try {
    const blob = await exportPopInventoryXlsx({
      shop: shop.value || undefined,
      keyword: keyword.value || undefined,
      sort_by: sort.value.key ?? undefined,
      sort_order: sort.value.key ? sort.value.order : undefined,
    });
    const filename = popExportFilename(meta.value?.data_through);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    exportMsg.value = `已导出 ${filename}（${skuTotal.value} 个 SKU）`;
  } catch (e) {
    exportFailed.value = true;
    exportMsg.value = popExportErrorMessage(e);
  } finally {
    exporting.value = false;
  }
}

onMounted(async () => {
  try {
    await loadMeta();
    await Promise.all([loadSummary(), loadDetail(), loadAlerts()]);
  } catch (e) {
    error.value = String(e);
  }
});
</script>

<template>
  <div class="pop" data-testid="pop-inventory-view">
    <header class="pop-head">
      <div>
        <h1 class="pop-title">POP 库存</h1>
        <p class="pop-sub">POP 库存 · 7 城库存分布 · 覆盖矩阵 · SKU 明细</p>
      </div>
      <div class="pop-head-tools">
        <span v-if="lastRefreshAt" class="pop-refresh-time">上次刷新 {{ lastRefreshAt }}</span>
        <button
          class="pop-refresh-btn"
          :disabled="refreshState === 'running'"
          data-testid="pop-refresh-btn"
          title="重新读取 POP 库存源表并入库（含 SKU 缩略图）。只刷新 POP 库存，不影响自营库存与单品数据。"
          @click="refreshPop"
        >
          <span class="pop-refresh-ico" :class="{ spinning: refreshState === 'running' }">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="23 4 23 10 17 10" />
              <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
            </svg>
          </span>
          <span>{{ refreshBtnText }}</span>
        </button>
        <span
          v-if="refreshState !== 'idle'"
          class="pop-refresh-pill"
          :class="`is-${refreshState}`"
          :title="refreshTitle"
          data-testid="pop-refresh-pill"
        >{{ refreshMsg }}</span>
      </div>
    </header>

    <!-- 首屏骨架：meta/KPI 未就绪前显示 -->
    <div v-if="!meta && !error" class="pop-skel" aria-label="POP 库存数据加载中">
      <div v-for="i in 6" :key="i" class="pop-skel-card">
        <div class="skel-line w40"></div>
        <div class="skel-line w70"></div>
      </div>
      <div class="pop-skel-table">
        <div v-for="i in 6" :key="'r' + i" class="skel-row">
          <div class="skel-thumb"></div>
          <div class="skel-line w30"></div>
          <div class="skel-line w45"></div>
        </div>
      </div>
    </div>

    <template v-else>
      <!-- KPI 卡（6 张） -->
      <div v-if="summary" class="pop-kpis" data-testid="pop-kpis">
        <div class="pop-kpi">
          <span class="pop-kpi-label">库存总量</span>
          <b class="pop-kpi-value">{{ fmtNumber(summary.total_stock) }}</b>
        </div>
        <div class="pop-kpi">
          <span class="pop-kpi-label">店铺预占</span>
          <b class="pop-kpi-value">{{ fmtNumber(summary.total_prestore) }}</b>
        </div>
        <div class="pop-kpi">
          <span class="pop-kpi-label">组套占用</span>
          <b class="pop-kpi-value">{{ fmtNumber(summary.total_combo) }}</b>
        </div>
        <div class="pop-kpi pop-kpi-em">
          <span class="pop-kpi-label">可售库存</span>
          <b class="pop-kpi-value">{{ fmtNumber(summary.available) }}</b>
        </div>
        <div class="pop-kpi">
          <span class="pop-kpi-label">SKU 数</span>
          <b class="pop-kpi-value">{{ fmtNumber(summary.sku_count) }}</b>
        </div>
        <div class="pop-kpi">
          <span class="pop-kpi-label">履约覆盖</span>
          <b class="pop-kpi-value">
            {{ fmtNumber(summary.covered_cells) }}<small class="pop-kpi-sub"> / {{ fmtNumber(summary.total_cells) }} 格</small>
          </b>
          <span class="pop-kpi-note" :class="{ warn: summary.out_of_stock_cells > 0 }">
            {{ summary.out_of_stock_cells > 0 ? `缺货 ${summary.out_of_stock_cells} 格` : "无缺货" }}
          </span>
        </div>
      </div>

      <!-- 7 城阈值条（可编辑，持久化到 SQLite；可售低于阈值 → 明细/矩阵着色） -->
      <AlertCityStrip
        v-if="alerts"
        :cities="alerts.cities"
        :saving="alertsSaving"
        @update:threshold="onThreshold"
      />

      <!-- 筛选条：店铺 / 数据截至 / 搜索 -->
      <div v-if="meta" class="pop-toolbar">
        <div class="pop-filters">
          <label class="pop-field">
            <span>店铺</span>
            <select v-model="shop" data-testid="pop-shop" @change="onFilterChange">
              <option value="">全部店铺</option>
              <option v-for="s in meta.shops" :key="s" :value="s">{{ s }}</option>
            </select>
          </label>
          <div class="pop-field">
            <span>数据截至</span>
            <span class="pop-date" data-testid="pop-date">{{ meta.data_through || "—" }}</span>
          </div>
          <label class="pop-field pop-search">
            <span>搜索</span>
            <input
              :value="keywordInput"
              data-testid="pop-keyword"
              type="text"
              placeholder="SKU / 商品名称 / 店铺"
              @input="onKeywordInput"
            />
          </label>
        </div>
        <!-- 导出：与自营库存矩阵导出同款（两个 sheet + 商品图，见 ADR-0032） -->
        <div class="pop-tools">
          <span
            v-if="exportMsg"
            class="pop-export-msg"
            :class="{ fail: exportFailed }"
            data-testid="pop-export-msg"
          >{{ exportMsg }}</span>
          <span
            v-else-if="exportHint"
            class="pop-export-msg"
            data-testid="pop-export-hint"
          >{{ exportHint }}</span>
          <button
            class="pop-export-btn"
            :disabled="exportDisabled"
            data-testid="pop-export-btn"
            :title="exportHint || '导出当前筛选下的全量 POP 库存为 xlsx（按SKU + 按城市两个 sheet，含商品图）'"
            @click="exportXlsx"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <path d="M7 10l5 5 5-5" />
              <path d="M12 15V3" />
            </svg>
            {{ exporting ? "导出中…" : "导出 XLSX" }}
          </button>
        </div>
      </div>

      <!-- 视图切换：SKU 明细 / 覆盖矩阵 -->
      <div class="pop-tabs">
        <div class="view-tabs">
          <button :class="{ on: isDetail }" data-testid="pop-tab-detail" @click="onTab('detail')">SKU 明细</button>
          <button :class="{ on: isMatrix }" data-testid="pop-tab-matrix" @click="onTab('matrix')">覆盖矩阵</button>
        </div>
        <span v-if="isDetail" class="pop-legend">以 SKU（商家商品编码）为单位 · 7 城固定列、缺货标 0</span>
        <span v-else class="pop-legend">
          <i class="sw sw-has"></i>有货
          <i class="sw sw-alert"></i>预警（可售低于阈值）
        </span>
      </div>

      <div v-if="error" class="pop-error" data-testid="pop-error">{{ error }}</div>

      <!-- SKU 明细 -->
      <div v-if="isDetail" class="pop-table-wrap" data-testid="pop-detail">
        <!-- 明细 meta 条（表格上方）：加载中胶囊 + 共N条 + 每页N条 + 折叠页码 + 跳转 -->
        <div v-if="detail" class="pop-table-meta" data-testid="pop-table-meta">
          <span v-if="loading" class="pop-loading">加载中…</span>
          <span class="pop-count">共 <b>{{ detail.total }}</b> 个 SKU</span>
          <span class="pop-pagesize">每页 <b>{{ pageSize }}</b> 条</span>
          <span class="pop-pageinfo">第 {{ page }} / {{ totalPages }} 页</span>
          <div class="pop-pager">
            <button :disabled="page <= 1" title="上一页" @click="onPageDelta(-1)">上一页</button>
            <template v-for="(it, i) in pageItems" :key="'pg-' + i">
              <span v-if="it === 'gap'" class="pop-page-gap" aria-hidden="true">…</span>
              <button
                v-else
                class="pop-page"
                :class="{ on: it === page }"
                :aria-current="it === page ? 'page' : undefined"
                :title="'第 ' + it + ' 页'"
                @click="goPage(it)"
              >{{ it }}</button>
            </template>
            <button :disabled="page >= totalPages" title="下一页" @click="onPageDelta(1)">下一页</button>
            <label class="pop-jump">
              跳至
              <select :value="page" @change="onPagePick">
                <option v-for="p in totalPages" :key="p" :value="p">第 {{ p }} 页</option>
              </select>
            </label>
          </div>
        </div>
        <div class="pop-table-scroll">
          <table class="pop-table">
            <thead>
              <tr>
                <th class="th-lead th-img">图片</th>
                <th class="th-lead th-info">信息</th>
                <th class="th-lead th-code">商品编码</th>
                <th
                  class="th-metric sortable"
                  :class="{ on: sort.key === 'stock', 'is-asc': sort.key === 'stock' && sort.order === 'asc' }"
                  :aria-sort="sort.key === 'stock' ? (sort.order === 'asc' ? 'ascending' : 'descending') : 'none'"
                  aria-label="按 7 城库存合计排序"
                  data-testid="pop-sort-stock"
                  @click="onSort('stock')"
                >
                  <span class="th-inner">库存
                    <svg class="sort-icon" viewBox="0 0 16 16" aria-hidden="true">
                      <path d="M8 13 4.5 9h7L8 13Z" />
                    </svg>
                  </span>
                </th>
                <th
                  class="th-metric sortable"
                  :class="{ on: sort.key === 'available', 'is-asc': sort.key === 'available' && sort.order === 'asc' }"
                  :aria-sort="sort.key === 'available' ? (sort.order === 'asc' ? 'ascending' : 'descending') : 'none'"
                  aria-label="按 7 城可售合计排序"
                  data-testid="pop-sort-available"
                  @click="onSort('available')"
                >
                  <span class="th-inner">可售
                    <svg class="sort-icon" viewBox="0 0 16 16" aria-hidden="true">
                      <path d="M8 13 4.5 9h7L8 13Z" />
                    </svg>
                  </span>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in detail?.rows ?? []" :key="row.sku">
                <td class="td-lead td-img">
                  <div class="imgbox" :title="row.pic ? '商品图' : '该 SKU 暂无商品图'">
                    <span class="imgph">
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                        <rect width="18" height="18" x="3" y="3" rx="2" />
                        <circle cx="9" cy="9" r="2" />
                        <path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21" />
                      </svg>
                      <span>暂无图片</span>
                    </span>
                    <img
                      v-if="picSrc(row)"
                      :src="picSrc(row)!"
                      :alt="row.product_name || row.sku"
                      loading="lazy"
                      decoding="async"
                      @error="onPicError(row)"
                    />
                  </div>
                </td>
                <td class="td-lead td-info">
                  <div class="info-name" :title="row.product_name || ''">{{ row.product_name || "—" }}</div>
                  <div class="info-line">{{ row.shop || "—" }}</div>
                  <div v-if="row.shop_mgmt_mode" class="info-tag">{{ row.shop_mgmt_mode }}</div>
                  <div class="info-group">
                    <div class="info-line info-muted">店铺编码 {{ row.shop_code || "—" }}</div>
                    <div class="info-line info-muted">{{ row.division_name || "—" }}{{ row.division_code ? ` · ${row.division_code}` : "" }}</div>
                  </div>
                </td>
                <td class="td-lead td-code">
                  <div class="code-label">事业部商品编码</div>
                  <div class="code-val">
                    <span class="code-text">{{ row.division_sku || "—" }}</span>
                    <button
                      v-if="row.division_sku"
                      class="copy-btn"
                      type="button"
                      :aria-label="`复制事业部商品编码 ${row.division_sku}`"
                      :title="`复制事业部商品编码 ${row.division_sku}`"
                      @click="copyCode(`${row.sku}:division`, row.division_sku)"
                    >
                      <svg v-if="copyState?.key === `${row.sku}:division` && copyState.ok" class="copy-icon done" viewBox="0 0 16 16" aria-hidden="true">
                        <path d="m3.5 8.5 3 3 6-6" />
                      </svg>
                      <svg v-else class="copy-icon" viewBox="0 0 16 16" aria-hidden="true">
                        <rect x="6" y="6" width="7" height="7" rx="1" />
                        <path d="M4 11V4a.5.5 0 0 1 .5-.5h6.5" />
                      </svg>
                    </button>
                    <span
                      v-if="copyState?.key === `${row.sku}:division`"
                      class="copy-tip"
                      :class="{ fail: copyState?.ok === false }"
                      role="status"
                      aria-live="polite"
                    >{{ copyState?.ok ? "已复制" : "复制失败" }}</span>
                  </div>
                  <div class="code-label">SKU</div>
                  <div class="code-val code-sku">
                    <span class="code-text">{{ row.sku }}</span>
                    <button
                      class="copy-btn"
                      type="button"
                      :aria-label="`复制 SKU ${row.sku}`"
                      :title="`复制 SKU ${row.sku}`"
                      @click="copyCode(`${row.sku}:sku`, row.sku)"
                    >
                      <svg v-if="copyState?.key === `${row.sku}:sku` && copyState.ok" class="copy-icon done" viewBox="0 0 16 16" aria-hidden="true">
                        <path d="m3.5 8.5 3 3 6-6" />
                      </svg>
                      <svg v-else class="copy-icon" viewBox="0 0 16 16" aria-hidden="true">
                        <rect x="6" y="6" width="7" height="7" rx="1" />
                        <path d="M4 11V4a.5.5 0 0 1 .5-.5h6.5" />
                      </svg>
                    </button>
                    <span
                      v-if="copyState?.key === `${row.sku}:sku`"
                      class="copy-tip"
                      :class="{ fail: copyState?.ok === false }"
                      role="status"
                      aria-live="polite"
                    >{{ copyState?.ok ? "已复制" : "复制失败" }}</span>
                  </div>
                </td>
                <td class="td-metric td-stock">
                  <div
                    v-for="c in row.cities"
                    :key="c.city"
                    class="cityline"
                    :class="{ 'cl-out': c.stock_qty <= 0 }"
                    :title="`${c.city}：库存 ${fmtNumber(c.stock_qty)} · 预占 ${fmtNumber(c.shop_prestore)} · 可售 ${fmtNumber(c.available)}`"
                  >
                    <span class="city">{{ c.city }}</span>
                    <span class="val">{{ fmtNumber(c.stock_qty) }}</span>
                  </div>
                  <div class="cityline total">
                    <span class="city">【合计】</span>
                    <span class="val">{{ fmtNumber(row.total_stock) }}</span>
                  </div>
                </td>
                <td class="td-metric td-avail">
                  <div
                    v-for="c in row.cities"
                    :key="c.city"
                    class="cityline"
                    :class="{ 'cl-out': c.available <= 0, 'cl-alert': c.available > 0 && belowThreshold(c) }"
                    :title="`${c.city}：可售 = 库存 ${fmtNumber(c.stock_qty)} − 预占 ${fmtNumber(c.shop_prestore)} − 组套 ${fmtNumber(c.combo_occupy)}${belowThreshold(c) ? '（低于阈值）' : ''}`"
                  >
                    <span class="city">{{ c.city }}</span>
                    <span class="val">{{ fmtNumber(c.available) }}</span>
                  </div>
                  <div class="cityline total">
                    <span class="city">【合计】</span>
                    <span class="val">{{ fmtNumber(row.total_available) }}</span>
                  </div>
                </td>
              </tr>
              <tr v-if="!detail?.rows?.length" class="row-empty">
                <td colspan="5">暂无匹配的 SKU。</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 覆盖矩阵 -->
      <div v-else class="pop-matrix-wrap" data-testid="pop-matrix">
        <table class="pop-matrix">
          <thead>
            <tr>
              <th class="th-lead">商品名称</th>
              <th v-for="c in meta?.cities ?? []" :key="c" class="th-city">{{ c }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in matrix?.rows ?? []" :key="row.sku">
              <td class="td-lead">
                <div class="cell-name" :title="row.product_name || row.sku">{{ row.product_name || row.sku }}</div>
                <div class="cell-sku" :title="row.sku">{{ row.sku }}</div>
              </td>
              <td
                v-for="c in row.cities"
                :key="c.city"
                class="cell"
                :class="matrixCellClass(c)"
                :title="`${c.city}：库存 ${fmtNumber(c.stock_qty)} · 预占 ${fmtNumber(c.shop_prestore)} · 组套 ${fmtNumber(c.combo_occupy)} · 可售 ${fmtNumber(c.available)}${belowThreshold(c) ? '（低于阈值）' : ''}`"
              >
                {{ fmtNumber(c.stock_qty) }}
              </td>
            </tr>
            <tr v-if="!matrix?.rows?.length" class="row-empty">
              <td :colspan="(meta?.cities?.length ?? 0) + 1">暂无 POP 库存数据，请点击右上角「刷新 POP 库存」摄入。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<style scoped>
/* POP 视图局部覆盖为「淡绿」主题，与全站红品牌隔离（ADR-0030） */
.pop {
  --color-brand: #3f9d4f;
  --color-brand-dark: #359043;
  --color-brand-darker: #2b7a38;
  --color-brand-tint: #eaf7ee;
  --color-brand-tint-2: #f0f9f2;
  --color-brand-tint-3: #f4faf6;
  --color-brand-tint-4: #f7fbf8;
  --color-brand-border: #bfe7c9;
  --color-brand-border-2: #d7f0de;
  /* 表头底色：淡绿强档（#d7f0de），比数据区白高一档半 */
  --color-surface-head: #d7f0de;
  --color-bg: #f7fbf8;
  --color-surface: #ffffff;
  --color-surface-2: #f4faf6;
  --color-surface-3: #f8fcf9;
  --color-border: #e5e7eb;
  --color-border-2: #e8f2ea;
  --color-border-4: #f1f5f9;

  background: var(--color-bg);
  border-radius: var(--radius-lg);
  padding: 18px;
  min-height: 100%;
  box-sizing: border-box;
}
.pop-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  margin-bottom: 16px;
}
.pop-title {
  font-size: calc(20px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
  letter-spacing: 0.5px;
}
.pop-sub {
  margin-top: 4px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-5);
}
.pop-head-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.pop-refresh-time {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  white-space: nowrap;
}
.pop-refresh-btn {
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
.pop-refresh-btn svg {
  width: 14px;
  height: 14px;
}
.pop-refresh-btn:hover:not(:disabled) {
  background: var(--color-brand-tint);
}
.pop-refresh-btn:disabled {
  background: var(--color-brand-tint);
  color: var(--color-brand);
  cursor: not-allowed;
}
.pop-refresh-ico {
  display: inline-flex;
  align-items: center;
}
.pop-refresh-ico.spinning svg {
  animation: pop-spin 0.8s linear infinite;
}
@keyframes pop-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .pop-refresh-ico.spinning svg { animation: none; }
}
.pop-refresh-pill {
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
.pop-refresh-pill.is-running {
  background: var(--color-brand-tint);
  color: var(--color-brand);
}
.pop-refresh-pill.is-done {
  background: var(--color-success-tint);
  color: var(--color-success-ink);
}
.pop-refresh-pill.is-error {
  background: var(--color-danger-tint);
  color: var(--color-danger-ink);
}

/* KPI 卡 */
.pop-kpis {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 14px;
}
@media (max-width: 1080px) {
  .pop-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
.pop-kpi {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-lg);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.pop-kpi-em {
  border-color: var(--color-brand-border);
  background: var(--color-brand-tint-2);
}
.pop-kpi-label {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.pop-kpi-value {
  font-size: calc(22px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
  font-variant-numeric: tabular-nums;
}
.pop-kpi-em .pop-kpi-value {
  color: var(--color-brand-darker);
}
.pop-kpi-sub {
  font-size: calc(13px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-4);
}
.pop-kpi-note {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-success-ink);
}
.pop-kpi-note.warn {
  color: var(--color-danger-ink);
}

/* 筛选条 */
.pop-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.pop-filters {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}
/* 导出按钮组：与筛选条同行右对齐（自营库存矩阵导出的同款位置） */
.pop-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-left: auto;
}
/* 导出提示：与按钮同行的轻量反馈（成功 / 失败两态） */
.pop-export-msg {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-3);
  max-width: 340px;
}
.pop-export-msg.fail {
  color: var(--color-danger-ink);
}
/* 导出按钮：主色实心（POP 局部 --color-brand 已被覆写成淡绿，与本页主题一致） */
.pop-export-btn {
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
.pop-export-btn svg {
  width: 14px;
  height: 14px;
}
.pop-export-btn:hover:not(:disabled) {
  background: var(--color-brand-dark);
  border-color: var(--color-brand-dark);
}
.pop-export-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.pop-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.pop-field select,
.pop-field input {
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
.pop-field select:focus,
.pop-field input:focus {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px rgba(63, 157, 79, 0.12);
}
.pop-search input {
  width: 220px;
}
.pop-date {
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

/* 视图切换 */
.pop-tabs {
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
  cursor: pointer;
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
.pop-legend {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
}
.pop-legend .sw {
  display: inline-block;
  width: 13px;
  height: 13px;
  border-radius: 3px;
  margin-left: 8px;
  border: 1px solid var(--color-border-2);
}
.pop-legend .sw-has {
  background: var(--color-brand-tint);
  border-color: var(--color-brand-border);
}
.pop-legend .sw-alert {
  background: var(--color-danger-tint);
  border-color: #f1b9b9;
}

.pop-error {
  background: var(--color-danger-tint);
  color: var(--color-danger-ink);
  border: 1px solid #f1b9b9;
  border-radius: var(--radius-md);
  padding: 10px 12px;
  font-size: calc(13px * var(--font-scale));
  margin-bottom: 12px;
}

/* 矩阵 / 明细 共用的表格样式 */
.pop-matrix-wrap,
.pop-table-wrap {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.pop-matrix {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
}
.pop-matrix th,
.pop-matrix td,
.pop-table th,
.pop-table td {
  border-bottom: 1px solid var(--color-border-4);
  text-align: center;
  padding: 10px 12px;
  font-size: calc(13px * var(--font-scale));
}
.pop-matrix th,
.pop-table th {
  background: var(--color-surface-head);
  color: var(--color-brand-darker);
  font-weight: 700;
  white-space: nowrap;
}
.pop-matrix .th-lead {
  width: 200px;
  text-align: left;
}
.pop-matrix .td-lead {
  text-align: left;
}
.pop-matrix .cell-name {
  font-weight: 600;
  color: var(--color-text-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 200px;
}
.pop-matrix .cell-sku {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  font-variant-numeric: tabular-nums;
}
.pop-matrix .cell,
.pop-table .cell {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}
.pop-matrix .cell.has,
.pop-table .cell.has {
  color: var(--color-brand-darker);
  background: var(--color-brand-tint-2);
}
.pop-matrix .cell.out,
.pop-table .cell.out {
  color: var(--color-danger-ink);
  background: var(--color-danger-tint);
}
/* 矩阵预警格（可售 < 该城阈值）：与断货同为红，但语义是「低于阈值」而非「库存=0」 */
.pop-matrix .cell.alert {
  color: var(--color-danger-ink);
  background: var(--color-danger-tint);
}

/* SKU 明细表 */
.pop-table-scroll {
  overflow-x: auto;
}
.pop-table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  min-width: 800px;
}
.pop-table .th-img { width: 150px; }
.pop-table .th-info { width: 200px; }
.pop-table .th-code { width: 185px; }
/* 明细表框线比矩阵表深一档：数据线用边框令牌，表头线再深一级。 */
.pop-table th,
.pop-table td {
  border-bottom: 1px solid var(--color-border-3);
}
.pop-table th {
  border-bottom-color: var(--color-divider-strong);
}
/* 库存 / 可售：单列竖排 7 城（城市名 + 数值 + 合计），对齐自营矩阵表 .td-stock 的槽位结构 */
.pop-table .th-metric { width: 120px; cursor: default; }
.pop-table .th-metric.sortable { cursor: pointer; }
.pop-table .th-metric.sortable:hover { color: var(--color-brand); }
.pop-table .th-inner { display: inline-flex; align-items: center; justify-content: center; gap: 6px; }
/* 排序指示：常驻单箭头（默认向下），当前排序列箭头转品牌绿，升序时旋转朝上。 */
.pop-table .sort-icon {
  width: 16px;
  height: 16px;
  fill: currentColor;
  color: var(--color-text-4);
  transform-box: fill-box;
  transform-origin: center;
}
.pop-table .th-metric.is-asc .sort-icon { transform: rotate(180deg); }
.pop-table .th-metric.on .sort-icon { color: var(--color-brand); }
.pop-table .td-img { text-align: center; }
.pop-table .td-info { text-align: center; }
.pop-table .td-code { text-align: center; }
.pop-table .td-metric { text-align: center; vertical-align: top; padding: 7px 10px; }
.pop-table .cityline {
  display: flex;
  justify-content: center;
  align-items: baseline;
  gap: 0;
  line-height: 1.8;
  font-variant-numeric: tabular-nums;
  color: var(--color-text-2);
}
.pop-table .cityline .city {
  /* 宽度自适应 + 不换行：字号放大到 1.3 倍时「【合计】」仍在一行内，不折行成两行 */
  flex: 0 0 auto;
  min-width: 52px;
  white-space: nowrap;
}
.pop-table .cityline .val {
  flex: 0 0 30px;
  width: 30px;
  display: flex;
  justify-content: center;
}
.pop-table .cityline.total {
  border-top: 1px dashed var(--color-border-3);
  margin-top: 2px;
  padding-top: 2px;
  font-weight: 600;
  color: var(--color-text-strong);
}
.pop-table .cityline.cl-out .val,
.pop-table .cityline.cl-alert .val {
  color: var(--color-danger-ink);
  font-weight: 600;
}

.imgbox {
  position: relative;
  width: 120px;
  height: 120px;
  margin: 0 auto;
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--color-surface-2);
  border: 1px solid var(--color-border-2);
}
.imgbox img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: var(--color-surface);
}
.imgph {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  color: var(--color-text-5);
  font-size: calc(12px * var(--font-scale));
}
.imgph svg {
  width: 20px;
  height: 20px;
}
.info-name {
  font-weight: 600;
  color: var(--color-text-strong);
  line-height: 1.35;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.info-line {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-3);
  margin-top: 4px;
}
.info-muted {
  color: var(--color-text-5);
  font-size: calc(12px * var(--font-scale));
}
/* 编码信息组：组内 2px 紧排、组间 8px 拉开，避免五行灰字糊成一团。 */
.info-group {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.info-group .info-line { margin-top: 0; }
.info-tag {
  display: inline-block;
  margin-top: 6px;
  padding: 1px 8px;
  border-radius: var(--radius-pill);
  background: var(--color-brand-tint);
  color: var(--color-brand-darker);
  font-size: calc(12px * var(--font-scale));
  font-weight: 600;
}
.pop-table .code-label {
  font-size: calc(12px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-4);
  margin-top: 8px;
  padding-bottom: 3px;
  border-bottom: 1px solid var(--color-border-2);
}
.pop-table .code-label:first-child { margin-top: 0; }
.pop-table .code-val {
  display: flex;
  align-items: flex-start;
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-2);
  font-variant-numeric: tabular-nums;
}
.pop-table .code-text { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.pop-table .code-sku { font-weight: 700; color: var(--color-text-strong); }
/* 复制按钮：20px 触控区 + 16px 实色图标，命中 1.2 描边保证低分屏也清晰。 */
.pop-table .copy-btn {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  margin-left: 4px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-text-4);
  cursor: pointer;
}
.pop-table .copy-btn:hover { color: var(--color-brand); }
.pop-table .copy-btn:focus-visible { outline: 1px solid var(--color-brand); outline-offset: 1px; }
.pop-table .copy-icon { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 1.2; }
.pop-table .copy-icon.done { stroke: var(--color-brand); stroke-width: 1.6; }
.pop-table .copy-tip {
  margin-left: 4px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-brand);
  white-space: nowrap;
}
.pop-table .copy-tip.fail { color: var(--color-danger-ink); }
.row-empty td {
  text-align: center;
  color: var(--color-text-5);
  padding: 24px;
}

/* 明细 meta 条（表格上方）：加载中胶囊 + 共N条 + 每页N条 + 折叠页码 + 跳转 */
.pop-table-meta {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  padding: 10px 14px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-4);
  border-bottom: 1px solid var(--color-border-4);
}
.pop-count b {
  color: var(--color-text-strong);
}
.pop-pagesize {
  color: var(--color-text-4);
}
.pop-pagesize b {
  color: var(--color-text-3);
  font-variant-numeric: tabular-nums;
}
.pop-loading {
  color: var(--color-brand);
}
.pop-pager {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
  flex-wrap: wrap;
}
.pop-pager button {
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
.pop-pager button:hover:not(:disabled) {
  border-color: var(--color-brand);
  color: var(--color-brand);
}
.pop-pager button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.pop-pager button.on {
  background: var(--color-brand);
  border-color: var(--color-brand);
  color: #fff;
  font-weight: 600;
}
.pop-page-gap {
  color: var(--color-text-5);
  padding: 0 2px;
}
.pop-jump {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--color-text-4);
  white-space: nowrap;
}
.pop-jump select {
  height: 30px;
  padding: 0 6px;
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-2);
  font-size: calc(12.5px * var(--font-scale));
  outline: none;
}
.pop-pageinfo {
  color: var(--color-text-4);
  font-variant-numeric: tabular-nums;
}

/* 骨架 */
.pop-skel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.pop-skel-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-lg);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  height: 64px;
  box-sizing: border-box;
}
.pop-skel-table {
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
  animation: pop-pulse 1.2s ease-in-out infinite;
}
.skel-line {
  height: 12px;
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  animation: pop-pulse 1.2s ease-in-out infinite;
}
.skel-line.w70 { width: 70%; }
.skel-line.w45 { width: 45%; }
.skel-line.w40 { width: 40%; }
.skel-line.w30 { width: 30%; }
@keyframes pop-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.45; }
}
@media (prefers-reduced-motion: reduce) {
  .skel-line, .skel-thumb { animation: none; }
}
</style>
