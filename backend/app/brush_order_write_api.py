# -*- coding: utf-8 -*-
"""刷单数据**写库** API：一次口令 + 新增整条记录 + 删除（墓碑）+ 撤销墓碑。

与只读的 ``brush_order_api.py`` **分开注册**（ADR-0021 的写库边界）：本文件会写
``brush_*`` 表，纯查询端点一个都不放这里，便于一眼看清「哪些端点会写库」。

端点：
  POST   /api/brush-order/auth                    口令换短期签名令牌
  POST   /api/brush-order/rows                     新增一条刷单记录（``is_manual=1``）
  DELETE /api/brush-order/rows/{row_id}            删除一行并登记墓碑
  DELETE /api/brush-order/tombstones/{order_no}    撤销墓碑（下一次导入恢复该行）

设计要点：
- **写逻辑全部在** ``brush_order.insert_row / delete_row / restore_tombstone``，
  本模块只做校验与鉴权（jobs 层因此仍可 CLI 直跑）。⛔ 在这里写裸 SQL：绕过
  jobs 就绕过了「``is_manual=1``」与「删除即登记墓碑」两道语义，手工记录会被
  20:15 夜链的下次导入静默冲掉。
- **口令体系复用、令牌受众独立**（2026-11-25 拍板）：读同一份 ``auth.json`` 的
  ``write_password`` 与 ``write_token_ttl_seconds``（环境变量可覆盖），但签名 payload
  前缀换成 ``"jd-brush-write|"``（ops 是 ``"jd-ops-daily-write|"``）⇒ 两边令牌互不可用。
  受众常量在本文件、``_password()/_ttl_seconds()`` 从 ops 借：⛔ 复制口令/TTL 解析——
  那套「非数字 TTL 不能让服务起不来 / 每次请求现读」的细节踩坑修过好几轮，
  抄一份就等于埋一份。
- **``order_no`` 是行身份**：格式 ``^\\d{6,20}$``；与现存行、墓碑集合分别查重，
  返回 422 且**逐字段**给错误（``detail.fields``），供弹层把红字落在对应输入框。
- **变更审计本次不做**（已拍板）：不引入 ops 的 ``revision`` 乐观锁——本模块是
  订单台账（只增、只删、不整表编辑），单人内网使用，冲突面几乎为零；删除有墓碑
  可追溯，手工行有 ``is_manual=1`` 标记。⚠️ 代价写明：两端同时编辑同一行是
  后写覆盖；真需要并发保护时按 ops 的 revision 模式补，⛔ 现在不留空壳字段。
- **受保护表指纹**（铁律 1）：每次写前后各拍一次，变化即 500 并明确告警。
  ⚠️ 诚实边界：jobs 的写函数自带事务、返回时已提交，这里**做不到回滚**——
  本端点只写 ``brush_*`` 表，指纹若变必是外部并发写入（如计划任务撞车），
  回滚反而会掩盖那次写入。所以定位是「把静默的数据真相破坏变成响亮的运维告警」，
  ⛔ 对外宣称能撤销。
- 口令来源：环境变量 ``JD_OPS_WRITE_PASSWORD`` → 仓库根 ``auth.json`` 的
  ``write_password`` → None。都没有时写端点一律 503，⛔ 静默放开；代码内**无默认密码**。

⚠️ 安全边界：单端口 HTTP 无 TLS，口令与令牌在网络上明文传输，内网/本机可接受，
公网暴露等于无防护。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import math
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date as _real_date
from typing import NoReturn, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from ..jobs import brush_order
from .ops_daily_write_api import (  # 同形状 + 同一套 auth_config 口令/TTL 读取，⛔ 复制解析逻辑
    AuthIn,
    AuthOut,
    _TOKEN_HEADER,
    _password,
    _ttl_seconds,
)

router = APIRouter(prefix="/api/brush-order")

# 令牌受众：与 ops 的唯一差异，也是「ops 令牌写不了刷单表」的全部机制
_AUDIENCE = "jd-brush-write|"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ORDER_NO_RE = re.compile(r"^\d{6,20}$")
# 进程内串行：避免两个请求同时通过「查重 → 插入」的竞态窗口。
# 跨进程（与 20:15 计划任务撞车）挡不住，交给 SQLite 自身写锁，与 ADR-0021 同口径。
_WRITE_LOCK = threading.Lock()


# ---- 请求 / 响应模型（新端点必写 response_model，ai-rules §3） ----

class BrushRowCreateIn(BaseModel):
    """新增一条刷单记录的请求体。

    Fields:
        order_no: 订单号，本模块的**行身份**（全局唯一）。
        date: ``YYYY-MM-DD``。
        shop: 店铺名。
        amount: 金额（本金）；None 表示源表未填，⛔ 用 0 代替。
        commission: 佣金；同上。
    """

    order_no: str
    date: str
    shop: str
    amount: Optional[float] = Field(None)
    commission: Optional[float] = Field(None)


class BrushWriteOut(BaseModel):
    """写操作统一响应。

    Fields:
        ok: 恒为 True（失败走 4xx/5xx）。
        row_id: 新增行的主键；删除/撤销墓碑时为 None。
        order_no: 本次操作涉及的订单号，供前端就地更新本地行集。
        message: 面向用户的简短结果文案。
    """

    ok: bool
    row_id: Optional[int] = None
    order_no: str = ""
    message: str = ""


class BrushWriteStatus(BaseModel):
    """``GET /write-status``：前端据此决定「新增/删除」按钮是否出现。

    Fields:
        write_enabled: 服务端是否配置了写口令；False 时所有写端点返回 503，
            前端应隐藏写入口而不是让用户点了才被告知不可用。
    """

    write_enabled: bool


# ---- 鉴权（受众独立，其余与 ops 同机制） ----

def _sign(payload: str) -> str:
    """用密码派生密钥给 payload 签 HMAC-SHA256；密钥带**刷单受众前缀**。

    与 ops 的 ``_sign`` 唯一差异就是 ``_AUDIENCE`` ⇒ 同一份密码、两套互不相通的
    令牌。改密码后两侧令牌同时失效（密钥由密码派生），无需维护黑名单。
    """
    key = hashlib.sha256(
        (_AUDIENCE + (_password() or "")).encode("utf-8")
    ).digest()
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _issue_token() -> tuple[str, int, int]:
    """签发 ``base64url(v1.<exp>.<sig>)``，返回 (令牌, 过期时间戳, 有效期秒数)。

    ``exp`` 与 ``ttl`` 取自**同一次** ``_ttl_seconds()``：配置是每次请求现读的，
    分两次读会出现「令牌实际 5 小时、响应却说 2 小时」的自相矛盾。
    """
    ttl = _ttl_seconds()
    exp = int(time.time()) + ttl
    payload = f"v1.{exp}"
    raw = f"{payload}.{_sign(payload)}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="), exp, ttl


def _token_valid(token: str | None) -> bool:
    """校验令牌签名与有效期；任何畸形输入一律 False，⛔ 抛异常给前端 500。"""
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
    """写端点的统一前置闸门：未配口令 503，令牌缺失/过期/串用 401。"""
    if not _password():
        raise HTTPException(
            status_code=503,
            detail="服务端未配置写密码（auth.json 的 write_password / 环境变量 JD_OPS_WRITE_PASSWORD），写操作已禁用",
        )
    if not _token_valid(token):
        raise HTTPException(
            status_code=401, detail="写权限校验失败或已过期，请重新输入密码"
        )


# ---- 内部工具 ----

def _conn() -> sqlite3.Connection:
    """打开刷单库连接；调用方负责关闭。"""
    return brush_order.get_conn()


def _ensure_write_schema(conn: sqlite3.Connection) -> None:
    """首次写时幂等建表。

    ⚠️ ``ensure_schema`` 内部用 ``executescript``，会**隐式 COMMIT**，必须在任何
    ``with conn:`` 事务之外调用（ai-rules §1.2）。
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='brush_order'"
    ).fetchone()
    if not exists:
        brush_order.ensure_schema(conn)


