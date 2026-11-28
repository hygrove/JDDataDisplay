<script setup lang="ts">
// 登录页（方案一 · 极简口令卡片）：只输一个访问口令即进入后台。
//
// 设计原则：
// - 视觉全部走项目 Design Tokens（style.css :root），不写魔法色值（ai-rules §2）。
// - 按钮用 EP 收敛层 AppButton；口令框沿用项目原生 input 惯例
//   （BrushOrderView / OpsDailyEditor 均如此），便于浏览器密码管理器识别。
// - 判定全在 modules/auth.ts 与 auth.ts 纯函数，本视图只管渲染与交互。
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { AppButton } from "../components/ui";
import {
  fetchAuthStatus,
  getSessionToken,
  LoginError,
  postLogin,
  setSessionToken,
} from "../auth";
import {
  formatTtl,
  loginErrorText,
  parseLoginError,
  resolveRedirectTarget,
  type LoginErrorKind,
} from "../modules/auth";

const route = useRoute();
const router = useRouter();

const password = ref("");
const visible = ref(false);
const submitting = ref(false);
const errorKind = ref<LoginErrorKind | null>(null);
const checking = ref(true);
// 服务端未配口令时显示「无需登录」提示，但仍允许点进入（后端全放行）。
const loginRequired = ref(true);
const ttlText = ref("");

const errorText = computed(() => (errorKind.value ? loginErrorText(errorKind.value) : ""));

/** 首屏查登录状态：未配口令直接放行进后台，配了则停留登录页。 */
onMounted(async () => {
  const status = await fetchAuthStatus();
  loginRequired.value = status.login_required;
  ttlText.value = formatTtl(status.ttl_seconds > 0 ? status.ttl_seconds : null);
  if (status.login_required && getSessionToken()) {
    // 已有令牌：直接进入（令牌有效性由后续 API 请求兜底）
    router.replace(resolveRedirectTarget(route.query.redirect));
    return;
  }
  if (!status.login_required) {
    // 未上锁：直接放行到目标页，用户无感
    router.replace(resolveRedirectTarget(route.query.redirect));
    return;
  }
  checking.value = false;
});

/** 提交口令：成功存令牌并回跳；失败按 status 分类显示文案。 */
async function submit(): Promise<void> {
  if (submitting.value || !password.value.trim()) return;
  submitting.value = true;
  errorKind.value = null;
  try {
    const res = await postLogin(password.value);
    setSessionToken(res.token, res.ttl_seconds);
    router.replace(resolveRedirectTarget(route.query.redirect));
  } catch (e) {
    errorKind.value = parseLoginError(e instanceof LoginError ? e.status : 0);
  } finally {
    submitting.value = false;
  }
}

/** 口令框回车提交。 */
function onKeydown(e: KeyboardEvent): void {
  if (e.key === "Enter") void submit();
}
</script>

