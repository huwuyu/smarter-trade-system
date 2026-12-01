"""神奇九转测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.core.indicators import td_sequential  # noqa: E402


class TDTest(unittest.TestCase):
    def test_high_nine(self):
        df = pd.DataFrame({"收盘": list(range(1, 21))})
        out = td_sequential(df)
        self.assertEqual(out["TD"].tolist().count("高9"), 1)
        self.assertEqual(out.loc[out["TD"] == "高9", "收盘"].iloc[0], 13)

    def test_low_nine(self):
        df = pd.DataFrame({"收盘": list(range(20, 0, -1))})
        out = td_sequential(df)
        self.assertEqual(out["TD"].tolist().count("低9"), 1)
        self.assertEqual(out.loc[out["TD"] == "低9", "收盘"].iloc[0], 8)


if __name__ == "__main__":
    unittest.main()
