// 刷单页「刷新数据」按钮的真浏览器实测（2026-11-26 新增）。
//
// 运行前提（与 verify_inventory_refresh.mjs 同口径）：
//   1. `npm run build` 已跑（后端托管的是 frontend/dist）；
//   2. 后端**测试实例**在 8013 跑，且 JD_DB_PATH / JD_DATA_DIR / JD_BRUSH_ORDER_DIR
//      都指向临时目录（⛔ 不能对生产库跑：本脚本会真触发刷单摄入）；
//   3. `npm install --no-save --no-package-lock playwright`（系统 Edge channel）；
//   4. `node verify_brush_refresh.mjs`
//
// 为什么必须真浏览器（ai-rules §3）：grep dist 只证明构建通过，不证明按钮真的渲染、
// 点击真的发请求、运行中真的禁用、胶囊真的变色、meta 真的被重拉。
//
// 截图输出到 .scratch/shuadan/shots/。
import { chromium } from "playwright";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { mkdirSync } from "node:fs";

const ROOT = dirname(fileURLToPath(import.meta.url));
const OUT = join(ROOT, "..", ".scratch", "shuadan", "shots");
const BASE = process.env.JD_BRUSH_E2E_BASE || "http://127.0.0.1:8013";
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });

let pass = 0;
let fail = 0;
function ok(l) { pass++; console.log(`PASS ${l}`); }
function bad(l, d) { fail++; console.log(`FAIL ${l}  ${d ?? ""}`); }

// 让刷新请求至少 600ms 才返回：否则导入秒级完成，看不到「刷新中」的禁用/旋转态。
await page.route("**/api/brush-order/refresh", async (route) => {
  await new Promise((r) => setTimeout(r, 600));
  await route.continue();
});

const refreshCalls = [];
let metaCalls = 0;
page.on("response", (r) => {
  if (r.url().includes("/api/brush-order/refresh")) {
    refreshCalls.push({ method: r.request().method(), status: r.status() });
  }
  if (r.url().includes("/api/brush-order/meta")) metaCalls++;
});

// 1. 打开刷单页
await page.goto(`${BASE}/brush-order`, { waitUntil: "networkidle" });
await page.waitForSelector('[data-testid="brush-refresh-btn"]', { timeout: 20000 });
await page.waitForSelector('[data-testid="brush-table"]', { timeout: 20000 });
ok("刷单页加载完成，刷新按钮已渲染");

// 1b. 按钮在页头 .hd 内、位于数据截止信息右侧、同一行
const placement = await page.evaluate(() => {
  const btn = document.querySelector('[data-testid="brush-refresh-btn"]');
  const hd = document.querySelector(".hd");
  const meta = document.querySelector(".hd .meta");
  if (!btn || !hd || !meta) return null;
  const b = btn.getBoundingClientRect();
  const m = meta.getBoundingClientRect();
  return {
    inHead: hd.contains(btn),
    rightOfMeta: b.left >= m.right - 4,
    sameRow: b.top < m.bottom && b.bottom > m.top,
  };
});
if (placement?.inHead) ok("按钮位于页头 .hd 内");
else bad("按钮位置", JSON.stringify(placement));
if (placement?.rightOfMeta && placement?.sameRow) ok("按钮在「数据截至」信息右侧同行");
else bad("按钮相对 .meta 的位置", JSON.stringify(placement));

// 1c. 描边蓝（不是实心写按钮）：文字是本页品牌蓝，底色不是
const styleInfo = await page.evaluate(() => {
  const btn = document.querySelector('[data-testid="brush-refresh-btn"]');
  if (!btn) return null;
  const s = getComputedStyle(btn);
  return { bg: s.backgroundColor, color: s.color, border: s.borderTopColor };
});
if (styleInfo && styleInfo.color === "rgb(37, 99, 235)" && styleInfo.bg !== styleInfo.color) {
  ok(`刷新按钮是描边蓝（文字 ${styleInfo.color}，底色 ${styleInfo.bg}）`);
} else {
  bad("刷新按钮配色不是描边蓝", JSON.stringify(styleInfo));
}

const countBefore = await page.evaluate(() => {
  const el = document.querySelector('[data-testid="brush-table"] .cnt b, [data-testid="brush-toolbar"]');
  const meta = document.querySelector(".hd .meta");
  return meta ? meta.textContent.trim() : null;
});
const metaBefore = metaCalls;

