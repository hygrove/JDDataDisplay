# -*- coding: utf-8 -*-
"""整站登录门：口令换短期签名令牌 + 保护所有数据 API 的中间件。

端点：
  GET  /api/auth/status   公开：下发是否需要登录（前端据此决定跳不跳登录页）
  POST /api/auth/login    公开：口令正确则签发会话令牌

令牌设计（与写令牌刻意隔离）：
- 签名密钥由**登录口令**派生，audience 前缀 ``jd-console-login|``；
  与 ops(``jd-ops-daily-write|``)/brush(``jd-brush-write|``) 互不通用的第三套令牌。
- 改登录口令 ⇒ 所有已签发会话令牌立即失效（密钥变了）。
- 有效期来自 auth_config.session_ttl_seconds()（每次签发现读）。

中间件的取舍：
- 只拦 ``/api/*``，且放行两个 auth 端点；静态资源与 SPA 回退不受影响。
- 未配登录口令 ⇒ 完全放行，现有验证脚本 / 夜链 / 本机开发零改动（用户拍板）。
- 写在 ``main.py`` 用 BaseHTTPMiddleware 注册；本模块只提供纯校验函数。

⚠️ 安全边界：单端口 HTTP 无 TLS，口令与令牌明文传输，内网/本机可接受，公网等于无防护。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

from ..jobs import auth_config

router = APIRouter(prefix="/api/auth")
SESSION_HEADER = "X-Session-Token"
# 会话过期的 401 响应头：前端据此区分「会话过期」与「写令牌失效」两类 401。
# 写端点校验写令牌失败也返回 401，但**不带**此头；只有本中间件拦下的未登录/过期才带，
# 前端只在看到此头时清令牌跳登录，避免把写令牌 401 误踢回登录页（ADR-0035 §3）。
SESSION_EXPIRED_HEADER = "x-session-expired"
_AUDIENCE = "jd-console-login|"


# ---- 请求 / 响应模型（新端点必写 response_model，ai-rules §3） ----

class LoginIn(BaseModel):
    """登录请求体。"""

    password: str


class LoginOut(BaseModel):
    """登录成功响应：令牌 + 过期时间戳 + 本次有效期（前端回显用，不硬编码）。"""

    token: str
    expires_at: int
    ttl_seconds: int


class StatusOut(BaseModel):
    """登录状态：是否要求登录 + 会话有效期（前端据此决定行为）。"""

    login_required: bool
    ttl_seconds: int


# ---- 令牌签发 / 校验 ----

def _sign(payload: str) -> str:
    """用登录口令派生密钥给 payload 签 HMAC-SHA256。"""
    key = hashlib.sha256(
        (_AUDIENCE + (auth_config.login_password() or "")).encode("utf-8")
    ).digest()
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def issue_token() -> tuple[str, int, int]:
    """签发 ``base64url(v1.<exp>.<sig>)``，返回 (令牌, 过期时间戳, 有效期秒数)。

    exp 与 ttl_seconds 必须来自同一次求值，避免配置在两次读取间被改动导致自相矛盾。
    """
    ttl = auth_config.session_ttl_seconds()
    exp = int(time.time()) + ttl
    payload = f"v1.{exp}"
    raw = f"{payload}.{_sign(payload)}".encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return token, exp, ttl


def token_valid(token: str | None) -> bool:
    """校验令牌签名与过期时间；任何畸形输入一律 False，不抛异常。"""
    if not token or not auth_config.login_password():
        return False
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded).decode("utf-8")
        payload, sig = raw.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(payload)):
            return False
        version, exp_text = payload.split(".", 1)
        return version == "v1" and int(exp_text) > int(time.time())
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return False


# ---- 中间件判定（纯函数，便于独立断言） ----

def needs_session(path: str) -> bool:
    """该请求路径是否需要登录会话；未配口令或 ``/api/auth/`` 公开端点返回 False。

    用前缀判断而非枚举白名单：``/api/auth/`` 下全是公开端点（status/login），
    以后新增 auth 端点不用同步改这份清单。与前端 ``shouldAttachToken`` 的
    ``/api/auth/`` 前缀规则保持同构，两端只看同一约定。
    """
    if not auth_config.login_password():
        return False
    return path.startswith("/api/") and not path.startswith("/api/auth/")


# ---- 端点 ----

@router.get("/status", response_model=StatusOut)
def auth_status() -> StatusOut:
    """公开：下发是否需要登录，前端据此决定跳不跳登录页。"""
    return StatusOut(
        login_required=bool(auth_config.login_password()),
        ttl_seconds=auth_config.session_ttl_seconds(),
    )


@router.post("/login", response_model=LoginOut)
def auth_login(body: LoginIn) -> LoginOut:
    """校验口令并签发会话令牌；未配口令 503、口令错 401。"""
    expected = auth_config.login_password()
    if not expected:
        raise HTTPException(status_code=503, detail="服务端未配置登录口令，登录功能未启用")
    if not hmac.compare_digest(body.password, expected):
        raise HTTPException(status_code=401, detail="访问口令不正确")
    token, exp, ttl = issue_token()
    return LoginOut(token=token, expires_at=exp, ttl_seconds=ttl)


class SessionMiddleware(BaseHTTPMiddleware):
    """整站登录门中间件：未登录访问数据 API 一律 401 JSON（带会话过期标记头）。"""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Any]]
    ) -> Any:
        if not needs_session(request.url.path):
            return await call_next(request)
        if not token_valid(request.headers.get(SESSION_HEADER)):
            return JSONResponse(
                status_code=401,
                content={"detail": "登录已失效或未登录，请输入访问口令"},
                headers={SESSION_EXPIRED_HEADER: "1"},
            )
        return await call_next(request)
