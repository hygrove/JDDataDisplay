<script setup lang="ts">
// 整体布局：左侧导航（模块 + 店铺切换），右侧主业务区。
import { computed, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import zhCn from "element-plus/es/locale/lang/zh-cn";
import { useModuleStore } from "./stores/module";
import { useUiStore } from "./stores/ui";
import { fetchManifest } from "./api";
import SettingsControl from "./components/SettingsControl.vue";
import ChatPanel from "./components/chat/ChatPanel.vue";
import NavIcon from "./components/NavIcon.vue";

const store = useModuleStore();
const ui = useUiStore();
const route = useRoute();
const router = useRouter();

onMounted(async () => {
  if (!store.manifest) {
    try {
      store.manifest = await fetchManifest();
      // ⚠️ 必须先等首次路由解析完成（router.isReady）再判断「是否在首页」：
      // InventoryView / SpuAnalysisView 都是懒加载 chunk，下载+解析期间
      // route.path 仍是初始 "/"；不等待就会把 /inventory 这类深链接
      // 误判成首页并劫持到第一个模块（实测截图复现过）。
      await router.isReady();
      // 首页自动跳到第一个模块
      if (route.path === "/" && store.manifest.modules.length) {
        router.replace(`/module/${store.manifest.modules[0].module_id}`);
      }
    } catch (e) {
      store.error = String(e);
    }
  }
});

/**
 * 侧边栏「店铺」列表。
 *
 * @remarks
 * 刻意**从路由上的 moduleId 查 manifest**，而不是用 store.currentModule：
 * 单品分析页不调用 store.init()，且离开模块页时 store.reset() 会清空 moduleId，
 * 依赖 store 会让分析页的店铺列表凭空消失。按路由自查 manifest 最稳。
 *
 * @returns {string[]} 当前模块的店铺名数组；manifest 未加载或模块不存在时为空数组。
 * @example
 * ```ts
 * shops.value; // ["钻芯旗舰店", "卡求旗舰店"]
 * ```
 */
const shops = computed(
  () => store.manifest?.modules.find((m) => m.module_id === route.params.moduleId)?.shops ?? [],
);

/**
 * 当前高亮的店铺。
 *
 * @remarks
 * 两个页面的「当前店铺」来源不同：
 * - 单品分析页以 URL 上的 query.shop 为准（可分享、可刷新保持）；
 * - 模块列表页以 store.shop（用户筛选状态）为准。
 *
 * @returns {string} 店铺名；空串表示「全部店铺」。
 * @example
 * ```ts
 * activeShop.value; // "" 或 "钻芯旗舰店"
 * ```
 */
const activeShop = computed(() =>
  route.name === "spu-analysis" ? ((route.query.shop as string) || "") : store.shop,
);

/**
 * 点击侧边栏店铺：按当前所在页面走不同行为。
 *
 * @remarks
 * 在单品分析页点店铺时**不能**只改 store.shop——分析页不读 store.shop，
 * 改了也看不到效果。所以这里跳转回模块页并把店铺带在 query 上，行为符合直觉。
 *
 * @param {string} shop - 目标店铺名；传空串表示「全部店铺」。
 * @returns {void} 无返回值。
 * @example
 * ```ts
 * onShopClick("钻芯旗舰店"); // 列表页：筛选该店；分析页：跳回列表页并带上 shop
 * onShopClick("");           // 切回全部店铺
 * ```
 */
function onShopClick(shop: string) {
  if (route.name === "spu-analysis") {
    // 分析页 -> 跳回模块列表页，店铺通过 query 传递（空店铺时不带 shop 参数）
    void router.push({
      name: "module",
      params: { moduleId: route.params.moduleId as string },
      query: shop ? { shop } : {},
    });
  } else {
    // 列表页 -> 直接切换筛选（store 内部会触发重新拉数据）
    store.setShop(shop);
  }
}

/**
 * 业务模块 -> 导航图标名。
 *
 * @remarks
 * 图标名与 NavIcon.vue 的 ICONS 字典 key 对应；未登记的 module_id
 * 回落到 "grid"（网格），保证以后新增模块不会出现空图标位。
 *
 * @param {string} moduleId - 模块标识（manifest 里的 module_id）。
 * @returns {string} NavIcon 可识别的图标名。
 * @example
 * ```ts
 * iconForModule("pop_spu_detail"); // "tag"
 * iconForModule("新模块");           // "grid"
 * ```
 */
function iconForModule(moduleId: string): string {
  const ICON_BY_MODULE: Record<string, string> = { pop_spu_detail: "tag" };
  return ICON_BY_MODULE[moduleId] ?? "grid";
}
</script>

<template>
  <!-- Element Plus 全局配置：提供中文语言包（分页「共 N 条」、日期选择器的
       「月/日/年」等文案）。组件是全局注册的，但 locale 必须由
       ElConfigProvider 提供——不包这一层，EP 组件会显示英文。 -->
  <el-config-provider :locale="zhCn">
  <!-- 登录页全屏（方案 A）：登录路由不套 .layout，侧栏 / 设置入口 / AI 悬浮助手
       全部不渲染，避免未登录时还能看到左侧导航（「全新页」而非共用页）。 -->
  <router-view v-if="route.name === 'login'" />
  <template v-else>
  <div class="layout" data-testid="app-shell">
    <aside class="sider" data-testid="app-sider">
      <div class="logo">
        <svg class="logo-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="M7 14l3-3 3 3 4-5"/></svg>
        <span>JD 数据平台</span>
      </div>

      <div class="nav-section">
        <div class="nav-title">
          <span class="nav-title-ico nav-title-ico--blue"><NavIcon name="box" :size="12" /></span>
          <span>库存</span>
        </div>
        <router-link
          class="nav-item"
          :class="{ active: route.path === '/inventory' }"
          to="/inventory"
        >
          <span class="nav-item-ico"><NavIcon name="box" /></span>
          <span class="nav-item-label">库存管理</span>
        </router-link>
      </div>

      <div class="nav-section" data-testid="app-nav-modules">
        <div class="nav-title">
          <span class="nav-title-ico nav-title-ico--red"><NavIcon name="grid" :size="12" /></span>
          <span>业务模块</span>
        </div>
        <router-link
          v-for="m in store.manifest?.modules ?? []"
          :key="m.module_id"
          class="nav-item"
          :class="{ active: route.params.moduleId === m.module_id }"
          :to="`/module/${m.module_id}`"
        >
          <span class="nav-item-ico"><NavIcon :name="iconForModule(m.module_id)" /></span>
          <span class="nav-item-label">{{ m.title }}</span>
        </router-link>
        <!-- 店铺运营数据：独立路由，不进 manifest v-for。
             ⛔ 不能放到下面的「店铺」分组：那一组带 v-if="route.params.moduleId"，
             独立路由没有 moduleId 参数，整组不会渲染。 -->
        <router-link
          class="nav-item"
          :class="{ active: route.path === '/ops-daily' }"
          to="/ops-daily"
          data-testid="app-nav-ops-daily"
        >
          <span class="nav-item-ico"><NavIcon name="bar-chart" /></span>
          <span class="nav-item-label">店铺运营数据</span>
        </router-link>
        <!-- 刷单数据：与「店铺运营数据」同样三重隔离（不进 manifest、不落
             /module/:moduleId），所以也必须放在本节而不是「店铺」分组。 -->
        <router-link
          class="nav-item"
          :class="{ active: route.path === '/brush-order' }"
          to="/brush-order"
          data-testid="app-nav-brush-order"
        >
          <span class="nav-item-ico"><NavIcon name="file-text" /></span>
          <span class="nav-item-label">刷单数据</span>
        </router-link>
      </div>

      <div v-if="route.params.moduleId" class="nav-section grow" data-testid="app-nav-shops">
        <div class="nav-title">
          <span class="nav-title-ico nav-title-ico--amber"><NavIcon name="store" :size="12" /></span>
          <span>店铺</span>
        </div>
        <a
          class="nav-item"
          :class="{ active: activeShop === '' }"
          @click="onShopClick('')"
        >
          <span class="nav-item-ico"><NavIcon name="grid" /></span>
          <span class="nav-item-label">全部店铺</span>
        </a>
        <a
          v-for="s in shops"
          :key="s"
          class="nav-item"
          :class="{ active: activeShop === s }"
          @click="onShopClick(s)"
        >
          <span class="nav-item-ico"><NavIcon name="store" /></span>
          <span class="nav-item-label">{{ s }}</span>
        </a>
      </div>

      <!-- 设置入口：侧栏底部独立一行（方案①）。
           放在 logo 行内会挤压「JD 数据平台」文字，故独立成行。
           margin-top:auto 把它推到底部，即使上方导航变长也始终贴底。 -->
      <div class="sider-actions">
        <SettingsControl />
      </div>

      <img class="sider-watermark" src="/navbar-background.svg" alt="" />
    </aside>

    <main class="main" data-testid="app-main">
      <router-view />
    </main>
  </div>

  <!-- AI 对话悬浮面板（全局组件，右上角气泡入口；与路由无关，任何页面可用） -->
  <ChatPanel />
  </template>

  <!-- 路由级加载遮罩：跳转到懒加载页面（单品分析/库存/运营/刷单等）时路由一开始即亮起，
       覆盖 chunk 下载+解析的等待；组件挂载后由目标视图复位（交棒页面自身遮罩）。
       ⚠️ 刻意放在 v-else 之外：登录成功跳库存页时 route 尚未切到 inventory，
       若收进 v-else，这段遮罩在登录跳转期间就永远亮不起来。 -->
  <div v-if="ui.navigating" class="nav-loading" data-testid="app-loading-overlay">
    <div class="nl-spinner"></div>
    <div class="nl-text">{{ ui.loadingText }}</div>
  </div>
  </el-config-provider>
</template>

<style scoped>
.layout {
  display: flex;
  height: 100vh;
  background: var(--color-bg);
}
.sider {
  width: 216px;
  flex: none;
  background: var(--color-surface);
  border-right: 1px solid var(--color-border);
  display: flex;
  flex-direction: column;
  padding: 16px 12px;
  box-sizing: border-box;
  position: relative;
  overflow: hidden;
}
/* 导航文字在插画水印之上，保证可读 */
.sider > *:not(.sider-watermark) {
  position: relative;
  z-index: 1;
}
/* 右下角插画水印（风格 D）：大尺寸、低透明度铺底，不干扰导航 */
.sider-watermark {
  position: absolute;
  right: -16px;
  bottom: 0;
  width: 184px;
  opacity: 0.2;
  pointer-events: none;
  z-index: 0;
}
/* ---------- 路由级加载遮罩（跳转单品分析页时立即出现）---------- */
.nav-loading {
  position: fixed;
  inset: 0;
  z-index: 300;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  background: rgba(255, 255, 255, 0.62);
  backdrop-filter: blur(1.5px);
  -webkit-backdrop-filter: blur(1.5px);
}
.nl-spinner {
  width: 44px;
  height: 44px;
  border: 4px solid var(--color-brand-border-2);
  border-top-color: var(--color-brand);
  border-radius: var(--radius-circle);
  animation: nl-spin 0.8s linear infinite;
}
@keyframes nl-spin {
  to { transform: rotate(360deg); }
}
.nl-text {
  font-size: calc(14px * var(--font-scale));
  color: var(--color-text-3);
  letter-spacing: 0.5px;
}
.logo {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(17px * var(--font-scale));
  font-weight: 700;
  color: var(--color-brand);
  padding: 4px 10px 16px;
}
.logo-ico {
  width: 22px;
  height: 22px;
  flex: none;
}
.nav-section {
  margin-bottom: 18px;
}
.nav-section.grow {
  flex: 1;
  overflow: auto;
}
.nav-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: calc(12px * var(--font-scale));
  color: var(--color-text-5);
  padding: 0 10px 8px;
}
/* 分组标题前的语义色图标芯片（20px）：蓝=库存、红=业务、琥珀=店铺。
   底色与文字色成对取自现有令牌（shop-self / brand / shop-pop），
   不新增全局色，避免动 style.css 的令牌层和 verify:tokens 闸门。 */
