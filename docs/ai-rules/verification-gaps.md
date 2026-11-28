# 禁令 → 可自动化检查 映射表

> 本文件是 **`docs/ai-rules/README.md` 总纲「验证可信度缺口原则」的落地工具**：把手册里每条禁令，逐一标出"现在靠什么兜住、能不能变成跑得起来的检查"。
> 目标不是再加禁令，而是**把信任从人肉手册搬进系统检查**。每条禁令的理想轨迹：仅手册 → 可建 → 已自动化（然后从手册正文降级为引用）。
> 本表与 `README.md` 附录 B（脚本索引）互为表里：附录 B 答"有哪些检查可跑"，本表答"每条禁令被哪道检查兜住、还有哪些缺口"。
> 本表随代码演进维护；与代码不符以代码为准。

## 图例

- **覆盖状态**
  - `已覆盖`：已有自动化检查能抓此禁令的违反。
  - `部分覆盖`：有相关检查但不完整，或只覆盖部分失败形态。
  - `仅手册`：只有文字禁令，无自动化检查（靠人记 / AI 记）。
- **自动化潜力**
  - `已自动化`：检查已存在，只需保证跑得到（pre-commit / CI）。
  - `可建`：目前仅手册，但技术上能做成一道检查。
  - `难自动化`：是写码/设计/流程纪律，不构成可机检的"违反"。
  - `不适用`：非检查类约定。

---

## §1 数据真相（最致命区）

| 禁令（出处） | 内容 | 覆盖状态 | 现有检查 | 自动化潜力 | 建议 |
|---|---|---|---|---|---|
| 1.1 `daily_detail` 只增不减（全项目无 `DELETE FROM daily_detail`） | 长表冻结成僵尸行是**无声失败**，唯一可观察抓手是"被移走文件的 key 在保留集缺失" | 部分覆盖 | organize 套件（decision/execute/acceptance 的逐格不变 + 哨兵）能抓**运行期**僵尸行；但**无**静态检查断言"源码里不存在 `DELETE FROM daily_detail`" | 可建 | 加静态扫描：grep 源码禁止 `DELETE FROM daily_detail`（白名单例外需在文档登记） |
| 1.2 摄入门控 = 全量 sha256 字典相等 | 改摄入逻辑边界易静默错 | 仅手册 | 无独立 verify（逻辑在 `db.py`） | 可建 | 摄入门控单测：触发/跳过边界 + 改名/改内容整表重算 |
| 1.3 明细 vs 推广过滤不一致——禁止统一 | 两路口径不同，强行统一漏数据 | 仅手册 | 无 | 可建 | 两路 key 提取各写单测 + 断言不共用函数 |
| 1.4 文件名约定（`{店}_{明细|推广}_{起}_{止}`） | 解析错 → 整批源表归错店 | 仅手册 | 无 | 可建 | 文件名解析单测 + `~$` 锁文件跳过 |
| 1.5 快照表 vs 长表语义 | 两套表语义混用 → 误删长表或漏删快照 | 部分覆盖 | `verify_inventory_retention.py` 守快照表保留/淘汰；长表侧仍靠 1.1 人肉 | 已部分；长表侧可建 | 长表侧加 1.1 的静态扫描即闭环 |

## §2 单一事实来源（SSOT）

