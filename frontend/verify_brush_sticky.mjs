// 刷单明细表「吸顶」真浏览器回归（⛔ 未并入 npm run verify：需要 playwright + 8000 在跑）
//
// 运行前提：
//   1. 生产服务在 8000（FastAPI 托管 frontend/dist，改完前端先 `npm run build`）；
//   2. `npm install --no-save --no-package-lock playwright`（用系统 Edge channel）；
//   3. `node verify_brush_sticky.mjs`
// 截图落 ../.scratch/shuadan/shots/。
//
// 守的是什么：表头与组名行的停靠线来自**工具条 / 表头的实测高度**，不是写死的数字。
// 一旦有人把它改回固定 px、或层级压过工具条，A2 / A5 / A8 / A10 会直接变红。
import { chromium } from "playwright";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { mkdirSync } from "node:fs";

const ROOT = dirname(fileURLToPath(import.meta.url));
const OUT = join(ROOT, "..", ".scratch", "shuadan", "shots");
mkdirSync(OUT, { recursive: true });
const BASE = "http://127.0.0.1:8000";

let pass = 0;
let fail = 0;
const ok = (l) => { pass++; console.log(`PASS ${l}`); };
const bad = (l, d) => { fail++; console.log(`FAIL ${l}  ${d ?? ""}`); };

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * 读三个吸顶相关元素的几何与生效样式。
 * 约定：`top/bottom/h` 是**屏幕矩形**（判断吸附结果用），`topCss` 是 **CSS 的 top 值**
 * （判断「停靠线是否等于实测高度」用）——两者混用会把这条回归写成假绿。
 */
const geom = () =>
  page.evaluate(() => {
    const main = document.querySelector('[data-testid="app-main"]');
    const brush = document.querySelector('[data-testid="brush-view"]');
    const tb = document.querySelector('[data-testid="brush-toolbar"]');
    const th = document.querySelector('[data-testid="brush-table"] thead th');
    const cs = getComputedStyle;
    const rc = (el) => {
      const r = el.getBoundingClientRect();
      return { top: Math.round(r.top), bottom: Math.round(r.bottom), h: Math.round(r.height) };
    };
    const line = (el) => ({ ...rc(el), pos: cs(el).position, topCss: cs(el).top, z: cs(el).zIndex });
    // 所有滚过吸附线的组名行都停在同一条线上，DOM 靠后的那个才压在最上层 ⇒ 取它
    const thBottom = th.getBoundingClientRect().bottom;
    const passed = [...document.querySelectorAll('[data-testid="brush-table"] tr.grp td')].filter(
      (c) => Math.abs(c.getBoundingClientRect().top - thBottom) <= 1
    );
    const top = passed.length ? passed[passed.length - 1] : null;
    // elementFromPoint：吸附线上真正被看到的那个元素属于哪个组（不靠推断）
    let painted = null;
    if (top) {
      const r = top.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 4);
      const cell = hit ? hit.closest("td") : null;
      painted = cell ? cell.textContent.trim() : null;
    }
    return {
      scrollTop: Math.round(main.scrollTop),
      mainTop: Math.round(main.getBoundingClientRect().top),
      mainPadTop: parseFloat(cs(main).paddingTop) || 0,
      toolbarH: tb.offsetHeight,
      headH: th.offsetHeight,
      varToolbar: cs(brush).getPropertyValue("--brush-toolbar-h").trim(),
      varHead: cs(brush).getPropertyValue("--brush-head-h").trim(),
      varPad: cs(brush).getPropertyValue("--brush-stick-pad").trim(),
      tb: rc(tb),
      th: line(th),
      grp: top ? { ...line(top), text: top.textContent.trim(), passed: passed.length } : null,
      painted,
      collapse: cs(document.querySelector('[data-testid="brush-table"]')).borderCollapse,
      groups: document.querySelectorAll('[data-testid="brush-table"] tr.grp').length,
    };
  });

/**
 * 把第 idx 个组名行滚到「刚越过吸附线」的位置（offset px），比写死 scrollTop 更抗数据变化。
 *
 * @param {number} idx 组序（0 起）
 * @param {number} offset 让组名行再往上滚过吸附线多少像素
 */
