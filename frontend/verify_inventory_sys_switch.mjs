// 库存页「自营库存 / POP 库存」切换的真浏览器回归。
//
// 守的是什么（对应用户的真实症状）：
//   用户从 POP 库存页切回自营库存页后，**自营页只剩骨架屏、没有数据**。
//   根因在「组件挂载生命周期」与「子视图切换方式」不匹配——本脚本把它钉死成红灯。
//
// 运行前提：
//   1. 生产服务在 8000（FastAPI 托管 frontend/dist；前端改动只需 npm run build，
//      ⚠️ 托盘服务不热重载，但**静态文件每次请求都从磁盘读** ⇒ build 完立即生效，
//      无需重启 8000；后端改动才必须重启）；
//   2. `npm install --no-save playwright`（用系统 Edge channel，无需下载浏览器）；
//   3. `node verify_inventory_sys_switch.mjs`
//
// ⛔ 本脚本**只读**：只切视图、只发 GET，绝不点「刷新库存数据」
//    （ADR-0028 起刷新会「真删」旧快照，不可逆）。
//
// 截图输出到 ../.scratch/inv-sys-switch/。
import { chromium } from "playwright";
import { mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const ROOT = dirname(fileURLToPath(import.meta.url));
const OUT = join(ROOT, "..", ".scratch", "inv-sys-switch");
mkdirSync(OUT, { recursive: true });
const BASE = "http://127.0.0.1:8000";

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let pass = 0;
let fail = 0;
const ok = (l) => { pass++; console.log(`PASS ${l}`); };
const bad = (l, d) => { fail++; console.log(`FAIL ${l}  ${d ?? ""}`); };

// ---- 诊断采集：控制台报错 + 失败请求 + 自营/POP 接口调用轨迹 ----
const consoleErrors = [];
const netErrors = [];
const selfCalls = [];
const popCalls = [];
page.on("console", (m) => {
  if (m.type() === "error") consoleErrors.push(m.text().slice(0, 300));
});
page.on("requestfailed", (r) => {
  netErrors.push(`${r.method()} ${r.url()} :: ${r.failure()?.errorText ?? "?"}`);
});
page.on("response", (r) => {
  const u = r.url();
  if (u.startsWith(BASE + "/api/inventory/")) selfCalls.push(`${r.status()} ${u.replace(BASE, "")}`);
  if (u.startsWith(BASE + "/api/inventory-pop/")) popCalls.push(`${r.status()} ${u.replace(BASE, "")}`);
});

/** 等某个选择器出现；超时返回 false（不抛，便于把多个断言各自记成红）。 */
async function has(sel, timeout = 8000) {
  try {
    await page.waitForSelector(sel, { timeout, state: "attached" });
    return true;
  } catch {
    return false;
  }
}

/** 当前视口的诊断摘要：失败时打印，避免「假 FAIL」——DOM 选择器会骗人，先看真实 DOM。 */
async function dump(label) {
  const info = await page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const inv = q('[data-testid="inv-view"]');
    return {
      url: location.href,
      skeleton: !!q('[data-testid="inv-skeleton"]'),
      selfTableMeta: !!q('[data-testid="inv-table-meta"]'),
      popTableMeta: !!q('[data-testid="pop-table-meta"]'),
      popView: !!q('[data-testid="pop-inventory-view"]'),
      selfError: q('[data-testid="inv-error"]')?.textContent?.trim() ?? null,
      popError: q('[data-testid="pop-error"]')?.textContent?.trim() ?? null,
      invHtml: (inv?.innerHTML ?? "").replace(/\s+/g, " ").slice(0, 400),
    };
  });
  console.log(`  ── dump(${label}) ──`);
  console.log(`  url=${info.url}`);
  console.log(`  skeleton=${info.skeleton} selfTableMeta=${info.selfTableMeta} popTableMeta=${info.popTableMeta} popView=${info.popView}`);
  console.log(`  selfError=${info.selfError} popError=${info.popError}`);
  console.log(`  invHtml=${info.invHtml}`);
  if (consoleErrors.length) console.log(`  consoleErrors=${JSON.stringify(consoleErrors.slice(0, 5))}`);
  if (netErrors.length) console.log(`  netErrors=${JSON.stringify(netErrors.slice(0, 5))}`);
  return info;
}

/** 点击切换器按钮（先 scrollIntoView，ai-rules §5：否则可能点到别的东西）。 */
async function clickSwitch(testid) {
  const el = page.locator(`[data-testid="${testid}"]`);
  await el.scrollIntoViewIfNeeded();
  await el.click();
  await sleep(300);
}