<template>
  <div class="login-page" data-testid="login-page">
    <form class="card" @submit.prevent="submit">
      <div class="brand">
        <span class="brand-mark">JD</span>
        <span class="brand-name">数据中心</span>
      </div>

      <template v-if="checking">
        <div class="checking" data-testid="login-checking">正在检查登录状态…</div>
      </template>
      <template v-else-if="!loginRequired">
        <div class="title">无需登录</div>
        <div class="subtitle">服务端未配置访问口令，可直接进入后台</div>
        <AppButton type="primary" class="submit" data-testid="login-enter-open" @click="router.replace(resolveRedirectTarget(route.query.redirect))">
          进入后台
        </AppButton>
      </template>
      <template v-else>
        <div class="title">欢迎回来</div>
        <div class="subtitle">请输入访问口令以进入后台查看数据</div>

        <label class="field-label" for="login-password">访问口令</label>
        <div class="pwd-row">
          <input
            id="login-password"
            v-model="password"
            :type="visible ? 'text' : 'password'"
            class="pwd-input"
            placeholder="请输入访问口令"
            autocomplete="current-password"
            data-testid="login-password"
            @keydown="onKeydown"
          />
          <button type="button" class="toggle-btn" data-testid="login-toggle" @click="visible = !visible">
            {{ visible ? "隐藏" : "显示" }}
          </button>
        </div>

        <div v-if="errorText" class="error" role="alert" data-testid="login-error">{{ errorText }}</div>

        <div class="options">
          <span class="ttl-hint" v-if="ttlText">有效期 {{ ttlText }}</span>
        </div>

        <AppButton type="primary" class="submit" :disabled="submitting || !password.trim()" data-testid="login-submit" @click="submit">
          {{ submitting ? "验证中…" : "进入后台" }}
        </AppButton>

        <div class="footnote">仅限授权人员访问 · 连续错误不会锁定，请谨慎保管口令</div>
      </template>
    </form>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: calc(24px * var(--font-scale));
  box-sizing: border-box;
  background: var(--color-bg);
}
.card {
  width: 100%;
  max-width: 360px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: calc(28px * var(--font-scale));
  box-sizing: border-box;
  box-shadow: var(--shadow-sticky);
}
.brand {
  display: flex;
  align-items: center;
  gap: calc(10px * var(--font-scale));
  margin-bottom: calc(22px * var(--font-scale));
}
.brand-mark {
  width: calc(36px * var(--font-scale));
  height: calc(36px * var(--font-scale));
  flex: none;
  border-radius: var(--radius-md);
  background: var(--color-brand-tint);
  color: var(--color-brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: calc(14px * var(--font-scale));
}
.brand-name {
  font-size: calc(16px * var(--font-scale));
  font-weight: 700;
  color: var(--color-text-strong);
}
.title {
  font-size: calc(17px * var(--font-scale));
  font-weight: 600;
  color: var(--color-text-strong);
  margin-bottom: calc(4px * var(--font-scale));
}
.subtitle {
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-5);
  line-height: 1.6;
  margin-bottom: calc(20px * var(--font-scale));
}
.checking {
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-5);
  padding: calc(16px * var(--font-scale)) 0;
}
.field-label {
  display: block;
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-2);
  margin-bottom: calc(6px * var(--font-scale));
}
.pwd-row {
  display: flex;
  gap: calc(8px * var(--font-scale));
  margin-bottom: calc(12px * var(--font-scale));
}
.pwd-input {
  flex: 1;
  min-width: 0;
  height: calc(36px * var(--font-scale));
  padding: 0 calc(10px * var(--font-scale));
  border: 1px solid var(--color-border-3);
  border-radius: var(--radius-md);
  font-size: calc(13px * var(--font-scale));
  color: var(--color-text-strong);
  background: var(--color-surface);
  box-sizing: border-box;
  outline: none;
}
.pwd-input:focus {
  border-color: var(--color-brand);
}
.pwd-input::placeholder {
  color: var(--color-text-6);
}
.toggle-btn {
  flex: none;
  padding: 0 calc(10px * var(--font-scale));
  height: calc(36px * var(--font-scale));
  border: 1px solid var(--color-border-3);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text-3);
  font-size: calc(13px * var(--font-scale));
  cursor: pointer;
}
.toggle-btn:hover {
  background: var(--color-surface-2);
}
.error {
  background: var(--color-danger-tint);
  border: 1px solid var(--color-danger-2);
  border-radius: var(--radius-md);
  padding: calc(8px * var(--font-scale)) calc(10px * var(--font-scale));
  font-size: calc(12px * var(--font-scale));
  color: var(--color-danger-ink);
  line-height: 1.5;
  margin-bottom: calc(12px * var(--font-scale));
}
.options {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: calc(8px * var(--font-scale));
  margin-bottom: calc(18px * var(--font-scale));
  flex-wrap: wrap;
}
.ttl-hint {
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
}
.submit {
  width: 100%;
}
.footnote {
  margin-top: calc(16px * var(--font-scale));
  text-align: center;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  line-height: 1.6;
}
</style>
