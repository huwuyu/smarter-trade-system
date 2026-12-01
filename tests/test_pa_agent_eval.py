"""PA_Agent 决策回放评估器的撮合逻辑测试（不依赖 PA_Agent/PyQt）。

运行：cd sts && .venv/bin/python -m unittest tests.test_pa_agent_eval -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))
sys.path.insert(0, str(STS / "tools"))

import pa_agent_eval as ev  # noqa: E402


def bars(rows):
    """rows: [(open, high, low, close), ...]，从 2026-01-01 起逐日。"""
    return pd.DataFrame([
        {"dt": pd.Timestamp("2026-01-01") + pd.Timedelta(days=i),
         "open": o, "high": h, "low": l, "close": c}
        for i, (o, h, l, c) in enumerate(rows)
    ])


def decision(**kw):
    base = {"record_time": pd.Timestamp("2026-01-01"), "symbol": "X", "timeframe": "1d",
            "direction": "long", "order_type": "market", "entry": 100.0,
            "stop": 98.0, "tp1": 105.0, "tp2": 110.0, "run_id": "r1"}
    base.update(kw)
    return pd.Series(base)


class SimulateTest(unittest.TestCase):
    def test_market_long_hits_tp(self):
        b = bars([(100, 101, 99, 100), (101, 106, 100.5, 105)])
        r = ev.simulate(decision(), b, cost_bps=0)
        self.assertEqual(r["status"], "filled")
        self.assertEqual(r["exit_reason"], "tp")
        self.assertAlmostEqual(r["net_r"], (105 - 101) / 2, places=3)

    def test_limit_not_filled(self):
        b = bars([(100, 101, 99, 100), (101, 102, 100, 101), (102, 103, 101, 102)])
        r = ev.simulate(decision(order_type="limit", entry=95), b, timeout=3)
        self.assertEqual(r["status"], "unfilled")

    def test_same_bar_stop_and_tp_prefers_stop(self):
        b = bars([(100, 101, 99, 100), (100, 110, 95, 100)])
        r = ev.simulate(decision(order_type="market", entry=100, stop=98, tp1=105), b)
        self.assertEqual(r["exit_reason"], "stop")
        self.assertLess(r["net_r"], 0)

    def test_short_market_hits_tp(self):
        b = bars([(100, 101, 99, 100), (100, 100, 94, 95)])
        r = ev.simulate(decision(direction="short", entry=100, stop=103, tp1=95), b, cost_bps=0)
        self.assertEqual(r["exit_reason"], "tp")
        self.assertGreater(r["net_r"], 0)

    def test_stop_order_fills_on_breakout(self):
        b = bars([(100, 101, 99, 100), (100, 103, 99, 102)])
        r = ev.simulate(decision(order_type="stop", entry=102, stop=98, tp1=108), b, cost_bps=0)
        self.assertEqual(r["status"], "filled")
        self.assertEqual(r["fill_price"], 102)

    def test_timeout_exit(self):
        b = bars([(100, 101, 99, 100), (100, 101, 99, 100), (100, 101, 99, 100)])
        r = ev.simulate(decision(stop=90, tp1=120), b, timeout=2, cost_bps=0)
        self.assertEqual(r["exit_reason"], "timeout")

    def test_missing_future_bars(self):
        b = bars([(100, 101, 99, 100)])
        r = ev.simulate(decision(), b)
        self.assertEqual(r["status"], "no_bars")


class LoadTest(unittest.TestCase):
    def test_load_pa_agent_csv(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "XAUUSDm_15m.csv"
            pd.DataFrame([{
                "record_time": "2026-01-02 10:00:00", "symbol": "XAUUSDm",
                "timeframe": "15m", "order_direction": "做多", "order_type": "限价单",
                "entry_price": "2650.5", "stop_loss_price": "2645.0",
                "take_profit_price": "2662.0", "take_profit_price_2": "2670",
            }, {
                "record_time": "2026-01-02 11:00:00", "symbol": "XAUUSDm",
                "timeframe": "15m", "order_direction": "做空", "order_type": "不下单",
                "entry_price": "", "stop_loss_price": "", "take_profit_price": "",
            }]).to_csv(p, index=False)
            df = ev.load_records(p)
        self.assertEqual(len(df), 1)  # 不下单被剔除
        self.assertEqual(df.iloc[0]["direction"], "long")
        self.assertEqual(df.iloc[0]["order_type"], "limit")
        self.assertAlmostEqual(df.iloc[0]["entry"], 2650.5)

    def test_load_bars_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "DEMO.csv"
            pd.DataFrame({"date": ["2026-01-01", "2026-01-02"],
                          "open": [1, 2], "high": [3, 4], "low": [0.5, 1.5],
                          "close": [2, 3]}).to_csv(p, index=False)
            m = ev.load_bars(p)
        self.assertIn("DEMO", m)
        self.assertEqual(len(m["DEMO"]), 2)


class MetricsTest(unittest.TestCase):
    def test_metrics(self):
        rows = [
            {"status": "filled", "net_r": 2.0, "bars_held": 3, "exit_reason": "tp"},
            {"status": "filled", "net_r": -1.0, "bars_held": 2, "exit_reason": "stop"},
            {"status": "unfilled"},
        ]
        m = ev.metrics(rows)
        self.assertEqual(m["records"], 3)
        self.assertEqual(m["filled"], 2)
        self.assertAlmostEqual(m["win_rate"], 0.5)
        self.assertAlmostEqual(m["avg_r"], 0.5)
        self.assertEqual(m["profit_factor"], 2.0)


if __name__ == "__main__":
    unittest.main()
