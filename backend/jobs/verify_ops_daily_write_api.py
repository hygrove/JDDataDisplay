# -*- coding: utf-8 -*-
"""验证运营数据写库 API（ADR-0022）：独立 ``__main__`` 入口，⛔ 不用 pytest。

运行（**必须从仓库根**以 -m 形式跑，直接跑文件路径会 ModuleNotFoundError）：
    python -m backend.jobs.verify_ops_daily_write_api

隔离：脚本在自己进程里把 ``JD_DATA_DIR`` / ``JD_DB_PATH`` 指向临时目录，
用 ``TestClient(app)`` 真发请求（ai-rules §3：include_router 在 app.routes 里是
_IncludedRouter 条目，按 r.path 数路由会得到 0），全程不碰生产库。
环境变量在 import backend.* **之前**设置——``config.DB_PATH`` 是导入期常量，
进程起来后再改环境变量无效（这是本脚本最容易踩的坑）。

覆盖：密码 / 令牌 / 过期 / 未配置禁用、本地 .env 密码读取（改文件即时生效）、
令牌有效期 5 小时默认与 .env 可配（环境变量优先 / 非法值容错 / 60 秒下限）、
原子列白名单、派生列拒绝、人工修订标记、删除墓碑、revision 单调递增与
乐观锁 409、受保护表指纹、/data 下发 id 与 revision、response_model 与 OpenAPI。
"""
from __future__ import annotations

import base64
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

# ⚠️ 必须在任何 backend.* 导入之前完成：config.py 在导入期就把这些值定死了。
_TMP_DIR = tempfile.mkdtemp(prefix="jd-ops-write-verify-")
os.environ["JD_DATA_DIR"] = _TMP_DIR
os.environ["JD_DB_PATH"] = os.path.join(_TMP_DIR, "app.db")
# ⚠️ 仅本脚本临时库用的**假密码**（含中文，专门验证 compare_digest 必须先编码成
#    bytes 的坑），不是任何真实凭证。生产密码来自仓库根 .env（本地、不入仓），
#    环境变量同名键可覆盖；本脚本刻意两者都用临时值，全程不碰真实凭证。
os.environ["JD_OPS_WRITE_PASSWORD"] = "TEST_ONLY_NOT_A_SECRET_中文-123"
os.environ["JD_OPS_TOKEN_TTL"] = "7200"
# 本地密码配置文件的测试副本放临时目录：⛔ 断言全程不碰仓库根真实 .env。
os.environ["JD_OPS_PASSWORD_FILE"] = os.path.join(_TMP_DIR, "ops-test.env")

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.main import app  # noqa: E402
from backend.app import ops_daily_write_api as write_api  # noqa: E402
from backend.jobs import config, ops_daily  # noqa: E402

PASS = 0
FAIL = 0


def check(condition: bool, label: str) -> None:
    """累加断言；失败打印标签但不中断，最后统一 sys.exit(1)。"""
    global PASS, FAIL
    if condition:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL  {label}")


def eq(actual, expected, label: str) -> None:
    """相等断言，失败时同时打印期望与实际。"""
    global PASS, FAIL
    if actual == expected:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL  {label}\n      期望 {expected!r}\n      实际 {actual!r}")


