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
- **论据**：`docs/adr/0015-inventory-snapshot-retention.md`（保留口径、删除顺序自愈论证、与 ADR-0006 回收站语义的边界）。

### 1.6 运营数据写端点必须复用既有 CRUD 函数

- **约束**：网页写操作只调 `ops_daily.insert_row` / `update_row` / `delete_row`，⛔ 不写裸 `UPDATE ops_shop_daily SET ...`。
- **为什么**：这三个函数自动置 `is_manual = 1`（人工修订跨次导入存活）、删除自动登记墓碑（不会被导入「复活」）。绕过它们会让人工值被下次导入悄悄改回，**零报错**。`metrics` 的键还要过 `ATOMIC_KEYS` 白名单：5 个派生指标是 `SUM/SUM` 现算、不落库，写了也白写。
- **怎么验证**：`python -m backend.jobs.verify_ops_daily_write_api`（66 断言，含 `is_manual` / 墓碑 / 派生列拒绝 / 409 乐观锁）。
- **论据**：`docs/adr/0022-ops-daily-crud-sync.md`。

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

- 🔴 **每晚23:15 计划任务（`JDViz_DailyRefresh`，SYSTEM）跑的是工作区代码，不是某个 commit** → 未提交的半成品会被当晚任务直接吃到。改动要么尽快提交，要么当天别留半成品过夜。
- 🔴 **托盘服务不热重载**：服务进程已把模块载入 `sys.modules`，`POST /api/refresh` 仍在旧代码上跑。验证后端改动要么**重启服务**（启停权归用户），要么用**新进程**直跑（如 `python -m backend.jobs.run_batch`）。
- 🔴 **运营数据写密码设在仓库根 `.env` 本地文件**：键名 `JD_OPS_WRITE_PASSWORD`（ADR-0022 决策修订，2026-11-09）。`.env` 已被 `.gitignore:65` 忽略，入仓的是空键模板 `.env.example`；⛔ 代码内**无默认密码**、不进 public 仓库。环境变量同名键可**覆盖**文件（容器 / CI / 临时预览用），也可通过 `JD_OPS_PASSWORD_FILE` 改文件路径。两边都没配 ⇒ 所有写端点 503、`/revision` 返回 `write_enabled=false`、前端隐藏编辑入口（⛔ 绝不「没配就放行」）。**改 `.env` 无需重启**：`_password()` 每次请求读文件，改完下次请求生效、旧令牌立即失效；⚠️ 但改**代码**仍要按上一条重启服务（不热重载）。⛔ 文件只准放仓库根：放进 `frontend/dist` 会被 SPA 回退当静态文件直接下载。⚠️ 单端口 HTTP 无 TLS，密码明文传输，仅限内网 / 本机部署。
- 🔴 **写令牌有效期默认 5 小时（18000 秒）**（ADR-0022 修订二，2026-11-10）：`JD_OPS_TOKEN_TTL` 与密码同一套优先级（环境变量 > 同一份 `.env` > 代码默认），**每次签发时现读**，改文件免重启；非法值跳过该来源、下限 60 秒，⛔ 不在导入期 `int(...)`（附录 A 踩过服务起不来）。⚠️ 只管**同一个标签页**：令牌存 `sessionStorage`，关/换标签页仍需重新验证，⛔ 别为「少输一次」擅自改 `localStorage`。⚠️ 前端**不硬编码「5 小时」**，时长由 `/auth` 的 `ttl_seconds` 下发、`formatOpsTokenTtl()` 回显，否则配置一改界面就说谎。
- ⚠️ 托盘日志文件名在导入期按"启动日"定死 → 查"今天"的访问日志要按**服务启动日**找文件。
- 🔴 **organize 生产开关设在调度链路，不在服务进程**：开关 `JD_ORGANIZE ∈ off|dry-run|on`（默认 `dry-run`）写在 `scripts/refresh_daily.ps1` 的纯 ASCII 环境变量里（用户/交互式环境变量对 SYSTEM 任务无效）。详见 `docs/organize-go-live.md`。

---

## 5. 前端专项坑（浓缩要点）

