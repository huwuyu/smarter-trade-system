"""债券周期与基金季度/基准测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.data.bond_cycle import AAA_CURVE, GOV_CURVE, compute_bond_cycle  # noqa: E402
from sts.data.funds import latest_quarter  # noqa: E402
from sts.services import fund_analysis as fa  # noqa: E402


class BondCycleTest(unittest.TestCase):
    def test_compute(self):
        dates = pd.date_range("2026-01-01", periods=25, freq="B")
        rows = []
        for i, d in enumerate(dates):
            rows.append({"曲线名称": GOV_CURVE, "日期": d, "3月": 1.2, "10年": 1.6 + i * 0.001})
            rows.append({"曲线名称": AAA_CURVE, "日期": d, "3月": 1.5, "10年": 2.0 + i * 0.001})
        out = compute_bond_cycle(pd.DataFrame(rows))
        self.assertEqual(out["date"], "2026-02-04")
        self.assertAlmostEqual(out["ten_year"], 1.624)
        self.assertGreater(out["change_20d_bp"], 0)
        self.assertAlmostEqual(out["slope_10y_3m"], 42.4)
        self.assertAlmostEqual(out["credit_spread_aaa"], 40.0)


class QuarterTest(unittest.TestCase):
    def test_unordered(self):
        rows = pd.DataFrame({"季度": ["2025年4季度股票投资明细", "2026年1季度股票投资明细", "2025年3季度"]})
        self.assertEqual(latest_quarter(rows), "2026年1季度股票投资明细")


class BenchmarkTest(unittest.TestCase):
    def test_mapping_and_mixed_bias(self):
        self.assertEqual(fa.benchmark_for_fund("沪深300ETF联接", "index")["code"], "510300")
        self.assertEqual(fa.benchmark_for_fund("中证500指数", "index")["code"], "510500")
        self.assertIsNone(fa.benchmark_for_fund("越南市场", "qdii")["code"])
        self.assertEqual(fa.classify_fund({"type": "混合型-偏债"}, "偏债混合"), "mixed")


if __name__ == "__main__":
    unittest.main()
