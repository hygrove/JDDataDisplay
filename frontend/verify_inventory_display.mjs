// 验证库存/补货视图的展示判定纯函数（frontend/src/modules/inventory.ts）。
// 矩阵表与补货工作台共用同一份实现，这里把行为锁死，防止改了一处忘了另一处。
// 运行：npm run verify:inventory
import {
  THUMB_SIZE,
  availCellClass,
  availTitle,
  erpText,
  gapFlagMeta,
  gapFlagTitle,
  invThumb,
  invThumbChain,
  invThumbSrcSet,
  orEmpty,
  refreshSummary,
  refreshVerifyWarning,
  sellableDaysText,
  shelfText,
} from "./src/modules/inventory.ts";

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

const PIC = "/inv-pics/jpzy/100080186911.jpg";

// 商品图 → 缩略图
eq(invThumb(PIC, 120, "avif"), "/thumbs/inv/jpzy/120/100080186911.avif", "缩略图路径");
eq(invThumb("", 120, "avif"), "", "空图路径返回空串");
eq(invThumb(null, 120, "avif"), "", "null 图路径返回空串");
eq(invThumb("/x.jpg", 120, "avif"), "", "层级不足的路径返回空串");

// 降级链：avif → webp → 原图
eq(invThumbChain(PIC, 120).length, 3, "降级链长度");
eq(invThumbChain(PIC, 120)[2], PIC, "降级链末档是原图");
eq(invThumbChain("", 120).length, 0, "无图时降级链为空");

// srcset
eq(
  invThumbSrcSet(PIC),
  `/thumbs/inv/jpzy/${THUMB_SIZE}/100080186911.avif ${THUMB_SIZE}w, /thumbs/inv/jpzy/${THUMB_SIZE}/100080186911.webp ${THUMB_SIZE}w`,
  "srcset 两种格式",
);

// ERP 编码：未登记是「--」，不是 0
eq(erpText("JD-10C-PKCTO"), "JD-10C-PKCTO", "ERP 有值原样");
eq(erpText(null), "--", "ERP 未登记(null)");
eq(erpText(""), "--", "ERP 未登记(空串)");
eq(erpText("0"), "0", "编码真的是 0 时原样显示");

// 缺值占位
eq(orEmpty(null), "—", "缺值占位(null)");
eq(orEmpty("x"), "x", "有值原样");

// 预计可售天数
eq(sellableDaysText(11.2), "11.2", "天数保留一位小数");
eq(sellableDaysText(8), "8.0", "整数也带一位小数");
eq(sellableDaysText(0), "0.0", "0 是有效值");
eq(sellableDaysText(null), "—", "天数缺值(null)");

// 上下柜状态
eq(shelfText("上架"), "上架", "上下柜原样");
eq(shelfText(null), "—", "上下柜缺值");

// 周期有货天数单元格的附加类（收缩估算行琥珀色）
eq(availCellClass("shrunk"), { "avail-low": true }, "收缩行标琥珀色");
eq(availCellClass("measured"), { "avail-low": false }, "直算行不标色");
eq(availCellClass(null), { "avail-low": false }, "缺销速方式不标色");

// 收缩估算行的悬浮说明（阈值来自服务端参数，前端不写死）
eq(
  availTitle("shrunk", 1, 6, 30),
  "窗口内仅 1 天有货（不足可信门槛 6 天），直算销速会把积压爆发当常态；已按 30 日参照周期收缩估算（销速前的 ≈ 即收缩值）",
  "收缩行悬浮说明",
);
eq(availTitle("measured", 14, 6, 30), undefined, "直算行不渲染悬浮说明");
eq(availTitle(null, null, null, null), undefined, "缺参数不渲染悬浮说明");

// 库存缺口关注徽章（档位来自服务端判定；文案统一为「关注」）
eq(gapFlagMeta("关注"), { text: "关注", cls: "st-gap" }, "关注徽章");
eq(gapFlagMeta("断货"), { text: "关注", cls: "st-gap" }, "旧档位也统一显示「关注」");
eq(gapFlagMeta("缺口"), { text: "关注", cls: "st-gap" }, "旧档位也统一显示「关注」");
eq(gapFlagMeta(""), null, "无档位不渲染徽章");
eq(gapFlagMeta(null), null, "null 档位不渲染徽章");
eq(gapFlagMeta("  "), null, "空白档位不渲染徽章");
eq(
  gapFlagTitle("关注", 83.6, 1, 14),
  "周期14 天仅 1 天有货（缺货 13 天），估算缺货损失 83.6 件",
  "关注悬浮说明",
);
eq(
  gapFlagTitle("关注", 15.6, 3, 14),
  "周期14 天仅 3 天有货（缺货 11 天），估算缺货损失 15.6 件",
  "关注悬浮说明（与导出说明列同口径）",
);
eq(gapFlagTitle("", 83.6, 1, 14), undefined, "无档位不渲染悬浮说明");
eq(gapFlagTitle(null, null, null, null), undefined, "缺参数不渲染悬浮说明");

// 刷新结果「删除概要」判定（ADR-0028）：
// deleted_* = 实际删除量（dry-run 恒 0）；dropped_* = 计划清理量（两种模式同口径）。
const rBase = {
  ok: true, reason: "已更新 3 个文件 · 915 行", changed: true, files: 3, rows: 915,
  changed_files: 3, shop_rows: {},
  retention_mode: "on", retention_kept: 1, retention_dropped: 1,
  retention_deleted_files: 0, retention_deleted_rows: 0, retention_dropped_rows: 915,
  retention_verify_ok: true, retention_verify_problems: [],
  thumbs: 0, duration_seconds: 1, steps: [], error: "",
};
eq(
  refreshSummary({ ...rBase, retention_deleted_files: 3, retention_deleted_rows: 915 }),
  "已清理 3 份旧快照 · 915 行",
  "真删了 → 说删了多少（文件数 + 行数）",
);
eq(
  refreshSummary(rBase),
  "1 份旧快照待清理 · 915 行",
  "只出清单 → 说将删多少（带计划行数）",
);
eq(
  refreshSummary({ ...rBase, retention_dropped_rows: 0 }),
  "1 份旧快照待清理",
  "计划行数为 0 时不显示行数",
);
eq(
  refreshSummary({ ...rBase, retention_dropped: 0, retention_dropped_rows: 0 }),
  "",
  "无任何删除动作 → 空串（调用方回落到 reason）",
);
eq(
  refreshVerifyWarning({ ...rBase, retention_verify_ok: false, retention_verify_problems: ["a", "b"] }),
  "删除后核对未通过（2 项），请检查库存数据",
  "核对未通过 → 给出问题条数",
);
eq(refreshVerifyWarning(rBase), "", "核对通过 → 无提示");
eq(
  refreshVerifyWarning({ ...rBase, retention_verify_ok: undefined }),
  "",
  "旧响应无该字段 → 无提示（向后兼容）",
);

console.log(`\n通过 ${pass} / 失败 ${fail}`);
if (fail > 0) process.exit(1);

