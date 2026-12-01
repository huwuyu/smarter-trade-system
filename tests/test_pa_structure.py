"""pa_structure 单元测试：用构造出来的 K 线验证结构判定，不联网。

运行：cd sts && .venv/bin/python -m unittest tests.test_pa_structure -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import pa_structure as pa  # noqa: E402


def make_df(closes, wick=0.004, seed=7, volume=None):
    closes = np.asarray(closes, dtype=float)
    rng = np.random.default_rng(seed)
    n = len(closes)
    op = np.r_[closes[0], closes[:-1]]
    hi = np.maximum(op, closes) * (1 + wick * rng.random(n))
    lo = np.minimum(op, closes) * (1 - wick * rng.random(n))
    vol = np.full(n, 1_000_000.0) if volume is None else np.asarray(volume, dtype=float)
    return pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=n, freq="B"),
        "开盘": op, "收盘": closes, "最高": hi, "最低": lo,
        "成交量": vol, "成交额": vol * closes,
    })


class RegimeTest(unittest.TestCase):
    def test_spike_detected(self):
        closes = [10.0] * 55 + [10.0 * 1.03 ** k for k in range(1, 6)]
        snap = pa.snapshot(make_df(closes))
        self.assertIsNotNone(snap)
        self.assertEqual(snap["regime"], "spike")
        self.assertIn("启动前 ATR", snap["text"])

    def test_steady_trend_is_channel_family(self):
        snap = pa.snapshot(make_df([10 * 1.006 ** k for k in range(80)]))
        self.assertIn(snap["regime"], ("tight_channel", "normal_channel", "broad_channel"))
        self.assertTrue(str(snap["always_in"]).startswith("long"))

    def test_oscillation_is_range_family(self):
        closes = [10 + 0.25 * np.sin(k / 2.5) for k in range(80)]
        snap = pa.snapshot(make_df(closes, wick=0.012))
        self.assertIn(snap["regime"], ("trading_range", "extreme_tr"))
        self.assertIsNotNone(snap["cycle"]["slope10"])

    def test_short_series_returns_none(self):
        self.assertIsNone(pa.snapshot(make_df([10.0] * 20)))

    def test_as_of_excludes_current_bar(self):
        df = make_df([10 * 1.004 ** k for k in range(60)])
        full = pa.snapshot(df)
        prev = pa.snapshot(df, as_of=df["日期"].iloc[-1].date())
        self.assertIsNotNone(prev)
        self.assertNotEqual(full["as_of"], prev["as_of"])


class BarTest(unittest.TestCase):
    def test_inside_bar(self):
        closes = [10.0] * 39 + [10.05]
        df = make_df(closes)
        # 构造一根严格内包线
        i = len(df) - 1
        df.loc[i, "最高"] = float(df.loc[i - 1, "最高"]) - 0.01
        df.loc[i, "最低"] = float(df.loc[i - 1, "最低"]) + 0.01
        self.assertEqual(pa.bar_profile(df, i)["type"], "inside")

    def test_trend_bar(self):
        df = make_df([10.0] * 39 + [10.3])
        df.loc[39, "开盘"] = 10.0
        df.loc[39, "最高"] = 10.32
        df.loc[39, "最低"] = 9.99
        df.loc[39, "收盘"] = 10.3
        self.assertEqual(pa.bar_profile(df, 39)["type"], "trend_bull")


class BreakoutTest(unittest.TestCase):
    def test_breakout_up(self):
        closes = [10 + 0.2 * np.sin(k / 2) for k in range(60)] + [10.9, 11.2]
        snap = pa.snapshot(make_df(closes))
        self.assertEqual(snap["breakout"]["state"], "breakout_up")
        self.assertGreater(snap["breakout"]["ref_high"], 9.0)

    def test_failed_breakout(self):
        closes = [10.0] * 58 + [10.8, 10.2]
        snap = pa.snapshot(make_df(closes))
        self.assertTrue(snap["breakout"]["failed"] or snap["breakout"]["state"].startswith("inside"))


class PatternTest(unittest.TestCase):
    def test_final_flag_confirmed(self):
        up = [10 * 1.006 ** k for k in range(70)]
        base = up[-1]
        closes = up + [base * 1.001, base * 0.999, base * 1.0,
                       base * 0.998, base * 0.997, base * 0.999]
        df = make_df(closes)
        df.loc[75, "最高"] = base * 1.02
        df.loc[75, "收盘"] = base * 1.0
        df.loc[75, "开盘"] = base * 1.005
        snap = pa.snapshot(df)
        self.assertTrue(snap["final_flag"]["is_final_flag"], snap["final_flag"])
        self.assertTrue(snap["final_flag"]["confirmed"])
        labels = [p["key"] for p in snap["patterns"]]
        self.assertIn("final_flag", labels)
        self.assertTrue(any(p["block"] and p["tighten_for"] == "long" for p in snap["patterns"]))

    def test_mtr_after_reversal(self):
        up = [10 * 1.005 ** k for k in range(70)]
        top = up[-1]
        closes = up + [top * 0.99, top * 0.975, top * 0.96, top * 0.95]
        snap = pa.snapshot(make_df(closes))
        self.assertEqual(snap["mtr"]["label"], "mtr", snap["mtr"])
        self.assertGreaterEqual(snap["mtr"]["score"], 3)
        self.assertIn("mtr", [p["key"] for p in snap["patterns"]])

    def test_no_pattern_on_clean_trend(self):
        snap = pa.snapshot(make_df([10 * 1.006 ** k for k in range(80)]))
        self.assertEqual([], snap["patterns"])

    def test_patterns_never_create_buy_signal(self):
        # 标签只描述风险；side 与 tighten_for 的映射必须一致，不能反过来给买点
        up = [10 * 1.006 ** k for k in range(70)]
        base = up[-1]
        closes = up + [base * 1.001, base * 0.999, base * 1.0,
                       base * 0.998, base * 0.997, base * 0.999]
        df = make_df(closes)
        df.loc[75, "最高"] = base * 1.02
        df.loc[75, "收盘"] = base * 1.0
        snap = pa.snapshot(df)
        for p in snap["patterns"]:
            self.assertIn(p["tighten_for"], ("long", "short"))
            self.assertTrue(p["block"] or p["key"].endswith("watch"))


class EquationTest(unittest.TestCase):
    def test_expectancy_math(self):
        eq = pa.trader_equation(entry=10, stop=9, target=12, win_rate=0.5)
        self.assertAlmostEqual(eq["rr"], 2.0, places=3)
        self.assertAlmostEqual(eq["expectancy_R"], 0.5, places=3)
        self.assertTrue(eq["ok"])

    def test_negative_expectancy(self):
        eq = pa.trader_equation(entry=10, stop=9, target=10.5, win_rate=0.4)
        self.assertLess(eq["expectancy_R"], 0)
        self.assertFalse(eq["ok"])

    def test_missing_prices(self):
        self.assertFalse(pa.trader_equation(None, 9, 12, 0.5)["ok"])


class SnapshotShapeTest(unittest.TestCase):
    def test_required_keys(self):
        snap = pa.snapshot(make_df([10 * 1.003 ** k for k in range(70)]), symbol="600000")
        for key in ("regime", "always_in", "legs", "breakout", "magnets",
                    "measured_move", "bar", "text", "atr_pct"):
            self.assertIn(key, snap)
        self.assertIn("【结构】", snap["text"])
        self.assertEqual(snap["symbol"], "600000")


if __name__ == "__main__":
    unittest.main()
