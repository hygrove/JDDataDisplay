# JDDataDisplay · AI 接手规则（唯一事实来源）

> 本文件是本项目 **AI 开发的规则唯一事实来源**。任何"怎么改才安全""为什么不能这么动"的问题，先读这里。  
> 论据与历史决策见 `docs/adr/`（架构决策记录，已被 `AGENTS.md` 注入）；工单过程见 `.scratch/<feature>/`。  
> 规则按"约束 → 为什么 → 怎么验证"组织；环境坑标注**实测版本**，版本升级后可能失效，失效即废弃，别锁死成永恒真理。

---

## 总纲 · 验证可信度缺口原则（元规则，覆盖 §0–§7）

- **约束**：任何改动**不允许靠人工禁令兜底安全**。安全必须用**可重复、自动、且无法被"构建通过 / 绿灯"伪装**的客观检查来证明。本手册里的禁止项（§1–§6）是**过渡性止血**，不是终点。
- **为什么**：本项目反复出现的险情——构建过 ≠ 真的能用、半成品被定时任务扫进生产、长表被静默删、红线被 grep 误判——共性是**反馈环断裂 + 验证靠人肉**。靠"出一次险情加一条禁令"补偿，禁令会无限膨胀直到撑爆上下文（本文件因此被迫从主文件拆出）；而真正的病灶是**系统不给可信、快速、真实的反馈**，于是用规则手册替代自动化检查。
- **方向（而非清单）**：当某条禁令能被自动化检查取代时，**优先修检查、再删禁令**。AI 助理的安全价值在于"帮把验证做成系统能力"（自动导入冒烟 / 真浏览器断言 / 幂等管道 / pre-commit / CI），而非"替人记住清单"。
- **怎么验证这条原则本身**：每次新增禁令时自问——"它能不能变成一道跑得起来的检查？"能 → 排期做成脚本（归入附录 B），做成了就从手册正文降级为引用。手册只保留**暂时无法自动化**的约束。
- **落地工具**：`docs/ai-rules/verification-gaps.md`——逐条把 §1–§6 的禁令标成「已覆盖 / 部分覆盖 / 仅手册」并给出「可建 / 已自动化」的迁移路线，是总纲的操作化清单。

---

## 0. 进项目第一件事（必做清单）

1. 读 `AGENTS.md`（已被 IDE 注入）→ 本文件 → 相关 ADR。
2. 后端改动前/后必跑：`python -c "from backend.app.main import app"`（真导入，见 §3）。
3. (可选)前端改动后跑：`npm run build` + 真浏览器实测（见 §3、§5）。
4. 任何不可逆动作（归档/迁移/删数据）走 §6 最小安全流程。
5. 非显然的技术选型，先写 ADR（`docs/adr/`）再动手。

---

## 1. 数据真相（最致命区，静默损坏数据）

### 1.1 长表 `daily_detail` 只增不减

- **约束**：`db.py:_upsert_long_table` 只有 `INSERT OR REPLACE`，全项目**无** `DELETE FROM daily_detail`。
- **为什么**：任何让源数据"消失"的动作（删/移/隔离源表）**不会清理对应行**，会冻结成僵尸行——仍在聚合、永不更新、零报错。
- **推论**：凡"把源表移走"的功能，必须先证明被移走的每个 key 在别处有来源。
- **论据**：`docs/adr/0001-archive-criterion-key-coverage.md`（关键覆盖判定）。

### 1.2 摄入门控 = 全量内容 sha256 字典相等

- **约束**：`db.py` 门控比对 `hashes==old and _count_rows()>0`，**不含 mtime/大小**；增/删/改名/改内容**一律整表重算**。
- **key** = `(shop, date, spu)`；行级去重三层：`unique(keep="last")` + `UNIQUE(date,shop,spu)` + `INSERT OR REPLACE`。
- **怎么验证**：改摄入逻辑后跑一次批处理，确认门控触发/跳过的边界正确。

### 1.3 明细 vs 推广的过滤条件不一致——禁止统一

- **约束**：明细要求 `spu` 非空 + ≠合计 + `date` 匹配 `^\d{4}-\d{2}-\d{2}$`；推广**只**要求 `spu` 非空 + ≠合计（无日期正则）。
- **为什么**：两者来源不同、口径不同，强行统一会漏数据或误判。
- **怎么验证**：key 提取必须复用各自规则，别抽一个公共函数统一。

### 1.4 文件名约定

- `{店铺名}_{商品明细|推广数据}_{起}_{止}.{xlsx|csv}`；`shop = path.name.split("_")[0]`；`~$` 前缀锁文件跳过。
- 数据范围由 `店铺spu登记信息.xlsx` 白名单门控——**改源文件不会自动新增店/SPU**，必须登记。

### 1.5 快照表 vs 长表：两种表语义，别混用

- **约束**：本项目的库存表与 POP 表是**两种不同的表语义**：
  - `daily_detail`（POP 销售明细）= **长表**，只增不减，⛔ 全项目无 `DELETE FROM daily_detail`（§1.1）。
  - `inventory_daily` / `inventory_city_slow`（库存）= **快照表**，按 `(shop, date)` 先删后插（ETL `inventory.py:_replace_file_rows` 本来就如此），并按**保留策略**滚动淘汰旧日期。
- **为什么**：库存快照是「某店某日一次库存状态的完整导出」，全部下游消费（矩阵表 / 补货 / 预警 / 结构分布）只用**单行快照内**的列，⛔ **无任何跨日期聚合**——补货的「近30日出库」「30日有货天数」是**源表自带的列**（`inventory_metrics.CITY_SUFFIXES`），后台导出时已算好。故删旧日期**不会**让任何业务数字算错。
- **保留策略**：每店保留**自己最新一份**快照（per-shop），旧的**永久删除**（真删，不进回收站）。正常情况三店同日下载 ⇒ 等价于「只保留最新一天」；某店漏下载时该店保留自己上一份，⛔ 不被删空（历史时点商家后台导不出来，删了不可再生）。
- **推论**：⛔ **不要把「长表只增不减」套到快照表上**，也别把快照表的删旧策略套到长表上。判据是「这张表是不是快照表」，不是「项目里有没有 DELETE」。
- **2026-11-25 补第三种语义（订单台账表）**：`brush_order`（刷单/补单）既不是长表也不是快照表——
  它的行身份是**订单号**（`UNIQUE (order_no)`），页面删一行 = **硬删数据行 + 登记 `brush_row_tombstone`**，
  导入时命中墓碑即跳过。因此「项目里出现了 `DELETE FROM brush_order`」**不违反** §1.1：
  §1.1 禁的是把**事实来源**从长表里移走导致僵尸行，而补单台账的源头是手工 Excel，
  删除的持久性由墓碑保证（⛔ 靠"导入时不写回"这种隐式行为）。
  判据仍是同一句：**先看表语义，再决定能不能删**。论据 `docs/adr/0025-brush-order-module.md`。
- **论据**：`docs/adr/0015-inventory-snapshot-retention.md`（保留口径、删除顺序自愈论证、与 ADR-0006 回收站语义的边界）。

### 1.6 运营数据写端点必须复用既有 CRUD 函数

- **约束**：网页写操作只调 `ops_daily.insert_row` / `update_row` / `delete_row`，⛔ 不写裸 `UPDATE ops_shop_daily SET ...`。
- **为什么**：这三个函数自动置 `is_manual = 1`（人工修订跨次导入存活）、删除自动登记墓碑（不会被导入「复活」）。绕过它们会让人工值被下次导入悄悄改回，**零报错**。`metrics` 的键还要过 `ATOMIC_KEYS` 白名单：5 个派生指标是 `SUM/SUM` 现算、不落库，写了也白写。
- **怎么验证**：`python -m backend.jobs.verify_ops_daily_write_api`（88 断言，含 `is_manual` / 墓碑 / 派生列拒绝 / 409 乐观锁）。
- **论据**：`docs/adr/0022-ops-daily-crud-sync.md`。
- **2026-11-25 扩展到刷单模块**：`/api/brush-order/*` 的写端点同样只调
  `brush_order.insert_row` / `delete_row` / `restore_tombstone`，⛔ 不写裸 `UPDATE/DELETE brush_order …`——
  同样因为「置 `is_manual`」与「登记墓碑」这两件事只在函数里做，绕过就静默失效。
  验证：`python -m backend.jobs.verify_brush_order_write_api`（62 断言）；论据 `docs/adr/0025-brush-order-module.md`。

