# ADR-0029 · 店铺运营数据导出改为服务端 xlsx（与页面指标矩阵同构）

- 状态：Accepted（2026-11-26，用户拍板「方案 B / 仅 Excel / 空结果仍出表头文件」）
- 影响范围：`backend/app/ops_daily_export.py`（新增）、`backend/app/ops_daily_api.py`、
  `frontend/src/api.ts`、`frontend/src/views/OpsDailyView.vue`、
  `frontend/src/modules/opsDaily.ts`、`frontend/verify_ops_daily.mjs`、
  `backend/jobs/verify_ops_daily_export.py`（新增）
- 关联：ADR-0027（服务端 xlsx 先例）、ADR-0023 D3（原 CSV 数值口径，已被本文取代）、
  SPEC `.scratch/ops-daily/SPEC.md` D15、工单 `.scratch/ops-daily/issues/17-export-xlsx.md`

## Context（为什么改）

原导出是前端分批拉 `/data` 再拼 **CSV**。与页面指标矩阵对照，有四处结构性差异：

- 表头只有一行「日期 / 店铺 / 类型 / 指标名」，没有六组业务域的合并层与单位；
- 类型列写库内原码 `self` / `pop`，页面显示「自营 / POP」；
- 数值是无千分位的纯文本，页面显示 `326,306.97`；
- 派生列的中文公式（页面 tooltip）在文件里完全丢失。

用户要求「导出的数据结构和格式同页面展示一样」。CSV 无法同时满足
**合并表头 + 千分位显示 + 底层可计算**：带逗号的数值会被 Excel 当文本，
不带逗号则与页面显示不一致。xlsx 的「数字格式」正好把两者分开——底层是真数字，
显示由格式负责。openpyxl 已是既有依赖（ADR-0027 刷单导出），⛔ 不新增依赖。

## Decision（决策）

1. **服务端生成单 sheet xlsx**：新模块 `backend/app/ops_daily_export.py`，
   端点 `GET /api/ops-daily/export` 挂在只读路由 `ops_daily_api.py`，
   openpyxl 在端点内延迟导入。只读 `ops_shop_daily` / `ops_metric_dict`，
   不建表、不写库、不改受保护表。

2. **`layout` 由前端下发，后端不复制分组配置**：参数形如
   `[{"title":"店铺核心数据","keys":["sales_amount",...]}]`，顺序即列序。
   六组业务域是前端视图层配置（`METRIC_GROUPS` → `visibleGroups`）的 SSOT，
   后端只用 `ops_metric_dict` 补名称 / 单位 / 精度 / 派生公式。
   - 未知指标 ⇒ 400（静默丢列会让导出与页面错位）；
   - 重复 key 只保留首次出现；空组丢弃；全空 / 非数组 / 超长 ⇒ 400；
   - 组数 / 组名长度 / layout 总长度有上限，⛔ 静默截断。

3. **筛选口径与 `/data` 一致，但不分页**：`from` / `to` 闭区间 + 可选 `shop` /
   `shop_type`。导出是筛选区间全量，行数超过 `_ALL_ROWS_CAP = 10_000` ⇒ 400
   （提示缩小日期范围），⛔ 悄悄截断。
   - **空结果 ⇒ 200 仅表头文件**（用户拍板）：保留原「0 行也出文件」的行为，
     ⛔ 改 404；空表头文件同样能说明「这个区间没有数据」。

4. **工作簿结构对齐页面**（用户拍板「仅指标矩阵」，不含 KPI 卡与月度趋势）：
   - A~C 固定列「日期 / 店铺 / 类型」纵向合并第 1~2 行；
   - 第 1 行每组组名横向合并本组列；**单列组不写单格合并区**
     （`H1:H1` 会让 Excel 打开时提示修复）；
   - 第 2 行「指标名 + 小字单位」用富文本（`CellRichText`），派生列斜体；
   - 派生列单元格批注写中文公式（如「转化率 = 成交人数 ÷ 访客数」），
     补上页面 tooltip 在文件里丢失的信息；
   - 冻结窗格 `D3`（固定三列 + 双层表头）。

5. **单元格语义与页面同口径**：
   - 数值写**真数字**，配三段格式 `#,##0.00;-#,##0.00;0` / `#,##0;-#,##0;0`；
     百分比以小数存储（`0.075`）配 `#,##0.00%;…`，Excel 仍可求和 / 透视；
   - 缺失（NULL / 分母为 0）写 `--` 灰字，⛔ 写 0；
   - 真实 0 保留为数字 0，显示 `0`；
   - 日期写文本格式 `@`；类型转中文（`self`→自营、`pop`→POP，未知类型原样回显）。

6. **前端只保留 Excel 一条路**：删除分批拉取 / `buildOpsCsv` / `csvCell` /
   `exportPages` / `EXPORT_BATCH` / `EXPORT_CONCURRENCY`；按钮文案「导出 Excel」，
   单次请求后 `<a download>` 下载。文件名 `店铺运营数据_{from}_{to}.xlsx`
   在前端 `opsExportFilename()` 与后端 `filename_for()` 各有一份、必须同规则
   （浏览器忽略 `Content-Disposition`，实际下载名由 `<a download>` 决定）。
   响应带 `Cache-Control: no-store`，并回 `X-Export-Rows` / `X-Export-Columns`
   供页面回显导出规模。

7. **免口令**：导出的是页面本就可读的数据，加口令不增加保护（与 ADR-0027 同理由）。

## Consequences（后果与风险）

- **CSV 导出入口消失**：依赖 CSV 做文本 diff / 脚本处理的下游需要改用 xlsx
  读取库（openpyxl / pandas）。这是用户明确选择的取舍。
- 导出上限 10,000 行：超限给 400 而不是静默截断；若未来单次导出常态超限，
  需要改成分块写入 / 流式响应（⛔ 直接放宽上限，内存会先炸）。
- `layout` 由前端下发意味着后端不能单独新增分组：字典新增指标会自动进入
  「未分类」组（前端 `groupMetricsForDisplay` 兜底），但**改组名 / 组序**
  必须同时改前端 `METRIC_GROUPS`。
- 空结果返回仅表头文件，用户可能误以为「导出成功但没数据」——页面提示条
  显示 `已导出 0 行 / N 列` 作为二次确认。
- 数字格式只影响显示：复制单元格得到的是原值（如 `0.075`），与页面文本
  `7.50%` 不同，这是 xlsx 的正常语义，不是 bug。
- 验证：`python -m backend.jobs.verify_ops_daily_export`（77 断言，临时库 +
  openpyxl `rich_text=True` 读回，含只读隔离）；前端 `npm run verify:ops`
  锁 layout 与表头同源、文件名规则。

## 未改（防范围蔓延）

- `/meta` / `/data` 的查询口径、分页、KPI、月度趋势 0 改动；写端点 0 改动。
- `ops_shop_daily` / `ops_metric_dict` / 受保护表 0 改动；导出只读。
- ⛔ 不做异步导出任务 / 导出历史 / 定时导出 / 多 sheet（那是刷单台账的形态，
  运营数据只要「与当前页面矩阵一致的一份表」）。
- ⛔ 不引入前端 xlsx 依赖（exceljs 等）：服务端 openpyxl 是既有依赖且与
  读接口同层，最容易核对口径。