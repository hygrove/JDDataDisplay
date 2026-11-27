<script setup lang="ts">
// 刷单数据页 ·「数据概览」视图：4 张 KPI 卡 + 店铺刷单总金额排名（横向堆叠柱）+ 店铺金额占比环。
//
// 三条硬约束（第 3 轮需求拍板，`.scratch/shuadan/prototype/DESIGN.md`）：
//   ① 本页**只展示图表**，⛔ 不放任何新增/删除按钮（写入口只在明细视图的操作列）；
//      这条由 `verify_brush_order.mjs` 静态断言（概览段内 button 数 = 0）+ 浏览器实测双保险。
//   ② KPI 卡没有「佣金率」（第 3 轮第 5 条去掉），四张卡由 `kpiCards()` 生成。
//   ③ 排名柱的柱长 = **金额 + 佣金**（刷单总金额），与 `/shops` 的 `total` 同口径；
//      金额段走品牌蓝、佣金段走琥珀，两段相加即柱长，图例已注明。
//
// 图表用内联 SVG 而非 echarts：原型基准就是内联 SVG，且 `fill: var(--color-brand)`
// 天然读局部令牌（库存页同款「克制蓝」覆盖），引 echarts 反而要额外的主题取色层。
// ⚠️ SVG 里的 `viewBox` 宽度固定 720、外层 `width="100%"`，等比缩放不糊字。
import { computed } from "vue";
import {
  BRUSH_EMPTY,
  CHART_GEO,
  donut,
  formatMoney,
  formatYuan,
  kpiCards,
  rankingChart,
  type BrushKpi,
  type BrushShopAgg,
} from "../../modules/brushOrder";

/**
 * 组件 Props。
 */
const props = defineProps<{
  /** `/data` 的 kpi（区间整体聚合，与明细同源） */
  kpi: BrushKpi | null;
  /** `/shops` 的店铺聚合（后端已按总金额倒序） */
  shops: BrushShopAgg[];
  /** 当前筛选区间，用于 KPI 脚注 */
  range: { start: string; end: string };
  /** 数据在途：图表区铺骨架，⛔ 与「筛出来真的没数据」混成一坨 */
  loading?: boolean;
}>();

/** 四张 KPI 卡（判定在 modules，视图只渲染）。 */
const cards = computed(() => kpiCards(props.kpi, props.range));

/** 排名图绘制数据。 */
const chart = computed(() => rankingChart(props.shops));

/** 占比环绘制数据。 */
const pie = computed(() => donut(props.shops));

/** 榜首一行说明。 */
const chartSub = computed(() =>
  chart.value.bars.length ? `${chart.value.bars.length} 家店铺 · 榜首 ${chart.value.bars[0].shop}` : "当前筛选无数据"
);

/** 内区右边界（坐标轴终点），避免模板里做算术。 */
const axisEnd = computed(() => chart.value.width - 108);

/** 骨架线：数据在途时铺几根灰条，避免整块空白像页面坏了。 */
const skeletonBars = computed(() => Array.from({ length: 4 }, (_, i) => i));
</script>

<template>
  <div class="ov" data-testid="brush-overview">
    <div class="kpis" data-testid="brush-kpis">
      <div v-for="c in cards" :key="c.label" class="kpi">
        <div class="lb">{{ c.label }}</div>
        <div class="vl">{{ c.value || BRUSH_EMPTY }}</div>
        <div v-if="c.note" class="nt">{{ c.note }}</div>
      </div>
    </div>

    <div class="grid2">
      <section class="card">
        <div class="chart-hd">
          <h3>店铺刷单总金额排名</h3>
          <span class="sub">{{ chartSub }}</span>
          <span class="sp"></span>
          <span class="legend"><i class="sw sw-amt"></i>金额</span>
          <span class="legend"><i class="sw sw-cm"></i>佣金</span>
        </div>
        <svg
          v-if="chart.bars.length"
          class="rank"
          data-testid="brush-rank-chart"
          :viewBox="`0 0 ${chart.width} ${chart.height}`"
          width="100%"
          :height="chart.height"
          role="img"
          aria-label="店铺刷单总金额排名横向柱状图"
        >
          <line
            v-for="t in chart.ticks"
            :key="`g${t.x}`"
            class="gl"
            :x1="t.x"
            :y1="26 - 8"
            :x2="t.x"
            :y2="chart.height - 14"
          />
          <text v-for="t in chart.ticks" :key="`t${t.x}`" :x="t.x" :y="10" font-size="10" text-anchor="middle">{{ t.text }}</text>
          <line class="ax" :x1="chart.left" :y1="chart.height - 14" :x2="axisEnd" :y2="chart.height - 14" />
          <g v-for="(b, i) in chart.bars" :key="b.shop">
            <text class="rk-nm" :x="chart.left - 12" :y="26 + i * 40 + 8" font-size="11" text-anchor="end">
              {{ b.rank }}. {{ b.name }}
            </text>
            <text class="rk-sub" :x="chart.left - 12" :y="26 + i * 40 + 22" font-size="10" text-anchor="end">
              {{ b.orders }} 单
            </text>
            <rect
              class="track"
              :x="chart.left"
              :y="26 + i * 40 + 4"
              :width="chart.innerWidth"
              height="18"
              rx="4"
            />
            <rect
              class="bl"
              :x="chart.left"
              :y="26 + i * 40 + 4"
              :width="b.wAmount"
              height="18"
              rx="4"
            >
              <title>{{ b.shop }} 金额 {{ formatYuan(b.amount) }}</title>
            </rect>
            <rect
              v-if="b.wCommission > 0"
              class="cm"
              :x="chart.left + b.wAmount"
              :y="26 + i * 40 + 4"
              :width="b.wCommission"
              height="18"
              rx="4"
            >
              <title>{{ b.shop }} 佣金 {{ formatYuan(b.commission) }}</title>
            </rect>
            <text class="rk-vl" :x="axisEnd + 10" :y="26 + i * 40 + 17" font-size="11">{{ formatYuan(b.total) }}</text>
          </g>
        </svg>
        <div v-else-if="shops.length === 0" class="empty" data-testid="brush-rank-empty">
          <div v-for="i in skeletonBars" :key="i" class="skbar" :style="{ width: 92 - i * 14 + '%' }"></div>
        </div>
        <div v-else class="empty-txt">当前筛选无数据</div>
        <p class="hint">柱长 = 金额 + 佣金（刷单总金额），随筛选实时重算</p>
      </section>

      <section class="card">
        <h3 class="ttl">店铺金额占比</h3>
        <div class="pie-wrap">
          <div class="pie" :style="{ background: pie.background }" data-testid="brush-donut">
            <div class="hole"></div>
            <div class="mid">
              <b>{{ pie.topPct }}</b>
              <span>{{ pie.topName }}</span>
            </div>
          </div>
        </div>
        <ul class="pie-legend">
          <li v-for="s in pie.segs.slice(0, 6)" :key="s.shop">
            <i class="sw" :style="{ background: s.color }"></i>
            <span class="nm" :title="s.shop">{{ s.shop }}</span>
            <span class="pc">{{ formatMoney(s.pct, 1) }}%</span>
            <span class="am">{{ formatYuan(s.amount) }}</span>
          </li>
        </ul>
        <p class="sub note">{{ pie.note }}</p>
      </section>
    </div>
  </div>
