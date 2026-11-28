import { createRouter, createWebHistory } from "vue-router";
import { useUiStore } from "./stores/ui";
import { getSessionToken } from "./auth";
import { isLoginGateActive } from "./modules/auth";

// 视图懒加载：首屏不加载非必要模块代码。
// 尤其 SpuAnalysisView 依赖 echarts（体积大），必须懒加载，否则会拖慢首屏。
const ModuleView = () => import("./views/ModuleView.vue");
const SpuAnalysisView = () => import("./views/SpuAnalysisView.vue");
// 库存管理模块：独立指标体系，单独懒加载，不拖慢首屏。
const InventoryView = () => import("./views/InventoryView.vue");
// 店铺运营数据：独立页（不在 manifest 模块体系内），同样懒加载成独立 chunk。
const OpsDailyView = () => import("./views/OpsDailyView.vue");
// 刷单数据：独立页（补单记录自成一套数据口径，不挂 manifest），懒加载独立 chunk。
const BrushOrderView = () => import("./views/BrushOrderView.vue");
// 登录页：首屏关键路径，同步引入（不懒加载），避免未登录时被懒加载 chunk 拖慢。
import LoginView from "./views/LoginView.vue";

// 首页空白占位（App.vue 会在拉到 manifest 后自动跳转到第一个模块）。
// ⚠️ 必须用 render 函数而不是 template 字符串：生产构建用的是 runtime-only 版本 Vue，
//    不含模板编译器，写 template 会在运行时报 "Component provided template option but
//    runtime compilation is not supported"。
const HomeBlank = { render: () => null };

/**
 * 全局路由实例（history 模式）。
 *
 * @remarks
 * 六条路由：
 * - `/` 首页空白占位，由 App.vue 拉到 manifest 后自动跳转到第一个模块；
 * - `/module/:moduleId` 模块页（SPU 明细）；
 * - `/module/:moduleId/spu/:spu` 单品分析页，可带 `?shop=xxx` 指定店铺；
 * - `/inventory` 库存管理（独立指标体系，不在 manifest 模块体系内）；
 * - `/ops-daily` 店铺运营数据（独立页，同样不在 manifest 模块体系内）；
 * - `/brush-order` 刷单数据（独立页，补单记录自成一套口径）。
 *
 * @example
 * ```ts
 * router.push({ name: "module", params: { moduleId: "pop_spu_detail" } });
 * router.push({ name: "spu-analysis", params: { moduleId: "pop_spu_detail", spu: "100123" } });
 * ```
 */
export const router = createRouter({
  history: createWebHistory(),
  routes: [
    // 登录页（公开）：服务端未配口令时由 LoginView 自动放行到目标页。
    { path: "/login", name: "login", component: LoginView },
    { path: "/", name: "home", component: HomeBlank },
    {
      path: "/module/:moduleId",
      name: "module",
      component: ModuleView,
      // props: true 让 :moduleId 直接作为 prop 传给组件，组件不必再用 route.params 取值
      props: true,
    },
    {
      // 单品分析页：/module/pop_spu_detail/spu/100xxxx?shop=xxx
      path: "/module/:moduleId/spu/:spu",
      name: "spu-analysis",
      component: SpuAnalysisView,
      props: true,
    },
    {
      // 库存管理模块（独立指标体系，不在 manifest 模块体系内）
      path: "/inventory",
      name: "inventory",
      component: InventoryView,
    },
    {
      // 店铺运营数据（独立页；不注册 modules/index.ts、不进 manifest v-for、
      // 不落入 /module/:moduleId，三重隔离避免影响单品明细与库存页）
      path: "/ops-daily",
      name: "ops-daily",
      component: OpsDailyView,
    },
    {
      // 刷单数据（独立页；不注册 modules/index.ts、不进 manifest v-for、
      // 不落入 /module/:moduleId —— 与 ops-daily 同样的三重隔离）
      path: "/brush-order",
      name: "brush-order",
      component: BrushOrderView,
    },
  ],
});

// 路由级加载遮罩：懒加载 chunk 的页面，点击跳转后要等 chunk 下载+解析，
// 这段时间内目标组件还没挂载、自身遮罩不会出现。这里在「跳转一开始」就亮起
// 全屏遮罩，组件挂载后再由目标视图 onMounted 把 navigating 复位（交棒给页面
// 自身的骨架屏 / 遮罩）：
// - spu-analysis：依赖 echarts 的大 chunk；
// - inventory：库存页 chunk + 首屏数据接口（meta + 三接口并发）；
// - ops-daily：新页 chunk + 首屏 meta / data 并发；
// - brush-order：刷单页 chunk + 首屏 meta / data 并发；
// - module：单品明细页（如 pop_spu_detail）chunk + init() 并行拉 manifest /
//   汇总 / 首屏行，期间只有一行「加载中…」小字，必须有遮罩兜住（2026-11-28）。
//
// ⚠️ 名单与「目标视图 onMounted 里有没有 setNavigating(false)」必须成对出现：
//    只加名单不复位 = 遮罩永久卡住；只复位不加名单 = 这里看似没事，其实遮罩
//    从来没亮过（漏掉本条的 brush-order 就是这个症状，页面不报错、只是白等一下）。
// ⚠️ useUiStore() 必须在导航发生的**运行时**调用（此时 Pinia 已装配），
//    不能放在模块顶层——模块顶层执行时机早于 Pinia 安装，会抛「no active Pinia」。
router.beforeEach((to) => {
  // 整站登录门：仅在后端配了登录口令时生效（门控标志由 main.ts 首屏 /auth/status 设定）。
  // 未配口令时本判定完全跳过，本地开发与现有验证脚本零影响。
  // ⚠️ 只拦「去登录页以外的路由且本地无令牌」；已在登录页时必须放行，否则死循环。
  if (
    isLoginGateActive() &&
    to.name !== "login" &&
    !getSessionToken()
  ) {
    const redirect = to.fullPath === "/" ? {} : { redirect: to.fullPath };
    return { name: "login", query: redirect };
  }

  // 只对懒加载 chunk 且首屏要拉数据的页面点亮：其它导航本来就很快，
  // 加遮罩反而会造成闪烁。
  // module 路由要排除 ?bare=1 诊断模式：诊断页 onMounted 提前 return、
  // 永远不会复位遮罩，点亮即卡死。
  const isLazyPage =
    to.name === "spu-analysis" ||
    to.name === "inventory" ||
    to.name === "ops-daily" ||
    to.name === "brush-order" ||
    to.name === "module";
  if (isLazyPage && !(to.name === "module" && to.query.bare !== undefined)) {
    useUiStore().setNavigating(true);
  }
});

// 兜底复位：路由解析失败（如 chunk 加载失败）时也要收起遮罩，
// 否则遮罩会永久卡住、页面再也无法操作
router.onError(() => {
  useUiStore().setNavigating(false);
});