.nav-title-ico {
  width: 20px;
  height: 20px;
  flex: none;
  border-radius: 5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.nav-title-ico--blue {
  background: var(--color-shop-self-bg);
  color: var(--color-shop-self-fg);
}
.nav-title-ico--red {
  background: var(--color-brand-tint);
  color: var(--color-brand);
}
.nav-title-ico--amber {
  background: var(--color-shop-pop-bg);
  color: var(--color-shop-pop-fg);
}
.nav-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
  border-radius: var(--radius-md);
  font-size: calc(14px * var(--font-scale));
  color: var(--color-text-2);
  text-decoration: none;
  cursor: pointer;
  margin-bottom: 2px;
  /* 侧栏 216px 是死宽度：字号放大（--font-scale>1）时文字不许换行，
     否则导航会自己长高、把底部设置按钮挤出去。 */
  white-space: nowrap;
  overflow: hidden;
}
/* 菜单项前的图标芯片（26px）：默认中性灰底，激活时红底白图标。 */
.nav-item-ico {
  width: 26px;
  height: 26px;
  flex: none;
  border-radius: 7px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--color-surface-2);
  color: var(--color-text-4);
}
/* 文字标签：占满剩余宽度，过长截断（overflow 已在 .nav-item 上声明）。 */
.nav-item-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.nav-item:hover {
  background: var(--color-surface-2);
}
/* 悬停时图标芯片提亮成白，避免与行 hover 底色（surface-2）糊成一团。 */
.nav-item:hover .nav-item-ico {
  background: var(--color-surface);
}
.nav-item.active {
  background: var(--color-brand-tint);
  color: var(--color-brand);
  font-weight: 600;
}
.nav-item.active .nav-item-ico {
  background: var(--color-brand);
  color: #fff;
}
/* 激活项行尾的红色状态点（4px）：::after 作为最后一个 flex 项，
   margin-left:auto 顶到行尾，与左侧图标芯片形成「起止」呼应。 */
.nav-item.active::after {
  content: "";
  width: 4px;
  height: 4px;
  flex: none;
  margin-left: auto;
  border-radius: 50%;
  background: var(--color-brand);
}
/* 设置入口容器：贴侧栏底部（logo 行内放不下，见 .sider-actions 注释） */
.sider-actions {
  margin-top: auto;
  padding-top: 10px;
}
.main {
  flex: 1;
  overflow: auto;
  padding: 20px 24px;
  box-sizing: border-box;
  /* 右侧主展示区背景：用前端 public 下的白底图片铺底（构建时原样拷进 dist 根目录，
     运行时以 /white-background.jpg 访问）；左侧 .sider 保持纯白不变。
     center/cover 保证图片居中且铺满整个展示区、按比例缩放不变形。 */
  background: var(--color-surface) url("/white-background.jpg") center / cover no-repeat;
}
</style>
