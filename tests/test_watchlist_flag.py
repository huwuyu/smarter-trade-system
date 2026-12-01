"""自选标记与持仓数量解耦测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.data.portfolio_store import normalize_portfolio  # noqa: E402


class WatchFlagTest(unittest.TestCase):
    def test_zero_position_can_remove_watch(self):
        df = pd.DataFrame([{
            "代码": "600000", "名称": "浦发银行", "持仓数量": 0, "可用数量": 0,
            "成本价": 0, "现价": 10, "市值": 0, "浮动盈亏": 0, "盈亏比例": 0,
            "资产类型": "股票", "板块": "银行", "备注": "", "自选": False,
        }])
        out = normalize_portfolio(df)
        self.assertTrue(out.empty)

    def test_zero_position_can_keep_watch(self):
        df = pd.DataFrame([{
            "代码": "600000", "名称": "浦发银行", "持仓数量": 0, "可用数量": 0,
            "成本价": 0, "现价": 10, "市值": 0, "浮动盈亏": 0, "盈亏比例": 0,
            "资产类型": "股票", "板块": "银行", "备注": "", "自选": True,
        }])
        out = normalize_portfolio(df)
        self.assertTrue(bool(out.loc[0, "自选"]))


if __name__ == "__main__":
    unittest.main()
