"""红黑榜判定测试：市场否决不能被当成个股卖点。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.ui.pages import screener  # noqa: E402


class VetoSplitTest(unittest.TestCase):
    def test_market_and_stock_veto_split(self):
        scan = {
            "否决": "指数处于中长期下降趋势（MA60 下方且 MA60 下行），禁止开新仓；"
                    "公告风险[减持]：2026-11-20 股东减持计划",
        }
        stock, market = screener._split_vetoes(scan)
        self.assertIn("中长期下降", market)
        self.assertIn("公告风险", stock)

    def test_relative_strength_is_stock_specific(self):
        scan = {"否决": "20日跑输指数 9.1 个百分点"}
        stock, market = screener._split_vetoes(scan)
        self.assertTrue(stock)
        self.assertFalse(market)


class SellRankTest(unittest.TestCase):
    def test_market_only_veto_stays_green(self):
        scan = {"本地信号": "偏多观察", "距止损%": 8.0,
                "否决": "指数处于中长期下降趋势（MA60 下方且 MA60 下行），禁止开新仓"}
        stock, _market = screener._split_vetoes(scan)
        self.assertEqual(screener._sell_rank(scan, stock), 2)

    def test_stock_veto_is_red(self):
        scan = {"本地信号": "偏多观察", "距止损%": 8.0,
                "否决": "公告风险[减持]：股东减持计划"}
        stock, _ = screener._split_vetoes(scan)
        self.assertEqual(screener._sell_rank(scan, stock), 0)

    def test_sell_signal_and_below_stop_are_red(self):
        self.assertEqual(screener._sell_rank({"本地信号": "卖点信号"}), 0)
        self.assertEqual(screener._sell_rank({"本地信号": "观望", "距止损%": -1.2}), 0)

    def test_near_stop_or_bearish_is_orange(self):
        self.assertEqual(screener._sell_rank({"本地信号": "观望", "距止损%": 2.0}), 1)
        self.assertEqual(screener._sell_rank({"本地信号": "偏空观察", "距止损%": 9.0}), 1)

    def test_error_is_gray(self):
        self.assertEqual(screener._sell_rank({"错误": "网络超时"}), 3)


if __name__ == "__main__":
    unittest.main()
