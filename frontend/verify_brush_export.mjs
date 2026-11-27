// 刷单明细「导出」按钮的真浏览器实测（2026-11-26 新增，ADR-0027）。
//
// 运行前提（与 verify_brush_refresh.mjs 同口径）：
//   1. `npm run build` 已跑（后端托管的是 frontend/dist）；
//   2. 后端**测试实例**在 8013 跑，JD_DB_PATH / JD_DATA_DIR 指向隔离库
//      （先跑 `.scratch/shuadan/seed_export_browser_db.py` 造 9 行跨月/跨年样本）；
//   3. `npm install --no-save --no-package-lock playwright`（系统 Edge channel）；
//   4. `node verify_brush_export.mjs`
//
// 为什么必须真浏览器（ai-rules §3）：grep dist 只证明构建通过，不证明
// 弹窗真的打开、默认期间真的是最新月、下拉真的能切店、下载真的发生、
// 文件名真的与后端同规则。下载出的 xlsx 内容用
// `.scratch/shuadan/check_downloaded_xlsx.py` 逐格核对。
//
// 截图与下载文件输出到 .scratch/shuadan/shots/。
import { chromium } from "playwright";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { mkdirSync } from "node:fs";

const ROOT = dirname(fileURLToPath(import.meta.url));
const OUT = join(ROOT, "..", ".scratch", "shuadan", "shots");
const BASE = process.env.JD_BRUSH_E2E_BASE || "http://127.0.0.1:8013";
mkdirSync(OUT, { recursive: true });

let pass = 0;
let fail = 0;
function ok(l) { pass++; console.log(`PASS ${l}`); }
function bad(l, d) { fail++; console.log(`FAIL ${l}  ${d ?? ""}`); }
function check(label, cond, detail) {
  if (cond) ok(`${label}${detail === undefined ? "" : ` -> ${JSON.stringify(detail)}`}`);
  else bad(label, detail === undefined ? "" : JSON.stringify(detail));
}

