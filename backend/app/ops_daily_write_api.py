# -*- coding: utf-8 -*-
"""店铺运营数据**写库** API（ADR-0022）：一次密码 + 原子列增删改 + 全局变更号。

与只读的 ``ops_daily_api.py`` **分开注册**（ADR-0021 的写库边界）：本文件会写
``ops_*`` 表，纯查询端点一个都不放这里，便于一眼看清「哪些端点会写库」。

端点：
  POST   /api/ops-daily/auth              密码换短期签名令牌
  GET    /api/ops-daily/revision         全局变更号（多端同步轮询，公开）
  POST   /api/ops-daily/rows             新增一行
  PUT    /api/ops-daily/rows/{row_id}    修改原子指标
  DELETE /api/ops-daily/rows/{row_id}    删除一行并写墓碑

设计要点：
- 所有写**只复用** ``ops_daily.insert_row`` / ``update_row`` / ``delete_row``，
  ⛔ 绝不写裸 ``UPDATE ops_shop_daily SET ...``：这三个函数自动置 ``is_manual=1``
  并登记删除墓碑，绕过它们会让人工修订被下次导入悄悄覆盖。
- ``metrics`` 只接受 ``ATOMIC_KEYS`` 白名单；5 个派生指标是 ``SUM/SUM`` 现算、
  不落库，写入既无意义又会被下次查询覆盖。
- 并发用**全局变更号乐观锁**：写请求带 ``base_revision``（前端打开弹层时
  ``/data`` 下发的号），服务端比对当前 ``MAX(id)``，不等即 409。全局粒度、
  偏保守，但零表结构改动；跨进程靠 SQLite 写锁兜底。
- 进程内 ``_WRITE_LOCK`` 串行化「检查 revision → 业务写 → 写日志」，
  避免同一进程两个请求同时通过检查。

⚠️ 安全边界：服务是单端口 HTTP、无 TLS，密码与令牌在网络上明文传输。
内网 / 本机可接受，**公网暴露等于无防护**。代码里没有任何默认密码。
密码来源（优先级从高到低）：环境变量 ``JD_OPS_WRITE_PASSWORD``
→ 仓库根 ``.env`` 文件（已 gitignore、异地部署需重新设置）→ None。
三者都没有时所有写端点返回 503，⛔ 不放行。
令牌有效期 ``JD_OPS_TOKEN_TTL`` 同样按「环境变量 → .env → 默认」读取，
默认 18000 秒（5 小时，2026-11-10 用户拍板）；两者都**每次请求现读**，
改配置文件下次请求即生效，⛔ 不在导入期缓存（托盘服务不热重载）。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from ..jobs import ops_daily

router = APIRouter(prefix="/api/ops-daily")

_PASSWORD_ENV = "JD_OPS_WRITE_PASSWORD"
_PASSWORD_FILE_ENV = "JD_OPS_PASSWORD_FILE"  # 可选：覆盖配置文件路径（测试 / 异地自定义）
_TTL_ENV = "JD_OPS_TOKEN_TTL"
_DEFAULT_TTL = 18000  # 5 小时：用户要求「验证一次管 5 小时不用重复输」；可用 .env / 环境变量覆盖
_MIN_TTL = 60
_TOKEN_HEADER = "X-Ops-Token"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# 仓库根 .env：已被 .gitignore 忽略，异地 clone 后天然缺失 ⇒ 写功能自动禁用。
# ⚠️ 绝不能放到 frontend/dist 或任何静态挂载目录下，否则能被 HTTP 直接下载。
_DEFAULT_PASSWORD_FILE = Path(__file__).resolve().parents[2] / ".env"

# 进程内串行锁：保证「revision 检查 → 业务写 → 日志」不被并发穿插。
# 跨进程（如与计划任务撞车）挡不住，交给 SQLite 自身写锁，与 ADR-0021 同口径。
_WRITE_LOCK = threading.Lock()


# ---- 认证 ----

def _password_file() -> Path:
    """返回本地密码配置文件路径；可用 ``JD_OPS_PASSWORD_FILE`` 覆盖。

    覆盖入口主要为验证脚本服务（把文件指向临时目录，⛔ 不碰仓库根真实 .env），
    异地部署也能用它把密码放到自己习惯的位置。
    """
    override = os.getenv(_PASSWORD_FILE_ENV, "").strip()
    return Path(override) if override else _DEFAULT_PASSWORD_FILE


def _env_file_value(key: str) -> str | None:
    """从本地 ``.env`` 读指定键；缺失、值为空返回 None。

    极简解析（只认 ``KEY=VALUE``，忽略注释与空行，支持成对单/双引号）：
    ⛔ 不引入 python-dotenv —— ``requirements.txt`` 是完整 freeze，不随意加依赖；
    我们只需要两个键，不值得引入一整个库。密码与令牌有效期共用此解析。
    """
    try:
        text = _password_file().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or name.strip() != key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        return value.strip() or None
    return None


def _password_from_file() -> str | None:
    """从本地 ``.env`` 读 ``JD_OPS_WRITE_PASSWORD``；键缺失或空值返回 None。"""
    return _env_file_value(_PASSWORD_ENV)


def _password() -> str | None:
    """读取写操作密码；未配置返回 None。

    优先级：**环境变量 > 本地 ``.env`` 文件 > None（禁用所有写端点）**。
    环境变量保留给容器 / CI / 临时预览；日常运维与异地部署用本地文件。

    ⚠️ 刻意**每次请求都读**，不在模块导入期缓存：改密码文件后**下次请求即生效**，
    不需要重启服务（比纯环境变量方案更省心）；改密码会让所有已签发令牌立即失效，
    因为签名密钥由密码派生。也避免「配置项写死在 sys.modules 里」的鬼打墙。
    """
    value = os.getenv(_PASSWORD_ENV, "").strip()
    if value:
        return value
    return _password_from_file()


def _ttl_seconds() -> int:
    """令牌有效期（秒），**每次签发令牌时**求值；默认 18000 秒 = 5 小时。

    优先级：环境变量 ``JD_OPS_TOKEN_TTL`` → 本地 ``.env`` 同名键 → 默认。
    与前一条密码规则一致：改 ``.env`` 后**下次签发**即按新值，无需重启服务。

    ⚠️ 不能在导入期写 ``int(os.getenv(...))``：环境变量是非数字时会在
    import 阶段抛 ValueError，导致**整个 FastAPI 服务起不来**（ai-rules 附录 A
    在 INVENTORY_KEEP_DAYS 上踩过同一个坑）。非法值直接跳过该来源继续往下找，
    而不是让整个服务 500。下限 ``_MIN_TTL`` 防止手滑填 0 变成永不过期。
    """
    for raw in (os.getenv(_TTL_ENV, "").strip(), _env_file_value(_TTL_ENV) or ""):
        if not raw:
            continue
        try:
            return max(_MIN_TTL, int(raw))
        except (TypeError, ValueError):
            continue
    return _DEFAULT_TTL


def _sign(payload: str) -> str:
    """用密码派生密钥给 payload 签 HMAC-SHA256。

    密钥含密码 ⇒ 改密码后所有已签发令牌立即失效，无需维护黑名单。
    """
    key = hashlib.sha256(
        ("jd-ops-daily-write|" + (_password() or "")).encode("utf-8")
    ).digest()
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _issue_token() -> tuple[str, int, int]:
    """签发 ``base64url(v1.<exp>.<sig>)``，返回 (令牌, 过期时间戳, 本次有效期秒数)。

    ⚠️ ``exp`` 与 ``ttl_seconds`` 必须来自**同一次** ``_ttl_seconds()`` 求值：
    配置是每次请求现读的，分两次读会出现「令牌实际 5 小时、响应却说 2 小时」
    这种自相矛盾，尤其用户正好在两次读取之间改了 .env。
    """
    ttl = _ttl_seconds()
    exp = int(time.time()) + ttl
    payload = f"v1.{exp}"
    raw = f"{payload}.{_sign(payload)}".encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return token, exp, ttl


def _token_valid(token: str | None) -> bool:
    """校验令牌签名与过期时间；任何畸形输入一律判 False，不抛异常。"""
    if not token or not _password():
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


def _require_write(token: str | None) -> None:
    """所有写端点的统一前置闸门：未配密码 503，令牌无效 401。"""
    if not _password():
        raise HTTPException(
            status_code=503,
            detail="服务端未配置写密码（仓库根 .env / 环境变量 JD_OPS_WRITE_PASSWORD），写操作已禁用",
        )
    if not _token_valid(token):
        raise HTTPException(
            status_code=401, detail="写权限校验失败或已过期，请重新输入密码"
        )


# ---- 请求 / 响应模型（新端点必写 response_model，ai-rules §3） ----

class AuthIn(BaseModel):
    """认证请求体。"""

    password: str


class AuthOut(BaseModel):
    """认证成功响应。"""

    token: str
    expires_at: int
    ttl_seconds: int


class RevisionOut(BaseModel):
    """全局变更号；``write_enabled`` 让前端决定是否显示编辑入口。"""

    revision: int
    write_enabled: bool


class RowCreateIn(BaseModel):
    """新增行请求体；``metrics`` 只允许 19 个原子指标键。"""

    date: str
    shop: str
    shop_type: str
    metrics: dict[str, Optional[float]] = Field(default_factory=dict)
    base_revision: int = Field(0, ge=0)


class RowUpdateIn(BaseModel):
    """修改行请求体；``metrics`` 里给 null 表示把该列置空。"""

    metrics: dict[str, Optional[float]] = Field(default_factory=dict)
    base_revision: int = Field(0, ge=0)


class WriteOut(BaseModel):
    """写操作统一响应：新的变更号供前端立即更新本地基准，避免自触发同步。"""

    ok: bool
    revision: int
    row_id: Optional[int] = None
    message: str = ""


# ---- 内部工具 ----

def _conn() -> sqlite3.Connection:
    """打开运营库连接；调用方负责关闭。"""
    return ops_daily.get_conn()


def _ensure_write_schema(conn: sqlite3.Connection) -> None:
    """首次写时幂等建表（含 ``ops_change_log``）。

    ⚠️ ``ensure_schema()`` 内部用 ``executescript``，会**隐式提交**当前事务，
    因此本函数必须在任何 ``with conn:`` 事务之外调用（ai-rules §1.2 /
    ops_daily.ensure_schema 的文档注释）。
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_change_log'"
    ).fetchone()
    if not exists:
        ops_daily.ensure_schema(conn)


