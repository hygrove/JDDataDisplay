// 纯逻辑断言：POP 库存预警判定 popBelowThreshold（可售 < 阈值 → 预警，两档）。
// 运行：在 frontend/ 下 `node verify_pop_threshold.mjs`（Node 24 原生剥离 .ts 类型）。
import { popBelowThreshold } from "./src/modules/popInventory.ts";

let pass = 0;
let fail = 0;
function eq(actual, expected, label) {
  if (actual === expected) pass++;
  else {
    fail++;
    console.log(`FAIL ${label}\n  期望 ${expected}\n  实际 ${actual}`);
  }
}

// ---------- popBelowThreshold ----------
eq(popBelowThreshold(5, 10), true, "可售 5 < 阈值 10 → 预警");
eq(popBelowThreshold(10, 10), false, "可售 == 阈值 → 不预警（边界不含）");
eq(popBelowThreshold(15, 10), false, "可售高于阈值 → 不预警");
eq(popBelowThreshold(0, 10), true, "可售 0（断货）低于阈值 → 预警");
eq(popBelowThreshold(-3, 10), true, "可售为负（超占）→ 预警");
eq(popBelowThreshold(5, 0), false, "阈值 0 = 不检测 → 恒不预警");
eq(popBelowThreshold(0, 0), false, "阈值 0 且可售 0 → 不检测，不预警");

console.log(`\n通过 ${pass}，失败 ${fail}`);
if (fail > 0) process.exit(1);