---

## 2. 单一事实来源（SSOT）

- **指标（明细/推广）**：后端 `sources/base.py:LONG_COLUMNS` 收 16 个可累加原始列；比率（`conversion_rate`/`avg_price`/`roi` 等）不入长表，由 `transforms.compute_metrics` **先求和再相除**，保证行/店/日/区间四层一致。⚠️ 分母依赖 `date` 的指标在 `aggregate(df,["shop"])` 时须在端点内单独分组算。
- **聚合行序必须确定**：`transforms.aggregate` / `build_summary` 的 `group_by`/`unique` 全部带 `maintain_order=True`——polars 默认行序随线程调度漂移（同进程两次调用都不同），ADR-0012 后 summary 每次请求重算，去掉它图表会在两次刷新间重排。⛔ 别当「冗余参数」删掉。
- **指标（前端）**：`frontend/src/metrics.ts:METRICS` 唯一事实来源；新增指标**三处同步**：①`models.py` ②`metrics.ts` spec ③`types.ts`；勾选态存 `localStorage jd.metric-config.v1`。
- **库存指标**：唯一来源 `backend/jobs/inventory_metrics.py`（identity/per_city/national + 可见/可聚合/锁定）；前端矩阵列与勾选面板由 `/api/inventory/meta` **动态构建，不写死**。
- **列投影**：按**列名白名单**投影（不按列位置；生产原表 2000+ 列乱序，"前 22 列是固定列"纯属巧合）。
- **城市匹配**：8 城（北京/武汉/上海/广州/成都/西安/德州/沈阳）**精确等值匹配**；`广州补货B`/`上海零售` 等衍生前缀自然排除——⛔ 不用 `startswith`（会误吞「西安」）。
- **设计令牌（颜色/边框/圆角）**：`frontend/src/style.css` 的 `:root` 是唯一事实来源；组件 scoped 样式一律引用 `var(--color-text-*)` 等变量，⛔ 不写魔法色值（改一处即全局生效）。
- 🔴 **给行 payload 加字段必须两处同时改**：装配处（dict 里塞值）**且** `RestockRowModel` 里显式声明。`model_config = {"extra": "allow"}` 意味着**未声明的字段会被 Pydantic 静默丢弃**——不声明 = 白加，接口返回里没有该字段，而前端类型已声明 → 表现为"前端拿到 undefined 却没人报错"。

---

## 3. 验证铁律（守住质量的闸门）

### 后端

- 🔴 改完必**真导入**：`python -c "from backend.app.main import app"`。`py_compile` 只查语法，**查不出 `NameError`**（类体默认值导入期求值）。
- ⛔ **不引入 pytest**：`requirements.txt` 是完整 freeze（为异地复现）；沿用独立脚本 + 自制断言计数器 + `sys.exit(1)`。
- 🔴 新端点必写 `response_model=`（否则 `/docs` 响应体空白）。
- ✅ 端点验证优先 `TestClient(app)`：免端口占用、可 monkeypatch 造边界；起真服务仅作最终 curl 确认。
- 🔴 **配了登录口令时 `TestClient(app)` 会 401**（ADR-0035）：只读 verify 脚本须在 `import backend.*` **之前**把 `JD_AUTH_CONFIG_FILE` 指向**不存在的临时文件**（`read_config()` 返回 `{}` ⇒ 门关），否则整套契约断言拿到 401 假红；专验登录门 / 写令牌的脚本另配临时 auth.json。2026-11-28 已给 8 个只读套件（pop/ops-daily/brush 的 api·export·refresh）补此旁路，新增同类脚本照此范式写。
- 🔴 FastAPI 0.141.x + Starlette 1.6.x 的 `include_router` 在 `app.routes` 里是 `_IncludedRouter` 条目（非展开的 `APIRoute`）→ 判路由是否注册用 **TestClient 真发请求**，按 `r.path` 过滤会得 0（虚惊）。

### 前端

- 🔴 改完 `.vue`/`.ts` **必须 `npm run build`**（FastAPI 托管 `frontend/dist`）。
- ⚠️ grep dist 字符串**只证明构建通过，不证明浏览器生效**——交付前必须真实浏览器实测（见 §5）。
- **判定与渲染分离**：判定集中进 `src/modules/*.ts` 纯函数（node 断言），`.vue` 只渲染。「roi=null 被当 0 排序」「阈值内小额 delta 误染」页面上看正常，只有断言能抓。⚠️ 判定用的格式化函数**自己写**，别复用通用 formatter（历史降级契约：`null` 可能要显示 `--` 而非 `0.00`）。
- 🔴 **最浅文字只走令牌，别手写浅灰**（2026-10-24 用户反馈：「最浅的字体都快看不清了」）：
  - 令牌层已把最浅三档整体加深一档——`--color-text-4 #56657a` / `--color-text-5 #64748b`（原 #94a3b8）/ `--color-text-6 #6b7b90`（原 #c4ceda）；**改令牌即全站生效**，不必逐处手改。
  - 新增「最浅/次要/脚注/占位/说明」文字 → 一律 `var(--color-text-5)`；「禁用/无数据/placeholder」→ `var(--color-text-6)`；⛔ 不许再手写比 text-6 更浅的灰色。
  - ⛔ **文字令牌不得用于边框/分隔线**（加深后虚线会过重）→ 用 `--color-divider`（#c4ceda）/ `--color-divider-strong`（#94a3b8）/ `--color-border-*`。
  - 自检闸门：`npm run verify:tokens`（阶梯单调性 + 对比度下限 + 禁手写浅灰 + 禁文字令牌当边框），已并入 `npm run verify` 首步。

---

## 4. 部署与运维（避免"改了不生效"的鬼打墙）

- 🔴 **每晚计划任务（`JDViz_DailyRefresh`，SYSTEM；触发时间见 `scripts/schedule.config.ps1`）跑的是工作区代码，不是某个 commit** → 未提交的半成品会被当晚任务直接吃到。改动要么尽快提交，要么当天别留半成品过夜。
- 🔴 **托盘服务不热重载**：服务进程已把模块载入 `sys.modules`，`POST /api/refresh` 仍在旧代码上跑。验证后端改动要么**重启服务**（启停权归用户），要么用**新进程**直跑（如 `python -m backend.jobs.run_batch`）。
- 🔴 **运营数据写口令设在仓库根 `auth.json`**：键名 `write_password`（ADR-0022 决策修订，2026-11-09；2026-11-28 起收敛到 auth.json，⛔ 不再解析 `.env`）。`auth.json` 已被 `.gitignore` 忽略，入仓的是模板 `auth.example.json`；⛔ 代码内**无默认口令**、不进 public 仓库。环境变量 `JD_OPS_WRITE_PASSWORD` 可**覆盖**文件（容器 / CI / 临时预览用）。两边都没配 ⇒ 所有写端点 503、`/revision` 返回 `write_enabled=false`、前端隐藏编辑入口（⛔ 绝不「没配就放行」）。**改 `auth.json` 无需重启**：`auth_config.write_password()` 每次请求读文件，改完下次请求生效、旧令牌立即失效；⚠️ 但改**代码**仍要按上一条重启服务（不热重载）。⛔ 文件只准放仓库根：放进 `frontend/dist` 会被 SPA 回退当静态文件直接下载。⚠️ 单端口 HTTP 无 TLS，口令明文传输，仅限内网 / 本机部署。
- 🔴 **写令牌有效期默认 5 小时（18000 秒）**（ADR-0022 修订二，2026-11-10）：`JD_OPS_TOKEN_TTL` 与写口令同一套优先级（环境变量 > 同一份 `auth.json` 的 `write_token_ttl_seconds` > 代码默认），**每次签发时现读**，改文件免重启；非法值跳过该来源、下限 60 秒，⛔ 不在导入期 `int(...)`（附录 A 踩过服务起不来）。⚠️ 只管**同一个标签页**：令牌存 `sessionStorage`，关/换标签页仍需重新验证，⛔ 别为「少输一次」擅自改 `localStorage`。⚠️ 前端**不硬编码「5 小时」**，时长由 `/auth` 的 `ttl_seconds` 下发、`formatOpsTokenTtl()` 回显，否则配置一改界面就说谎。
- ⚠️ 托盘日志文件名在导入期按"启动日"定死 → 查"今天"的访问日志要按**服务启动日**找文件。
- 🔴 **organize 生产开关设在调度链路，不在服务进程**：开关 `JD_ORGANIZE ∈ off|dry-run|on`（默认 `dry-run`）写在 `scripts/refresh_daily.ps1` 的纯 ASCII 环境变量里（用户/交互式环境变量对 SYSTEM 任务无效）。详见 `docs/organize-go-live.md`。

