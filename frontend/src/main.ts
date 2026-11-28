// 应用入口：装配 Vue 应用、Pinia 状态、路由后挂载到 #app。
//
// 装配顺序是**有讲究**的：必须先 use(createPinia()) 再 use(router)。
// 原因：router.ts 的全局前置守卫 beforeEach 里会调用 useUiStore() 来点亮加载遮罩，
// 而 useUiStore() 依赖已装配的 Pinia 实例；若 Pinia 晚于 router 安装，
// 首次导航触发守卫时就会报 "getActivePinia was called with no active Pinia"。
import { createApp } from "vue";
import { createPinia } from "pinia";
import App from "./App.vue";
import { router } from "./router";
import { readStoredScale } from "./stores/uiPrefs";
import { fetchAuthStatus, installSessionFetch } from "./auth";
import "./style.css";
// Element Plus：按需引入，只注册 components/ui/ 收敛层实际用到的组件。
// 为什么按需而非全量：全量注册会把整个 EP 打进产物，而本项目只用到
// 按钮 / 标签 / 下拉 / 数字输入 / 复选框 / 日期区间等少数几个。
// 收敛边界见 docs/adr/0020-tech-stack-layered-verdict.md 与 components/ui/index.ts。
import {
  ElButton,
  ElCheckbox,
  ElConfigProvider,
  ElDatePicker,
  ElDialog,
  ElInputNumber,
  ElOption,
  ElOptionGroup,
  ElSelect,
  ElTag,
} from "element-plus";
import zhCn from "element-plus/es/locale/lang/zh-cn";
import "element-plus/es/components/button/style/css";
import "element-plus/es/components/checkbox/style/css";
import "element-plus/es/components/config-provider/style/css";
import "element-plus/es/components/date-picker/style/css";
import "element-plus/es/components/dialog/style/css";
import "element-plus/es/components/input-number/style/css";
import "element-plus/es/components/option/style/css";
import "element-plus/es/components/option-group/style/css";
import "element-plus/es/components/select/style/css";
import "element-plus/es/components/tag/style/css";

// 挂载前把缩放系数写进 CSS 变量：首屏即按用户上次选的档位渲染，
// 避免先按标准档（--font-scale:1）出字、挂载后再跳档导致的闪烁。
document.documentElement.style.setProperty("--font-scale", String(readStoredScale()));

// 整站登录门装配：
// 1. 先装 fetch 包装（所有 /api/* 自动带会话令牌，401 自动跳登录）；
// 2. 异步查一次 /auth/status，设置门控标志供路由守卫同步读取；
// 3. 再挂载应用。⚠️ 必须先查 status 再挂载，否则首屏导航会在门控标志就绪前放行，
//    用户会看到一闪而过的受保护页面（守卫读到的还是默认 false）。
installSessionFetch();

void fetchAuthStatus().finally(() => {
  createApp(App)
    .use(createPinia())
    .use(router)
  // Element Plus 全局注册：与 components/ui/ 的语义包装一一对应。
  // 漏注册的后果不是构建报错，而是运行时渲染成未知元素（AppNumberInput
  // 曾因漏注册 ElInputNumber 而静默失效）；verify:ep 现在会把这条断言化。
  // 中文语言包必须挂在 ElConfigProvider 上，见 App.vue。
  .component("ElButton", ElButton)
  .component("ElCheckbox", ElCheckbox)
  .component("ElConfigProvider", ElConfigProvider)
  .component("ElDatePicker", ElDatePicker)
  .component("ElDialog", ElDialog)
  .component("ElInputNumber", ElInputNumber)
  .component("ElOption", ElOption)
  .component("ElOptionGroup", ElOptionGroup)
  .component("ElSelect", ElSelect)
    .component("ElTag", ElTag)
    .mount("#app");
});
