"""选股规则链测试：基本面防雷、技术面、配置开关、统计。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import filter_chain as fc  # noqa: E402


def _df(days: int = 60, start: float = 10.0, end: float = 12.0) -> pd.DataFrame:
    close = np.linspace(start, end, days)
    return pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=days, freq="B"),
        "收盘": close, "最高": close * 1.01, "最低": close * 0.99,
        "成交量": np.full(days, 1e4),
    })


class FundamentalTest(unittest.TestCase):
    def setUp(self):
        self.chain = fc.FilterChain([fc.FundamentalFilter(enabled=True, min_float_cap_yi=15)])

    def test_st_blocked(self):
        res = self.chain.run(fc.FilterContext("000001", "ST示例", {"float_mv": 100}))
        self.assertFalse(res.passed)
        self.assertEqual(res.blocked_by, "fundamental")

    def test_micro_cap_blocked(self):
        res = self.chain.run(fc.FilterContext("000001", "小盘", {"float_mv": 8}))
        self.assertFalse(res.passed)
        self.assertIn("微盘", res.reason)

    def test_missing_cap_skipped_not_blocked(self):
        res = self.chain.run(fc.FilterContext("000001", "正常", {"float_mv": None}))
        self.assertTrue(res.passed)
        self.assertTrue(res.results[0].skipped)

    def test_normal_passes(self):
        res = self.chain.run(fc.FilterContext("000001", "正常", {"float_mv": 100}))
        self.assertTrue(res.passed)
        counts = self.chain.stats()["counts"]["fundamental"]
        self.assertGreaterEqual(counts["checked"], 1)
        self.assertIn(counts["passed"] + counts["skipped"], (1,))


class TechnicalTest(unittest.TestCase):
    def test_far_above_ma20_blocked(self):
        flt = fc.TechnicalFilter(enabled=True, max_bias20=0.10, min_ret20=None)
        res = flt.evaluate(fc.FilterContext("000001", "x", {}, _df(start=10, end=40)))
        self.assertFalse(res.passed)
        self.assertIn("MA20", res.reason)

    def test_crash_blocked(self):
        flt = fc.TechnicalFilter(enabled=True, max_bias20=None, min_ret20=-15)
        res = flt.evaluate(fc.FilterContext("000001", "x", {}, _df(start=20, end=10)))
        self.assertFalse(res.passed)

    def test_missing_df_skipped(self):
        flt = fc.TechnicalFilter(enabled=True)
        res = flt.evaluate(fc.FilterContext("000001", "x", {}, None))
        self.assertTrue(res.skipped)

    def test_normal_passes(self):
        flt = fc.TechnicalFilter(enabled=True, max_bias20=0.10, min_ret20=-15)
        res = flt.evaluate(fc.FilterContext("000001", "x", {}, _df()))
        self.assertTrue(res.passed)


class ChainTest(unittest.TestCase):
    def test_short_circuits_and_counts(self):
        chain = fc.FilterChain([
            fc.FundamentalFilter(enabled=True, min_float_cap_yi=15),
            fc.TechnicalFilter(enabled=True, max_bias20=0.10, min_ret20=None),
        ])
        res = chain.run(fc.FilterContext("000001", "ST", {"float_mv": 3}, _df()))
        self.assertFalse(res.passed)
        self.assertEqual(len(res.results), 1)  # 第一关就短路
        stat = chain.stats()["counts"]
        self.assertEqual(stat["fundamental"]["blocked"], 1)
        self.assertEqual(stat["technical"]["checked"], 0)

    def test_disabled_chain_passes(self):
        chain = fc.FilterChain([fc.FundamentalFilter(enabled=True)], enabled=False)
        res = chain.run(fc.FilterContext("000001", "ST", {"float_mv": 1}))
        self.assertTrue(res.passed)
        self.assertEqual(res.results, [])

    def test_config_override_and_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "filter_chain.json"
            path.write_text(json.dumps({
                "enabled": True,
                "filters": {"fundamental": {"enabled": False}, "technical": {"enabled": True,
                                                                             "max_bias20": 0.5}},
            }), "utf-8")
            chain = fc.FilterChain.from_config(path=path)
            self.assertFalse(next(f for f in chain.filters if f.key == "fundamental").enabled)
            self.assertEqual(next(f for f in chain.filters if f.key == "technical").params["max_bias20"], 0.5)

    def test_describe(self):
        chain = fc.FilterChain([fc.FundamentalFilter(enabled=True)])
        chain.run(fc.FilterContext("000001", "ST", {}))
        text = chain.describe()
        self.assertIn("基本面", text)
        self.assertIn("拦截 1", text)

    def test_exception_in_filter_is_skipped(self):
        class Boom(fc.BaseFilter):
            key = "boom"
            label = "炸"

            def evaluate(self, ctx):
                raise RuntimeError("x")

        chain = fc.FilterChain([Boom()])
        res = chain.run(fc.FilterContext("000001", "x", {}))
        self.assertTrue(res.passed)
        self.assertTrue(res.results[0].skipped)


if __name__ == "__main__":
    unittest.main()