| 禁令（出处） | 内容 | 覆盖状态 | 现有检查 | 自动化潜力 | 建议 |
|---|---|---|---|---|---|
| 指标后端 `LONG_COLUMNS` / `compute_metrics` 先求和再相除 | 行/店/日/区间四层必须一致 | 仅手册 | 无 | 可建 | 聚合一致性单测（四层加总对得上） |
| 聚合行序 `maintain_order=True` | 删了图表两次刷新重排 | 仅手册 | 无 | 可建 | 行序稳定性测试（同输入两次结果一致） |
| 指标前端 `METRICS` 三处同步 | 漏同步 → 前端拿不到字段 | 仅手册 | 无 | 可建 | 构建期一致性断言（models/metrics/types 三处字段集合相等） |
| 库存指标 `inventory_metrics.py` 唯一来源 | 前端矩阵列动态构建不写死 | 部分覆盖 | `test_inventory_api` 间接 + `verify_inventory_display.mjs` 守前端展示 | 已部分 | 维持；新增指标走三处同步检查 |
| 列投影按列名白名单 | 按位置投影在 2000+ 乱序列会错位 | 仅手册 | 无 | 可建 | 投影单测（列名白名单，非位置） |
| 城市匹配精确等值 | `startswith` 误吞「西安」 | 仅手册 | 无 | 可建 | 匹配单测：8 城精确 + 衍生前缀排除 |
| 设计令牌 `var(--color-*)` | 手写魔法色值全局不生效 | 已覆盖 | `verify_text_tokens.mjs` + `verify_font.mjs`（单调性/对比度/禁手写浅灰/字号令牌化） | 已自动化 | 维持，确保进 `npm run verify`（已进） |
| 行 payload 加字段两处改 | `extra="allow"` 未声明字段静默丢弃 → 前端 undefined | 仅手册 | 无 | 可建 | 装配 dict 键集合 == `RestockRowModel` 字段集合 一致性测试 |

## §3 验证铁律

| 禁令（出处） | 内容 | 覆盖状态 | 现有检查 | 自动化潜力 | 建议 |
|---|---|---|---|---|---|
| 后端改完必真导入 | `py_compile` 查不出 `NameError` | 已覆盖 | 命令 `python -c "from backend.app.main import app"` 存在 | 已自动化 | 进 pre-commit / CI（串行放最后，避开与 build 的 dist 假报） |
| 不引入 pytest | freeze 复现前提 | 仅手册 | 无 | 可建 | CI 检查 `requirements.txt` 不含 pytest |
| 新端点必写 `response_model=` | 否则 `/docs` 响应体空白 | 仅手册 | 无 | 可建 | 路由注册扫描：断言每个 APIRoute 有 `response_model` |
| TestClient 优先 / `include_router` 用真发请求判注册 | 按 `r.path` 过滤得 0 虚惊 | 仅手册（写码指引） | 无 | 难自动化 | 维持为写码规范，不入检查 |
| 前端改完必 `npm run build` | FastAPI 托管 `dist` | 已覆盖 | 构建本身即闸门 | 已自动化 | 进 CI |
| grep dist 不证明浏览器生效 | 需真浏览器实测 | 部分覆盖 | `verify_visual_font.mjs` 是真浏览器回归，但**未并入** `npm run verify` / CI | 可建 | 纳入 CI 真浏览器套件（playwright 临时依赖） |
| 判定与渲染分离 | 判定进 `src/modules/*.ts` 纯函数 | 已覆盖 | `verify_month/agg/inventory/virtual.mjs` 全是纯函数断言 | 已自动化 | 维持 |
| 最浅文字走令牌 | 手写浅灰看不清 | 已覆盖 | `verify_text_tokens.mjs` + `verify_font.mjs` | 已自动化 | 维持 |

## §4 部署与运维

| 禁令（出处） | 内容 | 覆盖状态 | 现有检查 | 自动化潜力 | 建议 |
|---|---|---|---|---|---|
| 每晚计划任务跑工作区代码（时间见 `scripts/schedule.config.ps1`，半成品不过夜） | 未提交半成品被当晚任务吃 | 仅手册（纪律） | 无 | 难自动化 | 可做"提交前提示未提交改动"提醒，但本质是纪律 |
| 托盘不热重载 | 改后端要么重启要么新进程 | 仅手册 | 无 | 难自动化 | 维持为操作规范 |
| 日志文件名按启动日 | 查今天日志要按启动日找 | 仅手册（运行态事实） | 无 | 不适用 | 维持 |
| organize 生产开关在调度链路 | `JD_ORGANIZE ∈ off\|dry-run\|on` 写在 `refresh_daily.ps1` | 仅手册 | 无 | 可建 | CI / 启动检查 env var 存在且取值合法 |