- **涨跌配色先问"涨的是钱还是盈亏"**：成交红涨绿跌（中国习惯）；「加投/减投」无盈亏语义用中性色。
- **布局**：flex item 必须显式 `min-width:0`（默认 `auto=min-content` 撑开定宽列）；列宽用显式类名，⛔ 用 `:nth-child`（依赖"每行列数相同"隐藏前提）。
- **echarts 读不到 CSS 变量**（`var(--x)` 只生效于 CSS 属性，写进 SVG `fill` 静默失效）→ 用 `utils/cssVar.ts` 的 `cssVar()` 从 `:root` 读真实色值 + `withAlpha()`。SVG 三坑：①`getBBox()` 散点符号返退化值→用 `getBoundingClientRect()`；②只靠 `stroke` 认 markLine 会误计→还要匹配单段直线 `d`；③markLine label 一横一竖必打架→阈值数字放图下说明行。
- **跨浏览器布局炸弹**：「定高容器 + `align-items:flex-end` + 内容 `height:auto`」三者同现（Edge 与 Chrome 不一致）→ 修法：容器不定高 + `flex-start` + 显式 `line-height`（不用 `normal`）。headless 下差异常不复现，改中间量排查。
- **MonthCompareTable 特定口径**（2026-10-13 落地）：用 `rangeMap` 非 `rawRanges`；`target=min(各月天数)`，`trimToDays` 绝不反向延长；默认展开必补 `onMounted` 初始化（否则"开着但空白"）。改前 grep `utils/month.ts` + `DateRangePicker.vue`。
- **真浏览器实测要点**（Edge + CDP，⛔ 别用 agent-browser 的 Chromium）：视口设 1500×950；点击前 `scrollIntoView`；用 `data-testid` 区分表头与数据行；"看起来没变化"先 Ctrl+F5 排除缓存。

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

### 后端 · 单元/纯函数测试（stdlib `unittest`，⛔ 无 pytest）
- `backend/tests/test_alert_rules.py`：预警三档 / 可信销速三级估计 / 补货量。
- `backend/tests/test_erp_map.py`：ERP 映射。
- `backend/tests/test_inventory_api.py`：库存 API。**⚠️ 需真实 DB**，空库时大面积失败（`no such table: inventory_daily`）——那**不是**回归，是缺数据；跑前设 `JD_DB_PATH` 指向有数据的库。
- `backend/tests/test_inventory_refresh.py`：库存刷新端点的**真删开关**（ADR-0028）——`?apply=true` 真删旧快照（源文件 + 入库行）、不带 apply 恒 dry-run、**双闸门**（env=on 但没带 apply 仍不删；env=off 即使带 apply 也不删）、响应带删除概要。⛔ 它会**真删文件**：fixture 全程在临时源目录 + 临时库上跑（monkeypatch `jobdb.DB_PATH` / `config.INVENTORY_SOURCE_DIR` / 图片目录），⛔ 不碰生产。
- 跑法（**必须在 `backend/` 目录下**）：`python -m unittest discover -s tests -v`（或指定单模块 `python -m unittest tests.test_alert_rules -v`）。⚠️ 2026-11-08 实测：从仓库根跑 `python -m unittest backend.tests.test_alert_rules` 会报 `ModuleNotFoundError: No module named 'jobs'`——测试模块内是 `from jobs.xxx import ...`，只有把 `backend/` 作为包根才解析得到；从 `backend/` 目录全量 discover 共 **178 个用例全绿**（早期文档记的 137 是只跑部分模块时的数字，已作废）。

