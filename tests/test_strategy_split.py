"""策略解耦测试：conditions / signals / exits 可独立验证。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import conditions, exits, signals  # noqa: E402


def _df(days: int = 40, vol: float = 0.01) -> pd.DataFrame:
    close = np.linspace(10, 12, days)
    return pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=days, freq="B"),
        "收盘": close, "最高": close * (1 + vol), "最低": close * (1 - vol),
        "成交量": np.full(days, 1e4),
    })


class ConditionsTest(unittest.TestCase):
    def test_environment_texts(self):
        env = conditions.environment(
            {"state": "risk_off", "long_trend": "down"}, {"limit_down": 20, "limit_up": 2}
        )
        self.assertEqual(env["state"], "risk_off")
        self.assertTrue(any("弱势" in w for w in env["warnings"]))
        self.assertTrue(any("中长期下降" in v for v in env["vetoes"]))
        self.assertTrue(any("跌停" in v for v in env["vetoes"]))

    def test_trend_filter_can_be_disabled(self):
        env = conditions.environment({"state": "neutral", "long_trend": "down"},
                                     trend_filter_enabled=False)
        self.assertEqual(env["vetoes"], [])

    def test_unknown_regime_has_no_veto(self):
        env = conditions.environment({"state": "unknown"})
        self.assertEqual(env["vetoes"], [])
        self.assertEqual(env["warnings"], [])


class SignalsTest(unittest.TestCase):
    def test_score_returns_metrics_and_reasons(self):
        df = _df()
        close = df["收盘"]
        df["MA5"] = close.rolling(5).mean()
        df["MA20"] = close.rolling(20).mean()
        res = signals.score(df, len(df) - 1)
        self.assertIn("metrics", res)
        self.assertIsInstance(res["score"], int)
        self.assertEqual(res["reasons"], res["base"]["reasons"])

    def test_base_signal_matches_daily(self):
        from sts.strategy.daily import evaluate_trade_signal

        args = dict(price=10.5, ma5=10.2, ma20=9.8, dif=0.2, dea=0.1, macd=0.2,
                    rsi=45, change_pct=1.2, volume_ratio=1.6, high20=11.0, low20=9.0)
        a = evaluate_trade_signal(
            args["price"], args["ma5"], args["ma20"], args["dif"], args["dea"],
            args["macd"], args["rsi"], args["change_pct"], args["volume_ratio"],
            args["high20"], args["low20"],
        )
        b = signals.base_signal(**args)
        self.assertEqual((a["signal"], a["score"]), (b["signal"], b["score"]))


class ExitsTest(unittest.TestCase):
    def test_structural_stop_matches_formula(self):
        df = _df(40, vol=0.03)
        i = len(df) - 1
        price = float(df["收盘"].iloc[i])
        atr = exits.atr_pct(df, i)
        low5 = float(df["最低"].iloc[-5:].min())
        expected = max(min(low5 * 0.995, price * (1 - 2.5 * atr / 100)), price * 0.88)
        self.assertAlmostEqual(exits.structural_stop(df, i, price), round(expected, 3))

    def test_hard_floor_is_respected(self):
        df = _df(40, vol=0.08)  # 极高波动：ATR 止损会低于 12% 硬底线
        i = len(df) - 1
        price = float(df["收盘"].iloc[i])
        stop = exits.structural_stop(df, i, price)
        self.assertIsNotNone(stop)
        self.assertGreaterEqual(stop, round(price * 0.88, 3) - 1e-6)

    def test_defensive_stop_uses_nearer_level(self):
        df = _df(40, vol=0.02)
        i = len(df) - 1
        price = float(df["收盘"].iloc[i])
        stop, pct = exits.defensive_stop(df, i, price)
        self.assertLess(stop, price)
        self.assertGreater(pct, 0)
        self.assertAlmostEqual(pct, round((price - stop) / price * 100, 1))

    def test_missing_atr_returns_none(self):
        df = _df(4)
        self.assertIsNone(exits.structural_stop(df, 3, float(df["收盘"].iloc[-1])))


if __name__ == "__main__":
    unittest.main()
