// 验证店铺运营数据页的展示判定纯函数（frontend/src/modules/opsDaily.ts）。
//
// 判定与渲染分离（ai-rules §5）：表格 / KPI 卡共用展示格式化，CSV 导出共用数值基线，
// 这里把行为锁死，避免「页面上正常、导出里把 null 写成 0.00」这类静默漂移。
// D14：屏幕带千分位、CSV 保持纯数值（Excel 仍可求和），两者语义一致性由断言守住。
// 运行：npm run verify:ops
import {
  EMPTY,
  EXPORT_BATCH,
  EXPORT_CONCURRENCY,
  KPI_CARDS,
  MONTHLY_CHART,
  PAGE_SIZE,
  buildMonthlyChart,
  buildOpsCsv,
  classifyOpsError,
  classifyOpsWriteError,
  diffMetrics,
  editableMetrics,
  OPS_POLL_MS,
  OPS_TOKEN_KEY,
  OPS_TOKEN_TTL_KEY,
  formatOpsTokenTtl,
  shouldReloadForRevision,
  csvCell,
  shopTypeLabel,
  DEFAULT_SHOP,
  defaultMonthRange,
  defaultSelectedKeys,
  exportPages,
  formatTrend,
  formatValue,
  formatCsvValue,
  formatWan,
  groupThousands,
  groupFixed,
  avgDailySales,
  promoCostRatio,
  dayCountOf,
  kpiValue,
  kpiMetric,
  kpiNote,
  formatKpiTrend,
  kpiTrendClass,
  flattenGroupedMetrics,
  groupMetricsForDisplay,
  METRIC_GROUPS,
  isMissing,
  metricTitle,
  momSymbol,
  monthMom,
  orderMetricsForDisplay,
  previousMonthRange,
  quickRangeItems,
  matchQuickRange,
  buildShopSelectOptions,
  queryString,
  resolveDefaultShop,
  shouldCloseMetricPanel,
  spanMom,
  trendClass,
} from "./src/modules/opsDaily.ts";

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

// ---- NULL 与 0 分离：这条错了会把「没抓到」伪装成「没生意」 ----
eq(isMissing(null), true, "null 是缺失");
eq(isMissing(undefined), true, "undefined 是缺失");
eq(isMissing(NaN), true, "NaN 是缺失");
eq(isMissing(0), false, "0 不是缺失");
eq(formatValue(null, { unit: "元", precision: 2 }), EMPTY, "null 显示 --");
eq(formatValue(undefined, { unit: "元", precision: 2 }), EMPTY, "undefined 显示 --");
eq(formatValue(0, { unit: "元", precision: 2 }), "0", "真实 0 显示 0 而非 0.00");
eq(formatValue(2178.9, { unit: "元", precision: 2 }), "2,178.90", "金额两位小数 + 千分位");
eq(formatValue(80, { unit: "人", precision: 0 }), "80", "计数零位小数");
eq(formatValue(0.075, { unit: "%", precision: 2 }), "7.50%", "比率小数转百分比");
eq(formatValue(0, { unit: "%", precision: 2 }), "0", "零比率仍显示 0");

// ---- D14：千位分隔符（屏幕带分组、CSV 保持可计算纯数值） ----
eq(groupThousands("1234567"), "1,234,567", "整数千分位");
eq(groupThousands("-1234"), "-1,234", "负数千分位保留负号");
eq(groupThousands("80"), "80", "不足四位不分组");
eq(groupFixed("1234.50"), "1,234.50", "小数部分不参与分组");
eq(formatValue(326306.97, { unit: "元", precision: 2 }), "326,306.97", "大额金额千分位");
eq(formatValue(40883, { unit: "人", precision: 0 }), "40,883", "计数类千分位");
eq(formatValue(-1234567.891, { unit: "元", precision: 2 }), "-1,234,567.89", "负大额金额千分位");
eq(formatValue(999.99, { unit: "元", precision: 2 }), "999.99", "不足千位不加逗号");
eq(formatValue(12.345, { unit: "%", precision: 2 }), "1,234.50%", "超 1000% 的比率也分组");
eq(formatCsvValue(326306.97, { unit: "元", precision: 2 }), "326306.97", "CSV 导出保持纯数值");
eq(formatCsvValue(0.075, { unit: "%", precision: 2 }), "7.50%", "CSV 百分比基线不变");
eq(
  formatValue(326306.97, { unit: "元", precision: 2 }).replace(/,/g, ""),
  formatCsvValue(326306.97, { unit: "元", precision: 2 }),
  "展示去掉逗号后与导出逐字一致（数值语义等价）",
);

// ---- 查询串：from/to 必填，默认分页锁死 50 行 ----
const qs = queryString({ from: "2026-08-01", to: "2026-10-31" });
eq(qs.includes("from=2026-08-01"), true, "查询串含 from");
eq(qs.includes("to=2026-10-31"), true, "查询串含 to");
eq(qs.includes("page=1"), true, "查询串默认第 1 页");
eq(qs.includes(`page_size=${PAGE_SIZE}`), true, "查询串默认每页 50 行");
// ⛔ 用脱敏占位店名（§6.1 推前扫描④），编码值现算而不是写死中文 URL 串。
eq(queryString({ from: "2026-08-01", to: "2026-08-31", shop: "示例店", shop_type: "pop", page: 3 })
  .includes(`shop=${encodeURIComponent("示例店")}`), true, "中文店铺名正确编码");
eq(PAGE_SIZE, 50, "每页 50 行（性能契约 §4.1）");
eq(EXPORT_BATCH, 500, "导出每批 500 行");
eq(EXPORT_CONCURRENCY, 4, "导出并发上限 4");

// ---- 分批：1564 行 = 4 批，单次响应恒定 ----
eq(exportPages(1564), [1, 2, 3, 4], "1564 行分 4 批");
eq(exportPages(0), [], "0 行不产生请求");
eq(exportPages(500), [1], "恰好一批");
eq(exportPages(501), [1, 2], "多 1 行即多一批");

