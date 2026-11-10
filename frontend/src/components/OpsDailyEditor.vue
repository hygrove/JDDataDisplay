<script setup lang="ts">
// 店铺运营数据编辑弹层（ADR-0022）：一次密码 + 只改原子列 + 全局变更号乐观锁。
//
// 交互边界：
//   1. 本组件持有表单状态与写请求，父组件只负责「写成功后更新 revision + 重拉」。
//   2. 密码只在**本会话首次编辑**时输一次，令牌存 sessionStorage；401 自动清令牌并重弹。
//   3. 派生指标不出现在表单里——它们是 SUM/SUM 现算，改了会被下次查询覆盖。
//   4. 判定与渲染分离：差量、错误文案、可编辑列都走 opsDaily.ts 纯函数并写 node 断言。
//   5. ⛔ 业务组件不直写 el-* 标签：对话框与数值输入用收敛层 AppDialog / AppNumberInput。
import { computed, reactive, ref, watch } from "vue";
import { AppDialog, AppNumberInput } from "./ui";
import {
  authOpsDaily,
  clearOpsToken,
  createOpsDailyRow,
  deleteOpsDailyRow,
  getOpsToken,
  getOpsTokenTtl,
  setOpsToken,
  updateOpsDailyRow,
} from "../api";
import {
  classifyOpsWriteError,
  diffMetrics,
  editableMetrics,
  formatOpsTokenTtl,
  type OpsDailyRow,
  type OpsMetric,
  type OpsWritePayload,
  type OpsWriteResult,
} from "../modules/opsDaily";

const props = defineProps<{
  /** 显隐（由父组件控制） */
  modelValue: boolean;
  /** 编辑已有行 / 新增一行 */
  mode: "edit" | "create";
  /** 编辑目标；create 时为 null */
  row: OpsDailyRow | null;
  /** 指标字典（列的唯一来源，⛔ 不硬编码列数） */
  metrics: OpsMetric[];
  /** 可选店铺 / 类型（来自 /meta，不写死 self/pop） */
  shops: string[];
  shopTypes: string[];
  /** 打开弹层那一刻的全局变更号，提交时回传做乐观锁 */
  baseRevision: number;
}>();

const emit = defineEmits<{
  (e: "update:modelValue", v: boolean): void;
  (e: "success", result: OpsWriteResult, action: string): void;
  (e: "conflict"): void;
}>();

const visible = computed<boolean>({
  get: () => props.modelValue,
  set: (v) => emit("update:modelValue", v),
});

const authed = ref(false);
const password = ref("");
const busy = ref(false);
const errorText = ref("");
const confirmDelete = ref(false);
/** 服务端本次签发的令牌有效期（秒），仅用于界面回显；⛔ 不参与任何权限判定。 */
const tokenTtl = ref<number | null>(getOpsTokenTtl());
const ttlText = computed(() => formatOpsTokenTtl(tokenTtl.value));

interface Identity {
  date: string;
  shop: string;
  shop_type: string;
}
const identity = reactive<Identity>({ date: "", shop: "", shop_type: "" });
/** 打开弹层时的原值，用于求差量。 */
const initial = ref<Record<string, number | null>>({});
/** 表单当前值：undefined=没碰过，null=用户显式清空，number=新值。 */
const draft = reactive<Record<string, number | null | undefined>>({});

const atomic = computed(() => editableMetrics(props.metrics));
const isCreate = computed(() => props.mode === "create");
/** 老服务不下发 id ⇒ 无法按主键定位，降级为只读并给明确提示。 */
const canEdit = computed(() => isCreate.value || props.row?.id != null);
const dialogTitle = computed(() => (isCreate.value ? "新增一行运营数据" : "编辑运营数据"));

/** 每次打开都重新初始化：避免上一次未保存的输入串到下一行。 */
watch(
  () => props.modelValue,
  (open) => {
    if (!open) return;
    errorText.value = "";
    password.value = "";
    confirmDelete.value = false;
    authed.value = Boolean(getOpsToken());
    tokenTtl.value = getOpsTokenTtl();
    for (const key of Object.keys(draft)) delete draft[key];

    if (isCreate.value) {
      identity.date = "";
      identity.shop = "";
      identity.shop_type = props.shopTypes[0] ?? "";
      initial.value = {};
      return;
    }
    const row = props.row;
    identity.date = row?.date ?? "";
    identity.shop = row?.shop ?? "";
    identity.shop_type = row?.shop_type ?? "";
    const base: Record<string, number | null> = {};
    for (const m of atomic.value) {
      const v = row?.values?.[m.metric_key];
      base[m.metric_key] = v ?? null;
      draft[m.metric_key] = v ?? undefined;
    }
    initial.value = base;
  },
);

/**
 * 数值控件回调：把「清空」显式记成 null，与「没碰过」的 undefined 区分开。
 * 这样 diffMetrics 才能把置空作为一次真实提交，而不是静默忽略。
 */
