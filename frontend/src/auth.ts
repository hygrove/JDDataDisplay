// 登录门前端层：会话令牌存储 + 判定纯函数 + fetch 全局包装。
//
// 为什么不改 api.ts：该文件混有他人未提交改动，且 13 处散落的 fetch 无法逐一注入。
// 这里在 main.ts 里安装一次全局 fetch 包装，所有 /api/* 请求自动带 X-Session-Token，
// 覆盖 get/post/put/del、SSE 流式、导出下载全部路径，零遗漏。
//
// 判定逻辑集中在本文件纯函数（ai-rules §3 判定与渲染分离），视图只调函数。

import {
  isLoginGateActive,
  setLoginGateActive,
  SESSION_EXPIRED_HEADER,
  shouldAttachToken,
  shouldRedirectOn401,
} from "./modules/auth";

/** 会话令牌存储键（sessionStorage：关标签页即失效，与 ops/brush 写令牌一致）。 */
export const SESSION_TOKEN_KEY = "jd.session-token.v1";
/** 会话有效期回显键（后端 ttl_seconds 下发，前端不硬编码时长）。 */
export const SESSION_TTL_KEY = "jd.session-ttl.v1";
/** 会话令牌请求头名（与后端 auth_api.SESSION_HEADER 一致）。 */
export const SESSION_HEADER = "X-Session-Token";
/** 登录状态查询端点（公开，无令牌）。 */
export const AUTH_STATUS_URL = "/api/auth/status";
/** 登录端点（公开，无令牌）。 */
export const AUTH_LOGIN_URL = "/api/auth/login";

/**
 * 读取会话令牌；隐私模式下 sessionStorage 抛异常时降级为空串（会收到 401 重新登录）。
 */
export function getSessionToken(): string {
  try {
    return sessionStorage.getItem(SESSION_TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

/**
 * 存会话令牌与有效期；ttlSeconds 由后端下发，不写死。
 */
export function setSessionToken(token: string, ttlSeconds?: number): void {
  try {
    sessionStorage.setItem(SESSION_TOKEN_KEY, token);
    if (ttlSeconds !== undefined && Number.isFinite(ttlSeconds)) {
      sessionStorage.setItem(SESSION_TTL_KEY, String(Math.floor(ttlSeconds)));
    }
  } catch {
    /* 存储不可用时静默降级，后续请求 401 会重新引导登录 */
  }
}

/** 清除会话令牌与有效期（退出 / 401 时调用）。 */
export function clearSessionToken(): void {
  try {
    sessionStorage.removeItem(SESSION_TOKEN_KEY);
    sessionStorage.removeItem(SESSION_TTL_KEY);
  } catch {
    /* 忽略 */
  }
}

/** 回显会话有效期秒数；未存或非法返回 null。 */
export function getSessionTtl(): number | null {
  try {
    const raw = sessionStorage.getItem(SESSION_TTL_KEY);
    if (!raw) return null;
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
  } catch {
    return null;
  }
}

// shouldAttachToken / shouldRedirectOn401 为纯函数，定义在 modules/auth.ts 供验证断言。

/**
 * 安装全局 fetch 包装：首次调用后所有 /api/* 请求自动带会话令牌。
 * 幂等：重复调用不会套娃（用模块级标记）。
 */
let installed = false;
export function installSessionFetch(): void {
  if (installed) return;
  installed = true;
  const original = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const token = getSessionToken();
    const isDataApi = shouldAttachToken(url);
    // 门控已激活但未登录：数据请求不发网络（避免控制台 401 噪音），
    // 直接合成 401 让调用方走既有降级逻辑；不触发跳转（跳转由路由守卫负责）。
    if (isLoginGateActive() && isDataApi && !token) {
      return new Response(JSON.stringify({ detail: "尚未登录" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      });
    }
    const attach = isDataApi && !!token;
    let nextInit = init;
    if (attach) {
      const headers = new Headers(init?.headers);
      headers.set(SESSION_HEADER, token);
      nextInit = { ...init, headers };
    }
    const res = await original(input, nextInit);
    if (shouldRedirectOn401(res.status, res.headers.get(SESSION_EXPIRED_HEADER), url)) {
      clearSessionToken();
      const redirect = encodeURIComponent(window.location.pathname + window.location.search);
      window.location.assign(`/login?redirect=${redirect}`);
    }
    return res;
  };
}

/** 登录接口返回类型（与后端 LoginOut 对齐）。 */
export interface LoginResult {
  token: string;
  expires_at: number;
  ttl_seconds: number;
}

/** 登录状态返回类型（与后端 StatusOut 对齐）。 */
export interface AuthStatus {
  login_required: boolean;
  ttl_seconds: number;
}

/** 查询是否需要登录（公开端点；网络异常按「不上锁」降级，与后端未配口令放行一致）。 */
export async function fetchAuthStatus(): Promise<AuthStatus> {
  try {
    const res = await fetch(AUTH_STATUS_URL);
    if (!res.ok) {
      setLoginGateActive(false);
      return { login_required: false, ttl_seconds: 0 };
    }
    const status = (await res.json()) as AuthStatus;
    // 同步门控标志，供路由守卫在导航时读取（避免每次导航都发一次 /status 请求）
    setLoginGateActive(status.login_required);
    return status;
  } catch {
    setLoginGateActive(false);
    return { login_required: false, ttl_seconds: 0 };
  }
}

/** 登录失败错误：携带 HTTP 状态码，视图据此只调一次 parseLoginError 取文案。 */
export class LoginError extends Error {
  readonly status: number;
  constructor(status: number) {
    super(`login failed: ${status}`);
    this.status = status;
  }
}

/** 提交口令换会话令牌；失败抛 LoginError（status 交给视图分类），不再编码成字符串。 */
export async function postLogin(password: string): Promise<LoginResult> {
  const res = await fetch(AUTH_LOGIN_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
  if (!res.ok) throw new LoginError(res.status);
  return (await res.json()) as LoginResult;
}