def _reject(fields: dict[str, str], message: str = "请修正表单中的红色提示") -> NoReturn:
    """以 422 + **逐字段**错误终止请求（前端把红字落到对应输入框）。

    结构刻意与 FastAPI 自带的 422 不同（这里是 ``{message, fields}``）：业务查重
    需要「订单号已被占用」这类人能读懂的话，⛔ 拼一句「失败」让用户猜。
    """
    raise HTTPException(status_code=422, detail={"message": message, "fields": fields})


def _validate_create(body: BrushRowCreateIn) -> dict[str, object]:
    """校验并归一化新增请求，返回可直接交给 ``insert_row`` 的 payload。

    Raises:
        HTTPException: 任一字段非法 ⇒ 422 逐字段；数值非有限 ⇒ 422。
    """
    fields: dict[str, str] = {}
    order_no = str(body.order_no or "").strip()
    if not order_no:
        fields["order_no"] = "订单号不能为空"
    elif not _ORDER_NO_RE.match(order_no):
        fields["order_no"] = "订单号必须是 6~20 位数字（去掉空格与科学计数法）"
    date = str(body.date or "").strip()
    if not date:
        fields["date"] = "日期不能为空"
    elif not _DATE_RE.match(date):
        fields["date"] = "日期必须是 YYYY-MM-DD"
    else:
        try:
            # 格式过了还要过「真实存在的一天」：SQLite 的 TEXT 日期列不会拦
            # 2026-02-30，写进去就是一行永远筛不到的假账。
            _real_date.fromisoformat(date)
        except ValueError:
            fields["date"] = "日期不是真实存在的一天"
    shop = str(body.shop or "").strip()
    if not shop:
        fields["shop"] = "店铺不能为空"
    for label, value in (("金额", body.amount), ("佣金", body.commission)):
        if value is not None and not math.isfinite(float(value)):
            fields["amount" if label == "金额" else "commission"] = f"{label}必须是有限数值"
    if fields:
        _reject(fields)
    return {"order_no": order_no, "date": date, "shop": shop,
            "amount": body.amount, "commission": body.commission}