// ---- CSV：列序、-- 保留、转义 ----
eq(csvCell("含,逗号"), '"含,逗号"', "逗号转义");
eq(csvCell('含"引号'), '"含""引号"', "引号翻倍");
eq(csvCell("普通"), "普通", "普通文本不包裹");
const metric = (key, cn, unit = "元") => ({
  metric_key: key, cn_name: cn, source_name: cn, kind: "atomic",
  db_column: key, formula: "", unit, is_baseline: true, sort_order: 1, precision: 2,
});
const cols = [metric("sales_amount", "销售额"), metric("visitors", "访客数", "人")];
const csvRows = [
  { date: "2026-08-01", shop: "A店", shop_type: "pop", values: { sales_amount: 100, visitors: 0 } },
  { date: "2026-08-02", shop: "B店", shop_type: "self", values: { sales_amount: null, visitors: 12 } },
];
const csv = buildOpsCsv(cols, csvRows);
const lines = csv.split("\r\n");
eq(lines.length, 3, "CSV 行数 = 表头 + 2 行");
eq(lines[0], "日期,店铺,类型,销售额,访客数", "CSV 表头列序 = 勾选列序");
eq(lines[1], "2026-08-01,A店,pop,100.00,0", "真实 0 导出为 0 不是 --");
eq(lines[2].includes(`${EMPTY},12`), true, "缺失值导出 -- 原样保留");
eq(buildOpsCsv(cols, []).split("\r\n").length, 1, "空数据只出表头");
const bigCsv = buildOpsCsv(cols, [
  { date: "2026-08-03", shop: "C店", shop_type: "pop", values: { sales_amount: 326306.97, visitors: 40883 } },
]);
eq(
  bigCsv.split("\r\n")[1],
  "2026-08-03,C店,pop,326306.97,40883.00",
  "CSV 大数值不含千分位逗号（Excel 打开仍是可计算数值）",
);

// ---- D13：默认整月自然段（不是滚动 30 天） ----
// 库里 max(date)=2026-10-31 ⇒ 默认落在 2026-10，给的是 10/01~10/31 而非 10/02~10/31
eq(defaultMonthRange("2026-10-31"), { from: "2026-10-01", to: "2026-10-31" }, "默认整月自然段：10 月给 1 号到月末");
// 当月只到月中 ⇒ to 收在 data_through，既不越界到未来、也保证与上期等长可比
eq(defaultMonthRange("2026-11-05"), { from: "2026-11-01", to: "2026-11-05" }, "月中默认：to 收在数据截至日");
eq(defaultMonthRange("2026-08-01"), { from: "2026-08-01", to: "2026-08-01" }, "月初默认：区间收在数据截至日");
eq(defaultMonthRange("2026-01-31"), { from: "2026-01-01", to: "2026-01-31" }, "跨年取 1 月：from 不越到上一年 12 月");
eq(defaultMonthRange("2026-12-15"), { from: "2026-12-01", to: "2026-12-15" }, "12 月默认仍在当年内");

// ---- D13：上期跟月份走（上一个自然月的整月），不是等长 N 天 ----
eq(previousMonthRange("2026-10-01", "2026-10-31"), { from: "2026-09-01", to: "2026-09-30" }, "10 月整月的上期是 9 月整月");
eq(previousMonthRange("2026-09-01", "2026-09-30"), { from: "2026-08-01", to: "2026-08-31" }, "9 月整月的上期是 8 月整月");
eq(previousMonthRange("2026-01-01", "2026-01-31"), { from: "2025-12-01", to: "2025-12-31" }, "1 月的上期跨年到上一年 12 月");
// ⚠️ 日号钳制：31 号平移到 9 月（30 天）必须钳到 30，⛔ 不能让 Date 进位成 10/01
eq(previousMonthRange("2026-08-31", "2026-08-31"), { from: "2026-07-31", to: "2026-07-31" }, "8/31 的上期仍是 7/31（钳制不进位）");
eq(previousMonthRange("2026-03-31", "2026-03-31"), { from: "2026-02-28", to: "2026-02-28" }, "3/31 的上期钳到 2/28（平年）");
// 闰年：2028-02 有 29 天 ⇒ 3/31 的上期是 2/29
eq(previousMonthRange("2028-03-31", "2028-03-31"), { from: "2028-02-29", to: "2028-02-29" }, "3/31 的上期在闰年是 2/29");
// 跨多月区间：上期整体前移「所跨月数」个月，⛔ 不能与本期重叠（否则环比失真）
eq(previousMonthRange("2026-08-01", "2026-10-31"), { from: "2026-05-01", to: "2026-07-31" }, "跨 3 个月的区间：上期是前 3 个月，不与本期重叠");
eq(previousMonthRange("2026-10-15", "2026-10-20"), { from: "2026-09-15", to: "2026-09-20" }, "月内区间：上期是上月同样日段");
// ⚠️ from 与 to 必须是同一套月末/日号语义（双轴审查抓出）：
//    首版只给 to 用月末语义 ⇒ 手选「月末起」区间时上期比本期还长。
eq(previousMonthRange("2026-11-30", "2026-11-30"), { from: "2026-10-31", to: "2026-10-31" }, "月末单日区间的上期仍是月末单日（1 天，不是 2 天）");
eq(previousMonthRange("2026-02-28", "2026-02-28"), { from: "2026-01-31", to: "2026-01-31" }, "平年 2/28 的上期是 1/31（都是月末，不多一天）");
eq(previousMonthRange("2026-09-30", "2026-10-31"), { from: "2026-07-31", to: "2026-08-31" }, "月末起跨月区间：两端都按月末平移");

// ---- D13：默认店铺存在性校验，缺失降级为「全部店铺」 ----
eq(DEFAULT_SHOP, "钻芯旗舰店", "默认店铺常量");
eq(resolveDefaultShop(["钻芯旗舰店", "京喜自营"]), "钻芯旗舰店", "默认店铺存在于库里时选中它");
eq(resolveDefaultShop(["京喜自营"]), "", "默认店铺不在库里时降级为全部店铺");
eq(resolveDefaultShop([]), "", "库里没有店铺时降级为全部店铺");
eq(resolveDefaultShop(undefined), "", "meta 未就绪时降级为全部店铺");

