// 刷单明细表「列宽自适应 + 合计列 + 字体档」真浏览器回归（⛔ 未并入 npm run verify：需要 playwright + 8000 在跑）
//
// 运行前提：
//   1. 生产服务在 8000（FastAPI 托管 frontend/dist，改完前端先 `npm run build`）；
//   2. `npm install --no-save --no-package-lock playwright`（用系统 Edge channel）；
//   3. `node verify_brush_cols.mjs`
// 截图落 ../.scratch/shuadan/shots/。
//
// 守的是什么：
//   ① 合计列存在且等于「金额 + 佣金」（明细行与汇总行同口径）；
//   ② 每一行的单元格数与表头列数一致（新增列时 colspan 最容易漏）；
//   ③ 富余空间不再被「店铺」列独吞（店铺列与订单号列之间的空白要受控）；
//   ④ 字号档拉到 1.3 时订单号仍完整可见、表格不溢出卡片；
//   ⑤ 订单号比正文更大更深（字体档 F1 的落地结果）；
//   ⑥ 表头与内容同侧居中（含汇总行、操作列按钮组），组名行按设计保持左对齐。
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

await page.goto(`${BASE}/brush-order`, { waitUntil: "networkidle" });
await sleep(1800); // 流式渲染：等行铺完

/** 表头列名 + 每行单元格占用数 + 列宽 */
const structure = () =>
  page.evaluate(() => {
    const tbl = document.querySelector('[data-testid="brush-table"]');
    const ths = [...tbl.querySelectorAll("thead th")];
    const widths = ths.map((t) => Math.round(t.getBoundingClientRect().width));
    const spans = [...tbl.querySelectorAll("tbody tr")].slice(0, 40).map((tr) =>
      [...tr.children].reduce((a, td) => a + Number(td.getAttribute("colspan") || 1), 0)
    );
    return { heads: ths.map((t) => t.textContent.trim()), widths, spans, cols: ths.length };
  });

/** 明细行 / 汇总行的三列数字，用于核对合计口径 */
const money = () =>
  page.evaluate(() => {
    const num = (el) => Number((el?.textContent || "").replace(/[,\s]/g, ""));
    const rows = [...document.querySelectorAll('[data-testid="brush-table"] tbody tr.dt')].slice(0, 12);
    const detail = rows.map((r) => {
      const td = r.querySelectorAll("td");
      return { amount: num(td[4]), commission: num(td[5]), total: num(td[6]) };
    });
    const sums = [...document.querySelectorAll('[data-testid="brush-table"] tbody tr.sum')].map((r) => {
      const td = r.querySelectorAll("td");
      // 汇总行的 td 序：空 / 标题(colspan2) / 单数 / 金额 / 佣金 / 合计 / 空
      const g = (i) => (td[i]?.textContent || "").trim();
      const p = (s) => (s === "—" || s === "" ? null : Number(s.replace(/,/g, "")));
      return { amount: p(g(3)), commission: p(g(4)), total: p(g(5)) };
    });
    return { detail, sums };
  });

/** 店铺列文字右缘 → 订单号列左缘的空白（用户投诉的那片留白） */
const gap = () =>
  page.evaluate(() => {
    const tr = document.querySelector('[data-testid="brush-table"] tbody tr.dt');
    const td = tr.querySelectorAll("td");
    const shop = td[2].getBoundingClientRect();
    const rng = document.createRange();
    rng.selectNodeContents(td[2]);
    const shopTextRight = rng.getBoundingClientRect().right;
    const orderLeft = td[3].getBoundingClientRect().left;
    const mono = document.createRange();
    mono.selectNodeContents(td[3].querySelector(".mono"));
    return {
      gap: Math.round(orderLeft - shopTextRight),
      shopCol: Math.round(shop.width),
      orderCol: Math.round(orderLeft ? td[3].getBoundingClientRect().width : 0),
      monoW: Math.round(mono.getBoundingClientRect().width),
      monoFull: (td[3].textContent || "").trim().length,
    };
  });

/** 订单号与正文的字号/颜色（字体档 F1） */
const type = () =>
  page.evaluate(() => {
    const td = document.querySelector('[data-testid="brush-table"] tbody tr.dt td');
    const mono = document.querySelector('[data-testid="brush-table"] tbody tr.dt .mono');
    const cs = getComputedStyle(mono);
    return { bodyFont: cs.fontFamily, body: getComputedStyle(td).color, bodyPx: getComputedStyle(td).fontSize, monoPx: cs.fontSize, monoColor: cs.color, monoWeight: cs.fontWeight };
  });