---

## 5. 前端专项坑（浓缩要点）

- **涨跌配色先问"涨的是钱还是盈亏"**：成交红涨绿跌（中国习惯）；「加投/减投」无盈亏语义用中性色。
- **布局**：flex item 必须显式 `min-width:0`（默认 `auto=min-content` 撑开定宽列）；列宽用显式类名，⛔ 用 `:nth-child`（依赖"每行列数相同"隐藏前提）。
- **echarts 读不到 CSS 变量**（`var(--x)` 只生效于 CSS 属性，写进 SVG `fill` 静默失效）→ 用 `utils/cssVar.ts` 的 `cssVar()` 从 `:root` 读真实色值 + `withAlpha()`。SVG 三坑：①`getBBox()` 散点符号返退化值→用 `getBoundingClientRect()`；②只靠 `stroke` 认 markLine 会误计→还要匹配单段直线 `d`；③markLine label 一横一竖必打架→阈值数字放图下说明行。
- **跨浏览器布局炸弹**：「定高容器 + `align-items:flex-end` + 内容 `height:auto`」三者同现（Edge 与 Chrome 不一致）→ 修法：容器不定高 + `flex-start` + 显式 `line-height`（不用 `normal`）。headless 下差异常不复现，改中间量排查。
- **MonthCompareTable 特定口径**（2026-10-13 落地）：用 `rangeMap` 非 `rawRanges`；`target=min(各月天数)`，`trimToDays` 绝不反向延长；默认展开必补 `onMounted` 初始化（否则"开着但空白"）。改前 grep `utils/month.ts` + `DateRangePicker.vue`。
- **真浏览器实测要点**（Edge + CDP，⛔ 别用 agent-browser / 内置浏览器连接器的 Chromium——它的视口会被压扁到 `main` 可视高 25px，布局与吸顶根本量不出来）：用 playwright `channel: "msedge"` 显式设视口 1500×950；点击前 `scrollIntoView`；用 `data-testid` 区分表头与数据行；"看起来没变化"先 Ctrl+F5 排除缓存。模板见 `verify_brush_sticky.mjs`。
- **几何断言要拿眼睛能看到的证据**：判断"谁压在最上层"用 `document.elementFromPoint`（`querySelector` 返的是 DOM 首个匹配，不是最上面那个）；`getBoundingClientRect().top`（屏幕坐标，判吸附结果）与 `getComputedStyle().top`（CSS 值，判停靠线算法）分开命名，混在一处断言必假绿。

---

## 6. 不可逆动作最小安全流程（organize / 归档 / 迁移通用）

1. **前置指纹落盘**（源文件 sha256 + 大小 + 目录清单）。
2. **断言前置状态**（防重复执行；如断言 `_archive` 尚不存在）。
3. **执行**。
4. **后置逐份核对**：内容哈希 + 清单登记集合 == 实际集合 + 环境未被污染。
   - 「能撤回」要有前置基线才成立；备份必须在注入/改动**之前**拍；恢复的**唯一可信判据是逐字节比对**，⛔ 不靠"手工改回来"。
   - organize 回滚覆盖两区（`--rollback` 同时遍历归档与隔离清单）；目标已有同名→只报冲突不覆盖。
   - 论据：`docs/adr/0006-recycle-bin-cleanup.md`（回收站语义）。

### 6.1 推送到 public 远端（不可逆：推上去撤不回来）

**仓库 `hygrove/JDDataDisplay` 是 public**，业务数据一旦推上去就是公开的。

- ⛔ **业务数据禁入仓**：`ResourceData/`（业务 Excel/CSV/图）、`app.db`（含 POP 销售明细与库存业务数据）、`backend/app/data/` 运行时产物。`.gitignore` 已双保险（`ResourceData/` + `*.db` + `backend/app/data/`），`sample_data/` 是**脱敏样例**、刻意入库。
- 🔴 **核验只能看 `origin/main`，⛔ 不能用 `git log --all`**：`--all` 会把**本地未推送的分支与 worktree** 一并算进来，命中 `ResourceData/*.xlsx` 极易误判"业务数据已入库"，白折腾甚至做出错误决策。正确判据：
  ```bash
  git log origin/main --diff-filter=A --name-only --pretty=format: | grep -i '^ResourceData'   # 必须为空
  git ls-tree -r origin/main --name-only | grep -ci '^ResourceData'                              # 必须为 0
  ```
- **推前扫描四件套**：①`.gitignore` 双保险复核 ②密钥正则（`api_key|secret|token|private key|sk-|ghp_`）③外网硬编码 IP（排除 `127.0.0.1`/`0.0.0.0`/`localhost`）④真实店铺名/手机号。
- **推前必过验证闸门**（§3）：后端真导入 + 后端单测 + 前端 `npm run build` + `npm run verify:tokens`（纯静态项）。红灯不推。
- ⚠️ **并行跑「前端 build」与「后端真导入」会假报** `RuntimeError: Directory 'frontend/dist/assets' does not exist`——build 会清空重写 `dist/assets`，撞上后端导入读目录。**不是真 bug**，串行重跑即过。验证项之间要么串行，要么后端导入放最后。

### 6.2 工作区清理（workspace_cleanup，ADR-0026）

- **只删规则白名单命中的可再生产物**（`backend/jobs/workspace_cleanup.py` 的 `FULL_RULES`/`LOG_RULES`），红线区用 `PROTECTED_REL` 绝对前缀保护（`ResourceData` / `.venv` / `.git` / `frontend/dist` / `docs` / `app.db` / `tray.lock` / `.env` 等），任何规则命中都被拒并记报告。⛔ **不要把 `.gitignore` 当清理清单**：`ResourceData`、`*.db`、`frontend/dist` 都在里面，`git clean -xdf` 会把业务数据 + 生产库 + 生产页面一起删掉。
- **三态 `off/dry-run/on`，默认 dry-run**，`on` 必须 `--yes`（`--logs-only` 除外）。手动清理路径：
  ```bash
  python -m backend.jobs.workspace_cleanup --mode dry-run   # 先出报告（不删）
  python -m backend.jobs.workspace_cleanup --mode on --yes  # 真删
  ```
  **双击入口**：项目根 `clean_workspace.bat`（纯 ASCII，`chcp 65001` + `PYTHONUTF8=1`，中文菜单在 Python 里）双击即进交互菜单 `[1] 预览 / [2] 真删 / [3] 只轮日志`；无参数跑 `python -m backend.jobs.workspace_cleanup` 同效。
- **占用探测**：删前对每个目标做「重命名再改回」试探，被进程占用的跳过并报 `locked`（Edge 的 profile 目录常被占）。⛔ 脚本**默认不杀进程**；`--kill-locked` 可选、**窄杀**——只杀命令行里带着该 profile 绝对路径的 edge/chrome 进程，绝不无差别杀浏览器（会关掉用户正在用的 Edge、或误杀 uvicorn/托盘）。
- **CDP 探针 profile 约定（断来源）**：真浏览器验收脚本一律 `mkdtemp(tmpdir())` 起 `--user-data-dir`，`finally` 里 `rm(profile, {recursive:true, force:true})` 清理。⛔ 禁止再把 profile 落在 `.scratch/<feature>/edge-*`——那是 2.5G 淤积的元凶。
- **`.scratch` 生命周期**：feature 关闭时放一个空文件 `.scratch/<feature>/.done`；标记后 7 天，清扫该 feature 除 `SPEC.md`/`issues/`/`map.md`/标记文件外的产物。标记人工逐个下，⛔ 不自动猜。
- **日志轮转已并入夜链**：`scripts/refresh_data.py` 的 `log_rotation_step()` 随每晚 `JDViz_DailyRefresh` 自动清 `logs/*.log`（留 7 天），失败只写 `CLEAN FAIL` 不改退出码；`--no-clean` 可跳过。