// ---- 快捷区间（2026-11-23 方案 A）：锚定 data_through、含头含尾、选中态靠推导 ----
const QR = quickRangeItems("2026-11-22");
// 文案与顺序：CDP 验收脚本按文案定位胶囊，改文案要同步改脚本（刻意留一道人工闸门）。
eq(QR.map((i) => i.label), ["最新一天", "近7天", "近30天"], "胶囊文案与顺序");
eq(QR.map((i) => i.key), ["latest", "d7", "d30"], "key 是稳定标识（供 data-testid 与匹配）");
eq(
  QR[0],
  { key: "latest", label: "最新一天", from: "2026-11-22", to: "2026-11-22" },
  "最新一天 = 数据截至日当天（1 天，⛔ 不是日历昨天）",
);
eq(
  QR[1],
  { key: "d7", label: "近7天", from: "2026-11-16", to: "2026-11-22" },
  "近7天含头含尾 7 天（-6 天，不是 -7 天）",
);
eq(
  QR[2],
  { key: "d30", label: "近30天", from: "2026-10-24", to: "2026-11-22" },
  "近30天含头含尾 30 天",
);
// ⚠️ 终点恒等于 data_through：锚「日历今天」会在当天数据未产出时挂一段空日期，
//    看起来像数据丢了；锚日历昨天同理（批处理晚跑一天时昨天本来就没数据）。
eq(QR.every((i) => i.to === "2026-11-22"), true, "所有快捷项的终点都是数据截至日");
/** 含头含尾的实际自然日数（UTC 口径，与 shiftDays 同一套算法）。 */
function spanDays(a, b) {
  return Math.round((Date.parse(`${b}T00:00:00Z`) - Date.parse(`${a}T00:00:00Z`)) / 86400000) + 1;
}
eq(QR.map((i) => spanDays(i.from, i.to)), [1, 7, 30], "区间实际天数 == 定义天数（防 off-by-one）");
// 跨月 / 跨年 / 闰月：shiftDays 走 UTC，本地时区与夏令时不参与
eq(
  quickRangeItems("2026-11-01")[1],
  { key: "d7", label: "近7天", from: "2026-10-26", to: "2026-11-01" },
  "月初的近7天跨回上月",
);
eq(quickRangeItems("2026-01-05")[2].from, "2025-12-07", "近30天跨年回上一年 12 月");
eq(quickRangeItems("2028-03-01")[1].from, "2028-02-24", "闰年 3/1 的近7天落 2/24（2 月有 29 天）");
eq(quickRangeItems("2026-03-01")[1].from, "2026-02-23", "平年 3/1 的近7天落 2/23");
// meta 未就绪 ⇒ 空数组：视图整组不渲染，⛔ 不渲染「点了没反应」的按钮
eq(quickRangeItems(""), [], "data_through 为空串 → 无候选项");
eq(quickRangeItems(undefined), [], "meta 未就绪 → 无候选项");
eq(quickRangeItems(null), [], "null → 无候选项");

// ---- 选中态是推导的：起止精确相等才高亮，手改一天就取消 ----
eq(matchQuickRange(QR, "2026-11-22", "2026-11-22"), "latest", "区间等于最新一天 → 高亮 latest");
eq(matchQuickRange(QR, "2026-11-16", "2026-11-22"), "d7", "区间等于近7天 → 高亮 d7");
eq(matchQuickRange(QR, "2026-10-24", "2026-11-22"), "d30", "区间等于近30天 → 高亮 d30");
eq(matchQuickRange(QR, "2026-11-15", "2026-11-22"), null, "多一天就不算近7天（高亮不说谎）");
eq(matchQuickRange(QR, "2026-11-16", "2026-11-21"), null, "终点不是数据截至日 → 无高亮");
eq(matchQuickRange(QR, "", ""), null, "区间未就绪 → 无高亮");
eq(matchQuickRange([], "2026-11-16", "2026-11-22"), null, "候选项为空 → 无高亮");
// 与既有「上期跟月份走」共存：近30天跨两个自然月时，上期仍不得与本期重叠（否则环比失真）
eq(previousMonthRange(QR[2].from, QR[2].to), { from: "2026-08-24", to: "2026-09-22" }, "近30天的上期整体前移 2 个月");
eq(previousMonthRange(QR[2].from, QR[2].to).to < QR[2].from, true, "近30天的上期结束早于本期开始（不重叠）");

// ---- D3 绿涨红跌：up 对应 --color-up，down 对应 --color-down ----
eq(trendClass(120, 100), "up", "上涨 → up（绿）");
eq(trendClass(80, 100), "down", "下跌 → down（红）");
eq(trendClass(100, 100), "flat", "持平 → flat（中性）");
eq(trendClass(100, null), "flat", "上期缺失不染色");
eq(trendClass(null, 100), "flat", "本期缺失不染色");
eq(trendClass(100, 0), "flat", "上期为 0 不做除法");
eq(trendClass(100.0001, 100), "flat", "浮点噪声不染色");
eq(formatTrend(120, 100), "+20.00%", "环比文案带正号");
eq(formatTrend(80, 100), "-20.00%", "环比文案带负号");
eq(formatTrend(100, null), "", "上期缺失无环比文案");

// ---- D14 KPI 卡：6 张、统一「区间」标签 ----
eq(KPI_CARDS.length, 6, "6 张 KPI 卡");
eq(KPI_CARDS.filter((c) => c.derived).length, 4, "4 项需计算（2 派生 + 2 新增）");
eq(
  KPI_CARDS.map((c) => c.key),
  ["sales_amount", "visitors", "conversion_rate", "roi", "avg_sales_per_day", "promo_cost_ratio"],
  "KPI 卡 key",
);
eq(KPI_CARDS.every((c) => c.tag === "区间"), true, "6 张卡统一区间标签（原本 4 张同样按筛选区间聚合）");

