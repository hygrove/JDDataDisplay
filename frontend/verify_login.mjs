// 登录门判定层纯函数断言（无 DOM / 无 8000 依赖）。
// 运行：在 frontend/ 下 `node verify_login.mjs`（Node 24 原生剥离 .ts 类型）。
import {
  buildLoginRedirect,
  formatTtl,
  isLoginGateActive,
  loginErrorText,
  parseLoginError,
  pathOf,
  resolveRedirectTarget,
  setLoginGateActive,
  shouldAttachToken,
  shouldRedirectOn401,
} from "./src/modules/auth.ts";

let pass = 0;
let fail = 0;
function eq(actual, expected, label) {
  if (actual === expected) pass++;
  else {
    fail++;
    console.log(`FAIL ${label}\n  期望 ${expected}\n  实际 ${actual}`);
  }
}

// ---------- shouldAttachToken：只给 /api/*，排除 /api/auth/ 公开端点 ----------
eq(shouldAttachToken("/api/manifest"), true, "数据 API 带令牌");
eq(shouldAttachToken("/api/ops-daily/data?from=x"), true, "带查询串的数据 API 带令牌");
eq(shouldAttachToken("/api/auth/status"), false, "status 端点不带令牌");
eq(shouldAttachToken("/api/auth/login"), false, "login 端点不带令牌");
eq(shouldAttachToken("/api/auth/"), false, "auth 前缀不带令牌");
eq(shouldAttachToken("/api/authentication"), true, "/api/authentication 非 auth 前缀，带令牌");
eq(shouldAttachToken("/images/foo.jpg"), false, "静态图片不带令牌");
eq(shouldAttachToken("/module/demo"), false, "SPA 路由不带令牌");
eq(shouldAttachToken("/apiary/list"), false, "/apiary 前缀误判防护");
eq(shouldAttachToken("http://127.0.0.1:8013/api/manifest"), true, "绝对 URL 的 /api 带令牌");
eq(pathOf("/api/manifest?from=x"), "/api/manifest", "相对路径取 pathname 去查询串");
eq(pathOf("http://x.com/api/auth/login?a=1"), "/api/auth/login", "绝对 URL 取 pathname");
eq(shouldAttachToken("http://x.com/api/auth/login"), false, "绝对 URL 的 auth 端点不带令牌");

// ---------- shouldRedirectOn401：只认后端会话过期的 401（带 x-session-expired:1） ----------
// 签名 (status, expiredHeader, url)
eq(shouldRedirectOn401(401, "1", "/api/manifest"), true, "会话过期 401（带头）→ 跳登录");
eq(shouldRedirectOn401(401, "1", "/api/ops-daily/data"), true, "会话过期 401（带头，数据页）→ 跳登录");
eq(shouldRedirectOn401(401, null, "/api/manifest"), false, "无过期头的 401 不跳（写令牌失效）");
eq(shouldRedirectOn401(401, null, "/api/ops-daily/rows"), false, "写令牌 401 不误踢（无过期头）");
eq(shouldRedirectOn401(500, "1", "/api/manifest"), false, "500 不跳");
eq(shouldRedirectOn401(401, "1", "/api/auth/login"), false, "auth 公开端点 401 不跳");
eq(shouldRedirectOn401(401, "1", "/images/x.jpg"), false, "非 API 路径 401 不跳");

// ---------- parseLoginError：只看状态码 ----------
eq(parseLoginError(401), "bad-password", "401 → 口令错");
eq(parseLoginError(503), "disabled", "503 → 未启用");
eq(parseLoginError(500), "network", "500 → 网络/服务异常");
eq(parseLoginError(0), "network", "0 → 网络异常");
eq(loginErrorText("bad-password"), "访问口令不正确，请重新输入", "口令错文案");
eq(loginErrorText("disabled"), "服务端未配置登录口令，请联系管理员", "未启用文案");

// ---------- 门控标志 ----------
eq(isLoginGateActive(), false, "默认不上锁");
setLoginGateActive(true);
eq(isLoginGateActive(), true, "查到配口令后置位");
setLoginGateActive(false);
eq(isLoginGateActive(), false, "未配口令复位");

// ---------- buildLoginRedirect：编码回跳地址 ----------
eq(buildLoginRedirect("/ops-daily?from=2026-11"), "/login?redirect=%2Fops-daily%3Ffrom%3D2026-11", "回跳地址编码");
eq(buildLoginRedirect("/"), "/login?redirect=%2F", "根路径编码");

// ---------- resolveRedirectTarget：防开放重定向（判定已下沉到纯函数） ----------
eq(resolveRedirectTarget("/ops-daily"), "/ops-daily", "站内相对路径放行");
eq(resolveRedirectTarget("/ops-daily?from=x"), "/ops-daily?from=x", "带查询串放行");
eq(resolveRedirectTarget("/inventory"), "/inventory", "库存页站内路径放行");
eq(resolveRedirectTarget("//evil.com"), "/inventory", "协议相对 URL 拒绝 → 回落库存页");
eq(resolveRedirectTarget("https://evil.com"), "/inventory", "绝对 URL 拒绝");
eq(resolveRedirectTarget("javascript:alert(1)"), "/inventory", "非 / 开头拒绝");
eq(resolveRedirectTarget(undefined), "/inventory", "undefined 回落库存页");
eq(resolveRedirectTarget(123), "/inventory", "非字符串回落库存页");

// ---------- formatTtl：有效期回显 ----------
eq(formatTtl(18000), "5 小时", "18000 秒 = 5 小时");
eq(formatTtl(3660), "1 小时 1 分钟", "3660 秒 = 1 小时 1 分钟");
eq(formatTtl(600), "10 分钟", "600 秒 = 10 分钟");
eq(formatTtl(null), "", "null 回显空串");
eq(formatTtl(-5), "", "负数回显空串");

console.log(`\n通过 ${pass}，失败 ${fail}`);
if (fail > 0) process.exit(1);
