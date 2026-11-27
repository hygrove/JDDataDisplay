# 工作区清理脚本与 `.scratch` 生命周期

状态：Accepted（2026-11-26）

## Context（为什么改）

项目体积无界膨胀的元凶是 `.scratch` 里的无头浏览器 profile：每次 CDP 真浏览器
验收，Edge 用 `--user-data-dir=<feature>/edge-*` 起一份 profile，跑完不删，
单份几十到几百 MB。实测 `.scratch` 已达 2.5G（其中浏览器 profile 类约 2.4G），
叠加截图 / 探针 / 测试 DB / 构建缓存，成长期淤积。

同时「删错文件」在这里可能是**静默的**：`frontend/dist`（8000 端口正服务的生产页面）、
`app.db`（业务数据库）、`ResourceData`（业务源表）都在 `.gitignore` 里——把
`.gitignore` 当清理清单、或 `git clean -xdf`，都会把它们一起删掉。`.scratch` 本身
被 gitignore，删了**无 git 兜底**。

## Decision（决策）

1. **新增 `backend/jobs/workspace_cleanup.py`**：只删**规则白名单**（`FULL_RULES` /
   `LOG_RULES`）命中的可再生产物，红线区用 `PROTECTED_REL` 绝对前缀保护（任何规则命中
   都被拒并记报告）。三态 `off / dry-run / on` 与 organize / inventory_retention 同款，
   **默认 dry-run**，`on` 必须显式 `--yes`（`--logs-only` 除外）。删除分层沿用 ADR-0024
   口径：能再生的硬删；不能再生的（`app.db.bak-*` 历史备份）进回收站、留最新 1 份。
   护栏四条：①只删白名单 glob 命中的项，绝不按目录名 rmtree；②年龄门槛（截图/测试 DB
   3 天、探针/日志 7 天）护住正在做的活；③Windows 占用探测（重命名试探）兜底，
   锁定的跳过并报告；④`--kill-locked` 可选、**窄杀**——只杀命令行里带着该 profile 绝对
   路径的 edge/chrome 进程，绝不无差别杀浏览器。报告落 `logs/cleanup/report-*.{md,json}`，
   自身按 7 天轮转。

2. **`.scratch` 生命周期**：`.scratch/<feature>/` 下放一个空文件 `.done` 标记「已关闭」；
   标记后 7 天，清扫该 feature 除 `SPEC.md` / `issues/` / `map.md` / 标记文件外的所有产物。
   当前没有任何 feature 被标记为 done（标记是人工、逐个下的，不自动猜），故今日清扫不触发。

3. **断掉 profile 来源**：约定 CDP 探针一律 `mkdtemp(tmpdir())` 起 profile、`finally` 里
   `rm(profile, {recursive:true, force:true})` 清理（已在 3 个现存探针补上收尾）。历史
   `.scratch/ops-daily/edge-*` 交给 workspace_cleanup 清理。

4. **日志轮转并入夜链**：`scripts/refresh_data.py` 新增 `log_rotation_step()` 最佳努力步骤
   （`--no-clean` 可跳过），随每晚 `JDViz_DailyRefresh` 计划任务自动清 `logs/*.log`（留 7 天）。
   失败只记日志、不改退出码（同 `brush_ingest_step` 的口径）。

5. **双击入口**：项目根 `clean_workspace.bat`（纯 ASCII 薄壳：`chcp 65001` + `PYTHONUTF8=1`
   + 找 venv python + 调脚本 + `pause`），无参数运行 `workspace_cleanup` 进交互菜单
   `[1] 预览 / [2] 真删 / [3] 只轮日志`，真删需二次输入 `YES` 确认。

## Consequences（后果与风险）

- 手动清理路径：`python -m backend.jobs.workspace_cleanup --mode dry-run`（先出报告）→
  `--mode on --yes`（真删）。首次预计回收约 2.6G，大头是 `.scratch/ops-daily/edge-*`。
- 占用探测会跳过被 Edge 占用的 profile，报 `locked`；需先关 Edge 或加 `--kill-locked` 窄杀。
- 日志追溯窗口从「永久」缩到 7 天（与 ADR-0024 的归档/报告口径一致）。
- 新增测试 `backend/tests/test_workspace_cleanup.py`（9 断言，纯判定，不碰真实项目）。
- ⚠️ 本次**未对生产目录执行任何真删**：只跑了 dry-run 出报告，真删由人工过目后手动触发。
