# 库存刷新按钮的真删权限：显式 `apply` 参数与可见可审计的删除概要

状态：Accepted（2026-11-26）
来源：用户需求「旧数据已经没用了，让按钮直接能删，前端显示一下删除的大概信息」。
本 ADR **补充** ADR-0021 决策二（「UI 上的一个按钮不得悄悄提升不可逆动作的权限级别」），
不是推翻它——那条约束针对的是**默认行为**，本 ADR 把「删不删」从「隐含动作」改成
「显式参数」，并补上它在 UI 上的可见性。

## Context（为什么改）

**现象**：库存页「刷新库存数据」按钮（`data-testid="inv-refresh-btn"`）点下去会读最新
源表并入库，但**旧快照的数据行还留在库里**。库内实测：点过按钮后 `inventory_daily`
同时存在 `2026-11-24` 与 `2026-11-25` 两天各 401 行。

**为什么不删**：`backend/app/inventory_refresh.py` 的第 4 步（`retention.run()`）调用时
**没传 mode**，于是走 `resolve_mode()` 读环境变量 `JD_INVENTORY_RETENTION`，默认
`dry-run` —— 只算清单不删。这是 ADR-0021 决策二的直接结果：不可逆动作默认不生效。

**为什么现在要改**：库存快照**没有跨日期聚合**——矩阵表 / 补货 / 预警 / 结构分布全部
只用单行快照内的列，「近 30 日出库」这类是**源表自带的列**（`inventory_metrics.CITY_SUFFIXES`，
后台导出时已算好）。故删旧日期不会让任何业务数字算错（见 ai-rules §数据真相）。
业务侧明确「旧数据已无用」，于是把删除权限从「环境变量」前移到「刷新按钮」。

**约束**：删除**不可逆**——`os.remove` 不进回收站，库存快照是商家后台**当前时点**的
导出，历史某天导不回来（ADR-0015 / CONTEXT.md「快照淘汰」词条）。所以权限前移必须
同时满足两条：默认仍然安全 + 删除在 UI 上可见可审计。

## Decision（决策）

1. **端点默认仍是 dry-run，且用「双闸门」决定删不删**：新增查询参数 `apply: bool = False`。
   真删 = 请求带 `apply=true` **且** 环境变量明确允许（`dry-run` 默认口径 / `on`）：

   | 情况 | 结果 |
   |---|---|
   | 不带 `apply`（curl / 脚本 / 第三方调用） | 恒 dry-run，**即使运维把环境变量设成了 `on`** |
   | 带 `apply=true`（UI 刷新按钮） | 真删旧快照 |
   | 环境变量 `off`（运维显式关停） | **整个淘汰步骤跳过**（不探测、不删、不写报告），与批处理同口径 |
   | 环境变量**非法值**（如 `onn`） | 同上，按最保守处理 |

   ⚠️ 闸门读的是**原始** env 值，不是 `resolve_mode()` 的归一值——后者把非法值
   回退成 `dry-run`，而 `dry-run` 在本端点里是「允许真删的默认口径」，直接拿归一值
   判闸门会让 `onn` 这种拼错**反而放行真删**。
   ⇒ API 层的**安全默认不被任何配置项破坏**，同时保留运维用环境变量关停的能力。
   批处理路径（23:15）仍走 `run_batch.run_once()` → `retention.run()` 的环境变量口径，
   不经本端点、不受影响。

2. **`apply=true` 是显式授权**：前端刷新按钮固定携带 `?apply=true`，此时第 4 步走
   `retention.run(mode="on")`。差别在于「删不删」由**请求里那个显式参数**决定，
   而不是由「点了刷新」这个动作隐含触发。
   ⚠️ 前端函数 `postInventoryRefresh(apply = false)` 的默认值也是 **false**——
   不可逆授权不许藏在默认值里，调用方必须显式传 `true`。

3. **删除可见可审计**：响应新增五个字段，语义严格分开——
   | 字段 | 含义 | dry-run 下 |
   |---|---|---|
   | `retention_deleted_files` | **实际**删除的源文件数 | 恒为 0 |
   | `retention_deleted_rows` | **实际**删除的库行数（daily + slow） | 恒为 0 |
   | `retention_dropped` | 计划待删的文件数 | 有意义 |
   | `retention_dropped_rows` | **计划**清理的库行数（删前计数，两种模式同口径） | 有意义 |
   | `retention_verify_ok` / `retention_verify_problems` | 删后逐份核对结果 | 无核对，恒 true |

   前端状态胶囊优先显示删除概要（「已清理 N 份旧快照 · M 行」），完整 reason 放 `title`
   属性（胶囊有 420px 上限，直接拼接会被截断）；**核对未通过 ⇒ 胶囊转 error 态**，
   不让用户以为一切正常。

