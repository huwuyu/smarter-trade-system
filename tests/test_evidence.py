"""证据反查测试：真实数值通过，编造数值扣分并强制等待。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import evidence as ev  # noqa: E402


def _bars(days: int = 40, start: float = 10.0, step: float = 0.05) -> pd.DataFrame:
    close = np.array([start + step * i for i in range(days)])
    return pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=days, freq="B"),
        "开盘": close, "收盘": close,
        "最高": close * 1.01, "最低": close * 0.99,
        "成交量": np.full(days, 10000.0),
    })


class GroundingTest(unittest.TestCase):
    def test_accurate_evidence_passes(self):
        df = _bars()
        close = float(df["收盘"].iloc[-1])
        diag = {
            "confidence": 70,
            "key_signals": [{
                "bar": "K1", "what": "站稳均线",
                "evidence": f"收盘 {close:.2f}，站上 MA20 {df['收盘'].iloc[-20:].mean():.2f}",
            }],
        }
        res = ev.validate_evidence_grounding(diag, df)
        self.assertGreaterEqual(res["checked"], 1)
        self.assertEqual(res["unsupported"], [])
        self.assertFalse(res["force_wait"])
        self.assertEqual(res["penalty"], 0)

    def test_fabricated_prices_penalised_and_force_wait(self):
        df = _bars(start=10, step=0.05)  # 收盘约 11.95
        diag = {
            "confidence": 85,
            "key_signals": [
                {"bar": "K1", "what": "突破", "evidence": "收盘站上 28.50"},
                {"bar": "K2", "what": "支撑", "evidence": "低点 3.20 获得支撑"},
                {"bar": "K3", "what": "均线", "evidence": "MA20 在 45.00 上方"},
            ],
        }
        res = ev.validate_evidence_grounding(diag, df)
        self.assertGreaterEqual(len(res["unsupported"]), 3)
        self.assertTrue(res["force_wait"])
        self.assertGreater(res["penalty"], 0)
        self.assertEqual(res["adjusted_confidence"], 85 - res["penalty"])
        self.assertIn("强制", " ".join(res["notes"]))

    def test_units_and_small_counts_ignored(self):
        df = _bars()
        diag = {
            "confidence": 60,
            "key_signals": [{"bar": "K3", "what": "回撤", "evidence": "回撤 2 根，涨幅 3.5%，量比 1.8 倍"}],
        }
        res = ev.validate_evidence_grounding(diag, df)
        self.assertEqual(res["checked"], 0)
        self.assertEqual(res["penalty"], 0)

    def test_missing_frame_skips(self):
        res = ev.validate_evidence_grounding({"confidence": 50}, None)
        self.assertEqual(res["checked"], 0)
        self.assertFalse(res["force_wait"])
        self.assertTrue(res["notes"])

    def test_describe(self):
        res = {"checked": 3, "unsupported": [{}, {}], "penalty": 20, "force_wait": True}
        text = ev.describe_grounding(res)
        self.assertIn("2 条", text)
        self.assertIn("扣 20", text)
        self.assertIn("强制等待", text)


class IntegrationTest(unittest.TestCase):
    def test_run_two_stage_applies_grounding(self):
        from sts.services import ai_diagnosis as ai

        df = _bars()
        snap = {
            "regime": "tight_channel", "regime_cn": "窄通道", "always_in": "long",
            "as_of": "2026-02-20", "close": float(df["收盘"].iloc[-1]),
            "atr_pct": 2.0, "low5": float(df["最低"].iloc[-5:].min()),
            "high5": float(df["最高"].iloc[-5:].max()),
            "h": 1, "h_label": "H1", "breakout": {"state": "breakout_up", "follow_through": True},
        }
        payload = {
            "cycle_position": "tight_channel", "direction": "long", "always_in": "long",
            "confidence": 90, "market_phase": "stable", "climax_risk": "none",
            "key_signals": [
                {"bar": "K1", "what": "突破", "evidence": "收盘站上 99.00"},
                {"bar": "K2", "what": "支撑", "evidence": "低点 1.00 支撑"},
                {"bar": "K3", "what": "压力", "evidence": "前高 88.00 突破"},
            ],
            "structure_notes": "上升结构", "watch_points": ["站上 12.00"],
            "gate_result": "proceed",
            "gate_reasons": ["结构清晰"],
        }
        res = ai.run_two_stage(snap, llm=lambda s, u: __import__("json").dumps(payload),
                               audit=False, df=df, retries=0)
        grounding = res["grounding"]
        self.assertIsNotNone(grounding)
        self.assertTrue(grounding["force_wait"])
        self.assertEqual(res["diagnosis"]["gate_result"], "wait")
        self.assertLess(res["diagnosis"]["confidence"], 90)


if __name__ == "__main__":
    unittest.main()