// ---- D14：区间均值卡纯函数（分母、NULL、降级、配色） ----
eq(avgDailySales(326306.97, 31), 326306.97 / 31, "日均销售额 = 合计 ÷ 天数");
eq(avgDailySales(100, 0), null, "天数为 0 返回 null 而非 0");
eq(avgDailySales(null, 31), null, "销售额缺失返回 null");
eq(promoCostRatio(42593.75, 326306.97), 42593.75 / 326306.97, "推广占比 = 花费 ÷ 销售额（加权）");
eq(promoCostRatio(10, 0), null, "销售额为 0 返回 null");
eq(dayCountOf({ day_count: 31 }, "2026-10-01", "2026-10-31"), 31, "优先用后端 day_count");
eq(dayCountOf(undefined, "2026-10-01", "2026-10-31"), 31, "旧响应降级为自然日 31 天");
eq(dayCountOf(null, "2026-09-01", "2026-09-30"), 30, "降级：9 月 30 天");
eq(dayCountOf(null, "2026-10-31", "2026-10-01"), 0, "倒挂区间返回 0");
eq(kpiValue("avg_sales_per_day", { sales_amount: 310 }, 10), 31, "kpiValue 日均");
eq(kpiValue("promo_cost_ratio", { promo_cost: 50, sales_amount: 200 }, 10), 0.25, "kpiValue 占比");
eq(kpiValue("sales_amount", { sales_amount: 100 }, 10), 100, "kpiValue 字典项直读");
eq(kpiValue("unknown", {}, 10), null, "kpiValue 未知 key 返回 null");
const km = new Map();
eq(kpiMetric("promo_cost_ratio", km)?.unit, "%", "新卡百分比单位不依赖字典");
eq(kpiMetric("avg_sales_per_day", km)?.precision, 2, "新卡金额两位小数");
eq(kpiMetric("sales_amount", km) === undefined, true, "字典项仍由字典提供单位");
eq(kpiNote("日均", 31), "日均 31 天", "日均卡口径带动态天数");
eq(kpiNote("加权占比", 31), "加权占比", "其余口径静态");
eq(formatKpiTrend("promo_cost_ratio", 0.1305, 0.1294), "+0.11 pp", "成本率环比用百分点差");
eq(formatKpiTrend("sales_amount", 120, 100), "+20.00%", "金额卡沿用相对百分比");
eq(formatKpiTrend("promo_cost_ratio", null, 0.1), "", "本期缺失无环比文案");
eq(kpiTrendClass("promo_cost_ratio", 0.14, 0.12), "neutral", "成本率上涨不染绿色");
eq(kpiTrendClass("avg_sales_per_day", 80, 100), "down", "日均销售额仍绿涨红跌");
eq(kpiTrendClass("sales_amount", 120, 100), "up", "原卡配色不变");

// ---- 默认勾选 = 字典全选（2026-11-08 D7）----
const fakeDict = [
  ...Array.from({ length: 19 }, (_, i) => metric(`a${i}`, `原子${i}`)),
  ...Array.from({ length: 5 }, (_, i) => ({
    ...metric(`d${i}`, `派生${i}`), kind: "derived", formula: "a0/a1",
  })),
];
const picked = defaultSelectedKeys(fakeDict);
eq(picked.length, fakeDict.length, "默认勾选 = 字典全量 24 列");
eq(picked, fakeDict.map((m) => m.metric_key), "默认勾选顺序 = 字典顺序");
eq(defaultSelectedKeys([metric("x", "X")]).length, 1, "字典只有 1 项时只勾 1 项");
eq(defaultSelectedKeys([]), [], "空字典返回空数组不抛异常");

// ---- 表头弹窗：全中文，零代码变量名（D7）----
const titleDict = [
  metric("visitors", "访客数", "人"),
  metric("buyers", "成交人数", "人"),
  { ...metric("conversion_rate", "转化率", "%"), kind: "derived", formula: "buyers/visitors" },
  { ...metric("roi", "ROI", "倍"), kind: "derived", formula: "promo_order_amount/promo_cost" },
];
eq(metricTitle(titleDict[0], titleDict), "访客数（人）", "原子列 = 中文名 + 单位");
eq(metricTitle(titleDict[2], titleDict), "转化率 = 成交人数 ÷ 访客数", "派生列 = 中文名 + 中文分子 ÷ 中文分母");
eq(metricTitle(titleDict[3], titleDict), "ROI（倍）", "分子/分母查不到中文名时只回中文名");
eq(metricTitle(titleDict[3], titleDict).includes("promo_"), false, "任何情况下不得把 key 漏进弹窗");
eq(metricTitle({ ...titleDict[2], formula: "buyers" }, titleDict), "转化率（%）", "公式不是 a/b 时优雅回退");

// ---- 展示列序：派生紧跟分母（D7）----
const orderDict = [
  metric("sales_amount", "销售额"),
  metric("visitors", "访客数", "人"),
  metric("buyers", "成交人数", "人"),
  { ...metric("conversion_rate", "转化率", "%"), kind: "derived", formula: "buyers/visitors" },
  { ...metric("avg_price", "客单价", "元"), kind: "derived", formula: "sales_amount/buyers" },
  { ...metric("ppc", "PPC", "元"), kind: "derived", formula: "promo_cost/missing_key" },
];
const ordered = orderMetricsForDisplay(orderDict);
eq(
  ordered.map((m) => m.metric_key),
  ["sales_amount", "visitors", "conversion_rate", "buyers", "avg_price", "ppc"],
  "转化率夹在访客数与成交人数之间、客单价紧跟成交人数",
);
eq(ordered.length, orderDict.length, "重排不丢列");
eq(new Set(ordered.map((m) => m.metric_key)).size, orderDict.length, "重排后 key 唯一不重复");
eq(orderMetricsForDisplay([]), [], "空字典返回空数组");
const visibleOrder = orderMetricsForDisplay(orderDict)
  .filter((m) => new Set(["visitors", "conversion_rate", "buyers"]).has(m.metric_key));
eq(visibleOrder.map((m) => m.metric_key), ["visitors", "conversion_rate", "buyers"], "勾选只决定有哪些列、不改列序");