def _validate_identity(date: str, shop: str, shop_type: str) -> None:
    """校验行身份；⛔ 不写死 self/pop —— 合法类型由 DDL 的 CHECK 决定。"""
    if not _DATE_RE.match(date):
        raise HTTPException(status_code=400, detail="date 必须是 YYYY-MM-DD")
    if not shop.strip():
        raise HTTPException(status_code=400, detail="shop 不能为空")
    if not shop_type.strip():
        raise HTTPException(status_code=400, detail="shop_type 不能为空")


def _validate_metrics(metrics: dict[str, Optional[float]]) -> dict[str, Optional[float]]:
    """只放行原子指标键，并拒绝 NaN / Infinity（SQLite 会存成非法数值）。"""
    unknown = sorted(set(metrics) - set(ops_daily.ATOMIC_KEYS))
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"只允许写入原子指标，非法键（含派生列）: {unknown}",
        )
    for key, value in metrics.items():
        if value is not None and not math.isfinite(float(value)):
            raise HTTPException(status_code=400, detail=f"{key} 不是有限数值")
    return metrics


def _check_revision(conn: sqlite3.Connection, base_revision: int) -> None:
    """全局乐观锁：期间任何一行被改过就拒绝本次提交（409），不静默覆盖。"""
    current = ops_daily.current_revision(conn)
    if current != base_revision:
        raise HTTPException(
            status_code=409,
            detail=(
                f"数据已被他人更新（当前变更号 {current}，提交基于 {base_revision}），"
                "请刷新后重试"
            ),
        )


