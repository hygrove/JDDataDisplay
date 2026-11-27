// 验证刷单数据页（/brush-order）的展示判定纯函数与关键结构约束。
//
// 为什么需要这个脚本（ai-rules §3「判定与渲染分离」）：
//   刷单页最容易出的三类事故都不在浏览器里，而在「算错」里——
//   ① 把 null 当 0（源表没填佣金 → 显示 ¥0.00，读起来像「这单没成本」）；
//   ② 前端自己累加本页行当成区间合计（每页只装几十行，KPI 会静默偏小）；
//   ③ 分页把一组拆到两页（汇总行跟着分裂，同一天出现两次小计）。
//   这些用「打开页面看一眼」很难发现（数据少时看着都对），所以锁成断言。
//
// 另外锁几条**结构**约束（读源码文本断言）：
//   概览面板零写按钮、明细是默认视图、蓝色主题只在 .brush 局部（全局仍是品牌红）、
//   侧栏入口不能落进带 v-if="route.params.moduleId" 的店铺分组。
//   这些是第 2/3 轮用户明确拍板的行为，回归时最容易被「顺手改回去」。
//
// 运行：npm run verify:brush
import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  BRUSH_DEFAULT_PAGE_SIZE,
  BRUSH_PAGE_SIZES,
  BRUSH_TOKEN_KEY,
  BRUSH_TOKEN_TTL_KEY,
  CHART_GEO,
  DONUT_COLORS,
  advanceStream,
  alertSummary,
  brushGroupTitle,
  brushPageInfo,
  brushPageItems,
  brushRangeLabel,
  brushRowCount,
  brushSummaryLabel,
  brushTotal,
  brushExportFilename,
  brushExportMonthOptions,
  brushExportYearOptions,
  buildBrushLines,
  buildBrushQuery,
  classifyBrushError,
  clampPageSize,
  currentMonthRange,
  defaultBrushExportPeriod,
  defaultBrushRange,
  donut,
  formatMinute,
  formatMoney,
  formatYuan,
  isFullBrushRange,
  kpiCards,
  niceMax,
  parseBrushError,
  rankingChart,
  resetBrushRange,
  shopOptions,
  shouldRebaseBrushRange,
  toBrushPayload,
  tombstoneFromFields,
  validateBrushForm,
  warningTone,
} from "./src/modules/brushOrder.ts";
import { monthKeyOfRange } from "./src/utils/month.ts";
import { OPS_TOKEN_KEY } from "./src/modules/opsDaily.ts";

// npm script 的工作目录恒等于 package 根（frontend/），比 import.meta.url 稳：
// 本脚本会被 esbuild 打包到 node_modules/.cache/ 再执行，__dirname 会指错地方。
const ROOT = process.cwd();
const VIEW = readFileSync(join(ROOT, "src", "views", "BrushOrderView.vue"), "utf8");
const OVERVIEW = readFileSync(join(ROOT, "src", "components", "brush", "BrushOverview.vue"), "utf8");
const DATE_PICKER = readFileSync(join(ROOT, "src", "components", "DateRangePicker.vue"), "utf8");
const APP_VUE = readFileSync(join(ROOT, "src", "App.vue"), "utf8");
const ROUTER = readFileSync(join(ROOT, "src", "router.ts"), "utf8");
const API = readFileSync(join(ROOT, "src", "api.ts"), "utf8");
const STYLE_CSS = readFileSync(join(ROOT, "src", "style.css"), "utf8");

let pass = 0;
let fail = 0;

function eq(actual, expected, label) {
  const A = JSON.stringify(actual);
  const E = JSON.stringify(expected);
  if (A === E) pass++;
  else {
    fail++;
    console.log(`FAIL ${label}\n  期望 ${E}\n  实际 ${A}`);
  }
}

function ok(label) {
  pass++;
}

function has(haystack, needle, label) {
  eq(haystack.includes(needle), true, `${label}（应含 ${JSON.stringify(needle)}）`);
}

function hasNot(haystack, needle, label) {
  eq(haystack.includes(needle), false, `${label}（不应含 ${JSON.stringify(needle)}）`);
}

// ============================================================
// 1. NULL 与 0 分离：源表没填 ≠ 填了 0
// ============================================================
eq(formatMoney(1234.5), "1,234.50", "金额千分位 + 两位小数");
eq(formatMoney(9876543.217), "9,876,543.22", "大额金额四舍五入到分");
eq(formatMoney(999.9), "999.90", "不足千位也补齐小数位（列对齐）");
eq(formatMoney(null), "—", "null 金额显示破折号，⛔ 显示 0.00");
eq(formatMoney(undefined), "—", "undefined 同 null");
eq(formatMoney(NaN), "—", "NaN 不当数字渲染");
eq(formatMoney(0), "0.00", "真实 0 是业务值，必须显示 0.00");
eq(formatYuan(null), "—", "空值不带 ¥（¥— 读起来像「金额为负的破折号」）");
eq(formatYuan(0), "¥0.00", "0 带 ¥");
eq(formatYuan(8400), "¥8,400.00", "图表标注带 ¥");
// 合计列 = 金额 + 佣金（明细行与汇总行同口径，与 /shops 的 total 一致）
eq(brushTotal(128, 10), 138, "合计 = 金额 + 佣金");
eq(brushTotal(128, null), 128, "源表未填佣金 → 按 0 计，⛔ 整格显示破折号");
eq(brushTotal(null, 10), 10, "源表未填金额 → 只剩佣金");
eq(brushTotal(null, null), null, "两值皆空才是「—」（0 与「没填」必须区分）");
eq(brushTotal(0, 0), 0, "真实 0 支出仍是 0.00，⛔ 退化成破折号");
eq(formatMoney(brushTotal(608, 41)), "649.00", "汇总行合计与后端同源两数相加（⛔ 累加本页行）");
eq(
  // 后端 last_ingested_at 是 UTC ISO，本地展示必须换算，⛔ 原样甩给用户
  /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(formatMinute("2026-11-24T03:15:22+00:00")),
  true,
  "导入时间裁到本地「到分钟」",
);
eq(formatMinute(null), "—", "从未导入显示破折号");
eq(formatMinute("不是时间"), "不是时间", "解析不了就原样回显，不编造时间");