// ---- 方案 C：月份之间的环比徽章（真实 8/9/10 月数据，与 DB 汇总一致） ----
eq(monthMom(1784381.57, 1684635.96), { text: "+5.92%", cls: "up" }, "自营 8→9 环比 +5.92%（绿涨）");
eq(monthMom(1857021.66, 1784381.57), { text: "+4.07%", cls: "up" }, "自营 9→10 环比 +4.07%");
eq(monthMom(887928.02, 969031.55), { text: "-8.37%", cls: "down" }, "POP 8→9 环比 -8.37%（红跌）");
eq(monthMom(824654.28, 887928.02), { text: "-7.13%", cls: "down" }, "POP 9→10 环比 -7.13%");
eq(monthMom(100, null), { text: "--", cls: "flat" }, "上期缺失 ⇒ -- 且不染色");
eq(monthMom(null, 100), { text: "--", cls: "flat" }, "本期缺失 ⇒ -- 且不染色");
eq(monthMom(100, 0), { text: "--", cls: "flat" }, "上期为 0 不做除法");
eq(monthMom(100, 100), { text: "0.00%", cls: "flat" }, "持平显示 0.00% 且用中性色");
eq(formatWan(1684635.96), "168.46", "元转万两位小数");
eq(formatWan(1980905.76, 1), "198.1", "元转万支持 1 位小数（Y 轴刻度用）");
eq(formatWan(0), "0.00", "零值转万仍是 0.00");
eq(formatWan(null), EMPTY, "缺失转万显示 --");
eq(momSymbol("up"), "▲", "涨用 ▲（纯文字徽章的冗余编码）");
eq(momSymbol("down"), "▼", "跌用 ▼");
eq(momSymbol("flat"), "—", "持平 / 无可比用 —");

const monthly = [
  { month: "2026-08", sales_amount: 2653667.51, visitors: 225876, by_type: { pop: 969031.55, self: 1684635.96 } },
  { month: "2026-09", sales_amount: 2672309.59, visitors: 219940, by_type: { pop: 887928.02, self: 1784381.57 } },
  { month: "2026-10", sales_amount: 2681675.94, visitors: 260545, by_type: { pop: 824654.28, self: 1857021.66 } },
];
const chart = buildMonthlyChart(monthly);
const mid = (MONTHLY_CHART.left + MONTHLY_CHART.right) / 2;
eq(chart.months, ["2026-08", "2026-09", "2026-10"], "月份升序");
eq(chart.lines.map((l) => l.key), ["self", "pop"], "两条折线，自营在前 POP 在后");
eq(chart.lines[0].points.map((p) => p.x), [MONTHLY_CHART.left, mid, MONTHLY_CHART.right], "3 个月 X 轴均分");
eq(chart.lines[0].points.map((p) => p.label), ["168.46", "178.44", "185.70"], "自营数值标签");

// 徽章：每条线 n-1 个，位于相邻两月的中点，文案与颜色都由纯函数判定
eq(chart.lines[0].badges.length, 2, "每条线 2 个「月份之间」徽章");
eq(chart.lines[0].badges.map((b) => b.text), ["+5.92%", "+4.07%"], "自营徽章文案");
eq(chart.lines[1].badges.map((b) => b.text), ["-8.37%", "-7.13%"], "POP 徽章文案");
eq(chart.lines[0].badges.map((b) => b.cls), ["up", "up"], "自营徽章绿涨");
eq(chart.lines[1].badges.map((b) => b.cls), ["down", "down"], "POP 徽章红跌");
eq(chart.lines[0].badges[0].x, (chart.lines[0].points[0].x + chart.lines[0].points[1].x) / 2, "徽章 X 在两月之间");

// 2026-11-06 视觉优化：徽章统一移到折线上方（用户追加要求「自营徽章移到线条上方」）
const selfMidY = (chart.lines[0].points[0].y + chart.lines[0].points[1].y) / 2;
const popMidY = (chart.lines[1].points[0].y + chart.lines[1].points[1].y) / 2;
eq(chart.lines[0].badges[0].y < selfMidY, true, "自营徽章在线段上方（从线下方移上来）");
eq(chart.lines[1].badges[0].y < popMidY, true, "POP 徽章也在上方，两条线位置一致");
eq(MONTHLY_CHART.badgeDy < 0, true, "badgeDy 为负 = 统一放线上方");
eq(chart.lines[0].badges.map((b) => b.symbol), ["▲", "▲"], "自营徽章带 ▲");
eq(chart.lines[1].badges.map((b) => b.symbol), ["▼", "▼"], "POP 徽章带 ▼");

// 刻度：1 位小数 + 去「万」后缀 + 左边距 50→82，保证右对齐刻度不被裁切
eq(chart.ticks.length, 3, "3 条 Y 轴刻度（非零起点已在副标题标注）");
eq(chart.ticks.map((t) => t.label), ["198.1", "134.1", "70.1"], "Y 轴刻度 1 位小数、不带「万」");
eq(chart.ticks.every((t) => !t.label.includes("万")), true, "刻度不含「万」（单位统一放左上轴标题）");
const tickLeftEdge = MONTHLY_CHART.left - 12 - Math.max(...chart.ticks.map((t) => t.label.length)) * 6;
eq(tickLeftEdge > 0, true, `刻度左边界 ${tickLeftEdge.toFixed(1)} > 0，不会越出 viewBox 被裁`);

// 线型区分（方案 A）：不依赖颜色，色弱 / 黑白打印也能分辨
eq(chart.lines[0].dash, "", "自营实线");
eq(chart.lines[0].hollow, false, "自营实心点");
eq(chart.lines[1].dash, "6 4", "POP 虚线（段长随线宽 3→2 收细）");
eq(chart.lines[1].hollow, true, "POP 空心点");
eq(chart.totalMoms.map((t) => t.mom.text), ["+0.70%", "+0.35%"], "合计月环比 +0.70% / +0.35%");
eq(spanMom([1684635.96, 1784381.57, 1857021.66]), { text: "+10.23%", cls: "up" }, "自营首末区间 +10.23%");
eq(spanMom([969031.55, 887928.02, 824654.28]), { text: "-14.90%", cls: "down" }, "POP 首末区间 -14.90%");
eq(spanMom([1]), { text: "--", cls: "flat" }, "不足 2 点无首尾对比");

eq(buildMonthlyChart([]).lines.length, 0, "空月度点不画线");
const oneMonth = buildMonthlyChart([monthly[0]]);
eq(oneMonth.lines[0].badges.length, 0, "只有 1 个月不产生环比徽章");
eq(oneMonth.lines[0].points[0].x, mid, "单月 X 居中");

