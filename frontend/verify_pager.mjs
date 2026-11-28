// 纯逻辑断言：分页条折叠页码纯函数 foldPageItems（pager.ts 无扩展名依赖，Node 原生加载）。
// 运行：在 frontend/ 下 `node verify_pager.mjs`（Node 24 原生剥离 .ts 类型）。
import { foldPageItems } from "./src/modules/pager.ts";

let pass = 0;
let fail = 0;
function eq(actual, expected, label) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a === e) pass++;
  else {
    fail++;
    console.log(`FAIL ${label}\n  期望 ${e}\n  实际 ${a}`);
  }
}

// ---------- foldPageItems ----------
eq(foldPageItems(1, 1), [1], "单页 → [1]");
eq(foldPageItems(2, 2), [1, 2], "两页 → 全量");
eq(foldPageItems(1, 4), [1, 2, 3, 4], "差 1 页补出中间页（无省略号）");
eq(foldPageItems(1, 5), [1, 2, "gap", 5], "首页时末段折叠为省略号");
eq(foldPageItems(4, 7), [1, 2, 3, 4, 5, 6, 7], "中段短序列全量（≤7 页）");
eq(foldPageItems(3, 9), [1, 2, 3, 4, "gap", 9], "前段连排 + 后段折叠");
eq(foldPageItems(5, 9), [1, "gap", 4, 5, 6, "gap", 9], "两端折叠、当前页邻页恒显");
eq(foldPageItems(50, 100), [1, "gap", 49, 50, 51, "gap", 100], "大页码中段折叠");

console.log(`\n通过 ${pass}，失败 ${fail}`);
if (fail > 0) process.exit(1);
