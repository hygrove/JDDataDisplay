# -*- coding: utf-8 -*-
"""AI 查询工具层测试：同源断言、参数容错、零写库静态扫描、数据概览。

运行：仓库根 `python -m unittest backend.tests.test_chat_tools -v`

设计说明：
- **同源断言**（工单 02 验收核心）：同一输入下，工具输出与公共 HTTP 端点
  同数字——证明接地层只是"包装"而不是"另写一份查询"（ADR-0016）。
  需要真实 DB：POP / 库存各自空库时对应测试 skip（不是失败）。
- **零写库静态扫描**：chat 三模块源码不出现任何 SQL 写动词——把
  "chat 只读"从人工纪律固化成可跑的检查（ai-rules 元规则：禁令能自动化就自动化）。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import chat_service as svc  # noqa: E402
from backend.app import chat_tools as ct  # noqa: E402
from backend.app.main import app  # noqa: E402

_CLIENT = TestClient(app)

# 整站登录门（ADR-0035）：本套件只验证只读查询工具，口令配置指向一个必然
# 读不出内容的路径（临时目录），让 TestClient 免登录。⛔ 不读也不改生产 auth.json。
_ENV_PATCH = mock.patch.dict(
    os.environ,
    {
        "JD_AUTH_CONFIG_FILE": tempfile.gettempdir(),
        "JD_LOGIN_PASSWORD": "",
    },
)


def setUpModule() -> None:  # noqa: N802 —— unittest 约定名
    _ENV_PATCH.start()


def tearDownModule() -> None:  # noqa: N802
    _ENV_PATCH.stop()


def _pop_ready() -> bool:
    """POP 库是否有数据（manifest 200 = 有；404 = 空库）。"""
    return _CLIENT.get("/api/manifest").status_code == 200


def _inv_ready() -> bool:
    """库存库是否有数据（meta 的 shops 非空 = 有）。"""
    try:
        return bool(_CLIENT.get("/api/inventory/meta").json().get("shops"))
    except Exception:  # noqa: BLE001
        return False


def _ops_ready() -> bool:
    """运营库是否有数据（meta 200 + data_from 非空 = 有）。"""
    try:
        resp = _CLIENT.get("/api/ops-daily/meta")
        return resp.status_code == 200 and bool(resp.json().get("data_from"))
    except Exception:  # noqa: BLE001
        return False


def _brush_ready() -> bool:
    """刷单库是否有数据（meta.total_rows > 0 = 有）。"""
    try:
        return bool(_CLIENT.get("/api/brush-order/meta").json().get("total_rows"))
    except Exception:  # noqa: BLE001
        return False


class TestExecuteToolBasics(unittest.TestCase):
    """execute_tool 的分发与容错（不需要 DB）。"""

    def test_unknown_tool(self):
        result = ct.execute_tool("drop_all_tables", {})
        self.assertIn("error", result)
        self.assertIn("未知工具", result["error"])
        # 错误信息里列出可用工具，模型下一轮能自我纠正
        self.assertIn("pop_rows", result["error"])

    def test_args_not_dict_treated_as_empty(self):
        result = ct.execute_tool("inventory_alerts", "not-a-dict")
        # 库存空库时是 error 结果；有库时是正常数据——两种都不该抛异常
        self.assertIsInstance(result, dict)

    def test_pop_spu_analysis_requires_spu(self):
        result = ct.execute_tool("pop_spu_analysis", {})
        self.assertIn("error", result)
        self.assertIn("spu", result["error"])

    def test_schema_names_match_handlers(self):
        """schema 声明的工具名与分发表一一对应（漂移 = 模型调到不存在的工具）。"""
        schema_names = {t["function"]["name"] for t in ct.TOOLS_SCHEMA}
        self.assertEqual(schema_names, set(ct._HANDLERS))
        # 14 = POP 销售 3 + 自营库存 4 + 运营 2 + 刷单 2 + POP 库存 3
        self.assertEqual(len(schema_names), 14)
        for name in (
            "ops_daily_summary", "ops_daily_rows",
            "brush_order_summary", "brush_order_rows",
            "pop_inventory_summary", "pop_inventory_rows", "pop_inventory_alerts",
        ):
            self.assertIn(name, schema_names)

    def test_round_floats_stable(self):
        self.assertEqual(ct._round_floats({"a": 1.23456, "b": [2.0, "x", None, True]}),
                         {"a": 1.23, "b": [2.0, "x", None, True]})

    def test_pop_interval_metrics_formula(self):
        """区间比率 = 先求和再相除（SSOT），分母为 0 时为 None。"""
        from backend.app.api import DayMetric
        from backend.jobs.models import MetricRecord

        days = [
            DayMetric(date="2026-10-01", metrics=MetricRecord(visitors=100, buyers=10, amount=500)),
            DayMetric(date="2026-10-02", metrics=MetricRecord(visitors=50, buyers=20, amount=700)),
        ]
        m = ct._pop_interval_metrics(days)
        self.assertEqual(m["visitors"], 150.0)
        self.assertEqual(m["buyers"], 30.0)
        # 转化率 = (10+20)/(100+50) = 0.2 —— 绝不是 (0.1+0.4)/2 = 0.25
        self.assertEqual(m["conversion_rate"], 0.2)
        # 客单价 = (500+700)/30
        self.assertEqual(m["avg_price"], round(1200 / 30, 4))
        # 无推广数据 → ROI 为 None（不是 0、不是异常）
        self.assertIsNone(m["roi"])


class TestQueriedRangeEcho(unittest.TestCase):
    """查询工具回显"实际查询区间"，模型每查一次都看得见口径。

    期望值取自独立真相来源（/api/manifest 的全区间），不与 chat_tools
    内部实现同义反复。
    """

    def _manifest_range(self) -> list[str]:
        mod = _CLIENT.get("/api/manifest").json()["modules"][0]
        return mod["date_range"]

    def test_pop_rows_echoes_full_range_when_dates_omitted(self):
        """漏传日期 = 全区间：回显必须让模型看见它查的是全区间。"""
        if not _pop_ready():
            self.skipTest("POP 库为空（未跑批处理），跳过回显断言")
        tool = ct.execute_tool("pop_rows", {"page_size": 1})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        rng = self._manifest_range()
        self.assertEqual(tool["queried_range"], [rng[0], rng[-1]])

    def test_pop_rows_echoes_explicit_range(self):
        """显式传日期：原样回显，模型可核对与自己意图一致。"""
        if not _pop_ready():
            self.skipTest("POP 库为空（未跑批处理），跳过回显断言")
        tool = ct.execute_tool(
            "pop_rows", {"start": "2026-10-01", "end": "2026-10-05", "page_size": 1}
        )
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        self.assertEqual(tool["queried_range"], ["2026-10-01", "2026-10-05"])

    def test_pop_module_summary_includes_queried_range(self):
        """汇总天然是全区间口径：显式告诉模型，别把它当"本月"用。"""
        if not _pop_ready():
            self.skipTest("POP 库为空（未跑批处理），跳过回显断言")
        tool = ct.execute_tool("pop_module_summary", {})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        rng = self._manifest_range()
        self.assertEqual(tool["queried_range"], [rng[0], rng[-1]])

    def test_pop_spu_analysis_echoes_queried_range(self):
        """单品分析同样回显实际区间（显式传参原样回显）。"""
        if not _pop_ready():
            self.skipTest("POP 库为空（未跑批处理），跳过回显断言")
        rows = _CLIENT.get(
            "/api/module/pop_spu_detail/rows", params={"page_size": 1}
        ).json()["rows"]
        if not rows:
            self.skipTest("无可用 SPU，跳过")
        tool = ct.execute_tool(
            "pop_spu_analysis",
            {"spu": rows[0]["spu"], "start": "2026-10-01", "end": "2026-10-05"},
        )
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        self.assertEqual(tool["queried_range"], ["2026-10-01", "2026-10-05"])


class TestZeroWriteScan(unittest.TestCase):
    """chat 链路零写库的静态检查（可自动化的禁令，ai-rules 元规则）。"""

    def test_chat_modules_contain_no_write_sql(self):
        pattern = re.compile(
            r"(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|DROP\s+TABLE|ALTER\s+TABLE)",
            re.IGNORECASE,
        )
        for name in ("chat_api.py", "chat_service.py", "chat_tools.py"):
            path = Path(_REPO_ROOT / "backend" / "app" / name)
            src = path.read_text(encoding="utf-8")
            hits = pattern.findall(src)
            self.assertEqual(hits, [], f"{name} 出现 SQL 写动词：{hits}")


class TestSameSource(unittest.TestCase):
    """同源断言：工具输出与公共端点同数字（需要真实 DB，空库 skip）。"""

    def test_pop_rows_matches_endpoint(self):
        if not _pop_ready():
            self.skipTest("POP 库为空（未跑批处理），跳过同源断言")
        tool = ct.execute_tool("pop_rows", {"sort_by": "amount", "page": 1, "page_size": 5})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        resp = _CLIENT.get(
            "/api/module/pop_spu_detail/rows",
            params={"sort_by": "amount", "page": 1, "page_size": 5},
        ).json()
        self.assertEqual(tool["total"], resp["total"])
        self.assertEqual(len(tool["rows"]), len(resp["rows"]))
        if resp["rows"]:
            # 排序口径一致：第一名是同一个 SPU
            self.assertEqual(tool["rows"][0]["spu"], resp["rows"][0]["spu"])
            # 金额区间合计一致（工具四舍五入到 2 位，容差 0.01）
            endpoint_amount = sum(
                (d["metrics"].get("amount") or 0) for d in resp["rows"][0]["days"]
            )
            self.assertAlmostEqual(
                tool["rows"][0]["metrics"]["amount"], endpoint_amount, delta=0.01
            )

    def test_inventory_summary_matches_endpoint(self):
        if not _inv_ready():
            self.skipTest("库存库为空，跳过同源断言")
        tool = ct.execute_tool("inventory_summary", {})
        resp = _CLIENT.get("/api/inventory/summary").json()
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        # 逐数值键对比（工具只做了四舍五入，不允许出现端点没有的数字）
        for key, value in resp.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.assertAlmostEqual(
                    tool[key], value, delta=0.01, msg=f"KPI {key} 与端点不一致"
                )

    def test_restock_matches_endpoint(self):
        if not _inv_ready():
            self.skipTest("库存库为空，跳过同源断言")
        tool = ct.execute_tool("inventory_restock", {})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        resp = _CLIENT.get("/api/inventory/restock").json()
        self.assertEqual(tool["row_count"], len(resp["rows"]))
        if resp["rows"]:
            first = resp["rows"][0]
            tool_first = tool["rows"][0]
            self.assertEqual(tool_first.get("sku"), first.get("sku"))
            self.assertEqual(tool_first.get("qty"), first.get("qty"))
            self.assertEqual(tool_first.get("city"), first.get("city"))

    def test_empty_db_tools_return_error_not_crash(self):
        """工具对"查不到"的响应是 error 结果字典，绝不抛异常。

        用一个必不存在的 SPU 触发端点 404 路径（不需要空库）。
        """
        result = ct.execute_tool("pop_spu_analysis", {"spu": "999999999999999999"})
        self.assertIn("error", result)  # 404 detail 被转成模型可读结果
        self.assertNotIn("daily", result)


class TestOpsDailyTools(unittest.TestCase):
    """运营工具：与 /api/ops-daily/* 同源（需要真实 DB，空库 skip）。"""

    def _meta(self) -> dict:
        resp = _CLIENT.get("/api/ops-daily/meta")
        if resp.status_code != 200 or not resp.json().get("data_from"):
            self.skipTest("运营库为空，跳过同源断言")
        return resp.json()

    @staticmethod
    def _latest_month_range(meta: dict) -> tuple[str, str]:
        end = meta["data_through"]
        return f"{end[:7]}-01", end

    def test_summary_matches_endpoint(self):
        meta = self._meta()
        start, end = self._latest_month_range(meta)
        tool = ct.execute_tool("ops_daily_summary", {"start": start, "end": end})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        resp = _CLIENT.get(
            "/api/ops-daily/data",
            params={"from": start, "to": end, "page": 1, "page_size": 1},
        ).json()
        self.assertEqual(tool["total_rows"], resp["total"])
        self.assertEqual(tool["day_count"], resp["day_count"])
        for key, value in resp["summary"].items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.assertAlmostEqual(
                    tool["summary"][key], value, delta=0.01, msg=f"指标 {key} 与端点不一致"
                )

    def test_ranking_matches_per_shop_endpoint(self):
        meta = self._meta()
        start, end = self._latest_month_range(meta)
        tool = ct.execute_tool(
            "ops_daily_summary",
            {"start": start, "end": end, "top_metric": "sales_amount"},
        )
        rows = tool["ranking"]["rows"]
        self.assertTrue(rows)
        values = [r["value"] for r in rows if r["value"] is not None]
        self.assertEqual(values, sorted(values, reverse=True), "排名未按指标倒序")
        top = rows[0]
        resp = _CLIENT.get(
            "/api/ops-daily/data",
            params={
                "from": start,
                "to": end,
                "shop": top["shop"],
                "page": 1,
                "page_size": 1,
            },
        ).json()
        self.assertAlmostEqual(top["value"], resp["summary"]["sales_amount"], delta=0.01)

    def test_rows_matches_endpoint_and_respects_page_size(self):
        """明细分页必须与端点逐行同源，且 page_size 真的生效。

        回归：直接调用端点函数时 ``all_rows`` 的 FastAPI Query 默认值是对象
        （真值），漏传会走全量导出分支、静默忽略 page_size。
        """
        meta = self._meta()
        start, end = self._latest_month_range(meta)
        tool = ct.execute_tool(
            "ops_daily_rows", {"start": start, "end": end, "page": 1, "page_size": 2}
        )
        self.assertEqual(tool["page_size"], 2)
        self.assertLessEqual(len(tool["rows"]), 2)
        resp = _CLIENT.get(
            "/api/ops-daily/data",
            params={"from": start, "to": end, "page": 1, "page_size": 2},
        ).json()
        self.assertEqual(tool["total"], resp["total"])
        self.assertEqual(
            [(r["date"], r["shop"]) for r in tool["rows"]],
            [(r["date"], r["shop"]) for r in resp["rows"]],
        )
        if resp["rows"]:
            for key, value in resp["rows"][0]["values"].items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.assertAlmostEqual(
                        tool["rows"][0]["values"][key], value, delta=0.01
                    )


class TestBrushOrderTools(unittest.TestCase):
    """刷单工具：与 /api/brush-order/* 同源（需要真实 DB，空库 skip）。"""

    def _meta(self) -> dict:
        resp = _CLIENT.get("/api/brush-order/meta")
        if resp.status_code != 200 or not resp.json().get("total_rows"):
            self.skipTest("刷单库为空，跳过同源断言")
        return resp.json()

    def test_summary_matches_endpoint(self):
        meta = self._meta()
        tool = ct.execute_tool("brush_order_summary", {})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        self.assertEqual(tool["queried_range"], [meta["date_from"], meta["data_through"]])
        resp = _CLIENT.get(
            "/api/brush-order/data",
            params={"start": meta["date_from"], "end": meta["data_through"]},
        ).json()
        self.assertEqual(tool["total_rows"], resp["total_rows"])
        for key, value in resp["kpi"].items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.assertAlmostEqual(tool["kpi"][key], value, delta=0.01)
        shops = _CLIENT.get(
            "/api/brush-order/shops",
            params={"start": meta["date_from"], "end": meta["data_through"]},
        ).json()
        self.assertEqual([s["shop"] for s in tool["by_shop"]], [s["shop"] for s in shops])

    def test_rows_matches_endpoint(self):
        self._meta()
        tool = ct.execute_tool("brush_order_rows", {"page_size": 20})
        if "error" in tool:
            self.skipTest(f"工具返回 error：{tool['error']}")
        resp = _CLIENT.get("/api/brush-order/data", params={"page_size": 20}).json()
        self.assertEqual(tool["page"], resp["page"])
        self.assertEqual(tool["page_size"], resp["page_size"])
        self.assertEqual(tool["page_start_index"], resp["page_start_index"])
        self.assertEqual(tool["total_rows"], resp["total_rows"])
        self.assertEqual(tool["total_pages"], resp["total_pages"])
        self.assertEqual(
            [g["key"] for g in tool["groups"]], [g["key"] for g in resp["groups"]]
        )
        if resp["groups"]:
            self.assertEqual(
                [r["order_no"] for r in tool["groups"][0]["rows"]],
                [r["order_no"] for r in resp["groups"][0]["rows"]],
            )


class TestPopInventoryTools(unittest.TestCase):
    """POP 库存工具：与 /api/inventory-pop/* 同源（空库时为零值口径）。"""

    def _meta(self) -> dict:
        resp = _CLIENT.get("/api/inventory-pop/meta")
        if resp.status_code != 200:
            self.skipTest("POP 库存端点不可用，跳过同源断言")
        return resp.json()

    def test_summary_matches_endpoint(self):
        self._meta()
        tool = ct.execute_tool("pop_inventory_summary", {})
        resp = _CLIENT.get("/api/inventory-pop/summary").json()
        for key, value in resp.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.assertAlmostEqual(tool[key], value, delta=0.01, msg=f"{key} 不一致")
        thresholds = _CLIENT.get("/api/inventory-pop/alerts/summary").json()
        self.assertEqual(
            tool["thresholds"],
            {c["city"]: c["threshold"] for c in thresholds["cities"]},
        )

    def test_rows_match_endpoint(self):
        self._meta()
        tool = ct.execute_tool("pop_inventory_rows", {"page_size": 5})
        resp = _CLIENT.get(
            "/api/inventory-pop/rows", params={"page_size": 5}
        ).json()
        self.assertEqual(tool["total"], resp["total"])
        self.assertEqual(tool["data_through"], resp["data_through"])
        self.assertEqual([r["sku"] for r in tool["rows"]], [r["sku"] for r in resp["rows"]])
        if resp["rows"]:
            self.assertEqual(len(tool["rows"][0]["cities"]), 7)
            self.assertAlmostEqual(
                tool["rows"][0]["total_stock"], resp["rows"][0]["total_stock"], delta=0.01
            )

    def test_alerts_match_matrix_and_thresholds(self):
        self._meta()
        tool = ct.execute_tool("pop_inventory_alerts", {})
        matrix = _CLIENT.get("/api/inventory-pop/matrix").json()
        thresholds = _CLIENT.get("/api/inventory-pop/alerts/summary").json()
        self.assertEqual(tool["sku_total"], matrix["total"])
        self.assertEqual(
            [c["city"] for c in tool["cities"]],
            [c["city"] for c in thresholds["cities"]],
        )
        for city in tool["cities"]:
            self.assertLessEqual(
                city["out_of_stock"] + city["below_threshold"], city["sku_count"]
            )


class TestOverviewAndPrompt(unittest.TestCase):
    """动态数据概览与系统提示词组装。"""

    def test_overview_always_returns_text(self):
        text = ct.build_data_overview()
        self.assertIsInstance(text, str)
        self.assertTrue(len(text) > 0)
        # 有库时含店铺/模块信息；空库时含"尚未摄入"——两种都是合法输出
        self.assertTrue(
            ("尚未摄入" in text) or ("POP" in text) or ("库存" in text)
            or ("运营" in text) or ("刷单" in text)
        )

    def test_system_prompt_contains_boundary_and_overview(self):
        prompt = svc.build_system_prompt()
        self.assertIn("数据边界", prompt)
        self.assertIn("数据概览", prompt)
        self.assertIn("查询工具", prompt)
        # 概览段落确实嵌进了模板
        self.assertIn(ct.build_data_overview().splitlines()[0], prompt)

    def test_system_prompt_contains_time_anchor_and_range_rule(self):
        """prompt 给模型"时钟"（今天+数据截止日）并要求回答标注统计区间。"""
        from datetime import date

        prompt = svc.build_system_prompt()
        # 时间锚点：今天日期必须出现，模型才能换算相对时间
        self.assertIn(date.today().isoformat(), prompt)
        self.assertIn("时间锚点", prompt)
        # 铁律：回答开头注明实际统计区间
        self.assertIn("统计区间", prompt)
        # 新数据集进入提示词：工具名与概念必须可被模型看到
        self.assertIn("店铺运营", prompt)
        self.assertIn("brush_order_summary", prompt)
        self.assertIn("pop_inventory_summary", prompt)
        if _pop_ready():
            # 数据截止日取自独立真相来源：全部模块 date_range 末日的最大值
            # （与 get_pop_data_end 的口径一致，多模块区间不齐时不误判）
            mods = _CLIENT.get("/api/manifest").json()["modules"]
            ends = [m["date_range"][-1] for m in mods if m.get("date_range")]
            self.assertIn(max(ends), prompt)
        if _ops_ready():
            ops_end = _CLIENT.get("/api/ops-daily/meta").json()["data_through"]
            self.assertIn(ops_end, prompt)
            # 指标字典随概览注入，模型不必先花一轮问字典
            self.assertIn("sales_amount=销售额", prompt)


class TestUpstreamMessageCap(unittest.TestCase):
    """回归：历史里的超长消息（如模型上轮写出的整份 HTML 报告）不得原样回传。

    DeepSeek 单条消息硬限 20000 字符；超限回传会让此后每轮请求都 422，
    对话永久卡死。截断只作用于请求体，本地历史与界面展示不受影响。
    """

    LONG = "x" * 25000

    def test_short_content_unchanged(self):
        self.assertEqual(svc._cap_message_content("hello"), "hello")

    def test_long_content_capped_under_upstream_limit(self):
        capped = svc._cap_message_content(self.LONG)
        # 含省略标记在内仍必须低于上游硬限 20000
        self.assertLessEqual(len(capped), 20000)
        self.assertLess(len(capped), len(self.LONG))
        self.assertTrue(capped.startswith("x" * 1000))

    def test_generate_chat_frames_caps_history_in_payload(self):
        if not svc.load_ai_config()["api_key"]:
            self.skipTest("未配置 DeepSeek Key，跳过请求组装断言")
        captured: list[dict] = []

        def fake_stream(payload):
            captured.append(payload)
            yield {"choices": [{"delta": {"content": "ok"}}]}

        original = svc.stream_chat_completion
        svc.stream_chat_completion = fake_stream
        try:
            msgs = [
                {"role": "user", "content": "出个报告"},
                {"role": "assistant", "content": self.LONG},
                {"role": "user", "content": "本月哪家店铺销售额最高"},
            ]
            frames = list(svc.generate_chat_frames(msgs, use_tools=False))
        finally:
            svc.stream_chat_completion = original
        self.assertTrue(any(f.startswith("data:") for f in frames))
        sent = captured[0]["messages"]  # [system, user, assistant(截断), user]
        self.assertLessEqual(len(sent[2]["content"]), 20000)
        # 本地历史不被截断污染（界面仍能看到完整报告）
        self.assertEqual(len(msgs[1]["content"]), len(self.LONG))


if __name__ == "__main__":
    unittest.main()