const browser = await chromium.launch({ channel: "msedge", headless: true });
const context = await browser.newContext({ acceptDownloads: true, viewport: { width: 1440, height: 900 } });
const page = await context.newPage();
const consoleErrors = [];
const notFound = [];
page.on("console", (m) => {
  if (m.type() === "error") consoleErrors.push(m.text());
});
page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${e.message}`));
page.on("response", (r) => {
  if (r.status() === 404) notFound.push(r.url());
});

try {
  await page.goto(`${BASE}/brush-order`, { waitUntil: "networkidle", timeout: 30000 });
  const openBtn = page.getByTestId("brush-export-open");
  await openBtn.waitFor({ state: "visible", timeout: 15000 });
  await page.getByTestId("brush-pane-table").waitFor({ state: "visible" });
  check("明细页加载完成，导出按钮可见", await openBtn.isVisible());
  check("有数据时导出按钮可点", !(await openBtn.isDisabled()));
  await page.screenshot({ path: join(OUT, "export-1-button.png") });

  // ---- 方案 A 视觉契约：描边蓝辅助动作，与页头「刷新数据」同一语言 ----
  const normalStyle = await openBtn.evaluate((el) => {
    const s = getComputedStyle(el);
    return { height: s.height, bg: s.backgroundColor, color: s.color, border: s.borderTopColor };
  });
  check("导出按钮高 28px", normalStyle.height === "28px", normalStyle.height);
  check(
    "导出按钮为描边蓝（蓝字 / 浅蓝描边 / 白底）",
    normalStyle.color === "rgb(37, 99, 235)" &&
      normalStyle.border === "rgb(191, 219, 254)" &&
      normalStyle.bg === "rgb(255, 255, 255)",
    normalStyle
  );
  await openBtn.hover();
  await page.waitForTimeout(250); // 0.15s 过渡走完再取色，否则读到的是起始值
  const hoverStyle = await openBtn.evaluate((el) => {
    const s = getComputedStyle(el);
    return { bg: s.backgroundColor, border: s.borderTopColor };
  });
  check(
    "悬停填充淡蓝 + 描边加深",
    hoverStyle.bg === "rgb(239, 246, 255)" && hoverStyle.border === "rgb(147, 197, 253)",
    hoverStyle
  );
  await page.mouse.move(5, 5);
  await page.waitForTimeout(250); // 等 150ms 过渡收尾，再做后续交互

  // ---- 按月导出（全部店铺） ----
  await openBtn.click();
  const dlg = page.getByRole("dialog");
  await dlg.waitFor({ state: "visible", timeout: 5000 });
  check("导出弹窗打开", await dlg.isVisible());
  check("弹窗说明含 3 个 sheet", (await dlg.innerText()).includes("3 个 sheet"));
  const periodSel = page.locator('[data-testid="brush-export-period"]');
  check("月份默认 = 数据最新月 2026-11", (await periodSel.innerText()).includes("2026-11"), await periodSel.innerText());
  const shopSel = page.locator('[data-testid="brush-export-shop"]');
  check("店铺默认 = 全部店铺", (await shopSel.innerText()).includes("全部店铺"), await shopSel.innerText());
  await page.waitForTimeout(400); // 等弹窗开启动画结束再截图
  await page.screenshot({ path: join(OUT, "export-2-dialog-month.png") });

  const [dlMonth] = await Promise.all([
    page.waitForEvent("download", { timeout: 30000 }),
    page.getByTestId("brush-export-run").click(),
  ]);
  const monthPath = join(OUT, "export-2026-11.xlsx");
  await dlMonth.saveAs(monthPath);
  check("按月下载文件名正确", dlMonth.suggestedFilename() === "刷单数据_2026-11.xlsx", dlMonth.suggestedFilename());
  await page.getByTestId("brush-toast").filter({ hasText: "已导出" }).waitFor({ timeout: 10000 });
  check("成功 toast 提示 3 个 sheet", (await page.getByTestId("brush-toast").innerText()).includes("3 个 sheet"));
  await page.screenshot({ path: join(OUT, "export-3-month-done.png") });

  // ---- 重开弹窗（成功即关闭，重开应回到「最新月 · 全部店铺」）→ 按年 + 选单店 ----
  await openBtn.click();
  await dlg.waitFor({ state: "visible", timeout: 5000 });
  check("重开弹窗回到默认月 2026-11", (await periodSel.innerText()).includes("2026-11"), await periodSel.innerText());
  await page.getByTestId("brush-export-kind-year").click();
  check("切按年后期间默认 = 2026", (await periodSel.innerText()).includes("2026"), await periodSel.innerText());
  await page.locator('[data-testid="brush-export-shop"] .el-select__wrapper').click();
  const opt = page.locator(".app-select-popper:visible .el-select-dropdown__item", { hasText: "示例店A" });
  await opt.first().waitFor({ state: "visible", timeout: 5000 });
  await opt.first().click();
  check("店铺可切到 示例店A", (await shopSel.innerText()).includes("示例店A"), await shopSel.innerText());
  await page.waitForTimeout(400); // 等下拉收起动画结束再截图
  await page.screenshot({ path: join(OUT, "export-4-dialog-year-shop.png") });

  const [dlYear] = await Promise.all([
    page.waitForEvent("download", { timeout: 30000 }),
    page.getByTestId("brush-export-run").click(),
  ]);
  const yearPath = join(OUT, "export-2026-year.xlsx");
  await dlYear.saveAs(yearPath);
  check("按年下载文件名正确", dlYear.suggestedFilename() === "刷单数据_2026年.xlsx", dlYear.suggestedFilename());

  // 404 白名单：favicon（隔离库无首页图标）与 /api/manifest（隔离库没跑批处理，
  // 只有 brush_* 表）；其余 404 都算失败。
  const realErrors = consoleErrors.filter((t) => !t.includes("404"));
  check("浏览器控制台无 error", realErrors.length === 0, realErrors.slice(0, 3));
  const bad404 = notFound.filter((u) => !/favicon\.ico$/.test(u) && !/\/api\/manifest$/.test(u));
  check("无 favicon / manifest 之外的 404", bad404.length === 0, bad404.slice(0, 5));
} finally {
  await browser.close();
}

console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
console.log(`下载文件与截图在 ${OUT}`);
if (fail) process.exit(1);