"""交易分析统计测试：盈利因子、盈亏比、回撤、连续亏损、区间筛选。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import trade_analytics as ta  # noqa: E402


def _trades() -> pd.DataFrame:
    return pd.DataFrame([
        {"日期": "2026-11-03", "代码": "600000", "名称": "A", "方向": "卖出", "价格": 11, "数量": 100,
         "金额": 1100, "手续费": 0, "实现盈亏": 100},
        {"日期": "2026-11-04", "代码": "600001", "名称": "B", "方向": "卖出", "价格": 10, "数量": 100,
         "金额": 1000, "手续费": 0, "实现盈亏": -50},
        {"日期": "2026-11-05", "代码": "600002", "名称": "C", "方向": "卖出", "价格": 10, "数量": 100,
         "金额": 1000, "手续费": 0, "实现盈亏": -50},
        {"日期": "2026-11-06", "代码": "600003", "名称": "D", "方向": "卖出", "价格": 10, "数量": 100,
         "金额": 1000, "手续费": 0, "实现盈亏": -50},
        {"日期": "2026-11-07", "代码": "600004", "名称": "E", "方向": "卖出", "价格": 10, "数量": 100,
         "金额": 1000, "手续费": 0, "实现盈亏": 20},
    ])


class MetricsTest(unittest.TestCase):
    def test_core_metrics(self):
        m = ta.metrics(_trades(), total_assets=970.0, floating_pnl=0.0, today=pd.Timestamp("2026-11-10").date())
        self.assertAlmostEqual(m["realized"], -30.0)
        self.assertAlmostEqual(m["gross_profit"], 120.0)
        self.assertAlmostEqual(m["gross_loss"], 150.0)
        self.assertAlmostEqual(m["profit_factor"], 0.8)
        self.assertAlmostEqual(m["avg_win"], 60.0)
        self.assertAlmostEqual(m["avg_loss"], 50.0)
        self.assertAlmostEqual(m["payoff"], 1.2)
        self.assertEqual(m["win_rate"], 40.0)
        self.assertEqual(m["max_consecutive_losses"], 3)
        self.assertEqual(m["days_since_last"], 3)
        self.assertEqual(m["initial_equity"], 1000.0)
        self.assertAlmostEqual(m["return_pct"], -3.0)
        self.assertAlmostEqual(m["max_drawdown"], -13.64)

    def test_empty_trades(self):
        m = ta.metrics(pd.DataFrame(), total_assets=1000.0)
        self.assertEqual(m["count"], 0)
        self.assertEqual(m["realized"], 0)
        self.assertIsNone(m["profit_factor"])
        self.assertIsNone(m["max_drawdown"])

    def test_buy_rows_ignored_for_realized(self):
        df = pd.concat([_trades(), pd.DataFrame([{
            "日期": "2026-11-08", "代码": "600005", "名称": "F", "方向": "买入",
            "价格": 10, "数量": 100, "金额": 1000, "手续费": 0, "实现盈亏": 0,
        }])], ignore_index=True)
        m = ta.metrics(df, total_assets=970.0)
        self.assertAlmostEqual(m["realized"], -30.0)
        self.assertEqual(m["buy_count"], 1)
        self.assertEqual(m["sell_count"], 5)


class CurveTest(unittest.TestCase):
    def test_equity_curve_and_drawdown(self):
        closed = _trades()
        curve = ta.equity_curve(closed, initial_equity=1000.0)
        self.assertEqual(len(curve), 6)  # 含期初权益点
        self.assertAlmostEqual(curve["累计盈亏"].iloc[-1], -30.0)
        self.assertAlmostEqual(curve["权益"].iloc[-1], 970.0)
        dd = ta.max_drawdown(curve)
        self.assertAlmostEqual(dd["max_drawdown"], -13.64, places=2)
        self.assertAlmostEqual(dd["max_drawdown_amount"], -150.0)

    def test_calendar_matrix(self):
        weeks = ta.calendar_matrix(_trades(), 2026, 11)
        days = {cell["day"]: cell for week in weeks for cell in week if cell["day"]}
        self.assertEqual(days[3]["pnl"], 100.0)
        self.assertEqual(days[4]["count"], 1)


class FilterTest(unittest.TestCase):
    def test_period_filter(self):
        df = _trades()
        recent = ta.period_filter(df, "近30天", today=pd.Timestamp("2026-11-10").date())
        self.assertEqual(len(recent), 5)
        none = ta.period_filter(df, "近30天", today=pd.Timestamp("2027-02-01").date())
        self.assertEqual(len(none), 0)
        year = ta.period_filter(df, "今年", today=pd.Timestamp("2026-11-10").date())
        self.assertEqual(len(year), 5)

    def test_enrich_cost(self):
        out = ta.enrich(_trades())
        # 100 元盈利 / 100 股 -> 成本 10
        self.assertAlmostEqual(float(out.iloc[0]["成本价"]), 10.0)
        self.assertAlmostEqual(float(out.iloc[0]["单笔收益率"]), 10.0)


class ClosedTradeTest(unittest.TestCase):
    def _flow(self):
        return pd.DataFrame([
            {"日期": "2026-11-01", "代码": "600519", "名称": "茅台", "方向": "买入",
             "价格": 10, "数量": 100, "手续费": 1, "实现盈亏": 0},
            {"日期": "2026-11-02", "代码": "600519", "名称": "茅台", "方向": "买入",
             "价格": 12, "数量": 100, "手续费": 2, "实现盈亏": 0},
            {"日期": "2026-11-10", "代码": "600519", "名称": "茅台", "方向": "卖出",
             "价格": 15, "数量": 150, "手续费": 3, "实现盈亏": 0},
            {"日期": "2026-11-11", "代码": "600519", "名称": "茅台", "方向": "卖出",
             "价格": 9, "数量": 50, "手续费": 0, "实现盈亏": 0},
        ])

    def test_fifo_partial_and_fees(self):
        rows = ta.closed_trades(self._flow())
        self.assertEqual(len(rows), 2)
        first, second = rows.iloc[0], rows.iloc[1]
        self.assertAlmostEqual(first["买入价"], (100 * 10 + 50 * 12) / 150, places=4)
        self.assertAlmostEqual(first["实现盈亏"], 150 * 15 - 3 - (100 * 10 + 1 + 50 * 12 + 1), places=2)
        self.assertEqual(first["结果"], "盈利")
        self.assertEqual(first["匹配批次"], 2)
        self.assertAlmostEqual(second["实现盈亏"], 50 * 9 - (50 * 12 + 1), places=2)
        self.assertEqual(second["结果"], "亏损")

    def test_closed_summary_and_unmatched(self):
        summary = ta.closed_summary(ta.closed_trades(self._flow()))
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["win_rate"], 50.0)
        unmatched = pd.DataFrame([
            {"日期": "2026-11-01", "代码": "000001", "名称": "平安", "方向": "卖出",
             "价格": 10, "数量": 100, "手续费": 0, "实现盈亏": 0},
        ])
        rows = ta.closed_trades(unmatched)
        self.assertEqual(rows.iloc[0]["结果"], "未匹配")
        self.assertEqual(ta.closed_summary(rows)["count"], 0)


if __name__ == "__main__":
    unittest.main()