const scrollIntoGroup = (idx, offset = 45) =>
  page.evaluate(
    ({ idx, offset }) => {
      const m = document.querySelector('[data-testid="app-main"]');
      const grps = [...document.querySelectorAll('[data-testid="brush-table"] tr.grp')];
      if (!grps[idx]) return null;
      const docTop = grps[idx].getBoundingClientRect().top + m.scrollTop;
      m.scrollTop = docTop - m.getBoundingClientRect().top + offset;
      return { text: grps[idx].textContent.trim(), scrollTop: Math.round(m.scrollTop), count: grps.length };
    },
    { idx, offset }
  );

/** 吸附线以下第一条可见明细行（表头以上被盖住，不算可见）。 */
const firstRowBelowHeader = () =>
  page.evaluate(() => {
    const th = document.querySelector('[data-testid="brush-table"] thead th').getBoundingClientRect();
    const main = document.querySelector('[data-testid="app-main"]').getBoundingClientRect();
    const hit = [...document.querySelectorAll('[data-testid="brush-table"] tbody tr.dt')].find((r) => {
      const t = r.getBoundingClientRect().top;
      return t >= th.bottom - 1 && t < main.bottom;
    });
    if (!hit) return null;
    const tds = hit.querySelectorAll("td");
    return { seq: tds[0].textContent.trim(), date: tds[1].textContent.trim(), shop: tds[2].textContent.trim() };
  });

await page.goto(`${BASE}/brush-order`, { waitUntil: "domcontentloaded" });
await page.waitForSelector('[data-testid="brush-toolbar"]', { timeout: 20000 });
await page.waitForSelector('[data-testid="brush-table"] tbody tr', { timeout: 20000 });

// 默认区间是「最新一天」，行数太少滚不出多个组 ⇒ 一键还原全区间，并等流式铺完
await page.click('[data-testid="date-range-trigger"]');
await sleep(400);
await page.click(".drp-foot .link");
let prev = -1;
for (let i = 0; i < 30; i++) {
  await sleep(400);
  const n = await page.locator('[data-testid="brush-table"] tbody tr').count();
  if (n === prev) break;
  prev = n;
}

// A1 宽屏下工具条只占一行（否则吸顶堆叠会吃掉整屏，说明筛选区该收了）
let g = await geom();
if (g.toolbarH > 0 && g.toolbarH < 110) ok(`A1 工具条实测高度 ${g.toolbarH}px（单行）· 组数 ${g.groups}`);
else bad("A1 工具条高度", `期望 <110 实际 ${g.toolbarH}`);

// A2 表头 sticky，停靠线 == 工具条实测高度 − .main 的 padding-top（⛔ 写死就红）
const pad = g.mainPadTop;
const expTh = `${g.toolbarH - pad}px`;
const expGrp = `${g.toolbarH + g.headH - pad}px`;
if (g.th.pos === "sticky" && g.th.topCss === expTh && g.varToolbar === `${g.toolbarH}px` && g.varPad === `${pad}px`)
  ok(`A2 表头 sticky，CSS top=${g.th.topCss} == 工具条 ${g.toolbarH} − main padding ${pad}`);
else bad("A2 表头停靠线", JSON.stringify({ th: g.th, v: g.varToolbar, varPad: g.varPad, toolbarH: g.toolbarH, expTh }));

// A3 组名行 sticky，停靠线 == 表头线 + 表头高度（CSS 层，不看屏幕位置）
if (g.grp && g.grp.pos === "sticky" && g.grp.topCss === expGrp)
  ok(`A3 组名行 sticky，CSS top=${g.grp.topCss} == ${expTh}+${g.headH}`);
else bad("A3 组名行停靠线", JSON.stringify({ grp: g.grp, expGrp }));

// A4 边框模型：collapse 下吸顶表头的 1px 底线会留在原位
if (g.collapse === "separate") ok("A4 表格 border-collapse: separate（底线跟随表头）");
else bad("A4 边框模型", `实际 ${g.collapse}`);