## §5 前端专项坑

| 禁令（出处） | 内容 | 覆盖状态 | 现有检查 | 自动化潜力 | 建议 |
|---|---|---|---|---|---|
| 涨跌配色先问语义 | 成交红涨绿跌；加投减投中性 | 仅手册（设计指引） | 无 | 难自动化 | 维持为设计评审清单 |
| 布局 `min-width:0` / 显式列宽 | `:nth-child` 依赖隐藏前提 | 仅手册 | 无 | 难自动化 | 维持 |
| echarts 读不到 CSS 变量 | 写进 SVG `fill` 静默失效 | 仅手册（用 `cssVar()`） | 无 | 部分可建 | lint 禁止 echarts 配置里出现 `var(--` 字面量 |
| 跨浏览器布局炸弹 | 三条件同现 Edge/Chrome 不一致 | 仅手册 | 无 | 难自动化 | 维持 |
| MonthCompareTable 口径 | `rangeMap` / `target=min` / 不反向延长 | 已覆盖 | `verify_month_compare.mjs` | 已自动化 | 维持 |
| 真浏览器实测要点 | Edge+CDP，非 agent-browser Chromium | 部分覆盖 | `verify_visual_font.mjs` 部分覆盖 | 可建 | 系统化成真浏览器套件 |
| 吸顶停靠线写死 px / `collapse` 掉表头底线 | 工具条换行或字号放大就露缝压字；collapse 下底线留在原位像「表头没边」 | 已覆盖 | `verify_brush_order.mjs` ⑧（源码文本，进闸门）+ `verify_brush_sticky.mjs`（屏幕几何 + 截图） | 已自动化 | 新增吸顶层时同步加断言 |
| 层叠可见性断言写成假绿 | 拿 `querySelector` 首个匹配当「眼睛看到的」、屏幕 rect 与 CSS `top` 值混用 ⇒ 断言绿、屏幕上旧组名还叠着 | 已覆盖 | `verify_brush_sticky.mjs` 用 `elementFromPoint` 取证，`top`（rect）与 `topCss`（CSS 值）分开命名 | 难自动化 | 作为写断言的规范，review 时执行 |

## §6 不可逆动作最小安全流程

| 禁令（出处） | 内容 | 覆盖状态 | 现有检查 | 自动化潜力 | 建议 |
|---|---|---|---|---|---|
| 前置指纹 / 断言前置 / 后置逐份核对 | 通用不可逆动作骨架 | 部分覆盖 | organize 套件已实现指纹/哈希/逐份核对，但**无统一骨架**供其他不可逆动作复用 | 可建 | 抽 `irreversible_runner` 骨架（指纹→断言→执行→核对），新动作继承 |
| 6.1 推送 public 远端 | 业务数据禁入仓 / 推前扫描四件套 / 推前必过验证闸门 | 部分覆盖 | 有 grep 命令但**非单一脚本**；验证闸门依赖人串；并行 build/import 假报已注明串行 | 可建 | pre-push hook 跑：①扫描四件套 ②业务数据入仓检查（`origin/main` 视角）③验证闸门（串行） |

---

## 优先级建议（ROI 最高的"可建"项）

按"失败后果严重度 × 实现成本"排序，**优先做这 5 道**——它们都针对"静默数据损坏"或"业务数据意外公开"这类不可逆风险，且实现便宜：

1. **静态扫描 `DELETE FROM daily_detail`**（§1.1）——一行 grep 级检查，守住最致命的静默损坏。
2. **pre-push hook**（§6.1）——把现有 grep 命令串成一道闸门，防 public 仓泄漏业务数据。
3. **`requirements.txt` 不含 pytest**（§3）——守住 freeze 复现前提。
4. **路由 `response_model` 扫描**（§3）——防 `/docs` 响应体空白这类低级遗漏。
5. **`JD_ORGANIZE` env 检查**（§4）——防开关误置导致 organize 在生产误执行。