---

## 7. 协作纪律（代码可维护）

- **注释**：中文注释、英文标识符；类/公开函数必写文档注释（功能/参数/返回/异常/示例）；复杂逻辑加「为什么」。
- ⛔ **禁决策残留**：方案 A/B 只用一个，清掉另一个的痕迹（别留"本来想用 B"的注释）。
- **产出默认单文件**（除非用户明确要拆分）。
- **技术讲解/文档**：逆向挖隐式契约，不照抄；铁律带真实错误数字比抽象原则有效；长提示词关键约束重复三次防后段稀释。
- **评估先行**：接到功能/项目需求先出可行性、难度分级、主流 vs 用户方案差距、备选路线、演进趋势五步评估，再动手。
- **issue 追踪**：每个非平凡改动在 `.scratch/<feature>/` 开 issue 文件（状态行 `Status:`），不使用 GitHub Issues。

---

## 附录 A：环境坑（Windows 专属，标注实测版本）

- **回收站（ctypes，实测 Win）**：`SHFileOperationW` + `FOF_ALLOWUNDO` **成功**送回收站时返回码是 `2`（`ERROR_FILE_NOT_FOUND`）→ ⛔ 成功判据**不能看返回码**，要看"原位已消失 **且** `SHQueryRecycleBinW` 条目数/容量增加"。调用前**预检**回收站可用性（无回收站的卷上 `FOF_ALLOWUNDO` 退化为永久删除）。⛔ 不引 `send2trash`/`winshell`（破坏 freeze 复现）。
- **PowerShell 静默失败**（exit 0 但输出空）→ 进程操作用 Bash 直连 `tasklist`/`taskkill`。
- **TaskStop 只杀 launcher，child 残留** → ⛔ 别按镜像名批量结束（会误杀 `msedgewebview2`）→ 按 PID 逐个 `taskkill //PID <pid> //F`。
- **npm 在 Windows 是 `.cmd`** → `subprocess.run(["npm",...])` 会 `FileNotFoundError`；用 `shutil.which("npm")`。
- **vite proxy 必须写 `127.0.0.1`**：`dns.lookup('localhost')` 返 `[::1,127.0.0.1]` 且 Node20+ verbatim 不回落，uvicorn 只监听纯 IPv4 → ECONNREFUSED 整站 502。`curl localhost` 正常会误导，必须用 `node -e` 测。
- **后端静态前缀与 vite proxy 同步列举** `/api` + `/images` + `/thumbs`（漏 `/thumbs` → dev 图片全裂、生产正常，极具迷惑性）。
- **8000 常占** → `netstat -ano|findstr :8000` 拿 PID → `Stop-Process -Force`。
- **Edit 工具对多行中文易报"内容不一致"** → 改用 Python `io.open(...).read().replace(old,new)` + `assert s.count(old)==1`。
- **httpx 0.28.1 + 系统代理表含方括号 IPv6**（2026-11-28 实测）：Windows 注册表 NO_PROXY 含 `[::1]` 时，`httpx.Client()` 构造即抛 `InvalidURL: Invalid port ':1]'`（httpx 把它拼成 `all://*[::1]` 再解析）。凡是新建 `httpx.Client` 的代码都要像 `chat_service._http_client()` 一样做构造失败回退 `trust_env=False`；否则连请求都发不出去，表现为接口 500。
- **`.ps1`/`.vbs` 须纯 ASCII**（中文注释 GBK 失败）；`.pyw` 无此坑。

## 附录 B：验证脚本清单（改对应模块后必跑）

> ⚠️ 本附录是「有哪些检查可跑」的索引；**每条禁令是否已被自动化覆盖，见 `docs/ai-rules/verification-gaps.md`（禁令 → 可自动化检查映射表）**。两处任一与代码不符，以代码为准并顺手修正（手册也会漂移，见总纲）。

### 后端 · organize 套件（`backend/jobs/verify_organize*.py`，均为独立 `__main__` 入口）
- `verify_organize.py`（工单 01 底座）：子命令 `make-fixtures` / `snapshot` / `diff` / `selftest` / `env`——逐格比对 + 自证有牙齿。⚠️ **已无 `accept` 子命令**（原验收闸门已独立成 `verify_organize_acceptance.py`）。
- `verify_organize_decision.py`（工单 02）：判定层与真实规则 / 真实摄入结果对得上（5 项证据）。
- `verify_organize_execute.py`（工单 03）：执行层（真搬文件 / write-ahead 清单 / 幂等 / 可回滚 / 逐格不变）。
- `verify_organize_quarantine.py`（工单 04）：隔离 + 哨兵（被隔离文件独有 key → ERROR 告警）。
- `verify_organize_report.py`（工单 05）：五段报告 + 断档检测 + 7 天回收站清理。
- `verify_organize_acceptance.py`（工单 06，即原 `accept` 闸门）：全量端到端 A/B 双库逐格不变 + `processed_file` 核对 + 汇总报告。
- `verify_organize_rollback.py`（工单 07）：隔离文件回滚通道（`rollback()` 同时遍历归档与隔离清单）。

### 后端 · 库存快照淘汰
- `backend/jobs/verify_inventory_retention.py`（`python -m backend.jobs.verify_inventory_retention`）——**10 类**场景：报告日志 7 天保留、保留集判定（含落后店降级）、损坏文件不删、同店同日多文件不删、健康检查门控、执行后三集合相等、幂等、**中断自愈**（④-1/④-2 后崩溃重跑收敛）、dry-run 零副作用、VACUUM 回收磁盘。全程临时目录造 fixture，⛔ 不碰生产数据。

### 后端 · POP 店铺库存（2026-11-27 新增，ADR-0030）
- `python -m backend.jobs.verify_pop_inventory`（**38 断言**，临时库 + 临时源目录 + 临时图片目录）：POP 与自营文件识别互斥（自营 ETL 不摄入 `*POP*.xlsx`、POP ETL 只认 `*POP*.xlsx`）、POP 摄入幂等（二次导入 `changed=False` 且 `inventory_daily` 零写入）、主键 `(date, shop_code, warehouse_code, sku)` 无重复、按 SKU 分组 + 固定 7 城缺货补 0、图片命中（`/inv-pics/pop/<sku>.jpg`）与无图 SKU 不带 `pic`、四个只读端点 + 刷新端点的 `response_model` / OpenAPI 契约、阈值端点（`alert_thresholds_pop` 7 城 seed 默认 10、`GET /alerts/summary` 顺序 == `POP_CITIES`、`PUT /alerts/thresholds` UPSERT / 负数钳 0 / 非法城市码 422 / 未提交城市不动 / 不污染自营 `alert_thresholds`）。⚠️ 必须从仓库根以 `-m` 形式跑；直接跑文件路径会 `ModuleNotFoundError`。
- `python -m backend.jobs.verify_pop_inventory_export`（**116 断言**，临时库 + 临时源目录 + 临时图片目录，2026-11-28 新增，ADR-0032）：POP 库存**导出端点** `GET /api/inventory-pop/export` —— 端点注册与响应头（xlsx media type / UTF-8 附件名 / `no-store`）、两个 sheet（按SKU / 按城市）的名称与顺序、表头与列序（9 身份列 + 城市 + 4 指标列）、身份列跨 7 城**合并**（合计行不并入）、每城小计与表尾总计、**数值逐格独立重算**（合计 / 小计 / 总计 == 库内真值之和，且两 sheet 交叉一致）、口径与 `/rows` 一致（同一筛选下 SKU 集合相同）、缺货补 0、筛选无匹配 ⇒ 404、非法 date ⇒ 400、只读隔离（导出前后全库表内容哈希不变）。⚠️ 必须从仓库根以 `-m` 形式跑；直接跑文件路径会 `ModuleNotFoundError`。