if (g.groups < 3) {
  bad("A5 前置条件", `组数 ${g.groups} 不足以验证换组，跳过 A5-A7`);
} else {
  // A5 滚进第二个组：表头贴工具条下沿、组名行贴表头下沿、层级不打架
  const t1 = await scrollIntoGroup(1);
  await sleep(350);
  g = await geom();
  if (g.tb.top === g.mainTop)
    ok(`A5-0 工具条贴住滚动区上沿，无顶部行缝（tb.top=${g.tb.top} == main ${g.mainTop}）`);
  else bad("A5-0 顶部行缝未消除", `tb.top=${g.tb.top} mainTop=${g.mainTop} pad=${g.mainPadTop}`);
  if (Math.abs(g.th.top - g.tb.bottom) <= 1) ok(`A5-1 表头紧贴工具条下沿（间隙 ${g.th.top - g.tb.bottom}px）`);
  else bad("A5-1 表头停靠", `间隙 ${g.th.top - g.tb.bottom}px`);
  if (Math.abs(g.grp.top - g.th.bottom) <= 1) ok(`A5-2 组名行紧贴表头下沿（间隙 ${g.grp.top - g.th.bottom}px）`);
  else bad("A5-2 组名行停靠", `间隙 ${g.grp.top - g.th.bottom}px`);
  if (Number(g.th.z) < 5 && Number(g.grp.z) < Number(g.th.z))
    ok(`A5-3 层级正确 th:${g.th.z} grp:${g.grp.z} < 工具条:5`);
  else bad("A5-3 z-index 打架", `th=${g.th.z} grp=${g.grp.z}`);
  await page.screenshot({ path: join(OUT, "01-stuck-in-group.png") });

  // A6 吸顶组名报的日期 == 表头下方第一条明细行的日期（没认错组）
  const r1 = await firstRowBelowHeader();
  if (r1 && g.grp.text.includes(r1.date)) ok(`A6 吸顶组名「${g.grp.text}」与首行 ${r1.date} 同组`);
  else bad("A6 组名与首行不符", `grp=${g.grp.text} firstRow=${JSON.stringify(r1)}`);
  if (r1 && r1.seq !== "1") ok(`A6-2 已进入表格深处（首行序号 ${r1.seq}）`);
  else bad("A6-2 没滚到位", JSON.stringify(r1));
  // A7 再滚进更后面的组：组名换成新组，且旧组名不残留在同一高度叠着
  const t2 = await scrollIntoGroup(Math.min(4, g.groups - 1));
  await sleep(350);
  const g2 = await geom();
  const r2 = await firstRowBelowHeader();
  if (r2 && g2.grp.text.includes(r2.date) && g2.grp.text !== g.grp.text)
    ok(`A7-1 换组后组名跟着换：「${g.grp.text}」→「${g2.grp.text}」`);
  else bad("A7-1 换组未更新", `旧=${g.grp.text} 新=${g2.grp.text} 首行=${JSON.stringify(r2)}`);
  if (Math.abs(g2.th.top - g2.tb.bottom) <= 1 && Math.abs(g2.grp.top - g2.th.bottom) <= 1)
    ok("A7-2 深滚位置停靠线仍严丝合缝");
  else bad("A7-2 深滚错位", JSON.stringify({ th: g2.th, grp: g2.grp, tb: g2.tb }));
  // elementFromPoint 打到的才是眼睛看到的：滚过多个组头后，吸附线上只剩当前这一层
  if (g2.painted && g2.painted === g2.grp.text)
    ok(`A7-3 吸附线上实际渲染的就是当前组（已滚过 ${g2.grp.passed} 个组头，旧组不残留）`);
  else bad("A7-3 层叠露馅", `painted=${g2.painted} expect=${g2.grp && g2.grp.text}`);
  await page.screenshot({ path: join(OUT, "02-stuck-next-group.png") });

  // A8 字号放大：工具条换行变高，停靠线自己跟上（证明没有第二份常量）
  const beforeH = (await geom()).toolbarH;
  await page.evaluate(() => document.documentElement.style.setProperty("--font-scale", "1.25"));
  await sleep(450);
  const g3 = await geom();
  if (g3.varToolbar === `${g3.toolbarH}px` && g3.toolbarH > beforeH && Math.abs(g3.grp.top - g3.th.bottom) <= 2)
    ok(`A8 字号 1.25：工具条 ${beforeH}→${g3.toolbarH}px，表头 top 自动变 ${g3.th.topCss}`);
  else bad("A8 字号缩放未跟随", JSON.stringify({ v: g3.varToolbar, h: g3.toolbarH, beforeH, th: g3.th, grp: g3.grp }));
  await page.evaluate(() => document.documentElement.style.removeProperty("--font-scale"));
  await sleep(450);

  // A9 切概览再切回：概览里表格 display:none（实测归零），切回必须重新量回来
  await page.click('[data-testid="brush-tab-chart"]');
  await sleep(700);
  const hidden = await geom();
  await page.click('[data-testid="brush-tab-table"]');
  await sleep(700);
  const g4 = await geom();
  if (hidden.varHead === "0px" && g4.varHead === `${g4.headH}px` && g4.headH > 0)
    ok(`A9 概览视图表头实测 0px → 切回重新量得 ${g4.headH}px`);
  else bad("A9 切视图后偏移丢失", JSON.stringify({ hidden: hidden.varHead, back: g4.varHead, headH: g4.headH }));

  // A10 窄屏换行成两行：吸附线依旧等于实测高度
  await page.setViewportSize({ width: 840, height: 950 });
  await sleep(500);
  await scrollIntoGroup(1);
  await sleep(300);
  const g5 = await geom();
  if (g5.toolbarH > 110 && g5.varToolbar === `${g5.toolbarH}px` && Math.abs(g5.th.top - g5.tb.bottom) <= 1)
    ok(`A10 窄屏工具条两行高 ${g5.toolbarH}px，表头吸附在 ${g5.th.top}`);
  else bad("A10 窄屏偏移未跟随", JSON.stringify({ toolbarH: g5.toolbarH, v: g5.varToolbar, th: g5.th }));
  await page.screenshot({ path: join(OUT, "03-narrow-two-rows.png") });
  await page.setViewportSize({ width: 1500, height: 950 });
  await sleep(450);

  // A11 滚回顶部：吸附自然解除，表头回到卡片内自然位置（不留浮空条）
  await page.evaluate(() => {
    document.querySelector('[data-testid="app-main"]').scrollTop = 0;
  });
  await sleep(300);
  const g6 = await geom();
  const thInCard = await page.evaluate(() => {
    const t = document.querySelector('[data-testid="brush-table"] thead th');
    return Math.round(t.getBoundingClientRect().top) - Math.round(t.closest(".card").getBoundingClientRect().top);
  });
  if (g6.th.top >= g6.tb.bottom - 1 && thInCard > 0 && thInCard < 200)
    ok(`A11 回到顶部后表头在卡片内自然位置（距卡片顶 ${thInCard}px）`);
  else bad("A11 顶部残留吸附", JSON.stringify({ th: g6.th, tb: g6.tb, thInCard }));
  await page.screenshot({ path: join(OUT, "04-back-to-top.png") });

  console.log(`\n抽样：组「${t1.text}」@scrollTop=${t1.scrollTop} · 组「${t2.text}」@scrollTop=${t2.scrollTop}`);
}

