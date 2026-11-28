// 登录门判定层（纯函数，无 DOM / fetch 依赖，供 verify 断言）。
// 判定集中在此，视图与 auth.ts 只调用，不在渲染处写条件分支。

/** 登录错误分类：401=口令错、503=服务端未启用、其余=网络/服务异常。 */
export type LoginErrorKind = "bad-password" | "disabled" | "network";

/**
 * 按 HTTP 状态码分类登录失败原因。
 * ⚠️ 只匹配行首状态码（消息体里可能带数字，如「剩余 4 次」不能误判）。
 */
export function parseLoginError(status: number): LoginErrorKind {
  if (status === 401) return "bad-password";
  if (status === 503) return "disabled";
  return "network";
}

/** 各错误分类的用户可读文案（视图直接渲染，不自造文案）。 */
export const LOGIN_ERROR_TEXT: Record<LoginErrorKind, string> = {
  "bad-password": "访问口令不正确，请重新输入",
  disabled: "服务端未配置登录口令，请联系管理员",
  network: "无法连接服务，请稍后重试",
};

/** 由错误分类取文案。 */
export function loginErrorText(kind: LoginErrorKind): string {
  return LOGIN_ERROR_TEXT[kind];
}

// 模块级门控标志：main.ts 启动时异步查 /auth/status 后设置，路由守卫同步读取。
// 未配口令时 false → 守卫完全放行（本地开发与现有验证脚本零影响）。
let loginGateActive = false;
export function setLoginGateActive(active: boolean): void {
  loginGateActive = active;
}
export function isLoginGateActive(): boolean {
  return loginGateActive;
}

/** 从绝对路径或完整 URL 中取 pathname（相对 /api 与绝对 http://host/api 都要识别）。 */
export function pathOf(url: string): string {
  if (url.startsWith("/")) return url.split("?")[0].split("#")[0];
  try {
    return new URL(url).pathname;
  } catch {
    return "";
  }
}

/** 会话过期的 401 响应头名（与后端 auth_api.SESSION_EXPIRED_HEADER 同构）。 */
export const SESSION_EXPIRED_HEADER = "x-session-expired";

/** 请求是否需要注入会话令牌：只给 /api/*，排除 /api/auth/ 公开端点。
 *
 * 前缀判断而非枚举：/api/auth/ 下全是公开端点（status/login），新增端点不用改这里。
 * 与后端 needs_session 的 /api/auth/ 前缀规则同构。
 */
export function shouldAttachToken(url: string): boolean {
  const path = pathOf(url);
  return path.startsWith("/api/") && !path.startsWith("/api/auth/");
}

/** 该 401 是否应触发「清令牌 + 跳登录」。
 *
 * 只认后端会话中间件返回的 401——它带 ``x-session-expired: 1`` 响应头。
 * 写端点校验写令牌失败也返回 401 但**不带**此头，所以不会误把用户踢回登录页
 * （那类 401 由页面自身弹密码框处理，ADR-0035 §3）。
 */
export function shouldRedirectOn401(
  status: number,
  expiredHeader: string | null,
  url: string,
): boolean {
  return status === 401 && expiredHeader === "1" && shouldAttachToken(url);
}

/** 构造登录后回跳地址：非根路径带 redirect 查询参数（encodeURIComponent 防注入）。 */
export function buildLoginRedirect(path: string): string {
  return `/login?redirect=${encodeURIComponent(path)}`;
}

/** 解析登录成功后的回跳目标：只接受站内相对路径，防开放重定向。
 *
 * 双斜杠开头（``//evil.com``）会被浏览器当协议相对 URL 解析到外站，必须拒绝；
 * 绝对 URL、非字符串、空值一律回落库存页 ``/inventory``（方案 A：默认登录落地库存页）。
 */
export function resolveRedirectTarget(raw: unknown): string {
  return typeof raw === "string" && raw.startsWith("/") && !raw.startsWith("//") ? raw : "/inventory";
}

/** 会话有效期回显：秒数转「N 小时 M 分钟」，供登录页说明文字用。 */
export function formatTtl(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) return "";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (hours > 0) return minutes > 0 ? `${hours} 小时 ${minutes} 分钟` : `${hours} 小时`;
  return `${minutes} 分钟`;
}
