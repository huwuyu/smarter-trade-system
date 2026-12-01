"""现金设置：校准余额、总资产、调整记录。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import cash  # noqa: E402


class CashTest(unittest.TestCase):
    def _run(self, target=2000.0):
        df = pd.DataFrame([{"代码": "600519", "持仓数量": 1, "成本价": 1, "市值": 1000.0}])
        meta = {"available_cash": 500.0, "total_assets": 1500.0}
        saved = {}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cash_log.csv"
            with patch.object(cash, "load_portfolio", return_value=(df, meta)), \
                 patch.object(cash, "portfolio_summary", return_value={
                     "market_value": 1000.0, "total_assets": 1500.0,
                 }), \
                 patch.object(cash, "save_portfolio", side_effect=lambda d, m: saved.update(m)):
                res = cash.set_cash(target, reason="对账", note="test", path=path)
            hist = cash.history(path)
        return res, saved, hist

    def test_set_cash_updates_meta_and_total(self):
        res, saved, hist = self._run(2000.0)
        self.assertEqual(res["before"], 500.0)
        self.assertEqual(res["after"], 2000.0)
        self.assertEqual(res["delta"], 1500.0)
        self.assertEqual(saved["available_cash"], 2000.0)
        self.assertEqual(saved["total_assets"], 3000.0)
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist.iloc[0]["调整后"], 2000.0)

    def test_invalid_cash_rejected(self):
        with self.assertRaises(cash.CashError):
            cash.set_cash("not-a-number")


if __name__ == "__main__":
    unittest.main()