### 后端 · 整站登录门（2026-11-28 新增，ADR-0035）
- `python -m backend.jobs.verify_login`（**34 断言**，临时 auth.json + TestClient）：整站登录门——未配口令时 `/status` 报 `login_required=false`、数据 API 放行、`/login` 503；配口令后数据 API 无令牌 401（**带 `x-session-expired:1` 标记头**）、`/api/auth/` 前缀整体放行、错口令 401、对口令签发令牌；令牌 audience `jd-console-login|` 与 ops/brush 写令牌隔离；签名/过期畸形输入全 False；**改口令免重启**（现读 auth.json，旧令牌立即失效）；TTL env 优先 / 非法回退 / 下限 60。⚠️ 必须在 `import backend.*` 之前注入 `JD_DB_PATH` / `JD_AUTH_CONFIG_FILE` 指向临时目录，⛔ 不碰真实 auth.json / .env。变异测试已验证：改坏过期检查 → 脚本红 2 条。

### 后端 · 单元/纯函数测试（stdlib `unittest`，⛔ 无 pytest）
- `backend/tests/test_alert_rules.py`：预警三档 / 可信销速三级估计 / 补货量。
- `backend/tests/test_erp_map.py`：ERP 映射。
- `backend/tests/test_inventory_api.py`：库存 API。**⚠️ 需真实 DB**，空库时大面积失败（`no such table: inventory_daily`）——那**不是**回归，是缺数据；跑前设 `JD_DB_PATH` 指向有数据的库。
- `backend/tests/test_inventory_refresh.py`：库存刷新端点的**真删开关**（ADR-0028）——`?apply=true` 真删旧快照（源文件 + 入库行）、不带 apply 恒 dry-run、**双闸门**（env=on 但没带 apply 仍不删；env=off 即使带 apply 也不删）、响应带删除概要。⛔ 它会**真删文件**：fixture 全程在临时源目录 + 临时库上跑（monkeypatch `jobdb.DB_PATH` / `config.INVENTORY_SOURCE_DIR` / 图片目录），⛔ 不碰生产。
- `backend/tests/test_workspace_cleanup.py`：工作区清理的纯判定（红线保护 / 年龄门槛 / keep_newest / 规则安全扫描，9 断言，全临时目录、不碰真实项目）。
- 跑法（**必须在 `backend/` 目录下**）：`python -m unittest discover -s tests -v`（或指定单模块 `python -m unittest tests.test_alert_rules -v`）。⚠️ 2026-11-08 实测：从仓库根跑 `python -m unittest backend.tests.test_alert_rules` 会报 `ModuleNotFoundError: No module named 'jobs'`——测试模块内是 `from jobs.xxx import ...`，只有把 `backend/` 作为包根才解析得到；从 `backend/` 目录全量 discover 共 **187 个用例全绿**（早期文档记的 137 是只跑部分模块时的数字，已作废）→ **2026-11-28 实测 197 条全绿**（新增 AI 运营/刷单/POP 库存工具与 httpx 代理回退回归）。
- `backend/tests/test_chat_*.py`（3 个套件）：对话配置掩码 / SSE 帧 / 工具派生口径与端点同源 / 零写库扫描 / markdown 渲染 / 报告导出。⚠️ 真实 `auth.json` 配了口令时，TestClient 请求会 401——各套件在 `setUpModule()` 里用 `mock.patch.dict` 把 `JD_AUTH_CONFIG_FILE` 指向读不出内容的临时目录、`JD_LOGIN_PASSWORD=""` 绕过登录门，⛔ 不读也不改生产 auth.json；新增接口测试模块照此范式写。

### 后端 · ops-daily 独立断言（⛔ 不用 pytest，独立 `__main__` 入口）
- `python -m backend.jobs.verify_ops_daily`（**48 断言**，临时库）：表结构 / 指标字典 / 1564 行导入 / NULL 与 0 / 8-9 月源真值重算 / 10 月假零 / 幂等 / 增删改查与人工保护 / 删除墓碑 / 受保护表指纹与回滚 / 畸形源文件。样本行按数值定位（`ABS(...)<1e-6`）或 `WHERE date=... LIMIT 1` 动态取，⛔ 不硬编码店铺名。
- `python -m backend.jobs.verify_ops_daily_api`（**63 断言**，TestClient 真发请求）：`/meta` 字典 24 项、`shop_type_by_shop` 覆盖库内全部店铺且与库内 `GROUP BY shop / MIN(shop_type)` 独立重算逐项一致、`shop_types` 来自库内 `DISTINCT`、默认页大小 50、未知 `shop_type` 返回 200 + `total=0`（⛔ 不写死 `self/pop` 白名单）、三条件筛选与 DB 直查一致、派生 `SUM/SUM` 独立重算（**必须带与接口同一个 WHERE**，2026-11-24 补：漏了它就一直拿全库合计比筛选区间结果，靠「语料恰好等于区间」假绿了两个月）、`monthly` 全库月份口径、字典驱动新增项 0 改码出列、`response_model` 与 OpenAPI、10 张表只读隔离、D14 的 `day_count` 独立重算 / 全部店铺时 ≠ total / 单店时 == total（3 条）。⚠️ 必须从**仓库根**以 `-m` 形式跑；直接跑文件路径会 `ModuleNotFoundError`。🔴 **语料基线一律现取**（2026-11-24 改）：行数 / 店数 / 首末日期 / 月份集合全部从 `ops_shop_daily` 查，⛔ 不再写死「1564 行 / 17 店 / 8~10 月」——那种常量每加一个月报就集体变红，红海里分不清真回归和数据增长。本脚本只管**接口层契约**；「源 JSON → 库」的数据真相由下一条负责。
- `.scratch/ops-daily/verify_month_sync.py <YYYY-MM> ...`（2026-11-24 新增，同步新月份后必跑）：**独立实现**一套极简源文件解析（⛔ 不复用 `ops_daily.parse_monthly_file`），与该月 `ops_shop_daily` 逐格比对 19 个原子列（含 NULL 语义），再打印月度合计三档供人工对账。实测 527 行 × 19 列 = 10013 格；跑 2026-08 能复现 SPEC 记录的 265.37 / 168.46 / 96.90 万 ⇒ 证明它不是空转。另含一条覆盖断言在 `verify_ops_daily_api` 里：月报目录里有的月份，库里必须有。
- `python -m backend.jobs.verify_ops_daily_write_api`（**88 断言**，临时库 + TestClient，2026-11-09 新增、11-10 由 77 增至 89、11-28 收敛 auth.json 后 88，见 ADR-0022）：一次密码 / 令牌 / 过期 / 未配置即禁用、**auth.json 口令读取（含改文件即时生效 / 环境变量优先 / 文件缺失 503 / 空字符串不算口令）**、**令牌有效期 5 小时默认与 auth.json 可配（环境变量优先 / 非法值容错 / 60 秒下限 / `expires_at` 与 `ttl_seconds` 同一次求值）**、原子列白名单与派生列拒绝、`is_manual=1` 与删除墓碑、变更号单调递增与 409 乐观锁、受保护表指纹零变化、`/data` 下发 `id` 与 `revision`、新端点 `response_model` 与 OpenAPI。⚠️ 环境变量在 `import backend.*` **之前**注入临时目录（`config.DB_PATH` 是导入期常量），`JD_AUTH_CONFIG_FILE` 也指向临时文件，全程 ⛔ 不碰生产库与真实 `auth.json`。同样必须从仓库根以 `-m` 形式跑。
- `python -m backend.jobs.verify_ops_daily_export`（**77 断言**，临时库 + TestClient + openpyxl 读回，2026-11-26 新增，ADR-0029）：`GET /api/ops-daily/export`——layout 解析（未知指标 / 重复去重 / 空组丢弃 / 超长 / 非法 JSON 全报错）、类型中文映射与未知类型回显、三段数字格式（金额 / 计数 / 百分比）、文件名、OpenAPI 参数、xlsx 响应头（media type / UTF-8 文件名 / `no-store` / `X-Export-Rows` / `X-Export-Columns`）、双层表头（固定列纵向合并 / 组名横向合并 / **单列组不写单格合并区** / 富文本单位 / 派生批注）、真数字 + 数字格式、缺失 `--` 与真实 0 分离、日期文本格式、行序 / 列序、店铺与类型筛选、空区间 ⇒ 200 仅表头、非法日期 / 倒挂 / 非法 layout ⇒ 400、缺 layout ⇒ 422、导出前后全库 sha256 一致（**只读隔离**）。⚠️ `JD_DB_PATH` / `JD_DATA_DIR` 必须在 `import backend.*` 之前注入临时目录；openpyxl 读回须 `rich_text=True` 才能验富文本表头，⛔ 只断言文件非空。
- `python -m backend.jobs.verify_ops_daily_daily`（**67 断言**，临时库 + 临时源目录，2026-11-28 新增，ADR-0033）：日报 ETL（`ops_daily_daily.py`）——字段映射（POP 15 / 自营 10 字段 → 19 原子列逐格断言）、**按列合并**（日报缺的赔付/补单列不抹成 NULL）、**空值/占位符与脏值不覆盖月报已定稿值**、幂等（同文件二次导入跳过、表内容哈希不变）、缺文件容错、异常记录（未知字段 / 脏值 / 顶层键日期不符）、人工行不被覆盖、墓碑跳过、受保护表（daily_detail）指纹一致、只认 `YYYY-MM-DD` 文件名（月报与杂项 json 被排除）。⚠️ 必须从仓库根以 `-m` 形式跑。
- `python -m backend.jobs.verify_ops_daily_refresh`（**32 断言**，临时库 + 临时源目录，2026-11-28 新增，ADR-0034）：`POST /api/ops-daily/refresh`——端点注册与 `response_model`（OpsDailyRefreshResult）、月报/日报目录都缺 ⇒ `ok=false` 不 500、首次导入的月报/日报文件数与行数、`changed`（表指纹判定）与 `data_through`、二次导入幂等（`changed=false` 且表内容哈希不变）、人工行不被源表覆盖、墓碑行不复活 / 撤销后恢复、进程内锁忙 ⇒ 503、坏日报文件进 `warnings` 不抛 500、刷新结果与只读 `/meta` 同源、6 张受保护表全程零变化。⚠️ 必须在 `import backend.*` 之前把 `JD_DB_PATH` / `JD_DATA_DIR` / `JD_OPS_DAILY_DIR` / `JD_OPS_DAILY_DAILY_DIR` 注入临时目录；⛔ 不碰生产库。