// A12 概览视图（表格隐藏）：工具条同样贴住滚动区上沿。
//     抵 padding 那步动的是工具条本身，概览页也跟着变，这条证明它是正向的而不是新缝。
//     ⚠️ 必须压矮视口：概览内容在 1500×950 下不溢出（`scrollTop` 设不上去），根本无从判断吸附。
await page.click('[data-testid="brush-tab-chart"]');
await page.setViewportSize({ width: 1500, height: 600 });
await sleep(700);
await page.evaluate(() => {
  const m = document.querySelector('[data-testid="app-main"]');
  m.scrollTop = m.scrollHeight;
});
await sleep(350);
const g7 = await geom();
if (g7.scrollTop > 0 && g7.tb.top === g7.mainTop)
  ok(`A12 概览视图滚到底工具条仍贴合（tb.top=${g7.tb.top} == main ${g7.mainTop}，已滚 ${g7.scrollTop}px）`);
else bad("A12 概览视图顶部露缝", JSON.stringify({ scrollTop: g7.scrollTop, tb: g7.tb, mainTop: g7.mainTop }));
await page.screenshot({ path: join(OUT, "05-chart-toolbar.png") });
await page.setViewportSize({ width: 1500, height: 950 });
await page.click('[data-testid="brush-tab-table"]');

await browser.close();
console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
if (fail) process.exit(1);
console.log("全部通过 ✅");