// ============================================================
// 2. 查询串与每页白名单（第 2 轮需求第 7 条）
// ============================================================
eq(BRUSH_PAGE_SIZES, [20, 30, 50], "每页行数白名单 20/30/50");
eq(BRUSH_DEFAULT_PAGE_SIZE, 50, "默认 50 条一页");
eq(clampPageSize("30"), 30, "字符串 30 归一成数字");
eq(clampPageSize(20), 20, "20 命中白名单");
eq(clampPageSize(25), 50, "不在白名单的值退回默认 50（⛔ 原样下发）");
eq(clampPageSize(undefined), 50, "未选时用默认");
eq(clampPageSize("abc"), 50, "非法值不产生 NaN 查询参数");
eq(
  buildBrushQuery({ start: "2026-11-23", end: "", shop: undefined, page: 2, page_size: 20 }),
  "start=2026-11-23&page=2&page_size=20",
  "空串 / undefined 键不下发（否则后端按空店铺筛成空集）",
);
eq(
  buildBrushQuery({ shop: "示例旗舰店" }),
  `shop=${encodeURIComponent("示例旗舰店")}`,
  "中文店名正确编码",
);
eq(buildBrushQuery({ level: "warn", limit: 200 }), "level=warn&limit=200", "告警接口复用同一条拼串逻辑");
eq(buildBrushQuery({}), "", "空参数不产生前导 &");
// 墓碑接口必须编码订单号（纯数字，但防止将来出现带空格/符号的历史脏值）
has(API, "encodeURIComponent(orderNo)", "撤销墓碑的订单号走 URL 编码");
// 两个模块的写令牌受众独立（密钥派生前缀不同），⛔ 共用一个 sessionStorage 键
eq(BRUSH_TOKEN_KEY !== OPS_TOKEN_KEY, true, "刷单写令牌键与运营数据页不同名");
eq(BRUSH_TOKEN_KEY, "jd.brush-write-token.v1", "刷单令牌键定名（改了会让已验证的会话失效）");
eq(
  typeof BRUSH_TOKEN_TTL_KEY === "string" && BRUSH_TOKEN_TTL_KEY !== BRUSH_TOKEN_KEY,
  true,
  "有效期键有定义且不与令牌键冲突",
);
has(API, "sessionStorage", "令牌存 sessionStorage：关标签页即失效，⛔ 不落盘");
hasNot(API, "localStorage.setItem(BRUSH", "刷单令牌不写 localStorage");

// ============================================================
// 3. 默认区间 = 数据最近一天（第 2 轮需求第 4 条）
// ============================================================
eq(defaultBrushRange("2026-11-23"), { start: "2026-11-23", end: "2026-11-23" }, "默认落在数据最新日当天");
eq(defaultBrushRange(null), { start: "", end: "" }, "库里没数据时不编造区间");
eq(defaultBrushRange(""), { start: "", end: "" }, "空串 data_through 同样返回空区间");
eq(resetBrushRange("2026-11-23"), defaultBrushRange("2026-11-23"), "重置与「最近一天」快捷是同一条算法（⛔ 两份口径）");
// ⚠️ 跨月边界：最新日是月初 1 号，起点必须留在当月内（recentDaysRange 不含前一天）
eq(defaultBrushRange("2026-12-01"), { start: "2026-12-01", end: "2026-12-01" }, "月初当天不跨回上月");
// 只有一天数据时，「全区间」优先于「最近一天」（两者区间相同，但说「全区间」更准）
const meta = { date_from: "2026-10-01", data_through: "2026-11-23" };
eq(isFullBrushRange("2026-10-01", "2026-11-23", meta), true, "两端等于数据边界 → 全区间");
// 刷新后的「最近一天」跟随：只在用户没改过默认区间（旧上界单日）时才重锚
eq(shouldRebaseBrushRange("2026-11-23", "2026-11-23", "2026-11-23", "2026-11-25"), true,
  "旧默认「最近一天」→ 跟随新 data_through");
eq(shouldRebaseBrushRange("2026-11-01", "2026-11-23", "2026-11-23", "2026-11-25"), false,
  "手工筛选区间不跟随（不打断正在看的结果）");
eq(shouldRebaseBrushRange("2026-11-23", "2026-11-23", "2026-11-23", "2026-11-23"), false,
  "data_through 未变化不重锚");
eq(shouldRebaseBrushRange("2026-11-23", "2026-11-23", "", "2026-11-25"), false,
  "首次有数据不把空区间强行改成单日");
eq(shouldRebaseBrushRange("2026-11-23", "2026-11-23", "2026-11-23", null), false,
  "新上界为空不重锚");
