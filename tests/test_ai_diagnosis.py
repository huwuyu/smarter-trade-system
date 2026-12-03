"""ai_diagnosis 单元测试：JSON 修复、归一化、校验、闸门、降级，不联网。

运行：cd sts && .venv/bin/python -m unittest tests.test_ai_diagnosis -v
"""
from __future__ import annotations

import json
import sys
import unittest
from unittest import mock
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import ai_diagnosis as ad  # noqa: E402
from sts.strategy import pa_structure as pa  # noqa: E402


def make_df(closes, wick=0.004, seed=7):
    closes = np.asarray(closes, dtype=float)
    rng = np.random.default_rng(seed)
    n = len(closes)
    op = np.r_[closes[0], closes[:-1]]
    hi = np.maximum(op, closes) * (1 + wick * rng.random(n))
    lo = np.minimum(op, closes) * (1 - wick * rng.random(n))
    return pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=n, freq="B"),
        "开盘": op, "收盘": closes, "最高": hi, "最低": lo,
        "成交量": np.full(n, 1e6), "成交额": np.full(n, 1e8),
    })


SNAP = pa.snapshot(make_df([10 * 1.006 ** k for k in range(80)]), symbol="600000")


def good_diag(**kw):
    base = {
        "cycle_position": SNAP["regime"], "direction": "long", "always_in": "long",
        "confidence": 70, "market_phase": "stable", "climax_risk": "none",
        "key_signals": [{"bar": "K1", "what": "顺势", "evidence": "价格在 EMA20 上方"}],
        "structure_notes": "上行结构", "watch_points": ["跌破 MA20 视为转弱"],
        "gate_result": "proceed", "gate_reasons": ["结构清晰"],
    }
    base.update(kw)
    return base