/** 表头/内容居中程度：每格「文字墨迹中心」与「格子盒子中心」的偏差 */
const align = () =>
  page.evaluate(() => {
    const tbl = document.querySelector('[data-testid="brush-table"]');
    const boxCenter = (r) => (r.left + r.right) / 2;
    const inkCenter = (el) => {
      const btns = [...el.querySelectorAll("button")];
      if (btns.length) {
        const rs = btns.map((b) => b.getBoundingClientRect());
        return (Math.min(...rs.map((r) => r.left)) + Math.max(...rs.map((r) => r.right))) / 2;
      }
      const rg = document.createRange();
      rg.selectNodeContents(el);
      return boxCenter(rg.getBoundingClientRect());
    };
    const dev = (el) => Math.round(Math.abs(inkCenter(el) - boxCenter(el.getBoundingClientRect())));
    const filled = (tr) => [...tr.children].filter((td) => td.textContent.trim() && !td.querySelector(".skbar"));
    const ths = [...tbl.querySelectorAll("thead th")];
    const sum = tbl.querySelector("tbody tr.sum");
    const sumCells = filled(sum);
    return {
      thAlign: [...new Set(ths.map((t) => getComputedStyle(t).textAlign))],
      tdAlign: [...new Set([...tbl.querySelectorAll("tbody td")].map((t) => getComputedStyle(t).textAlign))],
      thDev: ths.map(dev),
      dtDev: filled(tbl.querySelector("tbody tr.dt")).map(dev),
      sumDev: sumCells.map(dev),
      // 「N 单」是旧版右对齐最显眼的那一格（汇总行 td 序：空 / 标题 colspan2 / 单数 / 金额 / 佣金 / 合计）
      orderCell: { text: sumCells[1].textContent.trim(), dev: dev(sumCells[1]) },
      grpAlign: getComputedStyle(tbl.querySelector("tbody tr.grp td")).textAlign,
    };
  });

const st = await structure();
console.log("表头:", st.heads.join(" | "));
console.log("列宽:", st.widths.join(" / "));

if (st.heads.includes("合计")) ok("B1 表头有「合计」列");
else bad("B1 表头缺「合计」列", st.heads.join(","));
if (st.heads.indexOf("合计") === st.heads.indexOf("操作") - 1) ok("B2 合计列紧邻操作列左侧（数值列成组）");
else bad("B2 合计列位置不对", st.heads.join(","));
if (st.spans.every((n) => n === st.cols)) ok(`B3 每行单元格数 == 表头列数 ${st.cols}（colspan 无遗漏）`);
else bad("B3 行与表头列数不齐", JSON.stringify([...new Set(st.spans)]));

const m = await money();
const badDetail = m.detail.filter((d) => Math.abs((d.amount || 0) + (d.commission || 0) - d.total) > 0.01);
if (m.detail.length && !badDetail.length) ok(`B4 ${m.detail.length} 条明细行的合计 == 金额 + 佣金`);
else bad("B4 明细行合计口径不符", JSON.stringify(badDetail.slice(0, 3)));
const badSum = m.sums.filter(
  (s) => s.total === null ? s.amount !== null || s.commission !== null : Math.abs((s.amount ?? 0) + (s.commission ?? 0) - s.total) > 0.01
);
if (m.sums.length && !badSum.length) ok(`B5 ${m.sums.length} 条汇总行合计取后端同源两数（⛔ 累加本页行）`);
else bad("B5 汇总行合计口径不符", JSON.stringify(badSum.slice(0, 3)));

const g = await gap();
console.log("空白:", JSON.stringify(g));
if (g.gap <= 260) ok(`C1 店铺→订单号空白 ${g.gap}px（改造前 ≈528px 由店铺列独吞）`);
else bad("C1 店铺列仍独吞富余", `${g.gap}px`);
if (g.monoW > 0 && g.monoW <= g.orderCol) ok(`C2 订单号 ${g.monoFull} 位在 ${g.orderCol}px 列内完整显示`);
else bad("C2 订单号超出列宽", JSON.stringify(g));

const t = await type();
const bodyPx = parseFloat(t.bodyPx);
const monoPx = parseFloat(t.monoPx);
if (monoPx > bodyPx) ok(`D1 订单号 ${monoPx}px > 正文 ${bodyPx}px`);
else bad("D1 订单号未放大", `${monoPx} vs ${bodyPx}`);
if (t.monoColor === t.body) ok(`D2 订单号与正文同色（${t.body}），⛔ 又退回浅灰`);
else bad("D2 订单号仍降灰", `${t.monoColor} vs ${t.body}`);
if (t.body === "rgb(30, 41, 59)") ok("D3 明细文字用 --color-text #1e293b");
else bad("D3 明细文字色未加深", t.body);

