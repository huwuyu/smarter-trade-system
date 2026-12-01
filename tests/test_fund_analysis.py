"""场外基金分析的类型分流与净值指标测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import fund_analysis as fa  # noqa: E402


class FundClassifyTest(unittest.TestCase):
    def test_types(self):
        self.assertEqual(fa.classify_fund({"type": "指数型-股票"}, "A500联接C"), "index")
        self.assertEqual(fa.classify_fund({"type": "股票型"}, "主动股票"), "stock")
        self.assertEqual(fa.classify_fund({"type": "债券型-长期纯债"}, "债券A"), "bond")
        self.assertEqual(fa.classify_fund({"type": "QDII-股票"}, "越南市场"), "qdii")
        self.assertEqual(fa.classify_fund({"type": "混合型"}, "混合"), "mixed")


class NavMetricsTest(unittest.TestCase):
    def test_metrics_shape(self):
        dates = pd.date_range("2025-01-01", periods=300, freq="B")
        nav = pd.Series([1 + i * 0.001 for i in range(300)])
        frame = pd.DataFrame({"日期": dates, "净值": nav, "日涨幅": nav.pct_change() * 100})
        metrics = fa._nav_metrics(frame)
        self.assertIn("return_1y", metrics)
        self.assertIn("max_drawdown_1y", metrics)
        self.assertIn("rsi14", metrics)
        self.assertGreater(metrics["nav"], 1)
        for key in ("return_1m", "return_3m", "return_6m", "return_1y", "return_2y"):
            self.assertIn(key, metrics)
        self.assertIsNone(metrics["return_2y"])

    def test_clean_records_normalizes_code_and_weight(self):
        frame = pd.DataFrame([{"股票代码": "300750", "股票名称": "宁德时代", "占净值比例": "0.12"}])
        rows = fa._clean_records(frame, ("股票代码", "股票名称", "占净值比例"))
        self.assertEqual(rows[0]["股票代码"], "300750")
        self.assertIsInstance(rows[0]["占净值比例"], float)

    def test_prompt_splits_equity_and_bond(self):
        equity = {
            "name": "A500", "code": "022460", "kind": "index", "kind_label": "指数基金",
            "type": "指数型", "metrics": {"nav": 1.0, "date": "2026-01-01"},
            "equity": {"quarter": "2026Q1", "sectors": [{"行业": "电子", "占净值比例": 10}],
                       "holdings": []},
        }
        text = fa.build_ai_prompt(equity)
        self.assertIn("行业暴露", text)
        self.assertIn("不要引用成交量", text)

        bond = {
            "name": "债券A", "code": "004042", "kind": "bond", "kind_label": "债券基金",
            "type": "债券型", "metrics": {"nav": 1.0, "date": "2026-01-01"},
            "bond": {"holdings": [{"债券名称": "国开债"}]},
        }
        text = fa.build_ai_prompt(bond)
        self.assertIn("利率周期", text)
        self.assertNotIn("行业暴露", text)


if __name__ == "__main__":
    unittest.main()
