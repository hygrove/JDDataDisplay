<script setup lang="ts">
// 导航语义图标（lucide 风格，24x24，currentColor 描边）。
// 与 MetricIcon.vue 同构，但图标集专用于左侧导航（分组标题 + 菜单项），
// 避免把「店面 / 齿轮」这类导航图标塞进「指标图标」的契约里。
//
// 为什么手写 SVG 而不是引入图标库：
//   同 MetricIcon.vue——只用到几个图标，引入整套 lucide/iconify 徒增打包体积；
//   内联 path 零依赖，currentColor 自动跟随父级文字色（激活态变红、图标底变白等）。
import { computed } from "vue";

const props = withDefaults(
  defineProps<{
    /** 图标名，见 ICONS 字典的 key（如 "box"、"store"） */
    name: string;
    /** 图标边长（px）；默认 18（导航菜单项的标准尺寸） */
    size?: number;
  }>(),
  { size: 18 },
);

/**
 * ICONS：图标名 -> SVG 内部标记（path / rect / circle）。
 *
 * @remarks
 * 只存**内部**标记，外层 <svg> 统一提供 viewBox 与描边属性，
 * 每个图标只需关心形状，颜色/线宽由外层统一控制（currentColor）。
 * 新增图标时：在这里加一项，并在调用处（App.vue）引用它。
 */
const ICONS: Record<string, string> = {
  // 库存（立体箱子）
  box: '<path d="M16.5 9.4 7.5 4.21"/><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="m3.27 6.96 8.73 5.05 8.73-5.05"/><path d="M12 22.08V12"/>',
  // 单品（价签）
  tag: '<path d="M12.59 2.59A2 2 0 0 0 11.17 2H4a2 2 0 0 0-2 2v7.17a2 2 0 0 0 .59 1.42l8.7 8.7a2.43 2.43 0 0 0 3.42 0l6.58-6.58a2.43 2.43 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".5" fill="currentColor"/>',
  // 运营数据（柱状图：多店汇总看板；折线已用于 Logo，避免导航撞图）
  "bar-chart": '<path d="M3 3v18h18"/><path d="M8 17v-5"/><path d="M13 17V8"/><path d="M18 17v-9"/>',
  // 刷单数据（文档台账：补单记录是逐单台账，盾牌的风控语义不够准）
  "file-text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v5h6"/><path d="M8 13h8"/><path d="M8 17h8"/><path d="M8 9h2"/>',
  // 店铺（店面 + 门）
  store: '<path d="M3 9h18l-1.5-5h-15z"/><path d="M5 9v11h14V9"/><path d="M9 20v-6h6v6"/>',
  // 网格（默认兜底 / 全部店铺）
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  // 设置（齿轮）
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/>',
};

/**
 * 当前图标的内部 SVG 标记。
 *
 * @remarks
 * 未知图标名时回退成一个空心圆，而不是渲染空 SVG——
 * 空 SVG 会让布局塌成 0 宽（图标位消失），空心圆至少占位稳定。
 */
const inner = computed(() => ICONS[props.name] ?? '<circle cx="12" cy="12" r="9"/>');
</script>

<template>
  <!--
    用 v-html 注入 inner：图标内容是可信的常量字符串（非用户输入），
    不存在 XSS 风险；且这样能避免为每个图标单写一个组件。
  -->
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    v-html="inner"
  ></svg>
</template>