4. **口径分离（易错点）**：`inventory_retention.execute()` 在 **dry-run 分支**里把
   `deleted_rows_daily/slow` 填成「**将要**删」的行数（COUNT 查询），而非已删量。
   若直接透传，会把「计划」误报成「既成事实」。故：
   - `inventory_retention` **新增** `planned_rows_daily/slow`（删前计数，两种模式同口径），
     ⛔ 不动既有 `deleted_rows_*` 的语义（既有验证脚本依赖它）；
   - API 层按 `retention_mode` 归零：非 `on` 模式下 `retention_deleted_*` 一律为 0，
     计划量另走 `retention_dropped_rows`。

5. **安全垫全部留在 `inventory_retention` 里**（按钮不重复造轮子）：60% 行数健康门控、
   损坏文件豁免（不参与判定也不删）、同 (shop, date) 多文件不删、per-shop 独立判定、
   前置指纹（sha256 + 大小落 `manifest`）、按 `(shop, date)` 精确删行、删后三集合核对、
   删除顺序自愈（哈希记录 → 入库行 → 源文件）、末尾 VACUUM 回收磁盘。
   核对结果**上浮到 HTTP 响应**（`retention_verify_ok`），不再只埋在日志里。

6. **只读诊断字段**：`/api/inventory/meta` 增加 `source_dir` 与 `db_path`
   （库存源目录与库文件的绝对路径）。用途：①运维一眼看出「这份数据来自哪个目录、
   存在哪个库里」；②真浏览器验收脚本据此**自证隔离**——刷新会真删源文件**与入库行**，
   只隔离源目录不够（源隔离但库连生产，同样会删生产库的行），故两者都要断言。
   这是有意暴露的只读信息（内网运营工具），登记在此以免日后被当作泄露面误删。

## 验收证据（2026-11-26 实测，可复现）

- **单测**：`backend/tests/test_inventory_refresh.py`（新增，stdlib unittest + TestClient，
  **5 例全绿**）——`?apply=true` 删源文件 + 删旧日期行 + 新文件保留；不带 apply 时
  dry-run 什么都不删；**双闸门两例**（env=on 但没带 apply ⇒ 不删；env=off 即使带
  apply ⇒ 不删）；响应带删除概要。fixture 全程在临时源目录 + 临时库上跑
  （monkeypatch `jobdb.DB_PATH` / `config.INVENTORY_SOURCE_DIR` / 图片目录），⛔ 不碰生产。
- **真浏览器**（仓库脚本 `frontend/verify_inventory_refresh.mjs`，隔离实例 8013，
  `JD_DB_PATH` / `JD_INVENTORY_DIR` / `JD_INV_PIC_DIR` 全部指向
  `.scratch/inv-apply-verify/`）→ **21 / 21 全通过**，其中与本 ADR 直接相关的六项：
  隔离双前置通过、请求带 `apply=true`、胶囊显示「已清理 1 份旧快照 · 3 行」、
  旧日期从库中消失（只剩 `2026-11-25`）、**生产源目录 7 个文件原样在位**。
- **前端判定层**：`frontend/verify_inventory_display.mjs` 新增 7 条断言
  （删除概要的两档口径、核对未通过提示、旧响应缺字段时降级），**43 / 43 通过**。
- **核心逻辑回归**：`python -m backend.jobs.verify_inventory_retention` → **79 / 79 通过**
  （本次给 `inventory_retention` 加了 `planned_rows_*`，⛔ 未改既有 `deleted_rows_*` 语义）。
- **生产零影响**：验收前后 `backend/app/data/app.db` 均为 802 行（11-24 + 11-25 各 401），
  `ResourceData/库存数据表/` 7 个文件全在。
- **闸门**：`npm run build` 通过（含 vue-tsc）；`npm run verify` 全绿；
  `cd backend && python -m unittest discover -s tests` → **187 个用例全绿**。

## 双轴评审后的修正（2026-11-26）

本 ADR 与实现经 `code-review-zh` 双轴审查（Standards / Spec），发现并已修正：

