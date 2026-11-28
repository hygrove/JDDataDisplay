// 分页条页码序列（纯函数，判定与渲染分离；自营库存矩阵 / POP SKU 明细共用）。
//
// 输出约定：数字 = 可点页码按钮；"gap" = 省略号占位（不可点）。

/** 分页条里的一项：具体页码，或「省略号」占位（不可点）。 */
export type PagerItem = number | "gap";

/**
 * 页码按钮序列：首末页 + 当前页及其左右邻页恒显，中间折叠为省略号。
 *
 * 折叠不是「只留 1/总页数」那种激进做法：先取 `{1, tp, cur-1, cur, cur+1}`，
 * 相邻两项间距为 1 时不出现省略号、间距为 2 时直接把中间那页补出来，
 * 只有真的被折叠掉 ≥3 页才渲染一个「…」占位。短序列（≤7 页）恒为全量页码。
 */
export function foldPageItems(page: number, totalPages: number): PagerItem[] {
  if (totalPages <= 1) return [1];
  const picked = new Set<number>([1, totalPages, page]);
  if (page - 1 >= 1) picked.add(page - 1);
  if (page + 1 <= totalPages) picked.add(page + 1);
  const nums = [...picked].sort((a, b) => a - b);
  const out: PagerItem[] = [];
  let prev = 0;
  for (const n of nums) {
    if (prev && n - prev > 1) {
      // 只差 1 页就别放省略号了，直接把这一页列出来更好点
      if (n - prev === 2) out.push(prev + 1);
      else out.push("gap");
    }
    out.push(n);
    prev = n;
  }
  return out;
}
