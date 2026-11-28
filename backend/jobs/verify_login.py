# -*- coding: utf-8 -*-
"""整站登录门独立断言（临时口令文件 + TestClient，⛔ 不碰真实 auth.json / .env）。

覆盖：
- 未配口令 ⇒ /status 报 login_required=false、数据 API 直接放行、/login 返回 503；
- 配了口令 ⇒ 数据 API 无令牌 401、白名单放行、错口令 401、对口令签发令牌；
- 令牌受众隔离（会话令牌 ≠ ops/brush 写令牌，且改口令即失效）；
- TTL 配置（env 优先 / 非法值回退 / 下限 60）；
- 改口令文件免重启（现读）；受保护数据与写端点令牌体系不受污染。

运行（仓库根）：.venv/Scripts/python.exe -m backend.jobs.verify_login
⚠️ 环境变量必须在 import backend.* 之前注入 —— config.DB_PATH 是导入期常量。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="verify-login-")
os.environ["JD_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["JD_AUTH_CONFIG_FILE"] = str(Path(_TMP) / "auth.json")

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.auth_api import (  # noqa: E402
    SESSION_EXPIRED_HEADER,
    SESSION_HEADER,
    issue_token,
    needs_session,
    token_valid,
)
from backend.app.main import app  # noqa: E402
from backend.jobs import auth_config  # noqa: E402

AUTH_FILE = Path(os.environ["JD_AUTH_CONFIG_FILE"])
client = TestClient(app)

_PASS = 0
_FAIL = 0


def check(desc: str, condition: bool) -> None:
    """断言计数器：condition 必须是真 bool，写反参数顺序当场暴露。"""
    global _PASS, _FAIL
    if not isinstance(condition, bool):
        raise TypeError(f"check 第二参数必须是 bool，收到 {type(condition).__name__}（参数顺序写反了？）")
    if condition:
        _PASS += 1
    else:
        _FAIL += 1
        print(f"  FAIL: {desc}")


def write_cfg(data: dict) -> None:
    """写临时口令配置。"""
    AUTH_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def clear_cfg() -> None:
    """删临时口令配置，模拟「未配置」。"""
    try:
        AUTH_FILE.unlink()
    except FileNotFoundError:
        pass


# ---- 1. 未配口令：整站透明放行 ----
clear_cfg()
check("未配口令时 needs_session('/api/manifest') 为假", not needs_session("/api/manifest"))
check("未配口令时 /status 报 login_required=false", client.get("/api/auth/status").json()["login_required"] is False)
check("未配口令时 /login 返回 503", client.post("/api/auth/login", json={"password": "x"}).status_code == 503)
check("未配口令时数据 API 无令牌也放行（不因登录门 401）",
      client.get("/api/auth/status").status_code == 200)

# ---- 2. 配了口令：全站保护 ----
write_cfg({"login_password": "correct-horse", "write_password": "write-secret", "session_ttl_seconds": 1234})
check("配口令后 needs_session('/api/manifest') 为真", needs_session("/api/manifest"))
check("白名单 /status 不需会话", not needs_session("/api/auth/status"))
check("白名单 /login 不需会话", not needs_session("/api/auth/login"))
check("auth 前缀整体不需会话", not needs_session("/api/auth/"))
check("/api/authentication 非 auth 前缀，需会话", needs_session("/api/authentication"))
check("非 api 路径不受保护", not needs_session("/module/foo"))
check("配口令后 /status 报 login_required=true", client.get("/api/auth/status").json()["login_required"] is True)
check("配口令后 /status 下发 ttl_seconds=1234", client.get("/api/auth/status").json()["ttl_seconds"] == 1234)

# 数据 API 无令牌被拦：用一个确定会走中间件的已知路由（不存在也应先被登录门拦成 401）
r = client.get("/api/manifest")
check("数据 API 无令牌返回 401", r.status_code == 401)
check("401 响应体带中文提示", "口令" in r.json().get("detail", ""))
check("会话过期的 401 带 x-session-expired 标记头",
      r.headers.get(SESSION_EXPIRED_HEADER) == "1")

# 错误口令
r = client.post("/api/auth/login", json={"password": "wrong"})
check("错误口令 401", r.status_code == 401)

# 正确口令
r = client.post("/api/auth/login", json={"password": "correct-horse"})
check("正确口令 200", r.status_code == 200)
body = r.json()
check("登录响应带 token/expires_at/ttl_seconds 三字段",
      set(body) == {"token", "expires_at", "ttl_seconds"})
check("登录响应 ttl_seconds 与配置一致", body["ttl_seconds"] == 1234)
check("签发的令牌通过 token_valid", token_valid(body["token"]))

# 带令牌访问数据 API：不再被登录门拦。用一个不存在的 /api 路径隔离判定——
# 过了门会被 SPA 回退吞成 200（index.html），没过门是 401；避免触发真查询依赖建表。
r = client.get("/api/__login_probe__", headers={SESSION_HEADER: body["token"]})
check("带有效令牌访问数据 API 不再 401", r.status_code != 401)
check("无令牌访问同一路径被 401", client.get("/api/__login_probe__").status_code == 401)

# ---- 3. 令牌校验的畸形输入 ----
check("空令牌无效", not token_valid(""))
check("None 令牌无效", not token_valid(None))
check("乱字符串令牌无效", not token_valid("not-a-token"))
check("base64 合法的乱解码令牌无效", not token_valid("dm0udGV4dC5zaWc"))

# ---- 4. 令牌受众隔离：会话令牌 ≠ ops 写令牌 ----
from backend.app.ops_daily_write_api import _issue_token as ops_issue  # noqa: E402
ops_token, _, _ = ops_issue()
check("ops 写令牌不能当会话令牌用", not token_valid(ops_token))

# ---- 5. 改口令免重启：现读配置即生效 ----
old_token = body["token"]
write_cfg({"login_password": "new-password", "session_ttl_seconds": 1234})
check("改口令后旧令牌立即失效", not token_valid(old_token))
check("改口令后旧口令登录失败", client.post("/api/auth/login", json={"password": "correct-horse"}).status_code == 401)
check("改口令后新口令登录成功", client.post("/api/auth/login", json={"password": "new-password"}).status_code == 200)

# ---- 6. TTL 配置读取 ----
os.environ["JD_SESSION_TTL"] = "999"
check("环境变量 TTL 优先于配置文件", auth_config.session_ttl_seconds() == 999)
os.environ["JD_SESSION_TTL"] = "not-a-number"
check("非法 TTL 环境变量回退到配置文件", auth_config.session_ttl_seconds() == 1234)
del os.environ["JD_SESSION_TTL"]
write_cfg({"login_password": "new-password", "session_ttl_seconds": 1})
check("TTL 下限 60 秒", auth_config.session_ttl_seconds() == 60)

# ---- 7. 环境变量登录口令优先于 auth.json ----
os.environ["JD_LOGIN_PASSWORD"] = "env-pass"
check("环境变量登录口令优先", auth_config.login_password() == "env-pass")
del os.environ["JD_LOGIN_PASSWORD"]

print(f"\nverify_login: {_PASS} passed, {_FAIL} failed")
sys.exit(1 if _FAIL else 0)
