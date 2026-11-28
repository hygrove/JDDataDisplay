<script setup lang="ts">
// 8 城预警紧凑条：城市名 + 常驻阈值输入。
//
// 设计要点：
// - 阈值是「城市级」的（一个数字管全城所有 SKU，2026-10 grilling 拍板）；
//   输入框 change 时抛 update:threshold，由父级 PUT 后端并刷新（持久化到 SQLite）。
// - 单元格底色统一为库存视图主题蓝渐变（#eff6ff → 白，对应父级覆盖的
//   --color-brand: #2563eb），与全站红品牌隔离；预警/在途计数与建议补货
//   合计已按要求移除，不再以徽章 / 文字展示。
// - 下柜 SKU 已由后端排除，计数口径与补货工作台一致。
// - 布局：容器通栏，8 城恒定单行、格子等分伸缩、整组居中；不够宽才换行，
//   详见 <style> 段注释（2026-10 重排）。
// - 样式：库存矩阵模式与补货工作台模式**完全一致**（2026-10-24 统一）——
//   阈值标签 13px、输入框文字 14px、边框 --color-border-3(#cbd5e1) 加深，
//   两种模式共用同一套规则，无需按模式分支。
// - 复用：自营（8 城，蓝色主题）与 POP（7 城，淡绿主题）共用本组件，
//   主题色全部走品牌令牌（--color-brand-tint / --color-brand），随父级覆盖自动换肤。

/** 预警条一格的最小契约：城市名 + 城市码 + 阈值（自营 / POP 各自的完整类型皆满足）。 */
interface AlertCityCell {
  city: string;
  code: string;
  threshold: number;
}

const props = defineProps<{
  /** 城市汇总（顺序与 meta.cities 一致） */
  cities: AlertCityCell[];
  /** 阈值保存中（禁用输入，防重复提交） */
  saving?: boolean;
}>();

const emit = defineEmits<{
  /** 阈值编辑提交（change 触发一次一条；父级负责 PUT + 全量刷新） */
  (e: "update:threshold", v: { code: string; threshold: number }): void;
}>();

/** 阈值输入 change：合法化后上报父级（父级 PUT 成功后回填新 summary）。 */
function onThreshold(c: AlertCityCell, e: Event): void {
  const raw = Number((e.target as HTMLInputElement).value);
  const v = Number.isFinite(raw) ? Math.max(0, Math.round(raw)) : 0;
  // 值没变就不打扰后端
  if (v === c.threshold) return;
  emit("update:threshold", { code: c.code, threshold: v });
}
</script>

<template>
  <div class="strip" data-testid="alert-city-strip">
    <div
      v-for="c in props.cities"
      :key="c.code"
      class="cell"
      :data-testid="'alert-city-' + c.code"
    >
      <span class="name">{{ c.city }}</span>
      <div class="th-row">
        <label class="th-label">阈值
          <input
            class="th-input"
            type="number"
            min="0"
            step="1"
            :value="c.threshold"
            :disabled="props.saving"
            :data-testid="'alert-threshold-' + c.code"
            @change="onThreshold(c, $event)"
          >
        </label>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* ============================================================
   城市条布局（2026-10 重排）：8 城恒定单行、格子等分、整组居中
   ============================================================
   - 容器：通栏（width:100%，不再用 fit-content）→ 用满内容列，把原先
     「卡外大片留白」变成格子本身的宽度；卡片随父级宽度自然向外扩展。
   - 格子：flex:1 1 0 + min-width:112px + max-width:180px
     ① 基准 0：换行判定按 min-width 算（8×112 + 7×1 = 903px），只要容器
        ≥ 903px 就恒定 8 城单行；不会像原先 flex:1 那样被等分拉伸变形。
     ② grow:1：单行时 8 格等分铺满，每格 = clamp(112, (W-7)/8, 180)，
        既不浪费空间，也没有「行尾参差」。
     ③ max-width:180：超宽屏时整组封顶居中，两侧留白，容器仍继续外扩。
   - 窄屏（容器 < 903px）：自动换行成多行，每行内格子等分铺满该行，
     内容完整显示、不溢出；单元格内边距收到 10px 以压低单行门槛。
   - 分隔：单元格之间 1px 白缝（gap，卡片底色即白），靠渐变断点区分城市格。
   ============================================================ */
.strip {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 1px;
  /* 通栏：用满内容列（原 fit-content 会把卡缩到内容宽，白白浪费两侧空间） */
  width: 100%;
  background: var(--color-surface);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-lg, 14px);
  /* 圆角裁切：分组贴到卡片边时切掉圆角外的部分（原先是 overflow-x:auto 滚动容器） */
  overflow: hidden;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06);
  margin-bottom: 14px;
}
.cell {
  /* 等分伸缩：基准 0 + grow → 8 城单行时等分铺满；min-width 定住换行门槛，
     max-width 防止超宽屏上格子过宽（原先是 flex:1 + min-width:148px）。
     min-width 112px：阈值标签(13px×2字=26px) + gap 5px + 输入框 58px = 89px，
     需 ≥ 89px 才不溢出；104px 扣掉内边距只剩 84px，故抬到 112px（内容宽 92px）。 */
  flex: 1 1 0;
  min-width: 112px;
  max-width: 180px;
  padding: 11px 10px 10px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  /* 品牌渐变：--color-brand-tint → 白。自营覆盖为蓝 #eff6ff、POP 覆盖为绿 #eaf7ee，
     随父级自动换肤，本组件不写死任何色值。 */
  background: linear-gradient(180deg, var(--color-brand-tint), var(--color-surface) 72%);
  transition: background 0.2s;
}
.name {
  font-size: calc(13.5px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
}
.th-row {
  display: flex;
  align-items: center;
  font-size: calc(11.5px * var(--font-scale));
  color: var(--color-text-4);
}
.th-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  /* 13px：原继承 .th-row 的 11.5px 偏小；抬到与输入框数值同档即可，
     不必抢表头（14px）的层级。 */
  font-size: calc(13px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-2);
  white-space: nowrap;
}
.th-input {
  /* 宽 58 / 高 26：14px 数字 + 3 位数 + 数字微调箭头需要更多横向空间，
     否则窄屏下数字会被挤压。 */
  width: 58px;
  height: 26px;
  padding: 0 6px;
  /* 边框用 --color-border-3(#cbd5e1)：库存视图把 --color-border-2 覆盖成
     #eef2f7，原边框几乎与白底同色、看不出输入框边界；抬到 slate-300
     才有明确轮廓。（:focus 态特异度更高，仍是品牌蓝） */
  border: 1px solid var(--color-border-3);
  border-radius: 6px;
  font-size: calc(14px * var(--font-scale));
  text-align: center;
  color: var(--color-text-2);
  font-variant-numeric: tabular-nums;
  outline: none;
  background: var(--color-surface);
  transition: border-color 0.15s, box-shadow 0.15s;
}
.th-input:focus {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-brand-tint);
}
.th-input:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