// 缺失值：徽章 --、不染色、折线断开而不是用 0 伪装
const gap = buildMonthlyChart([
  { month: "2026-08", sales_amount: 100, visitors: 10, by_type: { self: 100, pop: null } },
  { month: "2026-09", sales_amount: 200, visitors: 20, by_type: { self: null, pop: 50 } },
  { month: "2026-10", sales_amount: 300, visitors: 30, by_type: { self: 300, pop: 60 } },
]);
eq(gap.lines[0].badges.map((b) => b.text), ["--", "--"], "缺失点两侧都不算环比");
eq(gap.lines[0].badges.map((b) => b.cls), ["flat", "flat"], "缺失点徽章不染色");
eq(gap.lines[0].badges.map((b) => b.symbol), ["—", "—"], "缺失徽章用 — 破折号");
eq(gap.lines[0].path.split("M").length - 1, 2, "缺失月份把折线断成 2 段");

// 类型集合取自数据：新增店铺类型自动多一条线，前端 0 改码
const extra = buildMonthlyChart([
  { month: "2026-08", sales_amount: 6, visitors: 1, by_type: { self: 1, pop: 2, other: 3 } },
  { month: "2026-09", sales_amount: 9, visitors: 1, by_type: { self: 2, pop: 3, other: 4 } },
]);
eq(extra.lines.map((l) => l.key), ["self", "pop", "other"], "新类型自动追加第三条线");
eq(extra.lines[2].color, "var(--color-brand)", "未知类型回退到局部主蓝令牌");
eq(extra.lines[2].dash !== "", true, "新类型自动分配不同线型，不写死类型枚举");
eq(extra.lines[2].hollow, true, "新类型用空心点，与实心自营区分");

// ---- 判定与渲染分离：错误分类与类型显示名都在纯函数层（ai-rules §3 / 手册 §1.3）----
eq(classifyOpsError(new Error("401 Unauthorized")).state, "denied", "401 → 无权限态");
eq(classifyOpsError(new Error("403 Forbidden")).state, "denied", "403 → 无权限态");
eq(classifyOpsError(new Error("无权限访问")).state, "denied", "中文无权限文案 → 无权限态");
eq(classifyOpsError("500 网关超时").state, "error", "普通 5xx → 错误态");
eq(classifyOpsError(new DOMException("AbortError")).state, "error", "取消的请求按普通错误处理");
eq(classifyOpsError(undefined).state, "error", "非 Error 抛出值不崩溃");
eq(classifyOpsError(new Error("401 Unauthorized")).message, "401 Unauthorized", "denied 仍保留原始错误文案");
eq(classifyOpsError("boom").message, "boom", "error 态带回原始错误文案");
eq(shopTypeLabel("self"), "自营", "self 显示「自营」");
eq(shopTypeLabel("pop"), "POP", "pop 显示「POP」");
eq(shopTypeLabel("other"), "other", "未知类型原样显示，不误标成自营");

// ---- 浮层收起判定：点页面别处收起，点面板内部保持，未打开时不动作 ----
eq(shouldCloseMetricPanel(true, false), true, "展开时点外部 → 收起");
eq(shouldCloseMetricPanel(true, true), false, "展开时点面板内部 → 保持");
eq(shouldCloseMetricPanel(false, false), false, "未展开时点外部 → 不动作");
eq(shouldCloseMetricPanel(false, true), false, "未展开时点内部 → 不动作");
eq(shouldCloseMetricPanel(true, false) === !shouldCloseMetricPanel(true, true), true,
  "内外点击判定互斥，不会同时收起与保持");

// ---- D9 店铺下拉：分组 / 徽章 / 色调全部字典驱动，映射缺失时扁平降级 ----
// ⛔ 用脱敏占位店名（§6.1 推前扫描④），数量与真实一致：自营 6 / POP 11。
const selfShops = "ABCDEF".split("").map((c) => `自营示例店${c}`);
const popShops = "ABCDEFGHIJK".split("").map((c) => `POP示例店${c}`);
const allShops = [...selfShops, ...popShops];
const typeMap = Object.fromEntries([
  ...selfShops.map((s) => [s, "self"]),
  ...popShops.map((s) => [s, "pop"]),
]);
const shopOpts = buildShopSelectOptions(allShops, ["pop", "self"], typeMap);
eq(shopOpts[0], { value: "", label: "全部店铺" }, "首项是「全部店铺」且不分组");
eq(shopOpts.length, 18, "1 个置顶项 + 17 家店");
eq(shopOpts.filter((o) => o.group === "self").length, 6, "自营组 6 家");
eq(shopOpts.filter((o) => o.group === "pop").length, 11, "POP 组 11 家");
eq(shopOpts.findIndex((o) => o.group === "self") < shopOpts.findIndex((o) => o.group === "pop"),
  true, "自营排在 POP 前（与图表 TYPE_ORDER 一致）");
eq(shopOpts.find((o) => o.group === "self").groupLabel, "自营（6 家）", "分组标题带数量与中文标注");
eq(shopOpts.find((o) => o.group === "pop").badge, "POP", "徽章文案走 shopTypeLabel");
eq(shopOpts.find((o) => o.group === "self").tone, "self", "色调键是类型原始值，供 CSS 上底色");
eq(new Set(shopOpts.map((o) => o.value)).size, 18, "每个店铺只出现一次（含置顶项）");
// 新增第 3 类：后端字典多一项即自动成组，前端 0 改码
const third = buildShopSelectOptions([...allShops, "新类示例店"], ["pop", "self", "other"],
  { ...typeMap, "新类示例店": "other" });
eq(third.filter((o) => o.group === "other").length, 1, "第 3 类自动成组");
eq(third.find((o) => o.group === "other").badge, "other", "未知类型徽章原样回显，不误标自营");
// 老服务没下发映射：不白屏，全部扁平
const fallback = buildShopSelectOptions(allShops, ["pop", "self"], undefined);
eq(fallback.length, 18, "映射缺失仍输出全部店铺");
eq(fallback.every((o) => !o.group && !o.badge && !o.tone), true,
  "映射缺失降级为扁平下拉（无分组 / 无徽章 / 无底色）");