| 发现 | 处置 |
|---|---|
| 步骤 4 的注释仍写「真删须显式 `JD_INVENTORY_RETENTION=on`」，与新行为矛盾 | 改为双闸门表述；端点 docstring 的 `Args` / `并发保护` 段落顺序也一并修正 |
| 「不带 apply 恒 dry-run」不成立（env=on 时仍会真删） | 改为**双闸门**（请求参数 AND 环境变量非 off），并补 2 条单测锁住 |
| 不可逆授权藏在 `postInventoryRefresh(apply = true)` 的默认值里 | 默认值改 `false`，调用点显式传 `true` |
| `retention_dropped_rows` 在 on 模式下等于实际删除量（口径漂移） | `inventory_retention` 新增 `planned_rows_*`（删前计数），计划与实际彻底分开 |
| 删后核对结果被丢弃（核对失败在 HTTP 层不可见） | 新增 `retention_verify_ok` / `retention_verify_problems`，前端核对失败转 error 态 |
| 判定函数写在 `.vue` 里（违「判定与渲染分离」） | `refreshSummary` / `refreshVerifyWarning` 移入 `src/modules/inventory.ts` 并补 node 断言 |
| `InventoryMeta` 未同步后端新增字段（违「前端类型单一来源」） | `source_dir` / `db_path` 补进 `types.ts` |
| 验收脚本只隔离源目录、不隔离库；且未断言 `apply=true` 与删除结果 | 补「源目录 + 库路径」双前置断言与删除结果断言（21 项） |
| 新测试未登记进 `ai-rules` 附录 B、用例总数过期 | 已登记并更新为 187 |

### 第二轮复查又抓到的（已修）

| 发现 | 处置 |
|---|---|
| **env 拼错反而放行真删**：`resolve_mode()` 把非法值洗成 `dry-run`，而 `dry-run` 正是「允许真删的默认口径」 | 闸门改读**原始** env 值；非法值按最保守处理（跳过淘汰步骤），并补单测 |
| 淘汰步骤抛异常时响应会**说谎**（报「dry-run / 已删 0」，实际文件已删） | except 分支如实报告「本来打算用哪个模式」+ `retention_verify_ok=false` + 「删除结果未知，请人工核对」 |
| `meta.db_path` 报 `config.DB_PATH`，而实际连库用 `db.DB_PATH`（模块副本）——两者在测试里会分裂 | 改报 `jobdb.DB_PATH`（实际连的那个），隔离自证才靠得住 |
| `_run_refresh` / 端点 docstring 与端点行为不符（仍写「沿用环境变量口径」） | 已改成双闸门表述 |
| 端点 docstring 提到并不存在的 `_refreshing` 标志 | 已改为「`_REFRESH_LOCK`（非阻塞获取）」 |
| 验收脚本「旧日期已消失」这条断言在「库里本来就只有一天」时会**假绿** | 加前提断言：刷新前库内必须 >1 天，否则中止不点按钮 |
| ADR 里的断言条数与实际不符（8 → 实为 7） | 已改 |

## 后果与边界

- **接受**：库存页的刷新按钮成为**不可逆删除**的入口。误点即永久删除旧快照源文件与
  入库行（不进回收站）。用户已知悉并明确要求此行为。
- **保留的护栏**：API 默认仍 dry-run；真删还需环境变量不是 `off`（双闸门）；
  同一次刷新里 60% 门控不通过则该店不删；损坏 / 结构异常的文件永远不删；
  删除有前置指纹与删后核对（核对结果已上浮到响应）；并发重复点击被
  `_REFRESH_LOCK` 挡成 503。
- **有意暴露的只读信息**：`/api/inventory/meta` 回传 `source_dir` / `db_path`
  两个绝对路径（诊断用，验收脚本据此自证隔离）。内网运营工具，风险可接受；
  若日后要对外暴露该服务，需先摘掉这两个字段。
- **未提供**：二次确认弹窗（用户明确要「直接能删」）；跨进程互斥（进程内锁 + SQLite
  写锁兜底，见 ADR-0021 决策三）；删除历史留档 UI（清单只在 `logs/inventory-retention/`
  的报告文件里，且同名报告按日期单份保存、同一天多次执行会互相覆盖）。
- **演进线**：若将来要「库存时间序列」（周转天数 / 连续滞销天数），必须改
  `JD_INVENTORY_KEEP_DAYS` 并**从现在起**累积 —— 已删的时点永久不可回溯。