def _check_order_free(conn: sqlite3.Connection, order_no: str) -> None:
    """订单号查重：与现存行、与删除墓碑分别给不同文案（修法不同，⛔ 合并成一句）。"""
    if brush_order.find_by_order_no(conn, order_no) is not None:
        _reject({"order_no": "该订单号已存在（同一条补单不重复记账）"},
                "订单号重复")
    tomb = conn.execute(
        "SELECT deleted_at FROM brush_row_tombstone WHERE order_no = ?", (order_no,)
    ).fetchone()
    if tomb is not None:
        _reject(
            {"order_no": f"该订单号已被删除并登记墓碑（{tomb['deleted_at']}）"},
            "请先在「已删除记录」里撤销墓碑，再新增",
        )


def _guard_fingerprint(conn: sqlite3.Connection) -> dict[str, Optional[str]]:
    """写前拍受保护表指纹（铁律 1 的前置状态断言）。"""
    return brush_order.protected_fingerprint(conn)


def _assert_fingerprint(before: dict[str, Optional[str]], conn: sqlite3.Connection) -> None:
    """写后核对：任一受保护表内容变化 ⇒ 500 + 明确指向并发摄入。

    ⚠️ 此刻 brush 行**已提交**，本函数不回滚（见模块 docstring 的诚实边界）：
    目的是把「daily_detail 少了」这类静默破坏变成运维可见的告警。
    """
    after = brush_order.protected_fingerprint(conn)
    if after != before:
        changed = sorted(k for k in after if after[k] != before.get(k))
        raise HTTPException(
            status_code=500,
            detail=("受保护表在写入期间发生变化：" + "、".join(changed)
                    + "。本次刷单写入已落库，请立即核对（多与计划任务并发有关）"),
        )


# ---- 端点 ----

@router.post("/auth", response_model=AuthOut)
def authenticate(body: AuthIn) -> AuthOut:
    """用写口令换短期签名令牌（**刷单受众**，与 ops 令牌互不通用）。

    Raises:
        HTTPException: 未配置口令 503；口令错误 401。
    """
    configured = _password()
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="服务端未配置写密码（auth.json 的 write_password / 环境变量 JD_OPS_WRITE_PASSWORD），写操作已禁用",
        )
    # compare_digest 对 str 只支持 ASCII，中文口令必须先编码成 bytes（ops 踩过）
    if not hmac.compare_digest(body.password.encode("utf-8"), configured.encode("utf-8")):
        raise HTTPException(status_code=401, detail="密码错误")
    token, exp, ttl = _issue_token()
    return AuthOut(token=token, expires_at=exp, ttl_seconds=ttl)


@router.get("/write-status", response_model=BrushWriteStatus)
def get_write_status() -> BrushWriteStatus:
    """公开返回「服务端是否配置了写口令」，供前端决定要不要显示写入口。

    不设令牌：它只暴露一个布尔值，不泄露任何业务数据。
    """
    return BrushWriteStatus(write_enabled=_password() is not None)