// 部分映射缺失：归「未分类」而不是丢店
const partial = buildShopSelectOptions(allShops, ["pop", "self"],
  { ...typeMap, [allShops[0]]: undefined });
eq(partial.length, 18, "部分映射缺失不丢店");
eq(partial.filter((o) => o.group === "__unclassified__").length, 1, "缺映射的店归「未分类」");
eq(buildShopSelectOptions([], ["pop", "self"], typeMap).length, 1, "空店铺列表只有「全部店铺」");

// ---- 方案 C：业务域分组表头（判定与渲染分离，组边界由纯函数给出） ----
const atomicKeys = [
  "sales_amount", "visitors", "buyers", "search_traffic",
  "compensation_amount", "refund_amount", "refund_duration",
  "supplement_principal", "supplement_commission", "supplement_orders",
  "promo_clicks", "promo_order_amount", "promo_cost",
  "jd_union_commission", "jd_union_order_amount",
  "service_consult_score", "logistics_score", "aftersale_score", "product_experience_score",
];
const derivedFormulas = [
  ["conversion_rate", "buyers/visitors"],
  ["avg_price", "sales_amount/buyers"],
  ["ppc", "promo_cost/promo_clicks"],
  ["roi", "promo_order_amount/promo_cost"],
  ["jd_union_commission_rate", "jd_union_commission/jd_union_order_amount"],
];
const mkMetric = (metric_key, kind, formula) => ({
  metric_key, cn_name: metric_key, source_name: metric_key, kind, formula,
  db_column: metric_key, unit: "", is_baseline: false, sort_order: 0, precision: 2,
});
const groupDict = [
  ...atomicKeys.map((k) => mkMetric(k, "atomic", "")),
  ...derivedFormulas.map(([k, f]) => mkMetric(k, "derived", f)),
];

eq(METRIC_GROUPS.length, 6, "分组配置是 6 组");
eq(METRIC_GROUPS.map((g) => g.title),
  ["店铺核心数据", "售后服务类", "补单类", "京准通推广类", "京东联盟类", "动态评分类"],
  "组名与拍板一致");
eq(METRIC_GROUPS.reduce((n, g) => n + g.keys.length, 0), 24, "六组共覆盖 24 个指标");
eq(new Set(METRIC_GROUPS.flatMap((g) => g.keys)).size, 24, "分组配置无重复 key");

const grouped = groupMetricsForDisplay(groupDict);
eq(grouped.length, 6, "完整字典投影出 6 组");
eq(grouped.map((g) => g.span), [6, 3, 3, 5, 3, 4], "各组 colspan 与拍板列数一致");
eq(grouped.every((g) => g.span === g.cells.length), true, "colspan 恒等于实际列数");
eq(flattenGroupedMetrics(grouped).length, 24, "展开后不丢列");
eq(new Set(flattenGroupedMetrics(grouped).map((m) => m.metric_key)).size, 24, "展开后不重复");
eq(grouped[0].cells.map((c) => c.metric.metric_key).join(","),
  "sales_amount,visitors,conversion_rate,buyers,avg_price,search_traffic",
  "核心组列序按拍板顺序");
eq(grouped[4].cells[1].metric.metric_key, "jd_union_commission_rate",
  "联盟组佣金比例按拍板排在第 2 列");
eq(grouped.every((g) => g.cells[0].groupStart && g.cells[g.cells.length - 1].groupEnd), true,
  "每组首列有左框、末列有右框");
eq(grouped.every((g) => g.cells.slice(1, -1).every((c) => !c.groupStart && !c.groupEnd)), true,
  "组内列不带组框线");
eq(grouped[0].cells[0].groupEnd, false, "多列组的首列不是末列");

// 单列组必须四边闭合；未列入配置的指标一律进「未分类」，不丢列
const single = groupMetricsForDisplay(groupDict,
  [{ key: "x", title: "单列", keys: ["sales_amount"] }]);
eq(single.length, 2, "自定义分组 + 未分类兜底共 2 组");
eq(single[0].cells[0].groupStart && single[0].cells[0].groupEnd, true,
  "单列组首尾标记同时为真（框闭合）");
eq(single[1].title, "未分类", "未列入配置的指标进「未分类」组");
eq(single[1].span, 23, "未分类组收齐剩余 23 列");
eq(flattenGroupedMetrics(single).length, 24, "自定义分组仍不丢列");

// 字典新增指标：前端 0 改码，自动成组且列序连续
const grown = groupMetricsForDisplay([...groupDict, mkMetric("new_metric", "atomic", "")]);
eq(grown.length, 7, "新增指标自动多一组");
eq(grown[6].title, "未分类", "新指标归未分类");
eq(flattenGroupedMetrics(grown).length, 25, "新增指标不丢");

// 勾选子集：空组不渲染，colspan 随勾选变化，框线闭合不错位
const subset = groupMetricsForDisplay(groupDict.filter((m) =>
  ["sales_amount", "roi", "product_experience_score"].includes(m.metric_key)));
eq(subset.length, 3, "勾选 3 列只渲染 3 个非空组");
eq(subset.map((g) => g.span), [1, 1, 1], "子集各组 colspan=1");
eq(subset.every((g) => g.cells[0].groupStart && g.cells[0].groupEnd), true,
  "单列组四边闭合");
eq(flattenGroupedMetrics(subset).map((m) => m.metric_key),
  ["sales_amount", "roi", "product_experience_score"], "子集列序按组顺序展开");
eq(groupMetricsForDisplay([]).length, 0, "空字典无分组，不渲染空 thead");

// 表头 / 数据行 / CSV 必须同源：把分组摊平结果直接喂给 buildOpsCsv，
// 锁死「按组重排不会让导出列序与屏幕错位」（code-review-zh Spec 轴收尾项）。
const csvMetrics = flattenGroupedMetrics(grouped);
const csvLinked = buildOpsCsv(csvMetrics, [
  { date: "2026-10-02", shop: "示例店", shop_type: "pop", values: {} },
]);
const csvLines = csvLinked.split("\r\n");
eq(csvLines[0].split(","), ["日期", "店铺", "类型", ...csvMetrics.map((m) => m.cn_name)],
  "CSV 表头列序 = 分组摊平列序（表头/数据/导出同源）");
