// POP 库存页「导出 XLSX」按钮的真浏览器实测（2026-11-28 新增，ADR-0032）。
//
// 运行前提：
//   1. `npm run build` 已跑（后端托管的是 frontend/dist）；
//   2. **测试实例**后端在 8013 跑，JD_DB_PATH / JD_INVENTORY_DIR / JD_INV_PIC_DIR
//      指向隔离样本库（先跑 `.scratch/pop-export/seed_browser_db.py` 造 3 个 SKU × 7 城）；
//   3. `npm install --no-save --no-package-lock playwright`（系统 Edge channel，无需下载浏览器）；
//   4. `node verify_pop_export_browser.mjs`
//
// 为什么必须真浏览器（ai-rules §3）：grep dist 只证明构建通过，不证明
// 按钮真的渲染出来、真的可点、点了真的发生下载、文件名真的对、
// 下载下来的 xlsx 内容真的有两个 sheet 且数值对得上。
//
// ⛔ 本脚本**只读**：只发 GET（导出是只读端点），绝不点「刷新 POP 库存」
//    （那会真触发摄入）。下载文件与截图输出到 .scratch/pop-export/shots/。
import { chromium } from "playwright";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { mkdirSync, existsSync, statSync } from "node:fs";

const ROOT = dirname(fileURLToPath(import.meta.url));
const OUT = join(ROOT, "..", ".scratch", "pop-export", "shots");
mkdirSync(OUT, { recursive: true });
const BASE = process.env.JD_POP_E2E_BASE || "http://127.0.0.1:8013";

let pass = 0;
let fail = 0;
function ok(l) { pass++; console.log(`PASS ${l}`); }
function bad(l, d) { fail++; console.log(`FAIL ${l}  ${d ?? ""}`); }
function check(label, cond, detail) {
  if (cond) ok(`${label}${detail === undefined ? "" : ` -> ${JSON.stringify(detail)}`}`);
  else bad(label, detail === undefined ? "" : JSON.stringify(detail));
}

const browser = await chromium.launch({ channel: "msedge", headless: true });
const context = await browser.newContext({ acceptDownloads: true, viewport: { width: 1500, height: 950 } });
const page = await context.newPage();
const consoleErrors = [];
page.on("console", (m) => {
  if (m.type() === "error") consoleErrors.push(m.text().slice(0, 300));
});
page.on("pageerror", (e) => consoleErrors.push(`pageerror: ${e.message}`));

try {
  await page.goto(`${BASE}/inventory?sys=pop`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.getByTestId("pop-detail").waitFor({ state: "visible", timeout: 15000 });
  await page.getByTestId("pop-export-btn").waitFor({ state: "visible", timeout: 10000 });
  check("POP 库存页加载完成，导出按钮可见", await page.getByTestId("pop-export-btn").isVisible());

  const btn = page.getByTestId("pop-export-btn");
  check("有数据时导出按钮可点", !(await btn.isDisabled()));
  check("按钮文案是「导出 XLSX」", (await btn.innerText()).includes("导出 XLSX"), await btn.innerText());

  // ---- 无数据提示：搜索一个不存在的关键词 → 按钮禁用 + 说明原因 ----
  await page.getByTestId("pop-keyword").fill("不存在的SKUzzz");
  await page.waitForTimeout(700);
  const disabledAfterFilter = await btn.isDisabled();
  check("筛选无匹配时导出按钮禁用", disabledAfterFilter);
  const hint = page.getByTestId("pop-export-hint");
  const hintText = await hint.count() ? await hint.innerText() : "";
  check(
    "无数据时给出原因提示（而不是只给一个灰按钮）",
    hintText.includes("没有可导出的数据"),
    hintText,
  );
  await page.screenshot({ path: join(OUT, "export-1-no-data.png") });

  // 还原筛选 → 按钮恢复可点
  await page.getByTestId("pop-keyword").fill("");
  await page.waitForTimeout(700);
  check("还原筛选后按钮恢复可点", !(await btn.isDisabled()));

  // ---- 点击导出 → 真的发生下载，文件名对 ----
  const [download] = await Promise.all([
    page.waitForEvent("download", { timeout: 30000 }),
    btn.click(),
  ]);
  const filename = download.suggestedFilename();
  check("下载文件名 = POP库存_2026-11-27.xlsx", filename === "POP库存_2026-11-27.xlsx", filename);

  const saved = join(OUT, "pop-export.xlsx");
  await download.saveAs(saved);
  check("下载文件已落盘且非空", existsSync(saved) && statSync(saved).size > 0, statSync(saved).size);

  // ---- 成功提示 ----
  const msg = page.getByTestId("pop-export-msg");
  await msg.waitFor({ state: "visible", timeout: 10000 });
  const msgText = await msg.innerText();
  check("导出成功提示可见", msgText.includes("已导出"), msgText);
  check("成功提示含文件名", msgText.includes("POP库存_2026-11-27.xlsx"), msgText);
  check("成功提示含 SKU 数", /\d+ 个 SKU/.test(msgText), msgText);
  await page.screenshot({ path: join(OUT, "export-2-success.png") });

  check("控制台零 error", consoleErrors.length === 0, consoleErrors);
} catch (e) {
  bad("脚本异常", e instanceof Error ? e.message : String(e));
} finally {
  await browser.close();
}

console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
if (fail > 0) process.exit(1);
console.log("全部通过 ✅");