@router.post("/rows", response_model=BrushWriteOut)
def create_row(
    body: BrushRowCreateIn,
    x_ops_token: Optional[str] = Header(None, alias=_TOKEN_HEADER),
) -> BrushWriteOut:
    """人工新增一条刷单记录（自动 ``is_manual=1``，下次导入不覆盖）。

    Raises:
        HTTPException: 503 未配口令 / 表不可用；401 令牌无效；422 字段非法或订单号重复。
    """
    _require_write(x_ops_token)
    payload = _validate_create(body)
    with _WRITE_LOCK:
        with closing(_conn()) as conn:
            try:
                _ensure_write_schema(conn)
                _check_order_free(conn, str(payload["order_no"]))
                before = _guard_fingerprint(conn)
                row_id = brush_order.insert_row(conn, payload)
                _assert_fingerprint(before, conn)
            except sqlite3.Error as exc:
                raise HTTPException(
                    status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
                ) from exc
    return BrushWriteOut(
        ok=True, row_id=row_id, order_no=str(payload["order_no"]), message="已新增"
    )


@router.delete("/rows/{row_id}", response_model=BrushWriteOut)
def delete_row(
    row_id: int,
    x_ops_token: Optional[str] = Header(None, alias=_TOKEN_HEADER),
) -> BrushWriteOut:
    """删除一行并登记墓碑：下一次导入不会把它复活。

    Raises:
        HTTPException: 503 未配口令 / 表不可用；401 令牌无效；404 目标行不存在。
    """
    _require_write(x_ops_token)
    with _WRITE_LOCK:
        with closing(_conn()) as conn:
            try:
                _ensure_write_schema(conn)
                row = brush_order.get_row(conn, row_id)
                if row is None:
                    raise HTTPException(status_code=404, detail="目标记录不存在")
                order_no = str(row["order_no"])
                before = _guard_fingerprint(conn)
                brush_order.delete_row(conn, row_id=row_id)
                _assert_fingerprint(before, conn)
                tomb = conn.execute(
                    "SELECT 1 FROM brush_row_tombstone WHERE order_no = ?", (order_no,)
                ).fetchone()
            except sqlite3.Error as exc:
                raise HTTPException(
                    status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
                ) from exc
    if tomb is None:  # 理论上到不了：jobs 的 delete_row 与墓碑同一事务
        raise HTTPException(status_code=500, detail="删除已生效但墓碑登记失败，请重跑导入前人工核对")
    return BrushWriteOut(ok=True, row_id=row_id, order_no=order_no, message="已删除")


@router.delete("/tombstones/{order_no}", response_model=BrushWriteOut)
def restore_tombstone(
    order_no: str,
    x_ops_token: Optional[str] = Header(None, alias=_TOKEN_HEADER),
) -> BrushWriteOut:
    """撤销删除墓碑：**下一次导入**会把该订单号重新写回库（与 ops 同口径）。

    只清墓碑、不当场插数据行——恢复走 ``import_all`` 这条已被验证的幂等路径，
    ⛔ 在此复制一份「从源文件捞回来」的逻辑。

    Raises:
        HTTPException: 503 未配口令 / 表不可用；401 令牌无效；404 无此墓碑；
        422 订单号格式非法。
    """
    _require_write(x_ops_token)
    clean = str(order_no or "").strip()
    if not _ORDER_NO_RE.match(clean):
        _reject({"order_no": "订单号必须是 6~20 位数字"}, "订单号格式非法")
    with _WRITE_LOCK:
        with closing(_conn()) as conn:
            try:
                _ensure_write_schema(conn)
                exists = conn.execute(
                    "SELECT 1 FROM brush_row_tombstone WHERE order_no = ?", (clean,)
                ).fetchone()
                if exists is None:
                    raise HTTPException(status_code=404, detail="该订单号没有删除墓碑")
                before = _guard_fingerprint(conn)
                brush_order.restore_tombstone(conn, clean)
                _assert_fingerprint(before, conn)
            except sqlite3.Error as exc:
                raise HTTPException(
                    status_code=503, detail="刷单数据表不可用，请先导入刷单记录"
                ) from exc
    return BrushWriteOut(
        ok=True, order_no=clean, message="已撤销删除，下一次导入会恢复该记录"
    )
