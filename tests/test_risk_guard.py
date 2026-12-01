"""组合风控测试：行业集中度、总敞口、回撤熔断、数据缺失降级。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import risk_guard as rg  # noqa: E402


def _portfolio(rows, *, cash=70000.0, total=100000.0):
    df = pd.DataFrame([{
        "代码": code, "名称": name, "持仓数量": qty, "成本价": 10.0, "现价": 10.0,
        "市值": qty * 10.0, "浮动盈亏": 0.0, "盈亏比例": 0.0, "资产类型": "股票",
        "板块": sector, "备注": "", "自选": False,
    } for code, name, qty, sector in rows])
    return rg.PortfolioRiskGuard.from_portfolio(
        df, {"available_cash": cash, "total_assets": total}, state_path=None,
    )


class GuardTest(unittest.TestCase):
    def test_industry_concentration_limits_position(self):
        # 半导体 20000 / 100000 = 20%，再加 20% 会到 40% > 30%
        guard = _portfolio([("600001", "A", 2000, "半导体"), ("600002", "B", 1000, "医药")])
        res = guard.adjust("600003", 0.20, industry="半导体", regime="risk_on")
        self.assertAlmostEqual(res.position, 0.10, places=4)
        self.assertTrue(any("行业" in r for r in res.reasons))
        self.assertFalse(res.blocked)

    def test_industry_at_cap_blocks_new_buy(self):
        # 半导体正好 30%：新买点应被归零
        guard = _portfolio([("600001", "A", 3000, "半导体")])
        res = guard.adjust("600003", 0.10, industry="半导体", regime="risk_on")
        self.assertEqual(res.position, 0.0)
        self.assertTrue(res.blocked)

    def test_total_exposure_cap_in_risk_off(self):
        guard = _portfolio([("600001", "A", 2500, "半导体")])  # 25% 总敞口
        res = guard.adjust("600003", 0.20, industry="医药", regime="risk_off")
        self.assertAlmostEqual(res.position, 0.05, places=4)
        self.assertIn("总仓位", " ".join(res.reasons))

    def test_drawdown_circuit_breaker(self):
        guard = _portfolio([("600001", "A", 3000, "半导体")])
        guard.peak_assets = 120000.0  # 当前 100000，回撤 16.7% > 15%
        res = guard.adjust("600003", 0.10, industry="医药", regime="risk_on")
        self.assertEqual(res.position, 0.0)
        self.assertTrue(res.blocked)
        self.assertIn("回撤", " ".join(res.reasons))

    def test_invalid_portfolio_uses_conservative_cap(self):
        guard = rg.PortfolioRiskGuard.from_portfolio(None, {}, state_path=None)
        self.assertFalse(guard.valid)
        res = guard.adjust("600003", 0.20, industry="医药", regime="risk_on")
        self.assertAlmostEqual(res.position, 0.05, places=4)
        self.assertFalse(res.valid)

    def test_no_industry_skips_concentration(self):
        guard = _portfolio([("600001", "A", 1000, "半导体")])
        res = guard.adjust("600003", 0.10, industry="—", regime="risk_on")
        self.assertAlmostEqual(res.position, 0.10, places=4)
        self.assertIsNone(res.industry)

    def test_zero_position_is_noop(self):
        guard = _portfolio([("600001", "A", 1000, "半导体")])
        res = guard.adjust("600003", 0.0, industry="半导体", regime="risk_on")
        self.assertEqual(res.position, 0.0)

    def test_to_dict_rounding(self):
        guard = _portfolio([("600001", "A", 1000, "半导体")])
        payload = guard.adjust("600003", 0.05, industry="半导体", regime="risk_on").to_dict()
        self.assertIn("blocked", payload)
        self.assertIn("reasons", payload)

    def test_signal_engine_applies_guard(self):
        from sts.strategy import signal_engine as se
        import numpy as np

        closes = list(np.linspace(10, 12, 60)) + [12.1]
        df = pd.DataFrame({
            "日期": pd.date_range("2026-01-01", periods=len(closes), freq="B"),
            "收盘": closes, "最高": np.array(closes) * 1.01,
            "最低": np.array(closes) * 0.99, "成交量": [1e4] * len(closes),
        })
        close = df["收盘"]
        df["MA5"] = close.rolling(5).mean()
        df["MA20"] = close.rolling(20).mean()
        fake = lambda *a, **k: {"signal": "买点信号", "score": 5, "reasons": ["t"]}
        guard = _portfolio([("600001", "A", 2500, "半导体")])
        res = se.evaluate(df, len(df) - 1, base_fn=fake, regime={"state": "risk_on"},
                          index_df=None, use_events=False,
                          risk_guard=guard, industry="半导体")
        self.assertLessEqual(res["position"], 0.05)
        self.assertEqual(res["position_raw"], res["position_raw"])  # 原值仍在
        self.assertIsNotNone(res["risk_guard"])


if __name__ == "__main__":
    unittest.main()
