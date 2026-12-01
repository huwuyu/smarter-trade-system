"""数据源适配与持仓字段校验测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.data.funds import normalize_holding_frame  # noqa: E402
from sts.data.portfolio_store import normalize_portfolio  # noqa: E402


class HoldingAdapterTest(unittest.TestCase):
    def test_alias_and_types(self):
        raw = pd.DataFrame([{
            "code": "300750", "name": "宁德时代", "weight": "0.12",
            "shares": "1.6", "market_value": "642.72", "quarter": "2026年3季度",
        }])
        out = normalize_holding_frame(raw, "股票")
        self.assertEqual(list(out.columns), ["股票代码", "股票名称", "占净值比例", "持股数", "持仓市值", "季度"])
        self.assertEqual(out.iloc[0]["股票代码"], "300750")
        self.assertIsInstance(out.iloc[0]["占净值比例"], float)


class AssetTypeTest(unittest.TestCase):
    def test_unknown_type_and_sector(self):
        df = pd.DataFrame([{
            "代码": "1", "名称": "测试", "持仓数量": 100, "可用数量": 100,
            "成本价": 1, "现价": 1, "市值": 100, "浮动盈亏": 0, "盈亏比例": 0,
            "资产类型": "未知类型", "板块": "—", "备注": "", "自选": False,
        }])
        out = normalize_portfolio(df)
        self.assertEqual(out.iloc[0]["代码"], "000001")
        self.assertEqual(out.iloc[0]["资产类型"], "其他")
        self.assertEqual(out.iloc[0]["板块"], "未分类")


if __name__ == "__main__":
    unittest.main()