eq(csvLines[1].split(",").length, csvMetrics.length + 3, "CSV 数据行列数与表头一致");
eq(csvLines[1].split(",").slice(3).every((c) => c === EMPTY), true,
  "缺值按 -- 输出，分组重排不影响 NULL/0 分离");

// ===== ADR-0022：原子列编辑 + 一次密码 + 多端同步（判定层） =====
const dictSample = [
  { metric_key: "sales_amount", kind: "atomic", cn_name: "销售额", unit: "元" },
  { metric_key: "visitors", kind: "atomic", cn_name: "访客数", unit: "人" },
  { metric_key: "roi", kind: "derived", cn_name: "ROI", unit: "倍" },
  { metric_key: "conversion_rate", kind: "derived", cn_name: "转化率", unit: "%" },
];
eq(editableMetrics(dictSample).map((m) => m.metric_key), ["sales_amount", "visitors"],
  "只放行原子指标，派生列全部排除");
eq(editableMetrics([]), [], "空字典无可编辑列");

// 差量：undefined=没碰、null=显式清空、0=真实值，三者语义必须分开。
eq(diffMetrics({ sales_amount: 100 }, {}), {}, "没碰过任何控件 ⇒ 不提交");
eq(diffMetrics({ sales_amount: 100 }, { sales_amount: 100 }), {}, "值没变 ⇒ 不提交");
eq(diffMetrics({ sales_amount: 100 }, { sales_amount: 123 }), { sales_amount: 123 },
  "只提交真正改动的一列");
eq(diffMetrics({ sales_amount: 100 }, { sales_amount: null }), { sales_amount: null },
  "显式清空提交 null（不是跳过）");
eq(diffMetrics({ sales_amount: 100 }, { sales_amount: undefined }), {},
  "undefined 表示未触碰，不是清空");
eq(diffMetrics({ sales_amount: 100 }, { sales_amount: 0 }), { sales_amount: 0 },
  "真实 0 是有效改动，不能被当空值吞掉");
eq(diffMetrics({ sales_amount: 0 }, { sales_amount: 0 }), {}, "原值 0 且未改动 ⇒ 不提交");
eq(diffMetrics({ a: 1, b: 2 }, { a: 9, b: 2, c: 3 }), { a: 9, c: 3 },
  "多列差量：新增键也要提交");

// 轮询判定：弹层开着只记标记，⛔ 不重拉冲掉填到一半的表单。
eq(shouldReloadForRevision(3, 3, false), { reload: false, defer: false }, "变更号未变 ⇒ 不动作");
eq(shouldReloadForRevision(3, 2, false), { reload: false, defer: false }, "变更号倒退 ⇒ 不动作");
eq(shouldReloadForRevision(3, 4, false), { reload: true, defer: false }, "他人改动 ⇒ 立刻重拉");
eq(shouldReloadForRevision(3, 4, true), { reload: false, defer: true }, "弹层打开 ⇒ 延迟刷新");
eq(shouldReloadForRevision(3, NaN, false), { reload: false, defer: false }, "非法变更号 ⇒ 不动作");
eq(OPS_POLL_MS, 5000, "轮询间隔 5 秒");
eq(typeof OPS_TOKEN_KEY === "string" && OPS_TOKEN_KEY.length > 0, true, "令牌键有定义");

// 令牌有效期文案：时长由服务端 .env 配置，前端只负责格式化，⛔ 不硬编码「5 小时」。
eq(formatOpsTokenTtl(18000), "5 小时", "18000 秒 = 5 小时（当前默认）");
eq(formatOpsTokenTtl(7200), "2 小时", "7200 秒 = 2 小时（旧默认，可回退）");
eq(formatOpsTokenTtl(5400), "1 小时 30 分钟", "小时带分钟余数");
eq(formatOpsTokenTtl(1800), "30 分钟", "整分钟");
eq(formatOpsTokenTtl(90), "1 分钟 30 秒", "分钟带秒余数");
eq(formatOpsTokenTtl(60), "1 分钟", "60 秒归一成 1 分钟");
eq(formatOpsTokenTtl(45), "45 秒", "不足一分钟");
eq(formatOpsTokenTtl(3600.9), "1 小时", "小数向下取整");
eq(formatOpsTokenTtl(null), "未知时长", "null 降级不报错");
eq(formatOpsTokenTtl(undefined), "未知时长", "undefined 降级不报错");
eq(formatOpsTokenTtl(NaN), "未知时长", "NaN 降级不报错");
eq(formatOpsTokenTtl(0), "未知时长", "0 降级不报错");
eq(formatOpsTokenTtl(-1), "未知时长", "负数降级不报错");
eq(
  typeof OPS_TOKEN_TTL_KEY === "string" && OPS_TOKEN_TTL_KEY !== OPS_TOKEN_KEY,
  true,
  "有效期存储键有定义且不与令牌键冲突",
);

// 写错误文案：409 有两种来源，靠后端 detail 区分，不能一律说「冲突」。
eq(classifyOpsWriteError(new Error("401 写权限校验失败")), "写权限已过期，请重新输入密码",
  "401 提示重新输入密码");
eq(classifyOpsWriteError(new Error("403 forbidden")), "没有写入权限", "403 文案");
eq(classifyOpsWriteError(new Error("409 数据已被他人更新（当前变更号 5）")),
  "数据已被他人更新，请刷新后重试", "409 revision 冲突文案");
eq(classifyOpsWriteError(new Error("409 UNIQUE constraint failed")),
  "该日期与店铺的记录已存在，请检查后重试", "409 唯一键冲突文案");
eq(classifyOpsWriteError(new Error("503 未配置")), "服务端未启用编辑（未配置写密码），或数据暂不可用",
  "503 文案");
eq(classifyOpsWriteError(new Error("400 只允许写入原子指标")), "只允许写入原子指标",
  "400 去掉状态码保留后端详情");
eq(classifyOpsWriteError(new Error("网络断了")), "网络断了", "非状态码错误原样回显");

console.log(`\n合计：PASS ${pass} / FAIL ${fail}`);
if (fail) {
  console.log("验证失败 ❌");
  process.exit(1);
}
console.log("全部通过 ✅");