def _row_key(date: str, shop: str, shop_type: str) -> str:
    """行身份字符串，与 ``ops_row_tombstone`` 的三元组语义一致。"""
    return f"{date}|{shop}|{shop_type}"


def _detail(action: str, metrics: dict[str, Any]) -> str:
    """变更摘要（审计用）；⛔ 绝不写入密码或令牌。"""
    return json.dumps(
        {"action": action, "metrics": metrics}, ensure_ascii=False, sort_keys=True
    )


# ---- 端点 ----

@router.post("/auth", response_model=AuthOut)
def authenticate(body: AuthIn) -> AuthOut:
    """用密码换短期签名令牌；每个浏览器会话只需调用一次。

    Raises:
        HTTPException: 未配置密码 503；密码错误 401。
    """
    configured = _password()
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="服务端未配置写密码（仓库根 .env / 环境变量 JD_OPS_WRITE_PASSWORD），写操作已禁用",
        )
    # compare_digest 对 str 只支持 ASCII；中文密码必须先编码成 bytes，否则抛 TypeError。
    if not hmac.compare_digest(
        body.password.encode("utf-8"), configured.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="密码错误")
    token, exp, ttl = _issue_token()
    return AuthOut(token=token, expires_at=exp, ttl_seconds=ttl)


@router.get("/revision", response_model=RevisionOut)
def get_revision() -> RevisionOut:
    """返回全局变更号，供前端轮询判断「别人改过没有」。

    公开（不设密码）：它只暴露一个整数，不泄露业务数据；前端据此在
    未配置密码时隐藏编辑入口，避免用户点了才被告知 503。
    """
    with closing(_conn()) as conn:
        return RevisionOut(
            revision=ops_daily.current_revision(conn),
            write_enabled=_password() is not None,
        )