### 后端 · 刷单（补单）模块独立断言（2026-11-25 新增，ADR-0025）
- `python -m backend.jobs.verify_brush_order`（**69 断言**，临时库 + 临时坏样本 fixture）：4 张 `brush_*` 表结构与 `order_no` 唯一 / 告警 `level` CHECK、日期与订单号归一化（Excel 序列号、串日期补年、浮点订单号）、解析边界（重复表头、合计行、空行、文件内重复）、**列名别名照常入库并落 `info` 告警**（即需求要的「单独提醒」）、付款明细交叉核对（吻合不报 / 缺组不报 / 值不等报 `error`）、非法月份目录 ⇒ `error` + 整体跳过、幂等（二次导入 `changed=0`、全表内容哈希不变、告警不累积）、`is_manual=1` 不被覆盖、墓碑（删后不复活 / 撤销后下次导入恢复）、受保护表指纹变化 ⇒ 抛错回滚、真源目录只读勾稽。⚠️ 全程临时目录建库，真源目录**只读**，⛔ 不写生产 `app.db`。
- `python -m backend.jobs.verify_brush_order_api`（**128 断言**，TestClient；2026-11-26 加导出端点后 +1）：只读四端点契约——整组不跨页、`page_start_index`（🔴 **1 起**，越界空页返 0；分页基线用**手工推演的页表** `EXPECT_PAGES`，⛔ 再实现一遍贪心算法，否则贪心写错两边一起错）、组汇总 = 筛选范围内全量（⛔ 页内求和）、KPI 独立重算、NULL/0 分离、参数校验、`response_model`/OpenAPI、6 张受保护表 + 4 张 brush 表逐表 sha256 前后一致（**只读隔离**）。
- `python -m backend.jobs.verify_brush_order_write_api`（**62 断言**，临时库 + 临时 auth.json）：未配口令 ⇒ 503 且 `/write-status` 报 `write_enabled=False`、口令错 ⇒ 401、**ops 令牌与刷单令牌互不通用**（正反两个方向都验：受众前缀 `"jd-brush-write|"` vs `"jd-ops-daily-write|"`）、422 逐字段报错、新增行 `is_manual=1` 且紧接着重导入不被覆盖、删除 ⇒ 行消失 + 墓碑登记 + 重导入不复活 + 重复删 404、撤销墓碑 ⇒ 下次导入恢复、写后只读 `/data` 立刻可见。⚠️ `JD_DB_PATH` / `JD_DATA_DIR` / `JD_BRUSH_ORDER_DIR` / `JD_AUTH_CONFIG_FILE` 必须在 `import backend.*` **之前**注入临时目录（`config.DB_PATH` 是导入期常量，事后改无效）。
- `python -m backend.jobs.verify_brush_order_refresh`（**35 断言**，临时库 + 临时源目录）：`POST /api/brush-order/refresh` 的 `response_model` / OpenAPI 注册、源目录缺失 ⇒ `ok=false` 不 500、首次导入的 `files/rows/changed/data_through`、二次导入幂等（`changed=0` 且表内容哈希不变）、人工行不被源表覆盖、墓碑行不复活 / 撤销后恢复、进程内锁忙 ⇒ 503、非法月份目录进 `warnings`、刷新结果与只读 `/meta` 同源、6 张受保护表零变化。⚠️ 同样必须在 `import backend.*` 之前把 `JD_DB_PATH` / `JD_DATA_DIR` / `JD_BRUSH_ORDER_DIR` 注入临时目录；⛔ 不碰生产库。
- `python -m backend.jobs.verify_brush_order_export`（**50 断言**，2026-11-26 新增，ADR-0027）：按月 / 按年导出 `GET /api/brush-order/export`——`period` 解析（`YYYY-MM` / `YYYY`、月份越界、闰年 2 月）、3 个 sheet 的名称与顺序、Sheet1 序号连续 / 订单号与日期写文本 / NULL 与 0 分离 / 表尾总计、Sheet2/3 的组头 / 小计 / 总计（**小计 == 组内全量**）、店铺筛选、年边界、空期间 ⇒ 404、四种非法期间 ⇒ 400、OpenAPI 注册（`response_model` 不适用二进制流，改验参数集合）、6 张受保护表 + 4 张 brush 表前后 sha256 一致（**只读隔离**）。⚠️ `JD_DB_PATH` / `JD_DATA_DIR` 必须在 `import backend.*` 之前注入临时目录；openpyxl 读回工作簿核对，⛔ 只断言文件非空。
- ⚠️ 夜链环节**不在上述脚本里**：`scripts/refresh_data.py` 的刷单步骤失败只写一行 `BRUSH FAIL` 到 `logs/refresh.log`，**退出码仍由主链决定**（ADR-0025 决策 9）。排障时 ⛔ 只看退出码会以为「导入成功」，必须 grep 这行。

### 后端 · 自愈冒烟（非文件，是条命令）
- 改完必跑：`python -c "from backend.app.main import app"`（真导入，抓 `NameError` 类导入期错误；`py_compile` 查不出）。

