# -*- coding: utf-8 -*-
"""库存刷新端点的「真删」开关与删除概要字段（stdlib unittest + fastapi TestClient，零新依赖）。

运行：仓库根 `python -m unittest backend.tests.test_inventory_refresh -v`

被测接缝（公共 HTTP 接口）：
- `POST /api/inventory/refresh?apply=true` → 真删旧快照（源文件 + 入库行 + 哈希记录）；
- `POST /api/inventory/refresh`（不带 apply）→ 仍按 dry-run 口径，只出清单不动手；
- 两种模式都要在响应里给出**删除概要**（删了几份文件、删了多少行），供 UI 显示。

⚠️ **隔离前提**：本文件里的每个用例都在**临时源目录 + 临时库**上跑
（monkeypatch `jobdb.DB_PATH` / `config.INVENTORY_SOURCE_DIR` / 图片目录），
⛔ 绝不碰生产 `backend/app/data/app.db` 与 `ResourceData/库存数据表`。
删除动作是不可逆的，测试里也必须保证「删的是我自己造的临时文件」。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# 让本文件在任何工作目录下都能 import 到 backend 包
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.main import app  # noqa: E402

# 整站登录门（ADR-0035）绕过：真实 auth.json 配了口令会把 TestClient 请求挡成 401。
# 把 auth 配置指到**读不出内容的临时目录** ⇒ 登录门视为未配置、请求放行。
# ⛔ 不读也不改生产 auth.json。
_LOGIN_BYPASS = mock.patch.dict(
    os.environ,
    {"JD_AUTH_CONFIG_FILE": tempfile.gettempdir(), "JD_LOGIN_PASSWORD": ""},
)


def setUpModule() -> None:
    _LOGIN_BYPASS.start()


def tearDownModule() -> None:
    _LOGIN_BYPASS.stop()


# ============================== fixture ==============================


def _make_xlsx(path: Path, date: str, shop_label: str, rows: int = 3) -> None:
    """造一个最小可用的库存快照 xlsx（时间列 + SKU 列 + 一行数值列）。

    只造探测与门控真正会读到的列：探测读「时间」首行值；ETL 读「时间」「SKU」。
    """
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["时间", "SKU", "商品名称", "全国库存件数"])
    for i in range(rows):
        ws.append([date, f"10000000000{i}", f"{shop_label}商品{i}", 100 + i])
    wb.save(path)


class _RefreshBase(unittest.TestCase):
    """公共 fixture：临时源目录 + 临时库 + 一家店两份快照（旧 11-24 / 新 11-25）。"""

    def setUp(self):
        from backend.jobs import config
        from backend.jobs import db as jobdb

        self.tmp = Path(tempfile.mkdtemp(prefix="inv-refresh-test-"))
        self.src = self.tmp / "库存数据表"
        self.src.mkdir(parents=True, exist_ok=True)
        self.db_path = self.tmp / "app.db"

        # 造两份快照：同一家店，旧的一天 + 新的一天
        self.old_file = self.src / "2026-11-24家配自营库存明细.xlsx"
        self.new_file = self.src / "2026-11-25家配自营库存明细.xlsx"
        _make_xlsx(self.old_file, "2026-11-24", "家配")
        _make_xlsx(self.new_file, "2026-11-25", "家配")

        # 隔离：库、源目录、图片目录全部指向临时位置
        self._orig_db_path = jobdb.DB_PATH
        self._orig_src = config.INVENTORY_SOURCE_DIR
        self._orig_pic = config.INV_PIC_DIR
        self._orig_thumbs = config.INV_THUMBS_DIR
        self._orig_mode = config.INVENTORY_RETENTION_MODE
        jobdb.DB_PATH = self.db_path
        config.INVENTORY_SOURCE_DIR = self.src
        config.INV_PIC_DIR = self.tmp / "pics"
        config.INV_THUMBS_DIR = self.tmp / "thumbs"
        config.INVENTORY_RETENTION_MODE = "dry-run"

        # 先把两天都摄入库（绕过保留集），构造出「旧数据还在库里」的状态
        from backend.jobs import inventory as inventory_mod

        inventory_mod.ingest_inventory_to_db(root=self.src)

        self.client = TestClient(app)

    def tearDown(self):
        from backend.jobs import config
        from backend.jobs import db as jobdb

        jobdb.DB_PATH = self._orig_db_path
        config.INVENTORY_SOURCE_DIR = self._orig_src
        config.INV_PIC_DIR = self._orig_pic
        config.INV_THUMBS_DIR = self._orig_thumbs
        config.INVENTORY_RETENTION_MODE = self._orig_mode
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _dates_in_db(self) -> list[str]:
        """返回临时库里 inventory_daily 的全部日期（升序）。"""
        import sqlite3

        conn = sqlite3.connect(str(self.db_path))
        try:
            return [r[0] for r in conn.execute(
                "SELECT DISTINCT date FROM inventory_daily ORDER BY date")]
        finally:
            conn.close()


class TestApplyTrueDeletesOldSnapshot(_RefreshBase):
    """?apply=true：点按钮即真删旧快照（源文件 + 入库行 + 哈希记录）。"""

    def test_old_file_and_rows_are_deleted(self):
        resp = self.client.post("/api/inventory/refresh?apply=true")
        self.assertEqual(200, resp.status_code, resp.text)
        body = resp.json()

        self.assertEqual("on", body["retention_mode"], body)
        self.assertFalse(self.old_file.exists(), "旧快照源文件应被删除")
        self.assertTrue(self.new_file.exists(), "最新快照源文件必须保留")
        self.assertEqual(["2026-11-25"], self._dates_in_db(), "旧日期的行应从库里消失")

    def test_response_reports_deleted_summary(self):
        resp = self.client.post("/api/inventory/refresh?apply=true")
        self.assertEqual(200, resp.status_code, resp.text)
        body = resp.json()

        self.assertEqual(1, body["retention_deleted_files"], body)
        self.assertGreater(body["retention_deleted_rows"], 0, body)


class TestWithoutApplyStaysDryRun(_RefreshBase):
    """不带 apply：保持 dry-run 口径，只出清单不动手（API 层的安全默认）。"""

    def test_nothing_is_deleted(self):
        resp = self.client.post("/api/inventory/refresh")
        self.assertEqual(200, resp.status_code, resp.text)
        body = resp.json()

        self.assertEqual("dry-run", body["retention_mode"], body)
        self.assertTrue(self.old_file.exists(), "dry-run 不该删源文件")
        self.assertEqual(["2026-11-24", "2026-11-25"], self._dates_in_db(),
                         "dry-run 不该删库里的行")
        self.assertEqual(0, body["retention_deleted_files"], body)
        self.assertEqual(0, body["retention_deleted_rows"], body)


class TestApplyRespectsEnvGate(_RefreshBase):
    """双闸门（ADR-0028 决策 1）：真删 = 请求带 apply **且** 环境变量不是 off。"""

    def test_env_on_without_apply_does_not_delete(self):
        """环境变量 on 但请求没带 apply ⇒ 仍只出清单（curl 不会误删）。"""
        from backend.jobs import config

        config.INVENTORY_RETENTION_MODE = "on"
        resp = self.client.post("/api/inventory/refresh")
        self.assertEqual(200, resp.status_code, resp.text)
        body = resp.json()

        self.assertEqual("dry-run", body["retention_mode"], body)
        self.assertTrue(self.old_file.exists(), "没带 apply 不该删源文件")
        self.assertEqual(["2026-11-24", "2026-11-25"], self._dates_in_db())

    def test_env_off_with_apply_does_not_delete(self):
        """环境变量 off（运维显式关停）⇒ 即使带 apply 也不删（off 优先）。"""
        from backend.jobs import config

        config.INVENTORY_RETENTION_MODE = "off"
        resp = self.client.post("/api/inventory/refresh?apply=true")
        self.assertEqual(200, resp.status_code, resp.text)
        body = resp.json()

        # off ⇒ 整个淘汰步骤跳过（不探测、不删、不写报告），与批处理同口径
        self.assertEqual("off", body["retention_mode"], body)
        self.assertTrue(self.old_file.exists(), "off 优先，不该删源文件")
        self.assertEqual(["2026-11-24", "2026-11-25"], self._dates_in_db())

    def test_env_invalid_value_does_not_delete(self):
        """环境变量拼错（非法值）⇒ 安全侧不删。

        ⚠️ `inventory_retention.resolve_mode()` 把非法值回退成 dry-run，而
        dry-run 在本端点里是「允许真删的默认口径」——若直接用它的归一值判闸门，
        `onn` 这种拼错反而会**放行真删**。故闸门读**原始** env 值：非法值按
        最保守处理（跳过淘汰）。
        """
        from backend.jobs import config

        config.INVENTORY_RETENTION_MODE = "onn"
        resp = self.client.post("/api/inventory/refresh?apply=true")
        self.assertEqual(200, resp.status_code, resp.text)
        body = resp.json()

        self.assertEqual("off", body["retention_mode"], body)
        self.assertTrue(self.old_file.exists(), "非法 env 值不该删源文件")
        self.assertEqual(["2026-11-24", "2026-11-25"], self._dates_in_db())


if __name__ == "__main__":
    unittest.main()
