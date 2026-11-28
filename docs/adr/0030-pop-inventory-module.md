# ADR-0030：POP 店铺库存模块（独立表 + 独立 API + 页面切换）

- 状态：已接受
- 日期：2026-11-27

## 背景

库存管理当前只覆盖自营店铺（`inventory_daily` 184 列宽表 + 8 城白名单 + 补货导向）。POP 店铺是相对独立的系统：20 列长表、7 城平台仓、仅有「库存数量/预占/组套占用」三个数值。需要与自营并列、可在页面顶部切换。

## 决策

1. **独立表 `inv_pop_inventory`**，不塞进 `inventory_daily`。理由：POP 缺 180 个自营列，塞进去会制造「有数据其实是 0」的假象（违反 NULL/0 分离），且自营 8 城白名单不含绍兴/肇庆。快照表语义（按 date 先删后插）。
2. **独立 API 前缀 `/api/inventory-pop/*`**，不复用 `/api/inventory/*`（避免与自营矩阵/补货/淘汰链耦合）。刷新端点不带任何删除语义。
3. **术语隔离**：新代码统一 `pop_inventory`，禁止裸 `POP`（项目里 `POP_SOURCE_DIR`/`daily_detail` 的「POP」指单品销售明细，与「POP 店铺」是两码事）。
4. **文件识别显式互斥**：自营 ETL 只认 `*自营库存明细*.xlsx`，POP ETL 只认 `*POP*.xlsx`，替换当前「无『时间』列就跳过」的隐式契约。
5. **图片复用零改动**：`inv_pics` 索引本就扫描全部业务线子目录（含 pop），URL `/inv-pics/pop/<sku>.jpg`。
6. **前端切换器 + 独立视图**：页面顶部居中切换器，`?sys=pop` 记忆；`PopInventoryView.vue` 淡绿主题（局部覆盖 `--color-brand` 令牌族），不复用 `InventoryMatrixTable.vue`。

## 后果

- 正面：两套系统真隔离、可各自演进、不碰 `daily_detail` 长表与自营淘汰链。
- 代价：文件/表/API 前缀/前端状态四处都要独立，漏一处即串数据。
- 已知遗留：生产库有 `inv_pop_daily`/`inv_self_daily` 两张 0 行、零引用的旧草稿表，本模块不 DROP，保留待用户确认后清理。