@router.post("/rows", response_model=WriteOut)
def create_row(
    body: RowCreateIn,
    x_ops_token: Optional[str] = Header(None, alias=_TOKEN_HEADER),
) -> WriteOut:
    """人工新增一行（自动 ``is_manual=1``），并追加变更日志。

    Raises:
        HTTPException: 401 / 503 权限；400 参数或白名单；409 唯一键冲突或 revision 不等。
    """
    _require_write(x_ops_token)
    _validate_identity(body.date, body.shop, body.shop_type)
    metrics = _validate_metrics(body.metrics)
    key = _row_key(body.date, body.shop, body.shop_type)

    with _WRITE_LOCK:
        with closing(_conn()) as conn:
            _ensure_write_schema(conn)
            _check_revision(conn, body.base_revision)
            try:
                row_id = ops_daily.insert_row(
                    conn,
                    {
                        "date": body.date,
                        "shop": body.shop,
                        "shop_type": body.shop_type,
                        "metrics": metrics,
                    },
                )
            except sqlite3.IntegrityError as exc:
                raise HTTPException(
                    status_code=409, detail=f"该行已存在或店铺类型非法：{exc}"
                ) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            revision = ops_daily.log_change(conn, "insert", key, _detail("insert", metrics))

    return WriteOut(ok=True, revision=revision, row_id=row_id, message="已新增")


@router.put("/rows/{row_id}", response_model=WriteOut)
def update_row(
    row_id: int,
    body: RowUpdateIn,
    x_ops_token: Optional[str] = Header(None, alias=_TOKEN_HEADER),
) -> WriteOut:
    """修改一行的原子指标（自动 ``is_manual=1``），并追加变更日志。

    Raises:
        HTTPException: 401 / 503 权限；400 白名单；404 行不存在；409 revision 不等。
    """
    _require_write(x_ops_token)
    metrics = _validate_metrics(body.metrics)
    if not metrics:
        raise HTTPException(status_code=400, detail="没有需要修改的原子指标")

    with _WRITE_LOCK:
        with closing(_conn()) as conn:
            _ensure_write_schema(conn)
            _check_revision(conn, body.base_revision)
            try:
                row = ops_daily.get_row(conn, row_id)
            except sqlite3.Error as exc:
                raise HTTPException(
                    status_code=503, detail="运营数据表不可用，请先导入运营数据"
                ) from exc
            if row is None:
                raise HTTPException(status_code=404, detail="目标行不存在")
            try:
                updated = ops_daily.update_row(conn, row_id, metrics)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not updated:
                raise HTTPException(status_code=404, detail="目标行不存在")
            key = _row_key(row["date"], row["shop"], row["shop_type"])
            revision = ops_daily.log_change(conn, "update", key, _detail("update", metrics))

    return WriteOut(ok=True, revision=revision, row_id=row_id, message="已保存")


@router.delete("/rows/{row_id}", response_model=WriteOut)
def delete_row(
    row_id: int,
    base_revision: int = Query(0, ge=0),
    x_ops_token: Optional[str] = Header(None, alias=_TOKEN_HEADER),
) -> WriteOut:
    """删除一行并登记墓碑（防止下次导入复活），并追加变更日志。

    Raises:
        HTTPException: 401 / 503 权限；404 行不存在；409 revision 不等。
    """
    _require_write(x_ops_token)

    with _WRITE_LOCK:
        with closing(_conn()) as conn:
            _ensure_write_schema(conn)
            _check_revision(conn, base_revision)
            try:
                row = ops_daily.get_row(conn, row_id)
            except sqlite3.Error as exc:
                raise HTTPException(
                    status_code=503, detail="运营数据表不可用，请先导入运营数据"
                ) from exc
            if row is None:
                raise HTTPException(status_code=404, detail="目标行不存在")
            key = _row_key(row["date"], row["shop"], row["shop_type"])
            removed = ops_daily.delete_row(conn, row_id=row_id)
            if not removed:
                raise HTTPException(status_code=404, detail="目标行不存在")
            revision = ops_daily.log_change(
                conn, "delete", key, _detail("delete", {})
            )

    return WriteOut(ok=True, revision=revision, row_id=row_id, message="已删除")