function onMetricChange(key: string, value: number | undefined): void {
  draft[key] = value === undefined ? null : value;
  errorText.value = "";
}

async function onAuth(): Promise<void> {
  if (busy.value || !password.value) return;
  busy.value = true;
  errorText.value = "";
  try {
    const result = await authOpsDaily(password.value);
    setOpsToken(result.token, result.ttl_seconds);
    tokenTtl.value = result.ttl_seconds;
    authed.value = true;
    password.value = "";
  } catch (e) {
    errorText.value = classifyOpsWriteError(e);
  } finally {
    busy.value = false;
  }
}

/** 统一的写失败处理：401 退回密码门，409 冲突通知父组件刷新 revision。 */
function handleWriteError(e: unknown): void {
  const raw = e instanceof Error ? e.message : "";
  if (raw.trim().startsWith("401")) {
    clearOpsToken();
    tokenTtl.value = null;
    authed.value = false;
  }
  if (raw.trim().startsWith("409") && raw.includes("已被他人更新")) {
    emit("conflict");
  }
  errorText.value = classifyOpsWriteError(e);
}

async function onSave(): Promise<void> {
  if (busy.value || !canEdit.value) return;
  const changes = diffMetrics(initial.value, draft);
  if (!isCreate.value && !Object.keys(changes).length) {
    errorText.value = "没有修改任何指标，无需保存";
    return;
  }
  if (isCreate.value && (!identity.date || !identity.shop || !identity.shop_type)) {
    errorText.value = "日期、店铺、类型都要填";
    return;
  }
  busy.value = true;
  errorText.value = "";
  try {
    const payload: OpsWritePayload = {
      metrics: changes,
      base_revision: props.baseRevision,
    };
    if (isCreate.value) {
      payload.date = identity.date;
      payload.shop = identity.shop;
      payload.shop_type = identity.shop_type;
    }
    const result = isCreate.value
      ? await createOpsDailyRow(payload)
      : await updateOpsDailyRow(props.row!.id!, payload);
    emit("success", result, isCreate.value ? "已新增" : "已保存");
    visible.value = false;
  } catch (e) {
    handleWriteError(e);
  } finally {
    busy.value = false;
  }
}

async function onDelete(): Promise<void> {
  if (busy.value || !props.row?.id) return;
  // 二次确认：删除是真删（虽写墓碑可防止导入复活），不做成一次点击的误操作。
  if (!confirmDelete.value) {
    confirmDelete.value = true;
    return;
  }
  busy.value = true;
  errorText.value = "";
  try {
    const result = await deleteOpsDailyRow(props.row.id, props.baseRevision);
    emit("success", result, "已删除");
    visible.value = false;
  } catch (e) {
    handleWriteError(e);
  } finally {
    busy.value = false;
    confirmDelete.value = false;
  }
}
</script>