// 2. 点击刷新：先断言运行中态
await page.click('[data-testid="brush-refresh-btn"]');
await page.waitForSelector('[data-testid="brush-refresh-pill"]', { timeout: 5000 });
const during = await page.evaluate(() => {
  const btn = document.querySelector('[data-testid="brush-refresh-btn"]');
  const ico = btn?.querySelector(".brush-refresh-ico");
  return {
    disabled: btn?.disabled ?? false,
    spinning: ico?.classList.contains("spinning") ?? false,
    text: btn?.textContent?.trim(),
  };
});
if (during.disabled) ok("刷新中按钮已禁用（防连点）");
else bad("刷新中按钮未禁用", JSON.stringify(during));
if (during.spinning) ok("刷新中图标持续旋转");
else bad("刷新中图标未旋转", JSON.stringify(during));

// 3. 等刷新结束（胶囊落到成功态）
await page.waitForSelector('[data-testid="brush-refresh-pill"].is-done', { timeout: 120000 });
const pill = await page.evaluate(() => {
  const el = document.querySelector('[data-testid="brush-refresh-pill"]');
  return { text: el?.textContent?.trim() ?? "", cls: el?.className ?? "" };
});
console.log(`  胶囊文案：${pill.text}（class=${pill.cls}）`);
if (pill.text && !pill.text.includes("正在读取")) ok(`刷新完成并给出结果文案：${pill.text}`);
else bad("刷新结束但无结果文案", pill.text);
if (pill.cls.includes("is-done")) ok("结果胶囊为成功态（is-done）");
else bad("结果胶囊状态异常", pill.cls);

// 4. 断言真的发过 POST 且 200
if (refreshCalls.length === 1 && refreshCalls[0].method === "POST" && refreshCalls[0].status === 200) {
  ok("确实发出 POST /api/brush-order/refresh 并收到 200");
} else {
  bad("刷新请求未发出或状态异常", JSON.stringify(refreshCalls));
}

// 5. 断言 meta 被重拉（数据截至 / 最近导入时间必须跟着刷新走）
if (metaCalls > metaBefore) ok(`刷新后重拉了 /meta（${metaBefore} -> ${metaCalls}）`);
else bad("刷新后没有重拉 /meta", `before=${metaBefore} after=${metaCalls}`);

// 6. 断言表格仍有数据，且页头信息完整
const after = await page.evaluate(() => {
  const rows = document.querySelectorAll('[data-testid="brush-table"] tbody tr').length;
  const meta = document.querySelector(".hd .meta")?.textContent?.trim() ?? "";
  return { rows, meta };
});
console.log(`  刷新前页头：${countBefore}`);
console.log(`  刷新后：行数=${after.rows}，页头=${after.meta}`);
if (after.rows > 0) ok(`刷新后表格仍有数据（${after.rows} 行）`);
else bad("刷新后表格无数据", String(after.rows));
if (/数据截至\s*\d{4}-\d{2}-\d{2}/.test(after.meta)) ok("「数据截至」在刷新后仍然有效");
else bad("「数据截至」缺失或格式异常", after.meta);

await page.screenshot({ path: join(OUT, "01-brush-after-refresh.png"), fullPage: false });

// 7. 切到概览 Tab：页头按钮共用，仍可刷新
await page.click('[data-testid="brush-tab-chart"]');
await page.waitForTimeout(800);
const chartHasBtn = await page.evaluate(() => {
  const btn = document.querySelector('[data-testid="brush-refresh-btn"]');
  const hd = document.querySelector(".hd");
  return !!btn && !!hd && hd.contains(btn);
});
if (chartHasBtn) ok("概览 Tab 下刷新按钮同样存在（页头共用）");
else bad("概览 Tab 下按钮缺失");

await page.click('[data-testid="brush-refresh-btn"]');
// 先等进入运行中态，再等落回成功态：上一次的 is-done 胶囊还在 DOM 里，
// 只等「不是正在读取」会立刻命中旧文案，把第二次刷新测成假绿。
await page.waitForSelector('[data-testid="brush-refresh-pill"].is-running', { timeout: 5000 });
await page.waitForSelector('[data-testid="brush-refresh-pill"].is-done', { timeout: 120000 });
const pill2 = await page.evaluate(
  () => document.querySelector('[data-testid="brush-refresh-pill"]')?.textContent?.trim() ?? ""
);
if (pill2) ok(`概览 Tab 下刷新可用：${pill2}`);
else bad("概览 Tab 下刷新无结果");
if (refreshCalls.length === 2) ok("概览 Tab 下确实发出了第 2 次刷新请求");
else bad("概览 Tab 下未发出刷新请求", JSON.stringify(refreshCalls));

await page.screenshot({ path: join(OUT, "02-brush-chart-refresh.png"), fullPage: false });

await browser.close();
console.log(`\n通过 ${pass} / 失败 ${fail}`);
process.exit(fail ? 1 : 0);