eq(isFullBrushRange("2026-10-02", "2026-11-23", meta), false, "起点挪一天就不再是全区间");
eq(isFullBrushRange("2026-10-01", "2026-11-23", null), false, "meta 未就绪时不下「全区间」结论");
eq(brushRangeLabel("2026-10-01", "2026-11-23", meta), "全区间", "全区间文案");
eq(brushRangeLabel("2026-11-23", "2026-11-23", meta), "最近一天 · 2026-11-23", "最近一天带日期");
eq(brushRangeLabel("2026-11-20", "2026-11-22", meta), "2026-11-20 ~ 2026-11-22", "普通区间用起止");
eq(brushRangeLabel("", "", meta), "全区间", "未筛选时空串对也显示全区间");
eq(brushRangeLabel("2026-11-23", "2026-11-23", { date_from: "2026-11-23", data_through: "2026-11-23" }), "全区间", "库里只有一天 → 全区间优先");
eq(brushRangeLabel("2026-11-23", "2026-11-23", null), "2026-11-23", "meta 缺失时单日只显示日期");
// 当月区间随数据裁剪（月份面板点「11 月」时铺的就是这个）
const pad2 = (n) => String(n).padStart(2, "0");
const now = new Date();
const todayStr = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
const monthFirst = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-01`;
eq(
  currentMonthRange({ date_from: monthFirst, data_through: todayStr }),
  { start: monthFirst, end: todayStr },
  "当月整月按 data_through 截断（不越到未来日期）",
);

// ============================================================
// 4. 月份高亮判定（DESIGN.md 差异 6：单一判定落在 utils/month）
//    ⚠️ 朴素「年月相同就高亮」会在用户手改起止缩窄区间后继续亮着，
//       高亮必须与「点月份实际会得到什么」逐字相等。
// ============================================================
eq(monthKeyOfRange("2026-11-01", "2026-11-30"), "2026-11", "整月命中该月 key");
eq(monthKeyOfRange("2026-02-01", "2026-02-28"), "2026-02", "平年 2 月整月命中");
eq(monthKeyOfRange("2028-02-01", "2028-02-29"), "2028-02", "闰年 2 月按 29 天命中（月末取实际天数）");
eq(monthKeyOfRange("2026-11-05", "2026-11-23"), "", "月内缩窄区间不算整月");
eq(monthKeyOfRange("2026-10-01", "2026-11-30"), "", "跨月区间不属于任何单月");
// 裁剪语义：11 月整月在 max=11-23 处被裁成 11-01~11-23 ⇒ 只有裁剪后的区间才算命中
eq(monthKeyOfRange("2026-11-01", "2026-11-23", "2026-10-01", "2026-11-23"), "2026-11", "与数据区间取交集后的整月仍算命中");
eq(monthKeyOfRange("2026-11-01", "2026-11-30", "2026-10-01", "2026-11-23"), "", "超出 data_through 的月末不算命中");
eq(monthKeyOfRange("2026-10-01", "2026-10-31", "2026-10-05", "2026-11-23"), "", "起点被 date_from 裁掉 ⇒ 不是那个月的整月");
eq(monthKeyOfRange("2026-10-05", "2026-10-31", "2026-10-05", "2026-11-23"), "2026-10", "裁剪后两端吻合才高亮");
eq(monthKeyOfRange("", ""), "", "空区间不命中");
has(DATE_PICKER, "monthKeyOfRange(", "月份高亮委托给 utils/month 的单一判定（⛔ 组件内自算）");
hasNot(DATE_PICKER, "start.slice(0, 7) === end.slice(0, 7)", "组件里没有第二份「年月相同即整月」的朴素判断");

// ============================================================
// 5. 行序：组头 / 明细 / 汇总 + 跨页连续编号（第 2 轮需求第 3 条）
// ============================================================
const row = (id, date, shop, order_no, amount, commission, is_manual = false) => ({
  id, date, shop, order_no, amount, commission, is_manual,
});
const dataPage1 = {
  groups: [
    {
      key: "2026-11-23",
      rows: [row(1, "2026-11-23", "示例店A", "368943500001", 100, 5), row(2, "2026-11-23", "示例店A", "368943500002", null, null)],
      summary: { orders: 2, amount: 100, commission: 5 },
    },
    {
      key: "2026-11-22",
      rows: [row(3, "2026-11-22", "示例店B", "368943500003", 60, null, true)],
      summary: { orders: 1, amount: 60, commission: null },
    },
  ],
  kpi: { total_amount: 160, total_commission: 5, order_count: 3, day_count: 2 },
  page: 1,
  page_size: 20,
  page_start_index: 1,
  total_rows: 23,
  total_pages: 2,
  group_by: "date",
};
const lines1 = buildBrushLines(dataPage1);
eq(lines1.map((l) => l.kind), ["grp", "row", "row", "sum", "grp", "row", "sum"], "每组 = 组头 + 明细 + 汇总，且汇总在组尾");
eq(lines1.filter((l) => l.kind === "row").map((l) => l.seq), [1, 2, 3], "序号从 1 起连续（按日期分组）");
// ⚠️ 后端 page_start_index 是 **1 起**的全局序号（verify_brush_order_api.py 锁死「第 1 页 = 1」）。
//    前端把它当 0 起基数就会整页偏移 1：首行显示成 2、分页信息写成「本页 2–10」。
eq(buildBrushLines({ ...dataPage1, page_start_index: 1 }).find((l) => l.kind === "row").seq, 1, "首行序号 == page_start_index（1 起契约，⛔ 凭空 +1）");
eq(lines1.filter((l) => l.kind === "sum").every((l) => l.seq === undefined), true, "汇总行不占序号");
eq(lines1[0].text, "日期 2026-11-23 · 2 单", "按日期分组的组头文案");
eq(lines1[4].text, "日期 2026-11-22 · 1 单", "第二组组头");
eq(lines1[3].label, "本日汇总", "按日期分组 → 本日汇总");
eq(lines1[3].amount, 100, "汇总金额取后端整组聚合（含 null 行，⛔ 前端累加本页）");
eq(lines1[3].commission, 5, "汇总佣金");
eq(lines1[6].commission, null, "整组没填佣金仍是 null，不是 0");
// 第二页：序号起点必须续上后端下发的 page_start_index，⛔ 从 1 重来
const dataPage2 = { ...dataPage1, page: 2, page_start_index: 4, total_rows: 6, total_pages: 2 };
eq(buildBrushLines(dataPage2).filter((l) => l.kind === "row").map((l) => l.seq), [4, 5, 6], "第 2 页序号接着第 1 页（跨页连续）");
// 按店铺分组：组头与汇总主语都换
const dataShop = {
  ...dataPage1,
  group_by: "shop",
  groups: [{ key: "示例店A", rows: dataPage1.groups[0].rows, summary: dataPage1.groups[0].summary }],
};
eq(buildBrushLines(dataShop)[0].text, "示例店A · 2 单", "按店铺分组的组头不带「日期」前缀");
eq(buildBrushLines(dataShop)[3].label, "本店汇总", "按店铺分组 → 本店汇总");
eq(brushGroupTitle("2026-11-23", 9, "date"), "日期 2026-11-23 · 9 单", "组头文案单测");
eq(brushGroupTitle("示例店A", 12, "shop"), "示例店A · 12 单", "店铺组头带单数");
eq(brushSummaryLabel("date"), "本日汇总", "汇总主语：日期");
eq(brushSummaryLabel("shop"), "本店汇总", "汇总主语：店铺");
eq(buildBrushLines(null), [], "无数据返回空数组，视图走空态而不是崩溃");

// ============================================================
// 6. 流式懒加载推进：单调递增 + 收敛（第 2 轮需求第 7 条）
// ============================================================
eq(advanceStream(0, 20), { shown: 8, done: false }, "首批 8 行");
eq(advanceStream(8, 20), { shown: 16, done: false }, "第二批累加");
eq(advanceStream(16, 20), { shown: 20, done: true }, "末批夹到 total 并停机");
eq(advanceStream(0, 3), { shown: 3, done: true }, "不足一批时一次出完");
eq(advanceStream(20, 20), { shown: 20, done: true }, "已到底不再增长（定时器必须停）");
eq(advanceStream(-5, 10).shown, 3, "负数 current 也只是少显示一批，⛔ 出现负数行");
{
  // 单调性与收敛：任何时刻 shown 只增不减，且有限步内一定 done
  let cur = 0;
  let steps = 0;
  const seen = [];
  while (steps < 100) {
    const next = advanceStream(cur, 50);
    seen.push(next.shown);
    cur = next.shown;
    steps++;
    if (next.done) break;
  }
  eq(seen[seen.length - 1], 50, "流式最终收敛到全部行（⛔ 停在半路）");
  eq(seen.every((v, i) => i === 0 || v > seen[i - 1]), true, "可见行数严格递增，不会回退闪烁");
  eq(steps, 7, "50 行按每批 8 行需 7 批（上界可控，不会长尾）");
}

// ============================================================
// 7. 分页信息文案与页码序列（「整组不拆分」要说给人看）
// ============================================================
eq(brushRowCount(dataPage1), 3, "本页明细数 = 各组行数之和");
eq(brushRowCount(null), 0, "无数据为 0");
eq(brushPageInfo(dataPage1), "共 23 条 · 2 页 · 每页 ≤20 行（整组不拆分） · 本页 1–3", "分页信息含「整组不拆分」说明");
eq(brushPageInfo(null), "—", "meta/data 未就绪时不显示半截文案");
eq(brushPageInfo({ ...dataPage1, groups: [] }), "共 23 条 · 2 页 · 每页 ≤20 行（整组不拆分） · 本页 0", "空页显示 0 而不是负数区间");
eq(brushPageItems(3, 9), [1, 2, 3, 4, null, 9], "首尾恒显，当前页左右各留 1 页，其余折叠为省略号");
eq(brushPageItems(1, 1), [1], "只有一页时只有一个按钮");
eq(brushPageItems(1, 3), [1, 2, 3], "页数少时全展开");
eq(brushPageItems(4, 9), [1, null, 3, 4, 5, null, 9], "中间页两侧都有折叠");
eq(brushPageItems(5, 5), [1, null, 4, 5], "末页：首屏与当前页之间才折叠");
eq(brushPageItems(99, 5), [1, null, 4, 5], "越界页码夹到末页（⛔ 渲染空按钮）");
eq(brushPageItems(0, 5), [1, 2, null, 5], "页码 0 夹到第 1 页");
eq(brushPageItems(1, 0), [], "总页数 0 不产生按钮");
eq(brushPageItems(3, 9).filter((p) => p !== null).filter((p, i, a) => a.indexOf(p) !== i).length, 0, "同一页码不出现两次");
// 组为最小分页单位：装箱在服务端，前端只锁「页数文案与后端下发一致」的读法
eq(brushPageInfo({ ...dataPage1, page_size: 20, total_pages: 5, page_start_index: 44, groups: [dataPage1.groups[0]] }),
  "共 23 条 · 5 页 · 每页 ≤20 行（整组不拆分） · 本页 44–45",
  "每页 20 时序号段直接跟 page_start_index（组不跨页 ⇒ 页数为 5）");

// ============================================================
// 8. 排名横向堆叠柱：总额 = 金额 + 佣金（第 3 轮需求第 6 条）
// ============================================================
eq(niceMax(8734), 10000, "上界取整到 1/2/5 × 10^k");
eq(niceMax(8400), 10000, "8400 → 10000（⛔ 9000：4 等分会得出 2.3k/6.8k 的碎刻度）");
eq(niceMax(2100), 5000, "2100 → 5000（跨过 2 档）");
eq(niceMax(2000), 2000, "恰好 2×10^k 时不再放大");
eq(niceMax(1000), 1000, "整千值不被 log10 浮点误差抬高");
eq(niceMax(0), 1, "0 兜到 1，避免除零");
eq(niceMax(-5), 1, "负数兜到 1");
eq(niceMax(NaN), 1, "NaN 兜到 1");
const shopsAgg = [
  { shop: "示例旗舰店甲", amount: 8000, commission: 400, orders: 12, total: 8400 },
  { shop: "示例旗舰店乙", amount: 3000, commission: 0, orders: 5, total: 3000 },
  { shop: "示例旗舰店丙", amount: null, commission: 100, orders: 2, total: 100 },
];
const chart = rankingChart(shopsAgg);
eq(chart.bars.map((b) => b.shop), ["示例旗舰店甲", "示例旗舰店乙", "示例旗舰店丙"], "柱序沿用后端倒序（⛔ 前端偷排）");
eq(chart.bars.map((b) => b.rank), [1, 2, 3], "名次按返回顺序编号");
eq(chart.bars.every((b) => b.total === b.amount + b.commission), true, "柱长 = 金额 + 佣金（刷单总成本口径）");
eq(chart.bars[0].total, 8400, "榜首总额 8400");
eq(chart.bars[2].amount, 0, "null 金额按 0 参与堆叠（柱长仍由佣金给出）");
eq(chart.innerWidth, CHART_GEO.W - CHART_GEO.L - CHART_GEO.R, "内区宽度 = 画布 − 名区 − 数值区");
eq(chart.bars.every((b) => b.wAmount + b.wCommission <= chart.innerWidth + 1e-9), true, "任何一根柱都不溢出内区");
eq(chart.bars[1].wCommission, 0, "佣金为 0 不画第二层（不留 2px 假段）");
eq(chart.bars[2].wCommission >= 2, true, "极小佣金仍可见（最小 2，避免「看着没有佣金」）");
eq(chart.ticks.length, CHART_GEO.GRID + 1, "刻度数 = 网格数 + 1");
eq(chart.ticks[0].x, CHART_GEO.L, "首刻度贴内区左边界");
eq(chart.ticks[0].text, "0", "起点刻度是 0");
eq(chart.ticks.map((t) => t.text), ["0", "2.5k", "5k", "7.5k", "10k"], "四等分后每格都是整齐值（可读性契约）");
eq(chart.ticks[chart.ticks.length - 1].text, "10k", "末刻度是上界（≥1000 用 k 缩写）");
eq(chart.ticks.every((t, i) => i === 0 || t.x > chart.ticks[i - 1].x), true, "刻度单调右移，不会重叠");
eq(chart.height, CHART_GEO.T + 3 * CHART_GEO.RH + CHART_GEO.PAD_BOTTOM, "画布高度随行数增长（店多不挤压）");
eq(rankingChart([]).bars.length, 0, "无店铺不画柱");
eq(rankingChart([{ shop: "长店名测试长店名测试长店名测试", amount: 10, commission: 1, orders: 1, total: 11 }]).bars[0].name.endsWith("…"), true, "超长店名截断加省略号");
eq(rankingChart([{ shop: "小写", amount: 5, commission: null, orders: 1, total: null }]).bars[0].total, 5, "total 缺失时回退为金额+佣金（不一根空柱）");

// ============================================================
// 9. 占比环：分母只用金额，⛔ 混入佣金
// ============================================================
const pieShops = [
  { shop: "示例旗舰店甲", amount: 6000, commission: 999999, orders: 10, total: 1005999 },
  { shop: "示例旗舰店乙", amount: 3000, commission: 10, orders: 5, total: 3010 },
  { shop: "示例旗舰店丙", amount: 1000, commission: 0, orders: 2, total: 1000 },
];
const pie = donut(pieShops);
eq(pie.segs.map((s) => Number(s.pct.toFixed(1))), [60, 30, 10], "占比分母只用金额（巨额佣金不会把甲店压成小扇区）");
eq(Math.round(pie.segs.reduce((a, s) => a + s.pct, 0)), 100, "各段相加 = 100%（不留缺口）");
eq(pie.background.startsWith("conic-gradient("), true, "直接可塞进 background");
eq(pie.background.includes("#2563eb 0.00% 60.00%"), true, "首段色标与百分比逐字对齐");
eq(pie.segs.map((s) => s.color), DONUT_COLORS.slice(0, 3), "配色按档位顺序分配");
eq(donut([...pieShops, ...pieShops, ...pieShops]).segs[6].color, DONUT_COLORS[0], "超过 6 家店铺时配色循环，不产生 undefined");
eq(pie.topPct, "60.0%", "中心主数字是榜首占比");
eq(pie.note, "共 3 家店铺 · 榜首 示例旗舰店甲", "脚注同时给家数和榜首名");
eq(donut([]).segs.length, 0, "无数据不画环");
eq(donut([]).background, "var(--color-surface-2)", "无数据用中性底（⛔ 残留上一轮的彩色环）");
eq(donut([]).topPct, "—", "无数据中心显示破折号");
eq(donut([{ shop: "全是空值", amount: null, commission: null, orders: 0, total: null }]).note, "当前筛选无数据", "分母为 0 时不进除零分支");

// ============================================================
// 10. KPI 卡：四张、无佣金率（第 3 轮需求第 5 条）
// ============================================================
const cards = kpiCards({ total_amount: 1234.5, total_commission: 64.8, order_count: 12, day_count: 2, shop_count: 4 }, { start: "2026-11-01", end: "2026-11-23" });
eq(cards.map((c) => c.label), ["区间总金额", "区间总佣金", "订单数", "覆盖天数"], "四张卡与拍板一致");
eq(cards.length, 4, "⛔ 佣金率卡已删除（第 3 轮需求第 5 条）");
eq(cards.some((c) => JSON.stringify(c).includes("佣金率")), false, "任何卡的文案里都不该再出现「佣金率」");
eq(cards[0].value, "¥1,234.50", "金额带 ¥ 与千分位");
eq(cards[0].note, "2026-11-01 ~ 2026-11-23", "合计卡标注区间，避免被当全库合计");
eq(cards[2].value, "12 单", "订单数取后端 kpi.order_count");
eq(cards[2].note, "4 家店铺", "订单数脚注 = 后端 kpi.shop_count（⛔ 前端数本页店铺）");
eq(cards[3].note, "日均金额 ¥617.25", "日均 = 后端合计 ÷ 后端天数（⛔ 本页行数累加）");
eq(kpiCards(null, { start: "", end: "" }), [], "kpi 未就绪返回空数组（不渲染 4 张 0 卡）");
eq(kpiCards({ total_amount: null, total_commission: null, order_count: 0, day_count: 0 }, { start: "x", end: "y" }).map((c) => c.value), ["—", "—", "0 单", "0 天"], "空区间：金额是破折号、计数是 0（语义不同）");
eq(kpiCards({ total_amount: null, total_commission: null, order_count: 0, day_count: 0 }, { start: "x", end: "y" })[2].note, "", "老后端无 shop_count ⇒ 脚注留空（⛔ 显示 NaN/null 家店铺）");
eq(kpiCards({ total_amount: 100, total_commission: 0, order_count: 1, day_count: 0 }, { start: "x", end: "y" })[3].note, "日均金额 ¥100.00", "day_count 为 0 时按 1 兜底，不产生 Infinity");

// ============================================================
// 11. 告警警示条（第 1 轮拍板：告警落库 + 页面警示条）
// ============================================================
eq(alertSummary({ info: 2, warn: 1 }), { text: "上次导入发现 3 条提醒（2 信息 · 1 警告）", danger: false }, "info+warn 计数与文案");
eq(alertSummary({ error: 1, warn: 2, info: 3 }), { text: "上次导入发现 6 条提醒（3 信息 · 2 警告 · 1 错误）", danger: true }, "含 error 时整条标红");
eq(alertSummary({ info: 0, warn: 0, error: 0 }), null, "计数全 0 → 不渲染警示条");
eq(alertSummary({}), null, "没有计数字段同样不渲染");
eq(alertSummary(null), null, "meta 未就绪不渲染");
eq(warningTone("error"), { tone: "error", label: "error" }, "error 档位");
eq(warningTone("warn"), { tone: "warn", label: "warn" }, "warn 档位");
eq(warningTone("debug"), { tone: "info", label: "debug" }, "未知级别按 info 上色，⛔ 整条不显示");
eq(warningTone("").label, "", "徽章文案保留库内原始值，便于对账");

// ============================================================
// 12. 写操作：预校验 + 载荷 + 错误分类（工单 05 的前端侧）
// ============================================================
const okForm = { date: "2026-11-23", shop: "示例店A", order_no: "368943501238", amount: "", commission: "" };
eq(validateBrushForm(okForm), {}, "订单号合法、金额留空 → 无错误");
eq(validateBrushForm({ ...okForm, date: "" }).date, "日期必填", "日期必填");
eq(validateBrushForm({ ...okForm, shop: "   " }).shop, "店铺必填", "全空格视为未填");
eq(validateBrushForm({ ...okForm, order_no: "123" }).order_no, "订单号需为 6–20 位数字", "过短拒绝");
eq(validateBrushForm({ ...okForm, order_no: "3689435012380000000000" }).order_no, "订单号需为 6–20 位数字", "过长拒绝");
eq(validateBrushForm({ ...okForm, order_no: "JD3689435" }).order_no, "订单号需为 6–20 位数字", "含字母拒绝");
eq(validateBrushForm({ ...okForm, order_no: " 368943501238 " }), {}, "前后空格先清洗再校验（粘贴常见）");
eq(validateBrushForm({ ...okForm, amount: "abc" }).amount, "金额需为数字", "非数字金额");
eq(validateBrushForm({ ...okForm, amount: "1,234" }).amount, "金额需为数字", "带千分位的粘贴值拒绝（避免静默存成 NaN）");
eq(validateBrushForm({ ...okForm, commission: "1e999" }).commission, "佣金需为数字", "无穷大拒绝");
eq(toBrushPayload({ ...okForm, amount: " 64.8 ", commission: "  " }), { date: "2026-11-23", shop: "示例店A", order_no: "368943501238", amount: 64.8, commission: null }, "留空 → null（源表未填语义）");
eq(toBrushPayload({ ...okForm, amount: "0" }).amount, 0, "填了 0 就提交 0，⛔ 被当成没填而转 null");
eq(parseBrushError(new Error('422 {"detail":{"message":"请修正表单中的红色提示","fields":{"order_no":"该订单号已存在（同一条补单不重复记账）"}}}')),
  { status: 422, body: { message: "请修正表单中的红色提示", fields: { order_no: "该订单号已存在（同一条补单不重复记账）" } } },
  "逐字段错误能从抛出的字符串里还原");
eq(parseBrushError(new Error('401 {"detail":"写操作令牌无效，请重新输入密码"}')).body.message, "写操作令牌无效，请重新输入密码", "detail 是字符串时也能取到文案");
eq(parseBrushError(new Error("500 网关超时")), { status: 500, body: null }, "非 JSON 错误体只保留状态码");
eq(parseBrushError(new Error("网络断了")), { status: 0, body: null }, "无状态码前缀时不猜状态");
eq(classifyBrushError(new Error('401 {"detail":"令牌无效"}')).kind, "auth", "401 → 重新输口令");
eq(classifyBrushError(new Error('503 {"detail":"未配置写口令"}')).kind, "disabled", "503 → 写入口关闭（⛔ 提示密码错误，那是误导）");
eq(classifyBrushError(new Error('422 {"detail":{"message":"请修正表单","fields":{"date":"日期必填"}}}')).kind, "invalid", "422 → 逐字段红字");
eq(classifyBrushError(new Error("TypeError: Failed to fetch")).kind, "offline", "网络中断单独成态");
eq(classifyBrushError(new Error("500 boom")).kind, "error", "其它错误走兜底文案");
eq(classifyBrushError(undefined).kind, "error", "非 Error 抛出值不崩溃");
// ⚠️ 这条锁的是「用 includes("401") 判断状态码」的经典事故：
//    订单号 / 后端文案里出现 401 时，不能把业务错误误判成需要重新输口令。
const trapErr = new Error('422 {"detail":{"message":"请修正表单中的红色提示","fields":{"order_no":"该订单号 401523000000 已存在"}}}');
eq(classifyBrushError(trapErr).kind, "invalid", "订单号里含「401」不会被误判成鉴权失效");
eq(classifyBrushError(trapErr).fields.order_no.includes("401523"), true, "字段原文透传，便于用户核对是哪一单");
eq(tombstoneFromFields({ order_no: "该订单号已被删除并登记墓碑（2026-11-24T02:00:00+00:00）" }, "368943500001"),
  { orderNo: "368943500001", detail: "该订单号已被删除并登记墓碑（2026-11-24T02:00:00+00:00）" },
  "命中墓碑 → 给出撤销入口所需的订单号");
eq(tombstoneFromFields({ order_no: "该订单号已存在（同一条补单不重复记账）" }, "368943500001"), null, "普通重复不弹撤销墓碑");
eq(tombstoneFromFields(undefined, "368943500001"), null, "无字段错误时返回 null");
eq(shopOptions(["示例店A", "示例店B"]), [{ value: "", label: "全部店铺" }, { value: "示例店A", label: "示例店A" }, { value: "示例店B", label: "示例店B" }], "店铺下拉首项 = 全部店铺（空串）");
eq(shopOptions([]).length, 1, "只有「全部店铺」时下拉不为空壳");

// ============================================================
// 12b. 导出期间选项（工单 08）：月份 / 年份 / 默认值 / 文件名
// ============================================================
// 期间选项必须与页面月份下拉同源（availableMonths），否则两处口径会漂移：
// 页面能筛到的月份，导出弹窗里选不到（或反之）。
const exportMeta = { date_from: "2026-09-20", data_through: "2026-11-23" };
eq(
  brushExportMonthOptions(exportMeta),
  [
    { value: "2026-11", label: "2026-11" },
    { value: "2026-10", label: "2026-10" },
    { value: "2026-09", label: "2026-09" },
  ],
  "月份选项 = 数据跨度逐月枚举，最新月在前"
);
eq(brushExportMonthOptions(null), [], "无 meta → 无月份可导（弹窗打开也是空下拉）");
eq(
  brushExportYearOptions({ date_from: "2025-12-01", data_through: "2026-11-23" }),
  [
    { value: "2026", label: "2026 年" },
    { value: "2025", label: "2025 年" },
  ],
  "年份选项由月份去重推出，跨年也在内，最新年在前"
);
eq(brushExportYearOptions(undefined), [], "无 meta → 无年份可导");
eq(defaultBrushExportPeriod("month", exportMeta), "2026-11", "默认导出月 = data_through 所在月");
eq(defaultBrushExportPeriod("year", exportMeta), "2026", "默认导出年 = data_through 所在年");
eq(defaultBrushExportPeriod("month", null), "", "无数据 → 默认期间为空（导出按钮据此禁用）");
eq(brushExportFilename("2026-11"), "刷单数据_2026-11.xlsx", "月份文件名与后端 filename_for 同规则");
eq(brushExportFilename("2026"), "刷单数据_2026年.xlsx", "年份文件名带「年」字");
eq(brushExportFilename(""), "刷单数据.xlsx", "无期间时回退通用名（⛔ 拼出 刷单数据_.xlsx）");

// ============================================================
// 13. 结构约束（读源码文本，锁住用户拍板的形态）
// ============================================================
// ① 明细是第一个且默认视图（第 3 轮需求第 1 条）
has(VIEW, 'const tab = ref<"table" | "chart">("table")', "默认视图 = 刷单明细");
has(VIEW, 'data-testid="brush-pane-table"', "明细面板有稳定 testid");
// ② 新增 / 删除都在明细视图的操作列，概览页零写按钮（第 3 轮需求第 2 条）
hasNot(OVERVIEW, "<button", "数据概览面板内 0 个按钮（纯展示）");
const chartPane = VIEW.slice(VIEW.indexOf('data-testid="brush-pane-chart"'), VIEW.indexOf('data-testid="brush-pane-table"'));
hasNot(chartPane, "brush-add-open", "概览面板没有新增入口");
hasNot(chartPane, "brush-del", "概览面板没有删除入口");
has(chartPane, "<BrushOverview", "概览面板只挂 BrushOverview");
has(VIEW, 'data-testid="brush-add-open"', "新增入口在明细面板表头区");
has(VIEW, "'brush-del-' + ln.row.order_no", "删除按钮逐行渲染在操作列");
// ③ 日期控件复用生产 DateRangePicker（第 4 轮需求第 1 条：对齐 POP 页的 date-range-quick）
has(VIEW, "<DateRangePicker", "起止日期用生产控件（⛔ 另写一个 input[type=date]）");
has(VIEW, "show-last-day", "本页启用「最近一天」快捷（默认视图所需）");
has(DATE_PICKER, 'data-testid="date-range-quick"', "快捷区间容器沿用 POP 页的 testid");
// ③b 「日期选不上」的两道回归钉（2026-11-25 实测 bug）
//     根因：格子是 <span> 且组件被包进 <label> → label 把点 span 的点击转发给它的
//     第一个 labelable 后代（触发按钮）→ openPanel() 每次选日都把 pending 重置回 props。
//     浏览器实测：点格子后触发按钮的 click 计数 +1、高亮停在原区间端点。
{
  // ⛔ 直接在原文上找 <label> / <span>：解释这个坑的注释里就写着这两个字面量，
  //    会把断言点着（实测假红过一次）。判定一律先看去掉注释后的模板。
  const tpl = VIEW.replace(/<!--[\s\S]*?-->/g, "");
  const dp = DATE_PICKER.replace(/<!--[\s\S]*?-->/g, "");
  const beforePicker = tpl.slice(0, tpl.indexOf("<DateRangePicker"));
  eq(
    beforePicker.lastIndexOf("<label") > beforePicker.lastIndexOf("</label"),
    false,
    "本页没把 DateRangePicker 包进 <label>（会被转发点击重置面板）"
  );
  const gridBlock = dp.slice(dp.indexOf('class="drp-grid"'), dp.indexOf('pick(d)'));
  has(gridBlock, "<button", "日历格子是 <button>（interactive content，包进 label 也不转发）");
  hasNot(gridBlock, "<span", "⛔ 日历格子退回 <span>");
  const cellRule = dp.slice(dp.indexOf(".cell {"), dp.indexOf("}", dp.indexOf(".cell {")));
  has(cellRule, "border: none", ".cell 复位 button 的 UA 边框");
  has(cellRule, "background: transparent", ".cell 复位 button 的 UA 底色");
}
// ④ 蓝色主题只在本页作用域内，全局仍是品牌红
eq(STYLE_CSS.includes("--color-brand: #e1251b"), true, "全局品牌红未被改动");
eq(STYLE_CSS.includes("#2563eb"), true, "全局只有链接色是蓝（不是品牌色）");
eq((VIEW.match(/--color-brand: #2563eb/g) || []).length, 1, "本页只有一处品牌蓝覆盖声明（⛔ 复制到多个选择器）");
// 令牌声明本身存在还不够：AppDialog 把内容 teleport 到 body，⛔ 每个弹层槽内
// 必须有 .dlg-brush 包裹层，否则弹层里的 --color-brand 仍是全局红。
// （实测踩过：CSS 写了 `.brush, .dlg-brush` 却没有任何模板用到 .dlg-brush，
//   新增弹层的保存按钮是红色的，verify 只看 CSS 有 .dlg-brush 就误判通过。）
{
  const nDialogs = (VIEW.match(/<AppDialog[\s>]/g) || []).length;
  const nWrappers = (VIEW.match(/<div class="dlg-brush">/g) || []).length;
  eq(nDialogs > 0, true, "模板里确有 AppDialog 弹层");
  eq(nWrappers, nDialogs, `每个弹层槽都包了 .dlg-brush（${nWrappers}/${nDialogs}）`);
}
hasNot(VIEW, "var(--el-", "本页不直接引用 EP 变量（颜色只从本项目令牌出，verify:ep 同规则）");
hasNot(OVERVIEW, "var(--el-", "概览组件同样只吃本项目令牌");
// ⑤ 侧栏入口：放在「业务模块」节内、店铺分组之前（独立路由没有 moduleId 参数）
const navIdx = APP_VUE.indexOf('data-testid="app-nav-ops-daily"');
const brushIdx = APP_VUE.indexOf('data-testid="app-nav-brush-order"');
const shopsIdx = APP_VUE.indexOf('data-testid="app-nav-shops"');
eq(brushIdx > navIdx && brushIdx < shopsIdx, true, "刷单入口排在店铺运营数据之后、店铺分组之前");
// 入口标签自身不能带 v-if="route.params.moduleId"：/brush-order 是独立路由，没有该参数
const brushTag = APP_VUE.slice(APP_VUE.lastIndexOf("<router-link", brushIdx), APP_VUE.indexOf("</router-link>", brushIdx));
eq(brushTag.includes("v-if"), false, "刷单入口自身不带 v-if（否则整项永远不渲染）");
// ⑥ 路由与首屏遮罩名单同步（懒加载 chunk 的独立页都要点亮遮罩）
has(ROUTER, 'path: "/brush-order"', "路由已注册");
has(ROUTER, 'name: "brush-order"', "路由有稳定 name");
// ⚠️ 必须断言 beforeEach **函数体内**的名单：只写 has(ROUTER, '"brush-order"')
//    会被 routes 数组里的同名 name 满足，遮罩漏配照样绿灯（实测踩过）。
const GUARD = ROUTER.slice(ROUTER.indexOf("router.beforeEach"), ROUTER.indexOf("router.onError"));
for (const n of ["spu-analysis", "inventory", "ops-daily", "brush-order"]) {
  has(GUARD, `to.name === "${n}"`, `遮罩名单含 ${n}`);
}
// 名单与页面内的复位必须成对：只点亮不复位 = 遮罩永久卡住
has(VIEW, "ui.setNavigating(false)", "本页 onMounted 会接棒复位 navigating");
// ⑦ 后端契约字段名不在前端改名（只读断言：视图里出现的字段名都来自 response_model）
for (const f of ["page_start_index", "total_rows", "total_pages", "order_no", "is_manual", "write_enabled", "warning_counts", "data_through", "last_ingested_at"]) {
  has(VIEW + API, f, `契约字段 ${f} 在前端保持原名`);
}

// ⑦b 手动刷新（2026-11-26）：按钮放页头，两个 Tab 共用；重拉逻辑走纯函数判定
const hdStart = VIEW.indexOf('<div class="hd">');
const alertStart = VIEW.indexOf('data-testid="brush-alert"');
const refreshBtnIdx = VIEW.indexOf('data-testid="brush-refresh-btn"');
eq(hdStart >= 0 && refreshBtnIdx > hdStart && refreshBtnIdx < alertStart, true,
  "刷新按钮位于页头（两个 Tab 共用，⛔ 塞进某个 pane）");
eq((VIEW.match(/data-testid="brush-refresh-btn"/g) || []).length, 1, "刷新按钮全页唯一");
has(VIEW, 'data-testid="brush-refresh-pill"', "刷新结果胶囊有稳定 testid");
has(VIEW, "postBrushRefresh", "视图调用 postBrushRefresh");
has(API, '"/brush-order/refresh"', "api.ts 指向 /api/brush-order/refresh");
has(VIEW, "shouldRebaseBrushRange", "「最近一天」跟随判定走纯函数（本文件已断言）");
hasNot(chartPane, "brush-refresh-btn", "概览面板内不重复放刷新按钮");

// ⑦c 导出（工单 08）：按钮在明细表头区，弹窗期间 / 店铺独立于页面筛选
const exportBtnIdx = VIEW.indexOf('data-testid="brush-export-open"');
const tblHdIdx = VIEW.indexOf('<div class="tbl-hd">');
const tblIdx = VIEW.indexOf('<table class="tbl');
eq(
  tblHdIdx >= 0 && exportBtnIdx > tblHdIdx && tblIdx > exportBtnIdx,
  true,
  "导出按钮在明细工具条（.tbl-hd）内、表格之前"
);
eq((VIEW.match(/data-testid="brush-export-open"/g) || []).length, 1, "导出按钮全页唯一");
hasNot(chartPane, "brush-export-open", "概览面板内不放导出按钮（导出入口只在明细）");
has(VIEW, "exportBrushOrderXlsx", "视图导出走 api.ts 封装");
has(API, "/brush-order/export?", "api.ts 指向 /api/brush-order/export");
for (const c of [
  "brush-export-kind-month",
  "brush-export-kind-year",
  "brush-export-period",
  "brush-export-shop",
  "brush-export-run",
  "brush-export-err",
]) {
  has(VIEW, `data-testid="${c}"`, `导出弹窗元素 ${c} 有稳定 testid`);
}
has(VIEW, "brushExportMonthOptions", "月份下拉读纯函数（本文件已断言）");
has(VIEW, "defaultBrushExportPeriod", "默认期间读纯函数（最新月/年）");
has(VIEW, "brushExportFilename", "下载文件名与后端同规则（本文件已断言）");

// ⑧ 吸顶层级（工单 06：表头与组名行跟着吸顶工具条停靠）
//   这两个坑只有真浏览器看得出来（几何见 verify_brush_sticky.mjs，需 8000 + playwright），
//   但**回退**是纯文本可查的，所以锁在这里，让 `npm run verify` 每次兜住。
const STICKY_RULES = (VIEW.match(/[^{}]+\{[^}]*position: sticky;[^}]*\}/g) || []).map((r) =>
  r.replace(/\s+/g, " ")
);
eq(STICKY_RULES.length, 3, "本页 sticky 层 == 3（工具条 / 表头 / 组名行）");
for (const rule of STICKY_RULES) {
  const sel = (rule.match(/^ ?([^ {]+)/) || [])[1];
  const topVal = (rule.match(/top:([^;]*)/) || [])[1] || "";
  // 停靠线一律引用实测变量：写死数字会在工具条换行 / 字号放大时露缝或压住筛选区
  eq(/--brush-stick/.test(topVal), true, `${sel} 的停靠线来自实测变量（实为 ${JSON.stringify(topVal.trim())}）`);
  eq(/z-index: var\(--brush-z-/.test(rule), true, `${sel} 的层级来自 --brush-z-* 变量`);
}
const zOf = (name) => Number((VIEW.match(new RegExp(`--brush-${name}:\\s*(\\d+)`)) || [])[1]);
eq(zOf("z-bar") > zOf("z-th") && zOf("z-th") > zOf("z-grp"), true, "层级自上而下：工具条 > 表头 > 组名行");
eq((VIEW.match(/--brush-stick-(?:th|grp): calc/g) || []).length, 2, "两条停靠线各只定义一次（几何 SSOT）");
// 坑①：sticky 的基准是滚动容器的**内容盒**，`.main` 的 padding-top 会把吸附线整体下移
has(VIEW, "getComputedStyle(main).paddingTop", "padding-top 走实测（⛔ 假定吸附线 == 视口上沿）");
// 坑②：collapse 模型下边框由表格整体绘制，吸顶表头会掉一条 1px 底线
has(VIEW, "border-collapse: separate;", "表格用 separate 边框模型（collapse 会让吸顶表头掉底线）");
hasNot(VIEW, "border-collapse: collapse", "⛔ 回退成 collapse");

console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
if (fail) {
  console.log("验证失败 ❌");
  process.exit(1);
}
console.log("全部通过 ✅");
