# -*- coding: utf-8 -*-
"""口令配置唯一事实来源：登录口令 + 后台写口令统一放仓库根 auth.json。

为什么抽一份：登录要一个口令、后台写数据也要一个口令，两处各配一份容易漂移，
故一份 auth.json 同时装四个键（登录口令 / 写口令 / 登录会话 TTL / 写令牌 TTL）。

优先级（高到低，每个键都支持同名环境变量覆盖，供容器 / CI / 临时预览用）：
  login_password           环境变量 JD_LOGIN_PASSWORD    > auth.json.login_password          > None
  write_password           环境变量 JD_OPS_WRITE_PASSWORD > auth.json.write_password           > None
  session_ttl_seconds      环境变量 JD_SESSION_TTL        > auth.json.session_ttl_seconds       > 18000
  write_token_ttl_seconds  环境变量 JD_OPS_TOKEN_TTL      > auth.json.write_token_ttl_seconds   > 18000

⚠️ 2026-11-28 拍板：写口令不再读 .env（旧 `JD_OPS_PASSWORD_FILE` 那套 KEY=VALUE
解析已删），口令 SSOT 收敛到本文件。两个 TTL 共用同一套容错（非数字跳过、下限 60），
session / write 只是环境变量名与 JSON 键名不同。

安全边界：单端口 HTTP 无 TLS，口令明文传输，仅限内网/本机；代码内无默认口令。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_DEFAULT_CONFIG_FILE = Path(__file__).resolve().parents[2] / "auth.json"
_CONFIG_FILE_ENV = "JD_AUTH_CONFIG_FILE"
_LOGIN_ENV = "JD_LOGIN_PASSWORD"
_WRITE_ENV = "JD_OPS_WRITE_PASSWORD"
_SESSION_TTL_ENV = "JD_SESSION_TTL"
_WRITE_TTL_ENV = "JD_OPS_TOKEN_TTL"
_DEFAULT_TTL = 18000  # 5 小时
_MIN_TTL = 60


def config_path() -> Path:
    """返回口令配置文件路径；可用环境变量覆盖（测试指向临时文件，不碰真实配置）。"""
    override = os.getenv(_CONFIG_FILE_ENV, "").strip()
    return Path(override) if override else _DEFAULT_CONFIG_FILE


def read_config() -> dict[str, object]:
    """每次调用现读 auth.json；文件缺失/非法 JSON 一律当空配置，不抛异常。

    不缓存是刻意的：改口令文件后下次请求即生效（托盘服务不热重载）。
    """
    try:
        text = config_path().read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _string_key(key: str) -> str | None:
    """读字符串键；空串/非字符串返回 None。"""
    value = read_config().get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _password(env_name: str, key: str) -> str | None:
    """口令通用读取：环境变量优先，其次 auth.json 同名键；未配置返回 None。"""
    return os.getenv(env_name, "").strip() or _string_key(key)


def login_password() -> str | None:
    """登录口令；未配置返回 None（整站登录门关闭）。"""
    return _password(_LOGIN_ENV, "login_password")


def write_password() -> str | None:
    """后台写口令；未配置返回 None（所有写端点 503）。"""
    return _password(_WRITE_ENV, "write_password")


def _ttl(env_name: str, key: str) -> int:
    """TTL 通用读取：环境变量 > auth.json 同名键 > 默认；非法值跳过、下限 60。

    ⚠️ 不在导入期 ``int(os.getenv(...))``：环境变量非数字会在 import 阶段抛
    ValueError 搞挂整个 FastAPI 服务，故逐个容错跳过。
    """
    raw_values = (os.getenv(env_name, "").strip(), read_config().get(key))
    for raw in raw_values:
        if raw is None or raw == "":
            continue
        try:
            return max(_MIN_TTL, int(raw))
        except (TypeError, ValueError):
            continue
    return _DEFAULT_TTL


def session_ttl_seconds() -> int:
    """登录会话令牌有效期（秒）。"""
    return _ttl(_SESSION_TTL_ENV, "session_ttl_seconds")


def write_token_ttl_seconds() -> int:
    """后台写令牌有效期（秒）。"""
    return _ttl(_WRITE_TTL_ENV, "write_token_ttl_seconds")
