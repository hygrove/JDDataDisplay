# ADR-0035 · 整站口令登录门

- 日期：2026-11-28
- 状态：已落地（未提交，工作区混改见文末）
- 相关：ADR-0022（写口令与令牌）、ADR-0025（刷单口令复用）

## 背景

后台所有数据接口（`/api/manifest`、`/api/ops-daily/data`、库存/刷单等）原本完全公开，
只有限制「写操作」才需要口令。需求：加一道口令门，输对才能进入后台查看数据，
并出几个美观、符合用户习惯的登录页设计稿。

用户在设计稿中选「方案一 · 极简口令卡片」（只输一个口令，不需要账号），
在实现细节上拍板三点：① 全栈真保护（不是前端装样子的假门）；
② 口令用**独立配置文件**，且后台写口令也一并抽进去统一管理；
③ 未配口令时不上锁、直接放行。

## 决策

### 1. 口令配置：仓库根 `auth.json`，登录/写口令与两个 TTL 一份文件

```json
{ "login_password": "...", "write_password": "...", "session_ttl_seconds": 18000, "write_token_ttl_seconds": 18000 }
```

- `backend/jobs/auth_config.py` 是唯一读取层，每次请求现读（改文件免重启，兼容托盘不热重载）。
- 登录口令优先级：环境变量 `JD_LOGIN_PASSWORD` > `auth.json.login_password` > 无（不上锁）。
- 写口令优先级：环境变量 `JD_OPS_WRITE_PASSWORD` > `auth.json.write_password` > 无（写端点 503）。
  ⚠️ 2026-11-28 修订：删除 `.env` 解析层（原 `JD_OPS_PASSWORD_FILE` 那套 KEY=VALUE 解析），
  口令 SSOT 收敛到 auth.json；验证脚本改用 `JD_AUTH_CONFIG_FILE` 注入临时 auth.json。
- 写令牌有效期：环境变量 `JD_OPS_TOKEN_TTL` > `auth.json.write_token_ttl_seconds` > 18000。
- `auth.json` 加入 `.gitignore`；`auth.example.json` 是入仓模板，不含真实口令。

**为什么不用环境变量统一**：运维习惯改文件即时生效，且环境变量在 SYSTEM 计划任务里
覆盖面有限（见 ai-rules §4 organize 开关的同款教训）；文件 + env 覆盖是本项目既有模式。

### 2. 会话令牌：第三套 audience，与写令牌隔离

- `POST /api/auth/login` 校验口令，签发 `base64url(v1.<exp>.<sig>)`。
- 签名密钥由**登录口令**派生，audience 前缀 `jd-console-login|`。
- 与 ops（`jd-ops-daily-write|`）、brush（`jd-brush-write|`）令牌互不通用；
  改登录口令 ⇒ 所有会话令牌立即失效（无需黑名单）。
- 有效期 `session_ttl_seconds` 默认 18000 秒（5 小时），env `JD_SESSION_TTL` 优先，
  非法值跳过、下限 60 秒；由 `/auth/status` 的 `ttl_seconds` 下发，前端不硬编码。
- 存 `sessionStorage`：关标签页即失效，与 ops/brush 写令牌一致。

### 3. 全栈保护：中间件拦所有 `/api/*`

- `session_middleware`（BaseHTTPMiddleware）注册在 CORS/GZip 之后、业务路由之前。
- 放行白名单：`/api/auth/status`、`/api/auth/login`（否则无法登录）；
  非 `/api/*`（静态资源、SPA 回退）不受影响。
- **未配登录口令时 `needs_session()` 恒 False**：整条链路透明放行，
  现有全部验证脚本、夜链、本机开发零改动——这是「不上锁」拍板的落点。
- 前端三层配合：
  1. `main.ts` 首屏查 `/auth/status` 设置门控标志后**才挂载**（避免首屏闪现受保护页）；
  2. `router.beforeEach` 同步读门控标志，未登录跳 `/login?redirect=...`；
  3. `auth.ts` 全局 fetch 包装给所有 `/api/*` 注入 `X-Session-Token`，401 自动清令牌跳登录。

**为什么不改 `api.ts` 的 13 处 fetch**：该文件混有他人未提交的刷单模块改动，逐处改会
把他人代码卷入本次改动且极易遗漏；全局包装一处覆盖全部（含 SSE 流式与导出下载）。

**为什么写令牌 401 不跳登录**：会话中间件拦下的 401 会带 `x-session-expired: 1` 响应头，
写端点校验写令牌失败的 401 **不带**此头。前端 `shouldRedirectOn401` 只认此头才跳登录，
因此 ops/brush 写令牌失效的 401 由页面自身弹密码框处理，不会把用户踢回登录页。
（code-review 已发现此前的「带会话令牌就跳」写法会把写令牌 401 误踢，已修。）

### 4. 登录页视觉

遵循项目 Design Tokens（`style.css :root`），按钮走 EP 收敛层 `AppButton`，
口令框沿用项目原生 `<input type="password">` 惯例（利于密码管理器识别）。
错误态用 `LOGIN_ERROR_TEXT` 文案表（401 口令错 / 503 未启用 / 网络异常），不自造文案。
方案一是极简卡，只有口令一个输入（无账号、无「记住登录」勾选——会话令牌存 sessionStorage
关标签页即失效，勾选「记住」无实现意义，code-review 建议移除后已删除）。

## 验证

- 后端真导入 `python -c "from backend.app.main import app"` ✅
- `python -m backend.jobs.verify_login`：34 断言全绿；**变异测试**（改坏过期检查）→ 红 2 条，证明有牙齿 ✅
- 前端 `npm run build` ✅；`npm run verify` 全链（含新增 `verify:login` 43 断言）✅
- 后端 unittest 187 例、真浏览器实测：见交付说明。

## 后果 / 已知边界

- 单端口 HTTP 无 TLS，口令与令牌明文传输，**仅限内网/本机**，公网暴露等于无防护（沿用 ADR-0022 边界）。
- 中间件只挡 `/api/*`；`/images`、`/thumbs`、SPA 静态资源本身公开（本来就是静态内容）。
- 未匹配 `/api/*` 路径仍被 SPA 回退吞成 index.html（既有行为，非本次引入）。
- 会话令牌无服务端状态，无法主动失效单个令牌；靠「改口令」整体吊销。
- ⚠️ 工作区混有他人未提交的刷单模块改动（api.ts 等），本次提交须按 patch 精确隔离，
  不可整文件 `git add`（详见 ai-rules §混改提交流程）。