/** 数某个表格里的数据行数（排除表头行）。 */
async function countRows(tableSel) {
  return page.evaluate((sel) => {
    const t = document.querySelector(sel);
    if (!t) return -1;
    return t.querySelectorAll("tbody tr").length;
  }, tableSel);
}

// ---------- 场景 0：默认进入自营页必须正常（防止修复反而弄坏默认路径）----------
await page.goto(`${BASE}/inventory`, { waitUntil: "domcontentloaded" });
await sleep(400);
const s0meta = await has('[data-testid="inv-table-meta"]');
if (s0meta) ok("S0 默认进入自营页：表格 meta 行出现");
else { bad("S0 默认进入自营页：表格 meta 行出现", "未出现"); await dump("S0"); }

const s0rows = await countRows('[data-testid="inv-matrix-table"]');
if (s0rows > 0) ok(`S0 自营矩阵表有数据行（${s0rows} 行）`);
else { bad("S0 自营矩阵表有数据行", `行数=${s0rows}`); await dump("S0-rows"); }

const s0skel = await page.locator('[data-testid="inv-skeleton"]').count();
if (s0skel === 0) ok("S0 自营页无骨架屏残留");
else bad("S0 自营页无骨架屏残留", `骨架屏数=${s0skel}`);

// ---------- 场景 1：以 ?sys=pop 直接进入（= 用户截图的真实入口）----------
await page.goto(`${BASE}/inventory?sys=pop`, { waitUntil: "domcontentloaded" });
await sleep(400);
const s1meta = await has('[data-testid="pop-table-meta"]');
if (s1meta) ok("S1 ?sys=pop 直入：POP 表格 meta 出现（POP 侧正常）");
else { bad("S1 ?sys=pop 直入：POP 表格 meta 出现", "未出现"); await dump("S1"); }

const s1rows = await countRows('[data-testid="pop-detail"] table');
if (s1rows > 0) ok(`S1 POP 明细表有数据行（${s1rows} 行）`);
else { bad("S1 POP 明细表有数据行", `行数=${s1rows}`); await dump("S1-rows"); }

// ---------- 场景 2：切回自营 ⇒ 必须出数据（核心红点）----------
const selfCallsBefore = selfCalls.length;
await clickSwitch("inv-sys-self");

const s2meta = await has('[data-testid="inv-table-meta"]', 8000);
if (s2meta) ok("S2 POP→自营：自营表格 meta 行出现");
else {
  bad("S2 POP→自营：自营表格 meta 行出现", "8s 内未出现（自营页停在骨架屏）");
  await dump("S2");
}

const s2skel = await page.locator('[data-testid="inv-skeleton"]').count();
if (s2skel === 0) ok("S2 切回自营后骨架屏已消失");
else bad("S2 切回自营后骨架屏已消失", `骨架屏数=${s2skel}`);

const s2rows = await countRows('[data-testid="inv-matrix-table"]');
if (s2rows > 0) ok(`S2 切回自营后矩阵表有数据行（${s2rows} 行）`);
else { bad("S2 切回自营后矩阵表有数据行", `行数=${s2rows}`); await dump("S2-rows"); }

// 切换必须**真的重新拉了自营数据**（区分「重新加载」与「拿旧缓存凑数」）
const s2calls = selfCalls.slice(selfCallsBefore);
if (s2calls.some((c) => c.includes("/api/inventory/meta")) && s2calls.some((c) => c.includes("/api/inventory/rows"))) {
  ok(`S2 切回自营后确实重新请求了自营接口（${s2calls.length} 个）`);
} else {
  bad("S2 切回自营后确实重新请求了自营接口", `新增调用=${JSON.stringify(s2calls)}`);
}

const s2url = await page.evaluate(() => location.search);
if (!s2url.includes("sys=pop")) ok("S2 切回自营后 URL 已去掉 sys=pop");
else bad("S2 切回自营后 URL 已去掉 sys=pop", `search=${s2url}`);

await page.screenshot({ path: join(OUT, "s2-back-to-self.png") });

// ---------- 场景 3：再切回 POP ⇒ POP 原有功能不能被改坏 ----------
await clickSwitch("inv-sys-pop");
const s3meta = await has('[data-testid="pop-table-meta"]', 8000);
if (s3meta) ok("S3 自营→POP：POP 表格 meta 重新出现");
else { bad("S3 自营→POP：POP 表格 meta 重新出现", "未出现"); await dump("S3"); }