> 这 5 道做成后，手册 §1.1 / §3（pytest、response_model）/ §4（开关）/ §6.1 就能从"仅手册"降级为"引用检查"，正是总纲说的"优先修检查、再删禁令"。

## 新增检查脚本登记（2026-11-08，与附录 B 对齐）

> 2026-11-06 合并后新增 5 道检查，此前只在 `package.json` / 代码里，附录 B 与本表均未登记，属**索引漂移**。此处补齐并标明是否真正进入闸门。

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `backend/jobs/verify_ops_daily.py` | §1 数据真相（受保护表指纹/回滚）、§2 SSOT（19 原子 + 5 派生不落库）、§3 验证铁律 | 已覆盖 | ⛔ 手动跑（临时库，不接 CI） |
| `backend/jobs/verify_ops_daily_api.py` | §3 真发请求 / `response_model` / 只读隔离、§2 字典驱动（`shop_types` 取自库内 `DISTINCT`、`shop_type_by_shop` 与库内 `GROUP BY shop` 独立重算一致、默认页大小 50） | 已覆盖 | ⛔ 手动跑（TestClient） |
| `frontend/verify_ops_daily.mjs` | §3 判定与渲染分离（`classifyOpsError` / `shopTypeLabel`）、§5 最浅文字与字号令牌化（配合 `verify:font`） | 已覆盖 | ✅ `npm run verify:ops` |
| `frontend/verify_element_plus.mjs` | §2 SSOT（第三方 `--el-*` 单向映射到本项目令牌、业务层不直写 `el-*`），ADR-0020 决策二 | 已覆盖 | ✅ `npm run verify:ep` |
| `frontend/verify_inventory_refresh.mjs`（真浏览器 E2E） | §3「grep dist 不证明浏览器生效」 | 部分覆盖 | ⛔ 未接入：需 playwright + 8013 独立后端 + 临时 DB；文件头已注明运行前提 |

### 2026-11-25 新增（刷单模块，ADR-0025）

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `backend/jobs/verify_brush_order.py` | §1 数据真相（交叉核对勾稽、幂等 `changed=0`、受保护表指纹回滚）、§2 SSOT（`order_no` 作行身份、列名别名映射表唯一）、§3 独立 `__main__` + 自制断言 | 已覆盖 | ⛔ 手动跑（临时库 + 临时坏样本） |
| `backend/jobs/verify_brush_order_api.py` | §3 真发请求 / `response_model` / 只读隔离、§1「组汇总 = 筛选范围内全量，⛔ 页内求和」、`page_start_index` 1 起契约 | 已覆盖 | ⛔ 手动跑（TestClient） |
| `backend/jobs/verify_brush_order_write_api.py` | §6 不可逆动作（删除 ⇒ 墓碑 + 重导入不复活）、令牌受众隔离（ops 与刷单互不通用）、未配口令 ⇒ 503 | 已覆盖 | ⛔ 手动跑（临时库 + 临时口令文件） |
| `frontend/verify_brush_order.mjs` | §3 判定与渲染分离、§5 字号/令牌闸门配合 `verify:font`、概览面板 0 写按钮、`.dlg-brush` 包裹层计数、遮罩名单只查守卫函数体、**⑧ 吸顶层级与边框模型**（停靠线引用实测变量、⛔ `top: 0` 硬编码、⛔ 回退 `collapse`）、**⑨c 导出**（月份/年份选项同源 `availableMonths`、默认期间 = `data_through`、文件名前后端同规则、导出按钮位置与唯一性、`api.ts` 指向、弹窗 testid） | 已覆盖 | ✅ `npm run verify:brush` |