### 后端 · ops-daily 独立断言（⛔ 不用 pytest，独立 `__main__` 入口）
- `python -m backend.jobs.verify_ops_daily`（**48 断言**，临时库）：表结构 / 指标字典 / 1564 行导入 / NULL 与 0 / 8-9 月源真值重算 / 10 月假零 / 幂等 / 增删改查与人工保护 / 删除墓碑 / 受保护表指纹与回滚 / 畸形源文件。样本行按数值定位（`ABS(...)<1e-6`）或 `WHERE date=... LIMIT 1` 动态取，⛔ 不硬编码店铺名。
- `python -m backend.jobs.verify_ops_daily_api`（**62 断言**，TestClient 真发请求）：`/meta` 字典 24 项、`shop_type_by_shop` 覆盖 17 店且与库内 `GROUP BY shop / MIN(shop_type)` 独立重算逐项一致（D9 新增 5 条）、`shop_types` 来自库内 `DISTINCT`、默认页大小 50、未知 `shop_type` 返回 200 + `total=0`（⛔ 不写死 `self/pop` 白名单）、三条件筛选与 DB 直查一致、派生 `SUM/SUM` 独立重算、`monthly` 全库月份口径、字典驱动新增项 0 改码出列、`response_model` 与 OpenAPI、10 张表只读隔离、**D14 的 `day_count` 独立重算 / 全部店铺时 ≠ total / 单店时 == total（3 条）**。⚠️ 必须从**仓库根**以 `-m` 形式跑；直接跑文件路径会 `ModuleNotFoundError`。⚠️ 该脚本依赖**生产库真实数据**（写死 1564 行 / 17 店 / 2026-10-31），源码快照工作区无 `app.db` 时会失败，不是回归。
- `python -m backend.jobs.verify_ops_daily_write_api`（**89 断言**，临时库 + TestClient，2026-11-09 新增、11-10 由 77 增至 89，见 ADR-0022）：一次密码 / 令牌 / 过期 / 未配置即禁用、**本地 `.env` 配置文件读取（含改文件即时生效 / 环境变量优先 / 文件缺失 503）**、**令牌有效期 5 小时默认与 `.env` 可配（环境变量优先 / 非法值容错 / 60 秒下限 / `expires_at` 与 `ttl_seconds` 同一次求值）**、原子列白名单与派生列拒绝、`is_manual=1` 与删除墓碑、变更号单调递增与 409 乐观锁、受保护表指纹零变化、`/data` 下发 `id` 与 `revision`、新端点 `response_model` 与 OpenAPI。⚠️ 环境变量在 `import backend.*` **之前**注入临时目录（`config.DB_PATH` 是导入期常量），`JD_OPS_PASSWORD_FILE` 也指向临时文件，全程 ⛔ 不碰生产库与真实 `.env`。同样必须从仓库根以 `-m` 形式跑。

### 后端 · 自愈冒烟（非文件，是条命令）
- 改完必跑：`python -c "from backend.app.main import app"`（真导入，抓 `NameError` 类导入期错误；`py_compile` 查不出）。

### 前端 · 纯函数断言（`.mjs`，已并入 `npm run verify`）
- `npm run verify:tokens` → `verify_text_tokens.mjs`：最浅文字可读性 / 令牌单调性 / 禁手写浅灰（纯静态，**不需 8000**）。
- `npm run verify:month` → `verify_month_compare.mjs`：月份对比口径（需 8000 在跑）。
- `npm run verify:agg` → `verify_agg.mjs`：聚合断言（需 8000 在跑）。
- `npm run verify:inventory` → `verify_inventory_display.mjs`：库存/补货展示判定（矩阵表与补货工作台共用实现）。
- `npm run verify:virtual` → `verify_virtual_list.mjs`：虚拟滚动行高映射。
- `npm run verify:font` → `verify_font.mjs`：字号缩放令牌化（防回退）。
- `npm run verify:ops` → `verify_ops_daily.mjs`（**293 断言**，2026-11-23 由 270 增至 293）：店铺运营页纯函数层——月度环比与符号、SVG 几何与徽章位置、刻度与线型、字典驱动列、NULL/0 显示、分批导出与 CSV BOM、请求参数拼装、`classifyOpsError()` 401/403 判定与渲染分离、`shopTypeLabel()` 已知类型中文标注 / 未知类型原样回显、`shouldCloseMetricPanel()` 浮层收起判定、`buildShopSelectOptions()` 店铺分组字典驱动 / 映射缺失降级 / 新增类型自动成组、六组业务域分组投影（colspan / 组首尾框线 / 未分类兜底 / 勾选子集）与 CSV 列序联动、**D13 默认整月自然段（`defaultMonthRange`）+ 默认店铺存在性校验降级（`resolveDefaultShop`）+ 上期跟月份走（`previousMonthRange`，含日号钳制 / 闰年 / 跨多月不重叠 / 两端月末语义一致）**、**D14 千位分隔符（屏幕 `formatValue` / CSV `formatCsvValue` 分离、去逗号后语义相等、CSV 大数值无逗号）+ 6 张 KPI 卡统一「区间」标签 + `avgDailySales` / `promoCostRatio` / `dayCountOf`（后端值优先、旧响应按 UTC 自然日降级）/ `kpiValue` / `kpiMetric` / `kpiNote` / `formatKpiTrend`（成本率百分点差）/ `kpiTrendClass`（成本率中性色）**、**ADR-0022 写操作判定层（`editableMetrics` 原子列白名单 / `diffMetrics` 差量与显式置空 / `shouldReloadForRevision` 变更号轮询与弹层延迟 / `classifyOpsWriteError` 409 双来源 / `formatOpsTokenTtl` 令牌时长回显，共 38 条）**、**快捷日期区间（`quickRangeItems` 以 `data_through` 为锚含头含尾回推 1/7/30 天、跨月/跨年/闰日边界、截止日缺失即空数组不渲染；`matchQuickRange` 按 `from`/`to` 精确匹配推导高亮 ⇒ 手改日期自动取消，⛔ 不额外记"当前选了哪个预设"这份状态）**。
- `npm run verify:ep` → `verify_element_plus.mjs`（**157 断言**，每多一个业务组件文件就 +3 条，数字随文件数走）：Element Plus 收敛层静态检查——业务组件不直写 `el-*` 标签 / 不直引或自定义 `--el-*` 变量、收敛层 7 个组件齐备、每个用到的 EP 组件（含 D9 的 `el-option-group`）均已注册且引入样式。

