// 纯逻辑断言：POP 库存导出的判定层（文件名规则 / 禁用判定 / 错误提示分类）。
//
// 运行：在 frontend/ 下 `node verify_pop_export.mjs`（Node 24 原生剥离 .ts 类型）。
//
// 守的是什么（ai-rules §3「判定与渲染分离」）：
//   · popExportFilename —— 文件名规则必须与后端 filename_for **同规则**，
//     否则浏览器下载到的名字与用户预期不符；
//   · popExportDisabled —— 三种禁用原因（加载中 / 导出中 / 无数据）都要挡住，
//     免得用户点出一个空表；
//   · popExportErrorMessage —— 无数据（404）与真失败要分开说，
//     ⛔ 状态码只匹配行首：SKU 编号里就可能出现「404」，误判会把业务错误说成「没数据」。
import {
  popExportDisabled,
  popExportErrorMessage,
  popExportFilename,
  popExportHint,
} from "./src/modules/popInventory.ts";

let pass = 0;
let fail = 0;
function eq(actual, expected, label) {
  if (actual === expected) pass++;
  else {
    fail++;
    console.log(`FAIL ${label}\n  期望 ${expected}\n  实际 ${actual}`);
  }
}

// ---------- popExportFilename（与后端 filename_for 同规则） ----------
eq(popExportFilename("2026-11-27"), "POP库存_2026-11-27.xlsx", "有快照日期 → 带日期的文件名");
eq(popExportFilename(""), "POP库存_最新.xlsx", "空日期 → 「最新」");
eq(popExportFilename(null), "POP库存_最新.xlsx", "null 日期 → 「最新」");
eq(popExportFilename(undefined), "POP库存_最新.xlsx", "undefined 日期 → 「最新」");
eq(popExportFilename("2026-11-27").endsWith(".xlsx"), true, "文件名带 .xlsx 后缀");

// ---------- popExportDisabled ----------
eq(popExportDisabled(13, false, false), false, "有数据且空闲 → 可导出");
eq(popExportDisabled(0, false, false), true, "无数据 → 禁用（导出会是空表）");
eq(popExportDisabled(13, true, false), true, "加载中 → 禁用");
eq(popExportDisabled(13, false, true), true, "导出中 → 禁用（防连点）");
eq(popExportDisabled(0, true, true), true, "无数据 + 加载中 + 导出中 → 禁用");

// ---------- popExportHint（无数据时告诉用户该做什么） ----------
eq(popExportHint(13, true), "", "有数据 → 无提示");
eq(
  popExportHint(0, false),
  "暂无 POP 库存数据，请先点击「刷新 POP 库存」",
  "库内无快照 → 提示先刷新",
);
eq(
  popExportHint(0, true),
  "当前筛选下没有可导出的数据",
  "库内有数据但筛选筛空了 → 提示调筛选（不是刷新）",
);
eq(popExportHint(1, true), "", "只剩 1 个 SKU 仍可导出 → 无提示");

// ---------- popExportErrorMessage（无数据 vs 真失败） ----------
eq(
  popExportErrorMessage(new Error('404 {"detail":"当前筛选下没有可导出的 POP 库存数据"}')),
  "当前筛选下没有可导出的 POP 库存数据",
  "404 → 原样透出后端 detail（无数据）",
);
eq(
  popExportErrorMessage(new Error('404 {"detail":"POP 库存暂无数据，请先点击「刷新 POP 库存」"}')),
  "POP 库存暂无数据，请先点击「刷新 POP 库存」",
  "404（库内无快照）→ 透出可执行提示",
);
eq(
  popExportErrorMessage(new Error("404 无 JSON 响应体")),
  "无 JSON 响应体",
  "404 且响应体非 JSON → 退回正文（丢掉状态码前缀，状态码对用户无意义）",
);
eq(
  popExportErrorMessage(new Error("404 ")),
  "没有可导出的数据",
  "404 且响应体为空 → 通用「没有可导出的数据」",
);
eq(
  popExportErrorMessage(new Error('500 {"detail":"POP 库存导出失败：ValueError: boom"}')),
  "导出失败：POP 库存导出失败：ValueError: boom",
  "500 → 加「导出失败」前缀",
);
eq(
  popExportErrorMessage(new Error("500 服务端错误")),
  "导出失败：服务端错误",
  "500 且无 detail → 透出正文",
);
eq(
  popExportErrorMessage(new Error("500 ")),
  "导出失败（500）",
  "500 且响应体为空 → 只报状态码",
);
eq(
  popExportErrorMessage(new Error("400 {\"detail\":\"date 必须是 YYYY-MM-DD\"}")),
  "导出失败：date 必须是 YYYY-MM-DD",
  "400 → 透出参数错误",
);
eq(
  popExportErrorMessage(new TypeError("Failed to fetch")),
  "网络中断，请稍后重试",
  "网络类异常 → 断网提示",
);
eq(
  popExportErrorMessage(new Error("NetworkError when attempting to fetch resource.")),
  "网络中断，请稍后重试",
  "NetworkError → 断网提示",
);
eq(
  popExportErrorMessage(new Error("boom")),
  "导出失败：boom",
  "非 HTTP 异常 → 通用失败提示",
);
eq(
  popExportErrorMessage("10040400000001 不存在于 ERP 映射"),
  "导出失败：10040400000001 不存在于 ERP 映射",
  "⛔ 状态码只匹配行首：编号里的 404 不误判成「无数据」",
);
eq(
  popExportErrorMessage(new Error('404 {"detail":"编号 4040000001 无数据"}')),
  "编号 4040000001 无数据",
  "detail 内部含 404 仍按 404 分支处理",
);

console.log(`\n通过 ${pass}，失败 ${fail}`);
if (fail > 0) process.exit(1);