const al = await align();
console.log("居中偏差:", JSON.stringify(al));
if (al.thAlign.length === 1 && al.thAlign[0] === "center") ok("G1 表头全部居中（含金额/佣金/合计，旧版右对齐）");
else bad("G1 表头对齐不统一", JSON.stringify(al.thAlign));
const tdOff = al.tdAlign.filter((a) => a !== "center");
if (tdOff.length === 1 && tdOff[0] === "left" && al.grpAlign === "left")
  ok("G2 单元格只有组名行左对齐（通栏分段标题，按设计保留），其余全居中");
else bad("G2 出现意外的对齐侧", JSON.stringify({ tdAlign: al.tdAlign, grpAlign: al.grpAlign }));
const maxDev = Math.max(...al.thDev, ...al.dtDev, ...al.sumDev);
if (maxDev <= 3) ok(`G3 表头/明细/汇总的墨迹中心与格心偏差 ≤3px（实测最大 ${maxDev}px）`);
else bad("G3 内容未真正落在列中心", JSON.stringify(al));
if (al.orderCell.dev <= 3) ok(`G4 汇总行「${al.orderCell.text}」居中在订单号列（旧版右贴边）`);
else bad("G4 汇总行单数仍偏侧", JSON.stringify(al.orderCell));
if (Math.max(...al.dtDev.slice(7)) <= 3) ok("G5 操作列按钮组与「操作」表头同轴（flex 需 justify-content）");
else bad("G5 操作列按钮未居中", JSON.stringify(al.dtDev));

await page.screenshot({ path: join(OUT, "cols-1500.png") });

// 极端档：字号放大 1.3 + 窄屏 840，验证「不截断、不溢出卡片」
await page.evaluate(() => document.documentElement.style.setProperty("--font-scale", "1.3"));
await sleep(400);
const wide = await page.evaluate(() => {
  const tbl = document.querySelector('[data-testid="brush-table"]');
  const card = tbl.closest(".card");
  const mono = document.querySelector('[data-testid="brush-table"] tbody tr.dt .mono');
  const m = mono.getBoundingClientRect();
  const col = mono.closest("td").getBoundingClientRect();
  return {
    overflow: Math.round(tbl.getBoundingClientRect().right - card.getBoundingClientRect().right),
    monoRoom: Math.round(col.right - m.right),
    monoText: mono.textContent.trim(),
  };
});
if (wide.overflow <= 1) ok(`E1 字号 1.3：表格未溢出卡片（${wide.overflow}px）`);
else bad("E1 字号 1.3 表格溢出卡片", JSON.stringify(wide));
if (wide.monoRoom >= 0) ok(`E2 字号 1.3：${wide.monoText} 订单号完整（列内余量 ${wide.monoRoom}px）`);
else bad("E2 字号 1.3 订单号被切", JSON.stringify(wide));
await page.screenshot({ path: join(OUT, "cols-1500-scale13.png") });

await page.setViewportSize({ width: 840, height: 950 });
await sleep(500);
const narrow = await page.evaluate(() => {
  const tbl = document.querySelector('[data-testid="brush-table"]');
  const card = tbl.closest(".card");
  const mono = document.querySelector('[data-testid="brush-table"] tbody tr.dt .mono');
  const td = mono.closest("td");
  const last = [...document.querySelectorAll("[data-testid='brush-table'] tbody tr.dt td")].pop();
  // 判据 = 卡片的**边框右缘**（真正会裁掉东西的那条线），不是内容盒
  const cardRight = card.getBoundingClientRect().right;
  return {
    overflow: Math.round(tbl.getBoundingClientRect().right - cardRight),
    opsCut: Math.round(last.getBoundingClientRect().right - cardRight),
    opsText: last.textContent.trim(),
    clipped: Math.round(td.getBoundingClientRect().right - mono.getBoundingClientRect().right),
    docScrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
});
if (narrow.overflow <= 0 && narrow.docScrollX <= 0)
  ok(`F1 窄屏 840 + 字号 1.3：8 列全在卡片边框内（余量 ${-narrow.overflow}px）`);
else bad("F1 窄屏表格顶穿卡片", JSON.stringify(narrow));
if (narrow.opsCut <= 0) ok(`F2 窄屏最右列「${narrow.opsText}」未被卡片右缘切掉`);
else bad("F2 窄屏最右列被切", JSON.stringify(narrow));
if (narrow.clipped >= 0) ok("F3 窄屏订单号仍在列内（店名换行让位）");
else bad("F3 窄屏订单号被切", JSON.stringify(narrow));
await page.screenshot({ path: join(OUT, "cols-840-scale13.png") });

await browser.close();
console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
process.exit(fail ? 1 : 0);