def main() -> int:
    """跑完全部断言，返回进程退出码。"""
    db_path = Path(config.DB_PATH)
    eq(str(db_path.parent), _TMP_DIR, "测试库确实落在临时目录（没碰生产库）")

    # ---- 造样本：3 行真实数据 + 一张受保护表，让指纹断言「有牙齿」 ----
    conn = ops_daily.get_conn(db_path)
    ops_daily.ensure_schema(conn)
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS daily_detail (shop TEXT, date TEXT, spu TEXT, v REAL);"
        "INSERT INTO daily_detail VALUES ('哨兵店', '2026-10-01', 'SPU-X', 1.0);"
    )
    conn.commit()
    sample_ids = [
        ops_daily.insert_row(
            conn,
            {
                "date": "2026-10-01",
                "shop": "验证店A",
                "shop_type": "self",
                "metrics": {"sales_amount": 1000.0, "visitors": 100.0, "buyers": 10.0},
            },
        ),
        ops_daily.insert_row(
            conn,
            {
                "date": "2026-10-01",
                "shop": "验证店B",
                "shop_type": "pop",
                "metrics": {"sales_amount": 500.0},
            },
        ),
    ]
    eq(len(sample_ids), 2, "造了 2 行样本")
    eq(ops_daily.current_revision(conn), 0, "造样本不写变更日志，初始变更号为 0")
    protected_before = ops_daily.protected_fingerprint(conn)
    conn.close()

    client = TestClient(app)

    # ---- 1. /revision：公开、返回变更号与写开关 ----
    r = client.get("/api/ops-daily/revision")
    eq(r.status_code, 200, "GET /revision 返回 200")
    eq(r.json(), {"revision": 0, "write_enabled": True}, "/revision 初始值正确")

    # ---- 2. 认证：错误密码 / 正确密码 / 中文密码 ----
    r = client.post("/api/ops-daily/auth", json={"password": "错的"})
    eq(r.status_code, 401, "错误密码 401")
    r = client.post("/api/ops-daily/auth", json={"password": os.environ["JD_OPS_WRITE_PASSWORD"]})
    eq(r.status_code, 200, "正确密码 200")
    auth = r.json()
    check(bool(auth.get("token")), "认证返回非空 token")
    check(auth.get("expires_at", 0) > int(time.time()), "token 过期时间在未来")
    eq(auth.get("ttl_seconds"), 7200, "TTL 取自环境变量")
    token = auth["token"]
    headers = {"X-Ops-Token": token}

    # ---- 3. 写端点鉴权闸门 ----
    payload = {
        "date": "2026-10-03",
        "shop": "验证店C",
        "shop_type": "self",
        "metrics": {"sales_amount": 777.0},
        "base_revision": 0,
    }
    eq(client.post("/api/ops-daily/rows", json=payload).status_code, 401, "无 token 401")
    eq(
        client.post("/api/ops-daily/rows", json=payload, headers={"X-Ops-Token": "garbage"}).status_code,
        401,
        "畸形 token 401",
    )
    # 手工签一个已过期的 token（仍用真实密钥，确保只因过期被拒）
    expired_payload = f"v1.{int(time.time()) - 10}"
    expired_raw = f"{expired_payload}.{write_api._sign(expired_payload)}".encode("utf-8")
    expired_token = base64.urlsafe_b64encode(expired_raw).decode("ascii").rstrip("=")
    eq(
        client.post("/api/ops-daily/rows", json=payload, headers={"X-Ops-Token": expired_token}).status_code,
        401,
        "过期 token 401",
    )

    # ---- 4. 新增：人工标记 + revision 递增 ----
    r = client.post("/api/ops-daily/rows", json=payload, headers=headers)
    eq(r.status_code, 200, "新增 200")
    created = r.json()
    eq(created.get("ok"), True, "新增 ok=True")
    eq(created.get("revision"), 1, "新增后变更号 = 1")
    new_id = created.get("row_id")
    check(isinstance(new_id, int) and new_id > 0, "新增返回主键 id")

    c = ops_daily.get_conn(db_path)
    row = ops_daily.get_row(c, new_id)
    eq(row["is_manual"], 1, "新增行自动 is_manual=1（不被导入覆盖）")
    eq(row["source_file"], "manual", "新增行来源标记 manual")
    eq(row["sales_amount"], 777.0, "新增值确实落库")
    c.close()

    # ---- 5. /data 下发 id 与 revision ----
    r = client.get("/api/ops-daily/data?from=2026-10-01&to=2026-10-31")
    eq(r.status_code, 200, "GET /data 200")
    data = r.json()
    eq(data.get("revision"), 1, "/data 下发当前变更号")
    eq(data.get("total"), 3, "/data 可见 3 行（含新增）")
    ids = [x.get("id") for x in data.get("rows", [])]
    check(all(isinstance(i, int) for i in ids), "/data 每行都带整数 id")
    check(new_id in ids, "/data 里能找到刚新增的行")
    check(len(data["rows"][0]["values"]) == 24, "行 values 仍是 24 项（19 原子 + 5 派生）")

    # ---- 6. 修改原子列：白名单 / 人工标记 / revision ----
    r = client.put(
        f"/api/ops-daily/rows/{new_id}",
        json={"metrics": {"sales_amount": 999.0, "visitors": None}, "base_revision": 1},
        headers=headers,
    )
    eq(r.status_code, 200, "修改 200")
    eq(r.json().get("revision"), 2, "修改后变更号 = 2")
    c = ops_daily.get_conn(db_path)
    row = ops_daily.get_row(c, new_id)
    eq(row["sales_amount"], 999.0, "原子列已改")
    eq(row["visitors"], None, "给 null 的原子列置空（NULL 与 0 分离）")
    eq(row["is_manual"], 1, "修改行保持 is_manual=1")
    c.close()

    # ---- 7. 派生列 / 未知列 / 非有限数一律拒绝 ----
    for bad, label in (
        ({"roi": 1.0}, "派生列 roi 被拒"),
        ({"conversion_rate": 0.5}, "派生列 conversion_rate 被拒"),
        ({"not_a_column": 1.0}, "未知列被拒"),
    ):
        r = client.put(
            f"/api/ops-daily/rows/{new_id}",
            json={"metrics": bad, "base_revision": 2},
            headers=headers,
        )
        eq(r.status_code, 400, label)
    r = client.put(
        f"/api/ops-daily/rows/{new_id}",
        json={"metrics": {}, "base_revision": 2},
        headers=headers,
    )
    eq(r.status_code, 400, "空 metrics 被拒")
    check(
        client.put(
            f"/api/ops-daily/rows/{new_id}",
            content='{"metrics":{"sales_amount":1e400},"base_revision":2}',
            headers={**headers, "Content-Type": "application/json"},
        ).status_code in (400, 422),
        "非有限数（Infinity）被拒",
    )

    # ---- 8. 乐观锁：过期 base_revision → 409，且不改数据 ----
    r = client.put(
        f"/api/ops-daily/rows/{new_id}",
        json={"metrics": {"sales_amount": 11111.0}, "base_revision": 0},
        headers=headers,
    )
    eq(r.status_code, 409, "过期 revision 返回 409")
    check("已被他人更新" in r.text, "409 文案明确提示被他人更新")
    c = ops_daily.get_conn(db_path)
    eq(ops_daily.get_row(c, new_id)["sales_amount"], 999.0, "409 后数据未被改写")
    c.close()

    # ---- 9. 删除：行消失 + 墓碑 + revision ----
    r = client.delete(
        f"/api/ops-daily/rows/{new_id}?base_revision=2", headers=headers
    )
    eq(r.status_code, 200, "删除 200")
    eq(r.json().get("revision"), 3, "删除后变更号 = 3")
    c = ops_daily.get_conn(db_path)
    eq(ops_daily.get_row(c, new_id), None, "删除后行真的消失")
    tomb = c.execute(
        "SELECT * FROM ops_row_tombstone WHERE date=? AND shop=? AND shop_type=?",
        ("2026-10-03", "验证店C", "self"),
    ).fetchone()
    check(tomb is not None, "删除写了墓碑（下次导入不会复活）")
    # 变更日志：3 条、action 顺序、不含密码或令牌
    logs = ops_daily.change_log_rows(c, 10)
    eq([x["action"] for x in logs], ["delete", "update", "insert"], "日志 action 倒序为 delete/update/insert")
    check(all(token not in (x["detail"] or "") for x in logs), "日志不含 token")
    check(all(os.environ["JD_OPS_WRITE_PASSWORD"] not in (x["detail"] or "") for x in logs), "日志不含密码")
    eq(ops_daily.current_revision(c), 3, "变更号 = 日志 MAX(id)")
    c.close()

    # ---- 10. 冲突与边界 ----
    dup = {**payload, "base_revision": 3}
    eq(client.post("/api/ops-daily/rows", json=dup, headers=headers).status_code, 200, "删后可重新新增同 key")
    eq(
        client.post("/api/ops-daily/rows", json={**payload, "base_revision": 4}, headers=headers).status_code,
        409,
        "重复 key 返回 409（UNIQUE 约束）",
    )
    eq(
        client.put(
            "/api/ops-daily/rows/999999",
            json={"metrics": {"sales_amount": 1.0}, "base_revision": 4},
            headers=headers,
        ).status_code,
        404,
        "更新不存在的行 404",
    )
    eq(
        client.delete("/api/ops-daily/rows/999999?base_revision=4", headers=headers).status_code,
        404,
        "删除不存在的行 404",
    )
    eq(
        client.post(
            "/api/ops-daily/rows",
            json={**payload, "date": "2026/10/03", "base_revision": 4},
            headers=headers,
        ).status_code,
        400,
        "非法日期格式 400",
    )

    # ---- 11. 未配置密码 ⇒ 全部写禁用，且不静默放行 ----
    os.environ.pop("JD_OPS_WRITE_PASSWORD")
    eq(client.post("/api/ops-daily/auth", json={"password": "x"}).status_code, 503, "未配密码 auth 503")
    eq(client.post("/api/ops-daily/rows", json=payload).status_code, 503, "未配密码 新增 503")
    eq(
        client.put(
            f"/api/ops-daily/rows/{sample_ids[0]}",
            json={"metrics": {"sales_amount": 1.0}, "base_revision": 0},
            headers=headers,
        ).status_code,
        503,
        "未配密码 修改 503",
    )
    eq(
        client.get("/api/ops-daily/revision").json(),
        {"revision": 4, "write_enabled": False},
        "未配密码 /revision 明确 write_enabled=false",
    )
    os.environ["JD_OPS_WRITE_PASSWORD"] = "TEST_ONLY_NOT_A_SECRET_中文-123"

    # ---- 12. 只读接口仍然只读 + 受保护表零变化 ----
    c = ops_daily.get_conn(db_path)
    after = ops_daily.protected_fingerprint(c)
    eq(after, protected_before, "受保护表内容指纹零变化（daily_detail 等未被写）")
    c.close()

    # ---- 13. response_model 与 OpenAPI（新端点必写 response_model） ----
    spec = app.openapi()
    paths = spec.get("paths", {})
    for p in (
        "/api/ops-daily/auth",
        "/api/ops-daily/revision",
        "/api/ops-daily/rows",
        "/api/ops-daily/rows/{row_id}",
    ):
        check(p in paths, f"OpenAPI 含 {p}")
    for p, method in (
        ("/api/ops-daily/auth", "post"),
        ("/api/ops-daily/revision", "get"),
        ("/api/ops-daily/rows", "post"),
        ("/api/ops-daily/rows/{row_id}", "put"),
        ("/api/ops-daily/rows/{row_id}", "delete"),
    ):
        schema = (
            paths.get(p, {})
            .get(method, {})
            .get("responses", {})
            .get("200", {})
            .get("content", {})
            .get("application/json", {})
            .get("schema")
        )
        check(bool(schema), f"{method.upper()} {p} 的 200 响应有 schema（response_model 生效）")

    # ---- 14. 本地 .env 配置文件（2026-11-09 补记） ----
    # JD_OPS_PASSWORD_FILE 已在顶部指向临时目录，⛔ 全程不碰仓库根真实 .env。
    pw_file = write_api._password_file()
    eq(pw_file.parent, Path(_TMP_DIR), "测试密码文件在临时目录（没碰真实 .env）")
    pw_file.write_text(
        "# 本地配置\nJD_OPS_WRITE_PASSWORD='文件里的密码'\n", encoding="utf-8"
    )
    os.environ.pop("JD_OPS_WRITE_PASSWORD")
    eq(write_api._password(), "文件里的密码", "环境变量为空时从 .env 读密码（去掉成对引号）")
    eq(
        client.post("/api/ops-daily/auth", json={"password": "文件里的密码"}).status_code,
        200,
        "文件里的密码能换到令牌",
    )
    eq(
        client.get("/api/ops-daily/revision").json()["write_enabled"],
        True,
        "有文件密码时 /revision 报 write_enabled=true",
    )
    # 改文件即时生效，不需要重启服务
    pw_file.write_text("JD_OPS_WRITE_PASSWORD=新密码\n", encoding="utf-8")
    eq(write_api._password(), "新密码", "改文件后下次请求即生效（无需重启）")
    eq(
        client.post("/api/ops-daily/auth", json={"password": "文件里的密码"}).status_code,
        401,
        "改密码后旧密码立即失效",
    )
    # 文件缺失 ⇒ 禁用所有写端点
    pw_file.unlink()
    eq(write_api._password(), None, "文件缺失 ⇒ 无密码")
    eq(client.post("/api/ops-daily/rows", json=payload).status_code, 503, "文件缺失 ⇒ 写端点 503")
    eq(
        client.get("/api/ops-daily/revision").json()["write_enabled"],
        False,
        "文件缺失 ⇒ /revision 报 write_enabled=false",
    )
    # 环境变量优先级最高（容器 / CI 覆盖本地文件）
    os.environ["JD_OPS_WRITE_PASSWORD"] = "环境变量优先"
    pw_file.write_text("JD_OPS_WRITE_PASSWORD=文件值\n", encoding="utf-8")
    eq(write_api._password(), "环境变量优先", "环境变量优先于本地文件")
    # 注释行 / 空值都不算密码
    pw_file.write_text(
        "# JD_OPS_WRITE_PASSWORD=注释里的值\nJD_OPS_WRITE_PASSWORD=\n", encoding="utf-8"
    )
    os.environ.pop("JD_OPS_WRITE_PASSWORD")
    eq(write_api._password(), None, "注释行不算密码，空值也不算")
    os.environ["JD_OPS_WRITE_PASSWORD"] = "TEST_ONLY_NOT_A_SECRET_中文-123"

    # ---- 15. 令牌有效期 5 小时 + .env 可配（2026-11-10 用户拍板） ----
    # 与密码同一套优先级：环境变量 > 本地 .env > 默认；两者都每次请求现读。
    eq(write_api._DEFAULT_TTL, 18000, "默认令牌有效期 18000 秒 = 5 小时")
    eq(write_api._ttl_seconds(), 7200, "环境变量 JD_OPS_TOKEN_TTL 优先（脚本顶部设 7200）")

    os.environ.pop("JD_OPS_TOKEN_TTL")
    pw_file.write_text("JD_OPS_TOKEN_TTL=3600\n", encoding="utf-8")
    eq(write_api._ttl_seconds(), 3600, "环境变量未设时从 .env 读 TTL")
    auth_ttl = client.post(
        "/api/ops-daily/auth",
        json={"password": os.environ["JD_OPS_WRITE_PASSWORD"]},
    )
    eq(auth_ttl.status_code, 200, "文件 TTL 下认证仍成功")
    eq(auth_ttl.json()["ttl_seconds"], 3600, "/auth 回传文件里的 TTL")
    check(
        abs(
            auth_ttl.json()["expires_at"]
            - auth_ttl.json()["ttl_seconds"]
            - int(time.time())
        ) <= 2,
        "expires_at 与 ttl_seconds 来自同一次求值（响应不自相矛盾）",
    )

    pw_file.write_text("JD_OPS_TOKEN_TTL=18000\n", encoding="utf-8")
    eq(write_api._ttl_seconds(), 18000, "改 .env 的 TTL 下次求值即生效（无需重启）")
    pw_file.write_text("# JD_OPS_TOKEN_TTL=999\n", encoding="utf-8")
    eq(write_api._ttl_seconds(), 18000, "注释行不算 TTL，键缺失回退默认 5 小时")
    pw_file.write_text("JD_OPS_TOKEN_TTL=不是数字\n", encoding="utf-8")
    eq(write_api._ttl_seconds(), 18000, "非数字 TTL 回退默认，不让服务起不来")
    pw_file.write_text("JD_OPS_TOKEN_TTL=0\n", encoding="utf-8")
    eq(write_api._ttl_seconds(), 60, "TTL 下限 60 秒（防手滑填 0 变永不过期）")
    pw_file.write_text("JD_OPS_TOKEN_TTL=3600\n", encoding="utf-8")
    os.environ["JD_OPS_TOKEN_TTL"] = "不是数字"
    eq(write_api._ttl_seconds(), 3600, "非法环境变量被跳过，继续用文件值")
    os.environ["JD_OPS_TOKEN_TTL"] = "7200"
    eq(write_api._ttl_seconds(), 7200, "合法环境变量优先于文件")

    print(f"\n写库 API 断言：{PASS} 通过 / {FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)
    sys.exit(code)
