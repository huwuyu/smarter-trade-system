"""监控范围不应把场外基金送进股票行情接口。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.monitor import pool  # noqa: E402


class MonitorFundFilterTest(unittest.TestCase):
    def test_holdings_and_custom_exclude_funds(self):
        df = pd.DataFrame([
            {"代码": "510310", "名称": "沪深300ETF", "持仓数量": 100, "资产类型": "股票"},
            {"代码": "004042", "名称": "华夏鼎茂债券A", "持仓数量": 100, "资产类型": "场外基金"},
        ])
        with patch.object(pool, "load_portfolio", return_value=(df, {})):
            self.assertEqual(pool._watch_codes({"watch_mode": "我的持仓"}), ["510310"])
            self.assertEqual(
                pool._watch_codes({"watch_mode": "自定义代码", "codes": ["004042", "510310"]}),
                ["510310"],
            )


if __name__ == "__main__":
    unittest.main()