### 前端 · 真浏览器视觉回归（⛔ 未并入 `npm run verify`）
- `verify_visual_font.mjs`：字号缩放全链路 + localStorage 持久化。需 `npm run dev` 在 5173 跑 + `npm install --no-save playwright`（系统 Edge channel），再 `node verify_visual_font.mjs`；截图落 `.scratch/font-scale/`。
- `verify_inventory_refresh.mjs`：库存页「手动刷新」按钮的端到端回归（**22 项**：隔离双前置 / **刷新前库内 >1 天（防假绿）** / 按钮位置 / 配色 / 禁用与旋转 / 状态胶囊 / 真的发出 POST 且 200 / **请求带 apply=true** / **胶囊显示删除概要** / **旧日期已从库中消失** / **生产源目录未被触碰** / 数据重拉 / 补货 Tab 同效）。需**独立测试后端在 8013** + `npm install --no-save playwright`（系统 Edge channel）+ `JD_DB_PATH` / `JD_DATA_DIR` 指向临时目录隔离写库与缩略图。⛔ **2026-11-26 起（ADR-0028）刷新按钮固定带 `apply=true`，点一下会真删旧快照源文件与入库行** ⇒ 隔离必须**同时**覆盖 `JD_INVENTORY_DIR`（源目录）与 `JD_DB_PATH`（库），缺一即可能删生产数据；脚本已内置「源目录 + 库路径都不是生产路径」的双前置断言（拿不到即中止，不点按钮）。⛔ 它会真触发摄入，⛔ 不可对生产库跑。脚本自身头部有运行前提说明，未接入 `npm run verify` 是因为需要额外依赖与独立端口。

### 已删除（勿引用）
- `verify_all.py`、`verify_promo_*`：`78eb10f` 删除。

## 附录 C：不要做的（历史撤销项）

- **`/promo` 推广预算优化已撤销**（`e3b3f27` 加入、`78eb10f` 删除），当前树不含。若重新启用，先 `git show e3b3f27` 恢复 spec 与 4 份 ADR，⛔ 别凭记忆重写。
- **数据真相铁律优先于"省时间"叙事**：organize 实测**净 +1.15s**（判定侧要先全量读源算 key），唯一价值是目录可读性，⛔ 别拿性能推销它。
- ⛔ **不要动 POP 长表 `daily_detail`**：它是销售明细长表、只增不减（§1.1），**不参与**库存快照的保留策略（§1.5）。库存按「每店保留最新一份」淘汰旧快照（ADR-0015）时，**`daily_detail` 一行都不许删**——两套表语义，别把快照表的删旧策略套到长表上，也别把长表的只增不减套到快照表上。