### 2026-11-26 新增（刷单吸顶 + 索引自检 + 手动刷新）

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `frontend/verify_brush_sticky.mjs` | §3「grep dist 不证明浏览器生效」、§5 吸顶停靠线 == 工具条 / 表头 / `.main` padding 的**实测值**、层级不打架 | 已覆盖 | ⛔ 未接入：需 playwright + 8000 在跑。**可回退的文本子集已并进 `verify_brush_order.mjs` ⑧ 进闸门**，本脚本负责屏幕几何与截图 |
| `frontend/verify_check_index.mjs` | 本表「维护约定」第 1 条（新脚本必须双登记）、附录 B / 本表引用的脚本存在性、`package.json` 与「已并入 / 未并入」声明一致 | 已覆盖 | ✅ `npm run verify:index` |
| `backend/jobs/verify_brush_order_refresh.py` | §1 数据真相（刷新后人工行 / 墓碑 / 6 张受保护表不变）、§3 真发请求 / `response_model` / 幂等（二次 `changed=0`） | 已覆盖 | ⛔ 手动跑（临时库 + 临时源目录） |
| `frontend/verify_brush_refresh.mjs` | §3「grep dist 不证明浏览器生效」、刷新按钮渲染 / 点击真发 POST / 运行中禁用 / `/meta` 重拉 | 部分覆盖 | ⛔ 未接入：需 playwright + 8013 独立后端 + 临时 DB（会真触发摄入）；文件头已注明运行前提 |

### 2026-11-26 新增（刷单导出，ADR-0027）

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `backend/jobs/verify_brush_order_export.py` | §1 数据真相（导出 = 此刻快照：组小计 == 组内全量、NULL 与 0 分离、只读隔离前后 sha256 一致）、§3 真发请求 / 参数校验 / OpenAPI | 已覆盖 | ⛔ 手动跑（临时库 + openpyxl 读回核对，⛔ 只看文件非空） |
| `frontend/verify_brush_export.mjs` | §3「grep dist 不证明浏览器生效」、导出弹窗默认值 / 真下载 / 文件名前后端同规则 / 重开重置 / 控制台零 error / 描边蓝视觉契约（28px · 白底蓝字 · 悬停淡蓝） | 部分覆盖 | ⛔ 未接入：需 playwright + 8013 隔离库（先跑 `.scratch/shuadan/seed_export_browser_db.py`）；xlsx 内容由 `.scratch/shuadan/check_downloaded_xlsx.py` 逐格核对 |

### 2026-11-26 新增（运营导出，ADR-0029）

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `backend/jobs/verify_ops_daily_export.py` | §1 数据真相（导出与库内同口径：真数字 / NULL 写 `--` / 真实 0 保留 / 只读隔离前后 sha256 一致）、§2 SSOT（layout 列序由前端下发、后端字典补名称单位公式）、§3 真发请求 / 参数校验 / OpenAPI / openpyxl 读回结构而非只看文件非空 | 已覆盖 | ⛔ 手动跑（临时库 + openpyxl `rich_text=True` 读回核对） |
| `frontend/verify_ops_daily.mjs` | §3 判定与渲染分离、导出 layout 与表头同一份分组投影（组序 / 列序 / 空组不下发 / 长度上限）、文件名前后端同规则 | 已覆盖 | ✅ `npm run verify:ops` |

### 2026-11-28 新增（库存系统切换）

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `frontend/verify_inventory_sys_switch.mjs` | §3「grep dist 不证明浏览器生效」、**切换后目标系统数据真的加载**（POP→自营后自营表格出数据、骨架屏消失、确实重发自营接口）、两套系统状态隔离（店铺筛选互不污染、切回后筛选保留）、`?sys=pop` 记忆、`history.state` 完好（不破坏 vue-router 前进/后退） | 部分覆盖 | ⛔ 未接入：需 playwright + 8000 在跑（只读页面，不写库、不点刷新按钮） |

### 2026-11-28 新增（POP 库存导出，ADR-0032）

