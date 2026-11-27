# -*- coding: utf-8 -*-
"""工作区清理的纯判定测试：红线保护、年龄门槛、keep_newest、规则安全扫描。

运行：仓库根 `python -m unittest backend.tests.test_workspace_cleanup -v`

设计说明：全部用临时目录构造假树，**不碰真实项目**。被测的是 build_plan /
_is_protected / resolve_mode 这些纯逻辑；真删（execute / 回收站）涉及真实 I/O，
由人工 dry-run → on 流程覆盖。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.jobs import workspace_cleanup as wc  # noqa: E402


def _touch(p: Path, days_old: int = 0, mtime: float | None = None):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")
    if mtime is None:
        mtime = (datetime.now().timestamp() - days_old * 86400)
    os.utime(p, (mtime, mtime))
    return p


class ResolveModeTest(unittest.TestCase):
    def test_explicit_wins(self):
        self.assertEqual(wc.resolve_mode("on"), "on")
        self.assertEqual(wc.resolve_mode("off"), "off")
        self.assertEqual(wc.resolve_mode("dry-run"), "dry-run")

    def test_invalid_falls_back_to_dry_run(self):
        self.assertEqual(wc.resolve_mode("bogus"), "dry-run")


class ProtectedTest(unittest.TestCase):
    def test_red_lines_are_protected(self):
        for rel in ("ResourceData", "sample_data", ".venv", ".git", "frontend/dist",
                    "docs", ".workbuddy", ".env", "backend/app/data/app.db", "logs/tray.lock"):
            self.assertTrue(wc._is_protected(wc.ROOT / rel, wc.ROOT), rel)

    def test_scratch_and_backups_are_not_protected(self):
        self.assertFalse(wc._is_protected(wc.ROOT / ".scratch" / "ops-daily" / "edge-x", wc.ROOT))
        self.assertFalse(wc._is_protected(wc.ROOT / "backend" / "app" / "data" / "app.db.bak-1", wc.ROOT))
        self.assertFalse(wc._is_protected(wc.ROOT / "frontend" / "node_modules" / ".cache", wc.ROOT))


class BuildPlanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_edge_dir_matched_and_old_log_kept(self):
        edge = self.root / ".scratch" / "ops-daily" / "edge-profile"
        edge.mkdir(parents=True)
        _touch(edge / "Local State", days_old=10)
        log_old = _touch(self.root / "logs" / "server_20261101.log", days_old=10)
        _touch(self.root / "logs" / "server_20261126.log", days_old=0)

        selected, skipped = wc.build_plan(self.root, wc.FULL_RULES, datetime.now())
        rels = {str(i.path.relative_to(self.root)) for i in selected}
        self.assertIn(str(edge.relative_to(self.root)), rels)          # 目录规则命中
        self.assertIn(str(log_old.relative_to(self.root)), rels)       # 7 天前日志命中
        self.assertNotIn("logs/server_20261126.log", rels)             # 今天日志保留

    def test_keep_newest_one_backup(self):
        b1 = _touch(self.root / "backend" / "app" / "data" / "app.db.bak-1", days_old=30)
        b2 = _touch(self.root / "backend" / "app" / "data" / "app.db.bak-2", days_old=10)
        _touch(self.root / "backend" / "app" / "data" / "app.db.bak-3", days_old=1)

        selected, _ = wc.build_plan(self.root, [wc.MISC_RULES[-1]], datetime.now())
        rels = {str(i.path.relative_to(self.root)) for i in selected}
        self.assertIn(str(b1.relative_to(self.root)), rels)
        self.assertIn(str(b2.relative_to(self.root)), rels)
        self.assertNotIn("backend/app/data/app.db.bak-3", rels)        # 最新一份保留

    def test_protected_file_skipped_even_when_glob_matches(self):
        # 即便某条规则 glob 会扫到红线文件，也必须被拒（用宽规则 logs/* 直接测护栏）。
        trap = _touch(self.root / "logs" / "tray.lock", days_old=30)
        broad = wc.Rule("broad", "logs/*", "hard", 0)
        selected, skipped = wc.build_plan(self.root, [broad], datetime.now())
        self.assertNotIn(str(trap.relative_to(self.root)),
                         {str(i.path.relative_to(self.root)) for i in selected})
        self.assertTrue(any(p == trap for p, _ in skipped))


class RuleSafetyTest(unittest.TestCase):
    def test_no_rule_touches_node_modules_except_cache(self):
        for r in wc.FULL_RULES:
            if "node_modules" in r.pattern:
                self.assertEqual(r.pattern, "frontend/node_modules/.cache", r.key)

    def test_no_rule_pattern_enters_red_line_prefixes(self):
        for r in wc.FULL_RULES:
            self.assertFalse(r.pattern.startswith(("ResourceData", "sample_data",
                                                   ".venv", ".git", "frontend/dist",
                                                   "docs", ".workbuddy", ".env")), r.key)


if __name__ == "__main__":
    unittest.main()
