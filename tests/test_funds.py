"""场外基金持仓服务测试：新增/刷新/移除与组合统计。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import funds  # noqa: E402


class FundServiceTest(unittest.TestCase):
    def test_upsert_fund_updates_portfolio_and_meta(self):
        saved = {}
        with patch.object(funds, "fund_basic", return_value={"name": "华夏鼎茂债券A", "type": "债券型"}), \
             patch.object(funds, "fund_nav", return_value={"nav": 1.5, "date": "2026-11-30"}), \
             patch.object(funds, "load_portfolio", return_value=(pd.DataFrame(), {"available_cash": 1000.0})), \
             patch.object(funds, "save_portfolio", side_effect=lambda d, m: saved.update({"df": d, "meta": m})):
            row = funds.upsert_fund("004042", 1000, 1.4)
        self.assertEqual(row["代码"], "004042")
        self.assertEqual(row["资产类型"], "场外基金")
        self.assertEqual(row["市值"], 1500.0)
        self.assertEqual(saved["meta"]["market_value"], 1500.0)
        self.assertEqual(saved["meta"]["total_assets"], 2500.0)

    def test_refresh_navs(self):
        df = pd.DataFrame([{
            "代码": "004042", "名称": "华夏鼎茂债券A", "持仓数量": 1000, "可用数量": 1000,
            "成本价": 1.4, "现价": 1.4, "市值": 1400, "浮动盈亏": 0, "盈亏比例": 0,
            "资产类型": "场外基金", "板块": "场外基金", "备注": "", "自选": False,
        }])
        saved = {}
        with patch.object(funds, "fund_nav", return_value={"nav": 1.5, "date": "2026-11-30"}), \
             patch.object(funds, "load_portfolio", return_value=(df, {"available_cash": 1000.0})), \
             patch.object(funds, "save_portfolio", side_effect=lambda d, m: saved.update({"df": d, "meta": m})):
            res = funds.refresh_navs()
        self.assertEqual(res["updated"], 1)
        self.assertEqual(saved["df"].iloc[0]["现价"], 1.5)
        self.assertEqual(saved["df"].iloc[0]["市值"], 1500.0)

    def test_set_watch(self):
        df = pd.DataFrame([{
            "代码": "004042", "名称": "华夏鼎茂债券A", "持仓数量": 1000, "可用数量": 1000,
            "成本价": 1.4, "现价": 1.4, "市值": 1400, "浮动盈亏": 0, "盈亏比例": 0,
            "资产类型": "场外基金", "板块": "—", "备注": "", "自选": False,
        }])
        saved = {}
        with patch.object(funds, "load_portfolio", return_value=(df, {"available_cash": 1000.0})), \
             patch.object(funds, "save_portfolio", side_effect=lambda d, m: saved.update({"df": d})):
            self.assertTrue(funds.set_watch("004042", True))
        self.assertTrue(bool(saved["df"].iloc[0]["自选"]))


if __name__ == "__main__":
    unittest.main()