| 脚本 | 守住的禁令 | 覆盖状态 | 是否进闸门 |
|---|---|---|---|
| `backend/jobs/verify_pop_inventory_export.py` | §1 数据真相（导出 = 此刻快照：合计/小计/总计 == 库内真值之和、两 sheet 交叉一致、缺货补 0、只读隔离前后全库哈希不变）、§2 SSOT（导出口径与 `/rows` 同一套装配，SKU 集合相同）、§3 真发请求 / 参数校验 / OpenAPI / openpyxl 读回逐格核对 | 已覆盖 | ⛔ 手动跑（临时库 + 临时源目录） |
| `frontend/verify_pop_export.mjs` | §3 判定与渲染分离（文件名规则与后端同规则、禁用三态、404 无数据 vs 真失败分开）、§5 错误提示文案 | 已覆盖 | ✅ `npm run verify:pop-export` |
| `frontend/verify_pop_export_browser.mjs` | §3「grep dist 不证明浏览器生效」：导出按钮真实可点、无数据提示、**真的发生下载**、文件名正确、下载内容两个 sheet + 合计行、控制台零 error | 部分覆盖 | ⛔ 未接入：需 playwright + 8013 隔离后端（先跑 `.scratch/pop-export/seed_browser_db.py`）；只读页面与导出，不写库 |

**仍未闭合的缺口**（不因上述登记而消除）：

真浏览器脚本都需要 `npm install --no-save --no-package-lock playwright`（系统 Edge channel）才能跑：`verify_inventory_refresh.mjs` 与 `verify_brush_refresh.mjs` 另需独立端口 8013 + 临时 DB（两者都会真触发摄入），`verify_brush_sticky.mjs` 只需生产服务在 8000 跑且页面只读；`verify_brush_export.mjs` 也需 8013，但只用隔离样本库、**只读页面与导出**（不写库），下载的 xlsx 由 `.scratch/shuadan/check_downloaded_xlsx.py` 再核对一遍。把真浏览器套件系统纳入 CI 仍是 §3 / §5 里标注「可建」的待办。
✅ 2026-11-26 更新：本段原写「`verify_inventory_refresh.mjs` 是唯一需要额外依赖的真浏览器脚本」、刷单页「**连真浏览器脚本都没有**」——两句都已被 `verify_brush_sticky.mjs` 推翻，按"与代码不符以代码为准"修正。吸顶这类**纯几何**回归的可回退子集（边框模型、停靠线是否引用实测变量）已搬进 `verify_brush_order.mjs` ⑧，这样 ⛔ 出现"只有手动跑脚本才拦得住"的盲区。同日新增的 `verify_brush_refresh.mjs` 负责刷单页刷新按钮的端到端，`verify:brush` 里只保留可回退的结构子集（⑨b）。同日导出（ADR-0027）同口径：`verify:brush` ⑨c 锁结构，`verify_brush_export.mjs` 负责真下载，xlsx 内容由隔离库脚本逐格核对。

## 维护约定

- **新增检查脚本时，同时更新 `README.md` 附录 B 与本表**（2026-11-08 补：此前两者都没登记 ops-daily / EP 的 5 道检查，索引漂移了一轮才被审查发现）。⚠️ 2026-11-26 起这条由 `frontend/verify_check_index.mjs`（`npm run verify:index`）把关：附录 B 与磁盘清单双向核对 + 「已并入 / 未并入 npm run verify」与 `package.json` 对账。
- **本表 ⛔ 抄录断言条数**（2026-11-26 改）：条数以脚本自带的「合计：PASS n」为准。此前本表 3 行的数字（59 / 146 / 151）已与 `README.md` 附录 B（63 / 290 / 157）不一致——抄来的数一定过期，留着只会在红海里添噪音。
- 新增禁令时，先在 `README.md` 正文写约束，再在本表加一行；自问"能否变脚本"，能则排入上面的优先级。
- 某条禁令的检查做成并稳定后，把 `README.md` 正文该条标记为"已由 `<脚本>` 自动化，见验证-gaps 表"，正文收敛为引用。
- 本表与 `README.md` 附录 B 任一与代码不符，以代码为准并顺手修正。
