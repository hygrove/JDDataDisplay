# ADR-0023 · ops-daily KPI 均值卡：day_count 契约与千分位展示/导出分离

- 状态：已接受（2026-11-09，用户「动手」拍板）；**D3 的「CSV 导出」已被 ADR-0029（2026-11-26）取代**——导出改为服务端 xlsx，前端不再拼 CSV
- 影响范围：`backend/app/ops_daily_api.py`、`frontend/src/modules/opsDaily.ts`、`OpsDailyView.vue`、`frontend/src/style.css`
- 关联：SPEC v1.10 §18、工单 `14-kpi-avg-cards.md`、静态预览 `preview/ops_daily_ui/核心指标_新增均值卡_方案预览.html`

## 背景

需求：核心指标区新增「平均推广占比」「平均销售额」，现有 4 卡缩小、6 卡一行；补充「给数据加上千位分隔符」「灰字加深」。

三个必须先定的事实：

1. **原本 4 张卡也是按筛选区间算的** —— `summary_sql` 与表格行共用 `_where()`。所以「区间」标签不该只给新卡。
2. **`summary` 里没有天数**，而「平均」需要分母。`total` 是行数（全部店铺时 `total = 天数 × 店数`），不能当天数用。
3. **`formatValue()` 同时被表格和 CSV 导出调用**。加千分位会让 CSV 数字带逗号 → `csvCell` 转义 → Excel 整列变文本、求和失效。

## 决策

### D1 · 新指标不进字典，只在 KPI 卡层派生

`avg_sales_per_day = SUM(sales_amount) / day_count`、`promo_cost_ratio = SUM(promo_cost) / SUM(sales_amount)`。
⛔ 不新增 `ops_metric_dict` 行、不进表格列、不进导出列序 —— 字典是「列与公式的唯一来源」，KPI 卡专用的两项不属于表格列。

`promo_cost_ratio` 用**加权 SUM/SUM**，与 `_summary_exprs()` 一致；⛔ 不做「逐日占比再取平均」（小额日会拉高均值，且与 ROI / 转化率卡口径不一致）。字典里已有 `jd_union_commission_rate`，与之无关，勿混。

### D2 · `/data` 新增 `day_count = COUNT(DISTINCT date)`

- 不动表、不新增端点，只是响应多一个字段；`summary` 键集合仍严格等于字典 24 项（`_values_from` 只映射 metrics）。
- 前端 `dayCountOf()` **优先用后端值，旧响应缺失时按 UTC 自然日降级**。理由：托盘服务不热重载，后端发版后 8000 可能仍是旧进程；没有降级就会在重启前把日均算成 `--`。
- 当前 17 店 × 8~10 月每天有数据，两种算法恰好一致；但那是数据完整性、不是逻辑保证，缺天时以后端值为准。

### D3 · 展示带千分位（CSV 部分已被 ADR-0029 取代）

> 2026-11-26 更新：导出已改为服务端 xlsx（ADR-0029），前端不再生成 CSV。
> 下表保留的是**当时的决策记录**；现在导出由 Excel 数字格式负责千分位显示，
> 底层仍是可计算的数字。`formatValue()` 继续用于表格与 KPI 卡。

| 用途 | 函数 | 输出示例 |
|---|---|---|
| 表格 / KPI 卡 | `formatValue()`（内部基线 + `groupThousands()`） | `326,306.97` / `40,883` |
| ~~CSV 导出~~（已删除） | ~~`formatCsvValue()`~~ | 由服务端 xlsx 取代 |

- ⛔ 不用 `Intl.NumberFormat`：它会按宿主 locale 改变小数分隔符。
- 原契约「表格与 CSV 数值语义一致、文本表示不同」已随 CSV 退场；新契约是
  「xlsx 里底层数值 = 页面数值，显示格式负责千分位 / 百分比」，由
  `verify_ops_daily_export.py` 与 `verify:ops` 分别锁后端结构与前端 layout。

### D4 · 成本率环比用「百分点差 + 中性色」

`trendClass()` 只看数值方向（绿涨红跌）。推广占比是**成本率**，涨了不是利好，沿用绿涨红跌会出现「成本变高却显示绿色」。故 `formatKpiTrend()` 对 `promo_cost_ratio` 输出 `+0.12 pp`，`kpiTrendClass()` 返回 `neutral`。日均销售额是金额类，仍沿用绿涨红跌与相对百分比。

### D5 · 灰字在全局 `:root` 加深，不在页面局部覆盖

`--color-text-4/5/6` 改为 `#4b5a6e / #55657b / #5f7086`（白底 7.03 / 5.94 / 5.06:1，斑马底最浅 4.84:1，均过 WCAG AA 4.5），4 级阶梯仍单调。
- ⛔ 否决「在 `.ops-daily` 局部覆盖」：弹层 teleport 到 `body` 后不继承局部值 ⇒ 页面内深、下拉里浅（ai-rules §5）。
- ⛔ 否决「逐处把 text-5 改成 text-3」：会把次要文字与正文压成同色、层级变平，且要改约 20 处。
- 代价：**全站生效**，连带 EP 变量（`--el-color-info` / `--el-text-color-placeholder`），需 `verify:tokens` + 全链 verify 兜底。

### D6 · 布局固定 6 列 + 断点降级

`repeat(6, minmax(0,1fr))`，`≤1200px` → 3 列、`≤900px` → 2 列。⛔ 不用 `auto-fit minmax(180px,1fr)`：列数由容器宽度算出，1366 宽只排得下 5 列，第 6 张掉到第二行第一列、右侧留大片空白（Edge 真浏览器实测，非推测）。

## 后果

- 正向：6 卡在 1500 / 1366 / 1280 宽均一行；导出数值仍可在 Excel 中计算；最浅灰字过 AA；旧后端进程下页面照常可用。
- 代价 / 待办：
  - 后端改动**需重启 8000 才生效**（启停权归用户）。重启前走降级路径，数字当前正确；重启后 `day_count` 成为主路径。
  - 全局灰字影响其它页面，本次只做了全链静态验证；若用户对单品 / 库存页观感有意见，再收窄为页面级样式（⛔ 不用局部令牌覆盖）。
  - `KPI_CARDS` 的 `derived` 字段现为 4 项（2 字典派生 + 2 卡专用派生），仅用于断言与文档，不再控制「计算」标签 —— 6 张卡统一显示「区间」。