### 前端 · 纯函数断言（`.mjs`，已并入 `npm run verify`）
- `npm run verify:login` → `verify_login.mjs`（**43 断言**，2026-11-28 新增，ADR-0035）：整站登录门判定层——`shouldAttachToken`（只给 /api/* 且排除 /api/auth/ 前缀，防 `/apiary` 前缀误判）、`shouldRedirectOn401`（只认后端会话过期头 `x-session-expired:1` 的 401，写令牌 401 无此头不误踢）、`parseLoginError`（401/503/网络三态与文案）、门控标志默认值与置位、`buildLoginRedirect`（编码回跳地址）、`resolveRedirectTarget`（防开放重定向：协议相对/绝对/非字符串回落根）、`formatTtl`（小时/分钟回显，null/负数空串）。
- `npm run verify:tokens` → `verify_text_tokens.mjs`：最浅文字可读性 / 令牌单调性 / 禁手写浅灰（纯静态，**不需 8000**）。
- `npm run verify:chat` → `verify_chat.mjs`：AI 对话纯函数层——SSE 帧切分与解析、会话历史增删（不存在 id 幂等）、上下文裁剪 `CONTEXT_MESSAGE_LIMIT`、标题生成、停止标记、模型名归一、**14 个查询工具的中文标签映射与未知工具回退**（纯静态，不需 8000）。
- `npm run verify:delta` → `verify_compare_delta.mjs`：环比 `compareDelta` 的单位 / 方向色 / 反转 / 降级 / epsilon，`kpiValueOf`（退货率分母为 0 ⇒ `null`）。
- `npm run verify:helpers` → `verify_structure_helpers.mjs`：结构区共用纯函数 `withBarWidth`（空表、最大值满格、原字段保留）。
- `npm run verify:pager` → `verify_pager.mjs`：分页条折叠页码纯函数 `foldPageItems`（单页 / 两页 / 差 1 页补出中间页 / 首页末段折叠 / 中段短序列全量 / 两端折叠当前页邻页恒显 / 大页码折叠；自营库存矩阵与 POP SKU 明细共用，2026-11-28 从自营内联 `pageItems` 抽出）。
- `npm run verify:pop` → `verify_pop_threshold.mjs`：POP 库存预警判定 `popBelowThreshold`（可售 < 阈值 → 预警两档；边界相等不含、阈值 0 = 不检测恒不预警、断货 / 负可售归预警；2026-11-28 新增，驱动 POP 明细可售列与覆盖矩阵着色）。
- `npm run verify:pop-export` → `verify_pop_export.mjs`（**23 断言**，2026-11-28 新增，ADR-0032）：POP 库存导出的判定层——文件名规则 `popExportFilename`（与后端 `filename_for` 同规则）、禁用判定 `popExportDisabled`（加载中 / 导出中 / 无数据三态）、错误分类 `popExportErrorMessage`（**404 = 无数据**与真失败分开说；⛔ 状态码只匹配行首，编号里的「404」不误判成无数据）。
- `npm run verify:index` → `verify_check_index.mjs`：**验证脚本索引一致性**——磁盘上每个 `verify_*` 都登记在本附录、本附录与 `verification-gaps.md` 引用的脚本都还存在、标「已并入 / 未并入 `npm run verify`」的段落与 `package.json` 对得上、npm 链指向的文件没被改名。2026-11-26 加：本手册自记过两轮索引漂移（见 gaps 表 L101 那段），约定靠人记一定再漂，所以做成断言（纯静态，不需 8000）。
- `npm run verify:month` → `verify_month_compare.mjs`：月份对比口径（需 8000 在跑）。
- `npm run verify:agg` → `verify_agg.mjs`：聚合断言（需 8000 在跑）。
- `npm run verify:inventory` → `verify_inventory_display.mjs`：库存/补货展示判定（矩阵表与补货工作台共用实现）。
- `npm run verify:virtual` → `verify_virtual_list.mjs`：虚拟滚动行高映射。
- `npm run verify:font` → `verify_font.mjs`：字号缩放令牌化（防回退）。
- `npm run verify:ops` → `verify_ops_daily.mjs`（**277 断言**，2026-11-26 删 CSV 拼装 24 条、加导出 layout 9 条；2026-11-24 曾由 293 降至 290）：店铺运营页纯函数层——月度环比与符号、SVG 几何与徽章位置、刻度与线型、字典驱动列、NULL/0 显示、导出 layout 与表头同源、请求参数拼装、`classifyOpsError()` 401/403 判定与渲染分离、`shopTypeLabel()` 已知类型中文标注 / 未知类型原样回显、`shouldCloseMetricPanel()` 浮层收起判定、`buildShopSelectOptions()` 店铺分组字典驱动 / 映射缺失降级 / 新增类型自动成组、六组业务域分组投影（colspan / 组首尾框线 / 未分类兜底 / 勾选子集）与导出 layout 列序联动、**D13 默认整月自然段（`defaultMonthRange`）+ 上期跟月份走（`previousMonthRange`，含日号钳制 / 闰年 / 跨多月不重叠 / 两端月末语义一致）+ D13② 默认店铺「全部店铺」= 空串（查询串不发 `shop=`）**、**D14 千位分隔符（屏幕 `formatValue` 带千分位；导出由服务端 xlsx 数字格式负责，⛔ 前端不再拼 CSV）+ 导出文件名 `opsExportFilename` 与后端同规则 + 6 张 KPI 卡统一「区间」标签 + `avgDailySales` / `promoCostRatio` / `dayCountOf`（后端值优先、旧响应按 UTC 自然日降级）/ `kpiValue` / `kpiMetric` / `kpiNote` / `formatKpiTrend`（成本率百分点差）/ `kpiTrendClass`（成本率中性色）**、**ADR-0022 写操作判定层（`editableMetrics` 原子列白名单 / `diffMetrics` 差量与显式置空 / `shouldReloadForRevision` 变更号轮询与弹层延迟 / `classifyOpsWriteError` 409 双来源 / `formatOpsTokenTtl` 令牌时长回显，共 38 条）**、**快捷日期区间（`quickRangeItems` 以 `data_through` 为锚含头含尾回推 1/7/30 天、跨月/跨年/闰日边界、截止日缺失即空数组不渲染；`matchQuickRange` 按 `from`/`to` 精确匹配推导高亮 ⇒ 手改日期自动取消，⛔ 不额外记"当前选了哪个预设"这份状态）**。
- `npm run verify:brush` → `verify_brush_order.mjs`（**283 断言**，2026-11-25 新增；11-26 依次并入 ⑧ 吸顶层级、⑨b 刷新按钮、⑨c 导出的期间选项与弹窗结构）：刷单页纯函数层 + 结构约束——NULL/0 分离与格式化、查询串与 `page_size` 白名单、**令牌键与 ops 隔离**（`jd.brush-write-token.v1` vs ops 的键）、默认区间锚定 `data_through`、**刷新后默认区间跟随（`shouldRebaseBrushRange`：仅当旧区间恰为旧 `data_through` 单日才重定基线，用户手改过的筛选不动）**、月份高亮委托 `utils/month.monthKeyOfRange`（含「整月被数据区间裁剪」陷阱）、行序（组头/明细/汇总 + 🔴 `page_start_index` **1 起**契约：直接当 0 起会整页偏移一行，实测踩过）、流式推进单调收敛、页码折叠首尾恒显、排名柱 `total = 金额 + 佣金` 且不溢出、刻度只取 1/2/5×10^k（`niceMax` 违背自身 JSDoc 时会给出 2.3k/4.5k 这种读不动的刻度）、占比环分母只用金额、KPI 四张且**无佣金率**、`classifyBrushError` 五态（含「订单号里含 401 不误判成鉴权失效」）、⛔ 概览面板内 0 个写按钮（按 `chartPane` 切片计数）、区间控件复用 `DateRangePicker` + `show-last-day`、局部蓝只出现一处 `--color-brand: #2563eb` 且全局品牌红未动、**每个 `AppDialog` 槽都包 `.dlg-brush`**（dialog 数 == 包裹层数，否则弹层 teleport 到 body 后退回全局红）、`router.beforeEach` 遮罩名单**只查函数体内**的 `to.name === "…"`（查整个文件的同名字符串会被 routes 数组满足，漏配照样绿灯）、契约字段名不改名、**⑧ 吸顶层级：3 个 `position: sticky` 层的停靠线与 `z-index` 一律引用实测变量（⛔ 写死 px、⛔ 回退 `border-collapse: collapse`，这两条坑只有真浏览器看得出来，但回退是文本可查的）**、**⑨b 手动刷新：按钮在页头 `.hd` 内且先于告警条、唯一 `data-testid="brush-refresh-btn"`、成功胶囊 testid、视图调用 `postBrushRefresh`、`api.ts` 指向 `/brush-order/refresh`、视图使用 `shouldRebaseBrushRange`、概览面板切片内不得出现该按钮（页头共用而非面板内复制）**、**⑨c 导出（ADR-0027）：月份选项由 `availableMonths` 推（最新月在前、跨年去重成「2026 年」）、默认期间 = `data_through` 所在月/年、无数据 ⇒ 空串（按钮禁用）、文件名与后端 `filename_for` 同规则（月 `刷单数据_2026-11.xlsx` / 年 `刷单数据_2026年.xlsx` / 空串回退通用名）、导出按钮在 `.tbl-hd` 内且表格之前且全页唯一、概览面板内不得出现、视图走 `exportBrushOrderXlsx`、`api.ts` 指向 `/brush-order/export`、6 个弹窗 testid 齐备**。⛔ 判定全在 `src/modules/brushOrder.ts`，视图只渲染。
- `npm run verify:ep` → `verify_element_plus.mjs`（**157 断言**，每多一个业务组件文件就 +3 条，数字随文件数走）：Element Plus 收敛层静态检查——业务组件不直写 `el-*` 标签 / 不直引或自定义 `--el-*` 变量、收敛层 7 个组件齐备、每个用到的 EP 组件（含 D9 的 `el-option-group`）均已注册且引入样式。

### 前端 · 真浏览器视觉回归（⛔ 未并入 `npm run verify`）
- `verify_visual_font.mjs`：字号缩放全链路 + localStorage 持久化。需 `npm run dev` 在 5173 跑 + `npm install --no-save playwright`（系统 Edge channel），再 `node verify_visual_font.mjs`；截图落 `.scratch/font-scale/`。
- `verify_inventory_refresh.mjs`：库存页「手动刷新」按钮的端到端回归（**22 项**：隔离双前置 / **刷新前库内 >1 天（防假绿）** / 按钮位置 / 配色 / 禁用与旋转 / 状态胶囊 / 真的发出 POST 且 200 / **请求带 apply=true** / **胶囊显示删除概要** / **旧日期已从库中消失** / **生产源目录未被触碰** / 数据重拉 / 补货 Tab 同效）。需**独立测试后端在 8013** + `npm install --no-save playwright`（系统 Edge channel）+ `JD_DB_PATH` / `JD_DATA_DIR` 指向临时目录隔离写库与缩略图。⛔ **2026-11-26 起（ADR-0028）刷新按钮固定带 `apply=true`，点一下会真删旧快照源文件与入库行** ⇒ 隔离必须**同时**覆盖 `JD_INVENTORY_DIR`（源目录）与 `JD_DB_PATH`（库），缺一即可能删生产数据；脚本已内置「源目录 + 库路径都不是生产路径」的双前置断言（拿不到即中止，不点按钮）。⛔ 它会真触发摄入，⛔ 不可对生产库跑。脚本自身头部有运行前提说明，未接入 `npm run verify` 是因为需要额外依赖与独立端口。
- `verify_brush_refresh.mjs`：刷单页「刷新数据」按钮的端到端回归（按钮在页头 `.meta` 右侧同行 / 描边蓝 / 运行中禁用与旋转 / 成功胶囊 / 真的发出 POST 且 200 / 重拉 `/meta` / 表格仍有数据且「数据截至」有效 / 概览 Tab 共用同一按钮且可再次刷新）。需**独立测试后端在 8013** + `npm install --no-save playwright`（系统 Edge channel）+ `JD_DB_PATH` / `JD_DATA_DIR` / `JD_BRUSH_ORDER_DIR` 指向临时目录（⛔ 会真触发刷单摄入，⛔ 不可对生产库跑）；截图落 `.scratch/shuadan/shots/`。脚本自身头部有运行前提说明，未接入 `npm run verify` 是因为需要额外依赖与独立端口。
- `verify_brush_sticky.mjs`：刷单明细表吸顶回归（表头/组名行停靠线 == 工具条与 `.main` padding 的**实测值**、换组后旧组名不残留、字号缩放与窄屏换行自动跟随、`border-collapse` 必须是 separate、概览视图工具条同样贴合不留缝）。需 8000 在跑（走 `frontend/dist`，改完先 `npm run build`）+ `npm install --no-save --no-package-lock playwright`，再 `node verify_brush_sticky.mjs`；截图落 `.scratch/shuadan/shots/`。只读页面，不写库。
- `verify_brush_cols.mjs`：刷单明细表列结构与列宽回归（「合计」列存在且 == 金额 + 佣金、明细行与汇总行同口径、每行单元格数 == 表头列数（加列时 colspan 最易漏）、富余空间不被店铺列独吞、字号 1.3 与 840 窄屏下订单号完整且表格不顶穿卡片边框、订单号比正文更大更深）。需 8000 在跑 + playwright（同上）；截图落 `.scratch/shuadan/shots/cols-*.png`。只读页面，不写库。
- `verify_inventory_sys_switch.mjs`（2026-11-28 新增）：库存页「自营库存 / POP 库存」切换的端到端回归（**19 项**：默认进自营页数据正常 / `?sys=pop` 直入 POP 正常 / **POP→自营后自营表格真的出数据且骨架屏消失** / **切回自营确实重新发了自营接口** / 自营→POP 后 POP 仍正常 / 连续来回切换稳定 / **两套系统店铺筛选互不污染且切回后筛选保留** / **`?sys=pop` 刷新后仍停在 POP** / **`history.state` 完好**）。需 8000 在跑（走 `frontend/dist`，改完先 `npm run build`）+ `npm install --no-save --no-package-lock playwright`；截图落 `.scratch/inv-sys-switch/`。⛔ 只读页面、只发 GET，**绝不点「刷新库存数据」**（ADR-0028 起刷新会真删旧快照）。它守的是「切换后自营页停在骨架屏无数据」这个真 bug（根因：自营数据加载挂在父组件 `onMounted` 上，而切换只换 `v-if` 分支、父组件不重挂 ⇒ `onMounted` 不二次触发）。
- `verify_pop_export_browser.mjs`（2026-11-28 新增，ADR-0032）：POP 库存页「导出 XLSX」按钮的端到端回归（**12 项**：按钮可见且文案是「导出 XLSX」 / 有数据时可点 / **筛选无匹配时按钮禁用且给出原因提示** / 还原筛选后恢复可点 / **点击真的发生下载** / **下载文件名 = `POP库存_<日期>.xlsx`** / 文件非空 / 成功提示可见且含文件名与 SKU 数 / **控制台零 error**）。需**独立测试后端在 8013** 跑（`JD_DB_PATH` / `JD_INVENTORY_DIR` / `JD_INV_PIC_DIR` 指向隔离库，先跑 `.scratch/pop-export/seed_browser_db.py` 造 3 个 SKU × 7 城样本）+ `npm install --no-save --no-package-lock playwright`（系统 Edge channel）；下载文件与截图落 `.scratch/pop-export/shots/`。⛔ 只读页面、只发 GET，**绝不点「刷新 POP 库存」**（那会真触发摄入）。⚠️ 隔离库要建**全套 schema**（含 `daily_detail` 且塞几行）：页面首屏会拉 `/api/manifest`，缺表 ⇒ 500、空表 ⇒ 404（都是设计行为），会在控制台留 error 污染「控制台零 error」那条断言。
- `verify_brush_export.mjs`（2026-11-26 新增，ADR-0027）：刷单明细导出端到端——导出按钮可点、弹窗默认「最新月 · 全部店铺」、点击真的触发下载且文件名 `刷单数据_2026-11.xlsx`、成功 toast、重开弹窗回到默认值、切「按年」+ 下拉选单店后文件名 `刷单数据_2026年.xlsx`、控制台零 error、按钮视觉契约（28px / 白底蓝字 / 浅蓝描边 / 悬停淡蓝填充）。需**独立测试后端在 8013** + 隔离库（先跑 `.scratch/shuadan/seed_export_browser_db.py` 造跨月/跨年样本）+ `npm install --no-save --no-package-lock playwright`；下载的 xlsx 内容用 `.scratch/shuadan/check_downloaded_xlsx.py` 逐格核对（3 sheet / 组小计 / NULL 留白），⛔ 只看下载成功。只读页面，不写库；截图与下载落 `.scratch/shuadan/shots/`。

### 已删除（勿引用）
- `verify_all.py`、`verify_promo_*`：`78eb10f` 删除。

## 附录 C：不要做的（历史撤销项）

- **`/promo` 推广预算优化已撤销**（`e3b3f27` 加入、`78eb10f` 删除），当前树不含。若重新启用，先 `git show e3b3f27` 恢复 spec 与 4 份 ADR，⛔ 别凭记忆重写。
- **数据真相铁律优先于"省时间"叙事**：organize 实测**净 +1.15s**（判定侧要先全量读源算 key），唯一价值是目录可读性，⛔ 别拿性能推销它。
- ⛔ **不要动 POP 长表 `daily_detail`**：它是销售明细长表、只增不减（§1.1），**不参与**库存快照的保留策略（§1.5）。库存按「每店保留最新一份」淘汰旧快照（ADR-0015）时，**`daily_detail` 一行都不许删**——两套表语义，别把快照表的删旧策略套到长表上，也别把长表的只增不减套到快照表上。