class ExtractTest(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(ad.extract_json('{"a": 1}'), {"a": 1})

    def test_fenced_and_prose(self):
        text = '分析如下：\n```json\n{"a": 1, "b": 2}\n```\n以上。'
        self.assertEqual(ad.extract_json(text), {"a": 1, "b": 2})

    def test_trailing_comma(self):
        self.assertEqual(ad.extract_json('{"a": 1, "b": [1, 2,],}'), {"a": 1, "b": [1, 2]})

    def test_garbage(self):
        self.assertIsNone(ad.extract_json("我不知道"))

    def test_truncated(self):
        self.assertIsNone(ad.extract_json('{"a": 1, "b":'))


class NormalizeTest(unittest.TestCase):
    def test_synonyms(self):
        d, notes = ad.normalize_diagnosis(
            {"direction": "bullish", "always_in": "long_weak",
             "cycle_position": "紧通道", "gate_result": "放行",
             "market_phase": "稳定", "confidence": "70%"},
            SNAP,
        )
        self.assertEqual(d["direction"], "long")
        self.assertEqual(d["always_in"], "long")
        self.assertEqual(d["cycle_position"], "tight_channel")
        self.assertEqual(d["gate_result"], "proceed")
        self.assertEqual(d["confidence"], 70.0)
        self.assertTrue(notes)


class ValidateTest(unittest.TestCase):
    def test_good_is_ok(self):
        val = ad.validate_diagnosis(good_diag(), SNAP)
        self.assertTrue(val["ok"], val["errors"])

    def test_missing_field(self):
        bad = good_diag()
        bad.pop("market_phase")
        val = ad.validate_diagnosis(bad, SNAP)
        self.assertFalse(val["ok"])
        self.assertTrue(any(e.startswith("schema:") for e in val["errors"]))

    def test_bad_enum(self):
        val = ad.validate_diagnosis(good_diag(direction="up"), SNAP)
        self.assertFalse(val["ok"])

    def test_counter_trend_blocked(self):
        val = ad.validate_diagnosis(good_diag(direction="long", always_in="short"), SNAP)
        self.assertFalse(val["ok"])
        self.assertTrue(any(e.startswith("safety:") for e in val["errors"]))

    def test_climax_blocked(self):
        val = ad.validate_diagnosis(good_diag(climax_risk="triggered"), SNAP)
        self.assertFalse(val["ok"])

    def test_conflict_deducts_confidence(self):
        val = ad.validate_diagnosis(good_diag(cycle_position="trading_range"), SNAP)
        self.assertTrue(val["ok"])
        self.assertTrue(val["conflicts"])
        self.assertLess(val["effective_confidence"], 70)


class DecideTest(unittest.TestCase):
    def test_gate_wait_short_circuits(self):
        diag = good_diag(gate_result="wait")
        decision = ad.decide(diag, SNAP)
        self.assertEqual(decision["action"], "wait")
        self.assertEqual(decision["node"], "N1c")

    def test_validation_error_blocks(self):
        diag = good_diag(direction="long", always_in="short")
        decision = ad.decide(diag, SNAP)
        self.assertIn(decision["action"], ("wait", "observe"))
        self.assertEqual(decision["node"], "N1b")

    def test_trace_is_ordered(self):
        decision = ad.decide(good_diag(), SNAP)
        nodes = [t["node"] for t in decision["trace"]]
        self.assertEqual(nodes[0], "N0")
        self.assertGreaterEqual(len(nodes), 5)

    def test_pattern_blocks_long_when_enabled(self):
        snap = dict(SNAP)
        snap["patterns"] = [{"cn": "最终旗形", "block": True,
                             "tighten_for": "long", "evidence": "高位窄幅整理"}]
        with mock.patch.object(ad, "PATTERN_BLOCK_ENABLED", True):
            decision = ad.decide(good_diag(), snap)
        self.assertEqual(decision["action"], "observe")
        self.assertEqual(decision["node"], "N3b")

    def test_pattern_is_only_a_warning_by_default(self):
        # 预注册检验（reports/pa_n3b_study.md）未支持硬拦截，默认必须放行
        snap = dict(SNAP)
        snap["patterns"] = [{"cn": "最终旗形", "block": True,
                             "tighten_for": "long", "evidence": "高位窄幅整理"}]
        decision = ad.decide(good_diag(), snap)
        self.assertNotEqual(decision["node"], "N3b")
        node = [t for t in decision["trace"] if t["node"] == "N3b"][0]
        self.assertTrue(node["passed"])
        self.assertIn("仅提示", node["name"])

    def test_watch_pattern_does_not_block(self):
        snap = dict(SNAP)
        snap["patterns"] = [{"cn": "反转观察", "block": False,
                             "tighten_for": "long", "evidence": "两个组件"}]
        decision = ad.decide(good_diag(), snap)
        self.assertNotEqual(decision["node"], "N3b")

    def test_blocked_decision_keeps_reference_plan(self):
        """闸门阻断时也要给出「若触发」的三价，前端不再显示一排「—」。"""
        diag = good_diag(climax_risk="triggered")
        decision = ad.decide(diag, SNAP)
        self.assertEqual(decision["action"], "wait")
        self.assertEqual(decision["plan_kind"], "reference")
        self.assertIsNone(decision["entry"])  # 不可执行计划仍保持为空
        ref = decision["reference"]
        self.assertIsNotNone(ref, "阻断节点也应给出参考三价")
        self.assertGreater(ref["entry"], ref["stop"])
        self.assertGreater(ref["target"], ref["entry"])
        self.assertIn("stop_pct_ok", ref["within_rules"])
        markdown = ad.render_markdown(diag, decision, SNAP)
        self.assertIn("参考计划", markdown)

    def test_neutral_direction_falls_back_to_structural_plan(self):
        """模型说中性时，参考三价退回特征层 Always-In，避免整排「—」。"""
        decision = ad.decide(good_diag(direction="neutral", always_in="neutral"), SNAP)
        self.assertEqual(decision["node"], "N2")
        ref = decision["reference"]
        self.assertIsNotNone(ref)
        self.assertEqual(ref["direction"], "long")
        self.assertGreater(ref["entry"], ref["stop"])

    def test_position_view_for_held_symbol(self):
        cost = round(float(SNAP["close"]) * 0.9, 3)
        decision = ad.decide(good_diag(), SNAP, position={"quantity": 100, "cost": cost})
        pos = decision["position"]
        self.assertIsNotNone(pos)
        self.assertTrue(pos["held"])
        self.assertAlmostEqual(pos["pnl_pct"], 11.11, places=1)
        self.assertIsNotNone(pos["stop"])
        self.assertIn(pos["view"], ("hold", "add", "trim", "exit_watch", "observe"))
        self.assertTrue(pos["advice"])
        self.assertIn("持仓对照", ad.render_markdown(good_diag(), decision, SNAP))

    def test_position_view_without_holding(self):
        self.assertIsNone(ad.decide(good_diag(), SNAP)["position"])
        self.assertIsNone(
            ad.decide(good_diag(), SNAP, position={"quantity": 0, "cost": 10})["position"]
        )

    def test_long_plan_has_sane_prices(self):
        decision = ad.decide(good_diag(), SNAP)
        self.assertIn(decision["action"], ("buy_limit", "observe", "wait"))
        if decision["action"] == "buy_limit":
            self.assertGreater(decision["entry"], decision["stop"])
            self.assertGreater(decision["target"], decision["entry"])
            self.assertGreaterEqual(decision["rr"], 1.2)


class TwoStageTest(unittest.TestCase):
    def test_local_path(self):
        r = ad.run_two_stage(SNAP, audit=False)
        self.assertTrue(r["markdown"].startswith("## 一、结构定位"))
        self.assertIn(r["decision"]["action"], ("buy_limit", "observe", "wait"))
        self.assertEqual(r["diagnosis"]["_source"], "local")

    def test_llm_valid(self):
        r = ad.run_two_stage(SNAP, llm=lambda s, u: json.dumps(good_diag(), ensure_ascii=False),
                             audit=False)
        self.assertTrue(r["validation"]["ok"])
        self.assertEqual(len(r["attempts"]), 1)

    def test_llm_router_object_is_accepted(self):
        from sts.services import llm_router as lr

        router = lr.LLMRouter(
            [lr.LLMProvider(name="fake", base_url="https://example.com/v1",
                            api_key="k", model="m")],
            transport={"openai": lambda *a: json.dumps(good_diag(), ensure_ascii=False)},
            sleep=lambda s: None,
        )
        r = ad.run_two_stage(SNAP, llm=router, audit=False)
        self.assertTrue(r["validation"]["ok"])
        self.assertNotEqual(r["diagnosis"].get("_source"), "local_fallback")

    def test_llm_garbage_falls_back(self):
        r = ad.run_two_stage(SNAP, llm=lambda s, u: "抱歉，我无法输出 JSON", audit=False)
        self.assertEqual(r["diagnosis"]["_source"], "local_fallback")
        self.assertTrue(r["markdown"])

    def test_retry_then_tamper_blocks(self):
        calls = {"n": 0}

        def flaky(system, user):
            calls["n"] += 1
            if calls["n"] == 1:
                d = good_diag()
                d.pop("market_phase")  # schema 错误 → 允许重试
                return json.dumps(d, ensure_ascii=False)
            return json.dumps(good_diag(direction="short", always_in="short"), ensure_ascii=False)

        r = ad.run_two_stage(SNAP, llm=flaky, audit=False)
        self.assertEqual(r["diagnosis"]["_source"], "local_fallback")
        joined = " ".join(str(e) for a in r["attempts"] for e in a["errors"])
        self.assertIn("不可变字段", joined)

    def test_llm_exception_falls_back(self):
        def boom(system, user):
            raise RuntimeError("接口超时")

        r = ad.run_two_stage(SNAP, llm=boom, audit=False)
        self.assertEqual(r["diagnosis"]["_source"], "local_fallback")
        self.assertIn("call:", " ".join(str(e) for e in r["diagnosis"]["_fallback_reason"]))

    def test_audit_written(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            r = ad.run_two_stage(SNAP, audit=True, audit_root=Path(td))
            self.assertTrue(Path(r["audit_path"]).exists())
            payload = json.loads(Path(r["audit_path"]).read_text("utf-8"))
            self.assertEqual(payload["symbol"], "")


if __name__ == "__main__":
    unittest.main()
