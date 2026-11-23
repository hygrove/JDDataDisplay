<script setup lang="ts">
// 快捷区间胶囊组（方案 A · 分段控件）：灰底轨道 + 选中项白底蓝字。
//
// 存在的理由：日期区间已有 AppDateRangePicker，快捷项只是「一次把起止填好」的入口，
// 它本身**没有状态** ⇒ 组件不持有区间、也不判「哪几天算近7天」：候选项与命中项由
// `modules/opsDaily.ts` 的纯函数算完再传进来（判定与渲染分离，ai-rules §3），
// 这里只渲染 + 上报被点中的那一项。
// ⛔ 不写死日期、不引 EP：它是自研控件，颜色与圆角只走本项目令牌（ai-rules §2）。
import type { OpsQuickRangeItem } from "../modules/opsDaily";

const props = defineProps<{
  /** 候选项（`quickRangeItems(data_through)`）；为空 = meta 未就绪，整组不渲染。 */
  items: readonly OpsQuickRangeItem[];
  /** 命中的 key（`matchQuickRange(...)`）；null = 自定义区间，全部不高亮。 */
  active: string | null;
}>();

const emit = defineEmits<{ (e: "select", item: OpsQuickRangeItem): void }>();
</script>

<template>
  <div
    v-if="props.items.length"
    class="od-quick"
    role="group"
    aria-label="快捷日期区间"
    data-testid="ops-quick-ranges"
  >
    <button
      v-for="item in props.items"
      :key="item.key"
      type="button"
      class="od-quick-pill"
      :class="{ 'is-on': item.key === props.active }"
      :aria-pressed="item.key === props.active"
      :data-testid="`ops-quick-${item.key}`"
      :title="`${item.label}：${item.from} ~ ${item.to}`"
      @click="emit('select', item)"
    >
      {{ item.label }}
    </button>
  </div>
</template>

<style scoped>
/* 轨道用页面底色令牌：胶囊组贴在筛选栏白卡上，靠这一层浅灰底把「一组互斥选项」
   框成一个整体。⛔ 不写 hex（改令牌即全站跟随）。
   ⚠️ 不加 border：轨道 1px + 内边距 1px + 胶囊 30px 正好等于 EP 区间框的 32px，
   多一圈边框就会高出半格、和日期控件顶边不齐（真浏览器实测）。 */
.od-quick {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 1px;
  background: var(--color-bg);
  border-radius: var(--radius-md);
}
.od-quick-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 30px;
  padding: 0 11px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-4);
  background: transparent;
  border: none;
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.12s ease, color 0.12s ease;
}
.od-quick-pill:hover {
  color: var(--color-text-2);
  background: var(--color-border-2);
}
.od-quick-pill:focus-visible {
  outline: 2px solid var(--color-brand);
  outline-offset: 1px;
}
/* 选中态：白底 + 品牌深色字 + 极轻投影，靠「浮起」而不是整块主蓝表达选中，
   避免和导出按钮抢本页唯一的主蓝（沿用 D14 的克制配色约定）。 */
.od-quick-pill.is-on {
  color: var(--color-brand-darker);
  font-weight: 600;
  background: var(--color-surface);
  box-shadow: 0 1px 2px rgb(15 23 42 / 10%);
}
@media (prefers-reduced-motion: reduce) {
  .od-quick-pill {
    transition: none;
  }
}
</style>
