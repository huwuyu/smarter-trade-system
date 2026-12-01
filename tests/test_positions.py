"""修改持仓服务测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import positions  # noqa: E402


class PositionUpdateTest(unittest.TestCase):
    def test_update_does_not_touch_cash(self):
        df = pd.DataFrame([{
            "代码": "510310", "名称": "沪深300ETF", "持仓数量": 100, "可用数量": 100,
            "成本价": 4.0, "现价": 4.2, "市值": 420, "浮动盈亏": 20,
            "盈亏比例": 5, "资产类型": "股票", "板块": "未分类", "备注": "", "自选": False,
        }])
        meta = {"available_cash": 1000.0, "other_assets": 0.0}
        saved = {}
        with tempfile.TemporaryDirectory() as td:
            with patch.object(positions, "load_portfolio", return_value=(df, meta)), \
                 patch.object(positions, "save_portfolio", side_effect=lambda d, m: saved.update({"df": d, "meta": m})), \
                 patch.object(positions, "POSITION_ADJUSTMENT_CSV", Path(td) / "adj.csv"):
                res = positions.update_position("510310", quantity=200, cost=4.1, watch=True, reason="对账")
        self.assertEqual(res["quantity"], 200)
        self.assertEqual(saved["df"].iloc[0]["持仓数量"], 200)
        self.assertEqual(saved["meta"]["available_cash"], 1000.0)
        self.assertTrue(bool(saved["df"].iloc[0]["自选"]))


if __name__ == "__main__":
    unittest.main()
