"""蓄势池构建 / 文件读写测试（不联网）。

运行：cd sts && .venv/bin/python -m unittest tests.test_ignition -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import entry_rules as er  # noqa: E402
from sts.strategy import ignition as ig  # noqa: E402


def make_df(n=40, end=10.0, peak=10.0):
    closes = list(np.linspace(end * 0.95, peak, n - 3))
    closes += [peak * 1.002, peak * 0.996, peak * 0.992]
    closes = np.asarray(closes, dtype=float)
    highs = closes * 1.008
    lows = closes * 0.992
    vols = np.full(n, 1_000_000.0)
    vols[-3:] = [0.55e6, 0.60e6, 0.62e6]
    return pd.DataFrame({
        "日期": pd.date_range("2026-10-01", periods=n, freq="B"),
        "开盘": closes, "收盘": closes, "最高": highs, "最低": lows,
        "成交量": vols, "成交额": vols * 100 * closes,
    })


class BuildRowsTest(unittest.TestCase):
    def test_only_passed_setups_enter_pool(self):
        good = make_df()
        high = good.copy()
        high.loc[high.index[-1], "收盘"] = float(high["收盘"].iloc[-1]) * 1.05
        high.loc[high.index[-1], "最高"] = float(high["收盘"].iloc[-1]) * 1.05
        seen = []
        out = ig.build_rows(
            ["600000", "600001"],
            lambda code: good if code == "600000" else None,
            names={"600000": "甲股份"},
            on_item=seen.append,
        )
        self.assertEqual(out["scanned"], 1)
        self.assertEqual(out["missing"], 1)
        self.assertEqual([it["code"] for it in out["items"]], ["600000"])
        self.assertEqual(out["items"][0]["name"], "甲股份")
        self.assertEqual(len(seen), 1)

    def test_pool_io_and_message(self):
        out = ig.build_rows(["600000"], lambda code: make_df())
        path = Path(tempfile.mkdtemp()) / "coil_pool.json"
        ig.save_pool({"for_date": "2026-11-30", "items": out["items"]}, path)
        loaded = ig.load_pool(path)
        self.assertEqual(loaded["for_date"], "2026-11-30")
        self.assertEqual(ig.pool_codes(loaded), ["600000"])
        self.assertIn("600000", ig.pool_map(loaded))
        text = ig.pool_message(loaded)
        self.assertIn("今日入池 1 只", text)
        self.assertIn("MA5偏离", text)
        self.assertIn("主力净流出", text)

    def test_deadline_stops_early(self):
        import time
        out = ig.build_rows(
            ["600000", "600001", "600002"],
            lambda code: make_df(),
            deadline=time.monotonic() - 1,
        )
        self.assertEqual(out["scanned"], 0)
        self.assertEqual(out["items"], [])


if __name__ == "__main__":
    unittest.main()