<template>
  <AppDialog
    v-model="visible"
    :title="dialogTitle"
    :width="660"
    close-testid="ops-editor-close"
  >
    <!-- 密码门：本会话首次编辑才出现 -->
    <div v-if="!authed" class="ed-auth" data-testid="ops-editor-auth">
      <p class="ed-lead">本次会话首次编辑需要验证一次密码，之后自动带上写权限。</p>
      <div class="ed-auth-row">
        <input
          v-model="password"
          type="password"
          class="ed-input"
          placeholder="写操作密码"
          autocomplete="off"
          data-testid="ops-editor-password"
          @keyup.enter="onAuth"
        />
        <button class="ed-btn ed-btn-primary" type="button" :disabled="busy" @click="onAuth">
          {{ busy ? "验证中…" : "验证" }}
        </button>
      </div>
      <p v-if="errorText" class="ed-error" role="alert">{{ errorText }}</p>
      <p class="ed-hint">
        密码由服务端的本地配置文件提供，不会存进浏览器；验证一次后在有效期内不用重复输入
        （时长由服务端配置）。仅当前标签页有效，关闭或换标签页需重新输入。
      </p>
    </div>

    <div v-else data-testid="ops-editor-form">
      <p v-if="!canEdit" class="ed-warn">
        当前服务未下发行 id，无法定位要修改的记录，编辑已禁用。请升级后端服务后重试。
      </p>

      <div class="ed-identity">
        <label class="ed-field">
          <span>日期</span>
          <input
            v-model="identity.date"
            type="date"
            class="ed-input"
            :disabled="!isCreate"
            data-testid="ops-editor-date"
          />
        </label>
        <label class="ed-field">
          <span>店铺</span>
          <input
            v-model="identity.shop"
            type="text"
            class="ed-input"
            :disabled="!isCreate"
            :list="isCreate ? 'ops-editor-shops' : undefined"
            placeholder="店铺名"
            data-testid="ops-editor-shop"
          />
          <datalist v-if="isCreate" id="ops-editor-shops">
            <option v-for="s in shops" :key="s" :value="s" />
          </datalist>
        </label>
        <label class="ed-field">
          <span>类型</span>
          <select
            v-model="identity.shop_type"
            class="ed-input"
            :disabled="!isCreate"
            data-testid="ops-editor-type"
          >
            <option v-for="t in shopTypes" :key="t" :value="t">{{ t }}</option>
          </select>
        </label>
      </div>

      <div class="ed-grid">
        <label v-for="m in atomic" :key="m.metric_key" class="ed-metric">
          <span class="ed-metric-name">{{ m.cn_name }}<small v-if="m.unit">（{{ m.unit }}）</small></span>
          <AppNumberInput
            :model-value="draft[m.metric_key] ?? undefined"
            :step="0.01"
            :width="130"
            :disabled="!canEdit"
            placeholder="--"
            @update:model-value="(v) => onMetricChange(m.metric_key, v)"
          />
        </label>
      </div>

      <p v-if="tokenTtl !== null" class="ed-hint">
        本次验证有效 {{ ttlText }}（仅当前标签页；关闭或换标签页需重新输入）。
      </p>
      <p class="ed-hint">
        只显示 {{ atomic.length }} 个原子指标；转化率、客单价等派生指标由公式现算，不能编辑。
        留空表示置为缺失（显示为 --），与 0 不同。
      </p>
      <p v-if="errorText" class="ed-error" role="alert">{{ errorText }}</p>

      <div class="ed-actions">
        <button
          v-if="!isCreate"
          class="ed-btn ed-btn-danger"
          type="button"
          :disabled="busy || !canEdit"
          data-testid="ops-editor-delete"
          @click="onDelete"
        >
          {{ confirmDelete ? "再点一次确认删除" : "删除此行" }}
        </button>
        <span class="ed-spacer" />
        <button class="ed-btn" type="button" :disabled="busy" @click="visible = false">取消</button>
        <button
          class="ed-btn ed-btn-primary"
          type="button"
          :disabled="busy || !canEdit"
          data-testid="ops-editor-save"
          @click="onSave"
        >
          {{ busy ? "提交中…" : "保存" }}
        </button>
      </div>
    </div>
  </AppDialog>
</template>

<style scoped>
/* 全部走设计令牌（ai-rules §3）：⛔ 不手写浅灰、⛔ 不拿文字令牌当边框。 */
.ed-lead { margin: 0 0 12px; font-size: calc(13px * var(--font-scale)); color: var(--color-text-2); }
.ed-hint { margin: 10px 0 0; font-size: calc(12px * var(--font-scale)); color: var(--color-text-5); line-height: 1.7; }
.ed-error {
  margin: 10px 0 0;
  padding: 8px 10px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-danger-ink);
  background: var(--color-danger-tint);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-sm);
}
.ed-warn {
  margin: 0 0 12px;
  padding: 8px 10px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-danger-ink);
  background: var(--color-danger-tint);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-sm);
}
.ed-auth-row { display: flex; gap: 8px; align-items: center; }
.ed-identity { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; }
.ed-field { display: flex; flex-direction: column; gap: 5px; font-size: calc(12px * var(--font-scale)); color: var(--color-text-5); min-width: 0; }
.ed-input {
  min-width: 150px;
  padding: 6px 9px;
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text);
  background: var(--color-surface);
  border: 1px solid var(--color-border-3);
  border-radius: var(--radius-sm);
  outline: none;
}
.ed-input:disabled { opacity: .65; }
.ed-input:focus-visible, .ed-btn:focus-visible { outline: 2px solid var(--color-brand); outline-offset: 2px; }
.ed-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px 14px;
  max-height: 46vh;
  overflow-y: auto;
  padding: 12px;
  background: var(--color-surface-2);
  border: 1px solid var(--color-border-2);
  border-radius: var(--radius-md);
}
.ed-metric { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; }
.ed-metric-name { font-size: calc(12.5px * var(--font-scale)); color: var(--color-text-2); white-space: nowrap; }
.ed-metric-name small { color: var(--color-text-5); }
.ed-actions { display: flex; align-items: center; gap: 8px; margin-top: 14px; }
.ed-spacer { flex: 1; }
.ed-btn {
  padding: 7px 14px;
  font-size: calc(12.5px * var(--font-scale));
  color: var(--color-text-2);
  background: var(--color-surface);
  border: 1px solid var(--color-border-3);
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
}
.ed-btn:hover:not(:disabled) { background: var(--color-surface-2); }
.ed-btn:disabled { opacity: .5; cursor: not-allowed; }
.ed-btn-primary { color: #fff; background: var(--color-brand); border-color: var(--color-brand); }
.ed-btn-primary:hover:not(:disabled) { background: var(--color-brand-dark); }
.ed-btn-danger { color: var(--color-danger-ink); border-color: var(--color-border-2); }
</style>