const s3rows = await countRows('[data-testid="pop-detail"] table');
if (s3rows > 0) ok(`S3 POP 明细表仍有数据行（${s3rows} 行）`);
else { bad("S3 POP 明细表仍有数据行", `行数=${s3rows}`); await dump("S3-rows"); }

await page.screenshot({ path: join(OUT, "s3-back-to-pop.png") });

// ---------- 场景 4：连续来回切换的稳定性 ----------
await clickSwitch("inv-sys-self");
const s4 = await has('[data-testid="inv-table-meta"]', 8000);
if (s4) ok("S4 第二次切回自营：数据仍能加载");
else { bad("S4 第二次切回自营：数据仍能加载", "未出现"); await dump("S4"); }

// ---------- 场景 5：筛选状态隔离（自营选了店铺 → 切 POP → 切回，筛选不能丢）----------
await clickSwitch("inv-sys-self");
await page.waitForSelector('[data-testid="inv-shop"]', { timeout: 8000 });
// 选第一个真实店铺（跳过「全部店铺」空值项）
const shopValue = await page.evaluate(() => {
  const sel = document.querySelector('[data-testid="inv-shop"]');
  if (!sel) return null;
  const opt = [...sel.options].find((o) => o.value);
  if (!opt) return null;
  sel.value = opt.value;
  sel.dispatchEvent(new Event("change", { bubbles: true }));
  return opt.value;
});
if (shopValue) {
  await sleep(1200);
  const filteredRows = await countRows('[data-testid="inv-matrix-table"]');
  ok(`S5 自营按店铺筛选生效（店铺=${shopValue}，${filteredRows} 行）`);
} else {
  bad("S5 自营按店铺筛选生效", "找不到可选店铺");
}

await clickSwitch("inv-sys-pop");
await page.waitForSelector('[data-testid="pop-shop"]', { timeout: 8000 });
const popShop = await page.evaluate(() => {
  const sel = document.querySelector('[data-testid="pop-shop"]');
  return sel ? sel.value : null;
});
// POP 的店铺筛选必须独立：不应被自营刚才选的店铺污染
if (popShop === "") ok("S5 切到 POP 后 POP 店铺筛选独立（未被自营污染）");
else bad("S5 切到 POP 后 POP 店铺筛选独立", `pop-shop=${JSON.stringify(popShop)}`);

await clickSwitch("inv-sys-self");
await page.waitForSelector('[data-testid="inv-shop"]', { timeout: 8000 });
const selfShopAfter = await page.evaluate(() => {
  const sel = document.querySelector('[data-testid="inv-shop"]');
  return sel ? sel.value : null;
});
if (selfShopAfter === shopValue) ok(`S5 切回自营后筛选状态保留（${selfShopAfter}）`);
else bad("S5 切回自营后筛选状态保留", `期望 ${shopValue}，实际 ${JSON.stringify(selfShopAfter)}`);

// ---------- 场景 6：?sys=pop 记忆（刷新后仍停在 POP）----------
await clickSwitch("inv-sys-pop");
const urlBeforeReload = await page.evaluate(() => location.href);
await page.reload({ waitUntil: "domcontentloaded" });
await sleep(600);
const s6 = await has('[data-testid="pop-table-meta"]', 8000);
if (s6) ok("S6 刷新后仍停在 POP 库存（?sys=pop 记忆生效）");
else { bad("S6 刷新后仍停在 POP 库存", "刷新后没回到 POP"); await dump("S6"); }
const urlAfterReload = await page.evaluate(() => location.href);
if (urlAfterReload.includes("sys=pop")) ok("S6 刷新后 URL 仍带 sys=pop");
else bad("S6 刷新后 URL 仍带 sys=pop", `url=${urlAfterReload}`);
// 顺带确认 history.state 没被 replaceState 抹掉（vue-router 前进/后退依赖它）
const histState = await page.evaluate(() => window.history.state);
if (histState && typeof histState === "object") ok(`S6 history.state 完好（position=${histState.position}）`);
else bad("S6 history.state 完好", `history.state=${JSON.stringify(histState)}`);
void urlBeforeReload;

console.log(`\n通过 ${pass}，失败 ${fail}`);
if (consoleErrors.length) console.log(`控制台错误：${JSON.stringify(consoleErrors.slice(0, 8))}`);
if (netErrors.length) console.log(`失败请求：${JSON.stringify(netErrors.slice(0, 8))}`);
await browser.close();
if (fail > 0) process.exit(1);
