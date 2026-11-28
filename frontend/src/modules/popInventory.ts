// POP 库存判定纯函数（判定与渲染分离；明细/矩阵着色共用，node 断言覆盖）。
//
// 预警规则（2026-11-28 拍板）：可售 < 阈值 → 预警（两档）。POP 无「采购未到货
// (在途)」字段，故照搬不了自营的「在途可补足」中间档，只做「正常 / 预警」两档。

/**
 * 某城市格是否预警：可售低于该城阈值。
 *
 * @param available 可售 = 库存 − 预占 − 组套占用。
 * @param threshold 城市级阈值；≤ 0 视为不检测（恒不预警，与自营 alert_status 口径一致）。
 */
export function popBelowThreshold(available: number, threshold: number): boolean {
  return threshold > 0 && available < threshold;
}

// ───────────────────────────── 导出 ─────────────────────────────

/**
 * POP 库存导出文件名（与后端 `pop_inventory_api.filename_for` **同规则**）。
 *
 * @remarks
 * 浏览器 `<a download>` 用的是前端给的名字（会忽略后端 `Content-Disposition`），
 * 两处规则必须一致，否则用户下载到的文件名与预期不符（与刷单/运营导出口径一致）。
 *
 * @param date - 快照日期 `YYYY-MM-DD`；空/未加载表示最新。
 * @returns 文件名（带 `.xlsx` 后缀）。
 * @example
 * ```ts
 * popExportFilename("2026-11-27"); // "POP库存_2026-11-27.xlsx"
 * popExportFilename("");            // "POP库存_最新.xlsx"
 * ```
 */
export function popExportFilename(date: string | null | undefined): string {
  return `POP库存_${date || "最新"}.xlsx`;
}

/**
 * 导出按钮是否应当禁用。
 *
 * @remarks
 * 三种禁用原因都要区分开，否则用户只看到一个灰按钮、不知道该做什么：
 * - 没加载出元信息（`meta` 未就绪）→ 还没到能导出的状态；
 * - 当前筛选下一个 SKU 都没有 → 导出会是空表（后端也会 404）；
 * - 正在导出 → 防连点。
 *
 * @param total - 当前筛选下的 SKU 总数。
 * @param loading - 是否正在加载（加载中禁用）。
 * @param exporting - 是否正在导出。
 * @returns 该禁用时返回 `true`。
 */
export function popExportDisabled(
  total: number,
  loading: boolean,
  exporting: boolean,
): boolean {
  return loading || exporting || total <= 0;
}

/**
 * 导出按钮旁的原因提示（无数据时告诉用户**该做什么**，而不是给一个灰按钮）。
 *
 * @remarks
 * 两种「无数据」要分开说，用户才知道下一步动作：
 * - 库内根本没有 POP 快照 → 得先「刷新 POP 库存」把数据吃进来；
 * - 库里有数据但当前筛选（店铺 / 搜索）筛没了 → 调筛选即可，不用刷新。
 *
 * @param total - 当前筛选下的 SKU 总数。
 * @param hasSnapshot - 库内是否有 POP 快照（`meta.data_through` 非空）。
 * @returns 提示文案；可导出时返回空串。
 */
export function popExportHint(total: number, hasSnapshot: boolean): string {
  if (total > 0) return "";
  if (!hasSnapshot) return "暂无 POP 库存数据，请先点击「刷新 POP 库存」";
  return "当前筛选下没有可导出的数据";
}

/**
 * 把导出异常映射成一句人话（判定与渲染分离，ai-rules §3）。
 *
 * @remarks
 * 状态码只匹配行首（`api.ts` 的抛错格式保证），⛔ 不用 `includes("404")`：
 * SKU 编号里就可能出现「404」，会把业务错误误判成「没有数据」。
 * 404 = 后端明确说「没有可导出的数据」；其它非 2xx = 服务端或参数问题；
 * 网络类异常（fetch 直接 reject）= 断网/服务没起来。
 *
 * @param e - 捕获到的异常对象。
 * @returns 可直接展示给用户的中文提示。
 */
export function popExportErrorMessage(e: unknown): string {
  const raw = e instanceof Error ? e.message : String(e);
  if (e instanceof TypeError || /Failed to fetch|NetworkError|ERR_/i.test(raw)) {
    return "网络中断，请稍后重试";
  }
  const m = raw.match(/^(\d{3})\s([\s\S]*)$/);
  if (m) {
    const status = Number(m[1]);
    let detail = m[2];
    try {
      const parsed = JSON.parse(m[2]) as { detail?: unknown };
      if (typeof parsed.detail === "string") detail = parsed.detail;
    } catch {
      // 响应体不是 JSON：退回原文
    }
    if (status === 404) return detail || "没有可导出的数据";
    return detail ? `导出失败：${detail}` : `导出失败（${status}）`;
  }
  return `导出失败：${raw}`;
}