</template>

<style scoped>
/* 颜色一律引用设计令牌（本页作用域内 --color-brand 已被父级覆盖成蓝），
   ⛔ 不出现裸 hex —— 见 frontend/verify_text_tokens.mjs 的文字色对比度闸门。 */
.ov {
  display: block;
}
.kpis {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
  margin-bottom: 14px;
}
.kpi {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-xl);
  padding: 14px 16px;
  position: relative;
  overflow: hidden;
}
/* 左侧 3px 色条：KPI 卡的「主指标」锚点，与库存页同款处理 */
.kpi::before {
  content: "";
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 3px;
  background: var(--color-brand);
}
.kpi .lb {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
.kpi .vl {
  font-size: calc(23px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
}
.kpi .nt {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
  margin-top: 3px;
}
.grid2 {
  display: grid;
  grid-template-columns: 1.75fr 1fr;
  gap: 12px;
}
.card {
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-xl);
  padding: 14px 16px;
}
.card h3,
.card .ttl {
  font-size: calc(14px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-strong);
}
.card .ttl {
  margin-bottom: 8px;
}
.card .sub {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
.chart-hd {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}
.chart-hd .sp {
  flex: 1;
}
.legend {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-4);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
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
.rank {
  display: block;
}
.rank .gl {
  stroke: var(--color-border-4);
  stroke-width: 1;
  stroke-dasharray: 3 3;
}
.rank .ax {
  stroke: var(--color-border);
  stroke-width: 1;
}
.rank .track {
  fill: var(--color-surface-2);
}
.rank .bl {
  fill: var(--color-brand);
}
.rank .bl:hover {
  fill: var(--color-brand-dark);
}
.rank .cm {
  fill: var(--color-warn-2);
}
.rank .cm:hover {
  fill: var(--color-warn);
}
/* 图表内文字**不参与 --font-scale 缩放**（verify_font 规则②：坐标写死的标注
   放大后会互相重叠）。字号因此写在 <text font-size="…"> 属性上，CSS 只管配色
   ——与 MonthCompareTable.vue 的 `:font-size="tl.fs"` 同一套做法。 */
.rank text {
  fill: var(--color-text-5);
}
.rank text.rk-nm {
  fill: var(--color-text-3);
}
.rank text.rk-sub {
  fill: var(--color-text-6);
}
.rank text.rk-vl {
  fill: var(--color-text-strong);
  font-weight: 600;
}
.empty {
  padding: 14px 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.skbar {
  height: 18px;
  border-radius: 4px;
  background: linear-gradient(90deg, var(--color-surface-2), var(--color-border-2), var(--color-surface-2));
  background-size: 200% 100%;
  animation: sk-sh 1s linear infinite;
}
@keyframes sk-sh {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}
.empty-txt {
  padding: 40px 0;
  text-align: center;
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-6);
}
.hint {
  margin-top: 8px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
.pie-wrap {
  display: flex;
  align-items: center;
  justify-content: center;
  margin: 6px 0 12px;
}
.pie {
  width: 132px;
  height: 132px;
  border-radius: 50%;
  position: relative;
}
.pie .hole {
  position: absolute;
  inset: 33px;
  background: var(--color-surface);
  border-radius: 50%;
}
.pie .mid {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}
.pie .mid b {
  font-size: calc(17px * var(--font-scale));
  color: var(--color-text-strong);
}
.pie .mid span {
  font-size: calc(11px * var(--font-scale));
  color: var(--color-text-5);
  max-width: 76px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pie-legend {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.pie-legend li {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-3);
}
.pie-legend .nm {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pie-legend .pc {
  font-variant-numeric: tabular-nums;
  color: var(--color-text-2);
  min-width: 46px;
  text-align: right;
}
.pie-legend .am {
  font-variant-numeric: tabular-nums;
  color: var(--color-text-4);
  min-width: 88px;
  text-align: right;
}
.note {
  margin-top: 10px;
  text-align: center;
}
</style>
