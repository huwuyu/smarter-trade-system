"""蓄势观察池 / 盘中点火的纯逻辑测试（不依赖网络）。

运行：cd sts && .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

import ignition as ig  # noqa: E402


def make_coil_df(n=70, base=10.0, amp=0.018, shrink=0.7, drift=0.0, box=None):
    """构造低波动窄幅横盘的日线。"""
    idx = np.arange(n)
    closes = base * (1 + drift) ** idx * (1 + 0.002 * np.sin(idx * 1.7))
    highs = closes * (1 + amp / 2)
    lows = closes * (1 - amp / 2)
    if box is not None:
        hi, lo = box
        highs = np.minimum(highs, hi)
        lows = np.maximum(lows, lo)
    vols = np.full(n, 1_000_000.0)
    vols[-5:] *= shrink
    amounts = vols * 100 * closes
    return pd.DataFrame({
        "日期": pd.date_range("2026-08-01", periods=n, freq="B"),
        "开盘": closes, "收盘": closes, "最高": highs, "最低": lows,
        "成交量": vols, "成交额": amounts,
    })


def make_quote(**kw):
    q = {
        "名称": "测试股", "最新": 10.11, "昨收": 10.0, "今开": 10.06,
        "最高": 10.12, "最低": 10.05, "金额": 1.0e8, "总手": 1.0e5,
        "量比": 2.1, "涨幅": 1.1,
    }
    q.update(kw)
    return q


class CoilTest(unittest.TestCase):
    def test_low_vol_shrink_is_coil(self):
        m = ig.coil_metrics(make_coil_df())
        self.assertIsNotNone(m)
        v = ig.coil_verdict(m)
        self.assertTrue(v["is_coil"], v["fails"])
        self.assertGreaterEqual(v["score"], 60)
        self.assertAlmostEqual(m["amp20"], 1.8, places=1)
        # 5 日均量 / 20 日均量：近 5 日缩到 0.7 倍，20 日均值被摊薄后约 0.76
        self.assertLess(m["shrink"], 0.8)
        self.assertLess(m["spread"], 1.0)

    def test_high_vol_rejected(self):
        m = ig.coil_metrics(make_coil_df(amp=0.08))
        v = ig.coil_verdict(m)
        self.assertFalse(v["is_coil"])
        self.assertTrue(any("低波动" in f for f in v["fails"]))

    def test_no_shrink_rejected(self):
        m = ig.coil_metrics(make_coil_df(shrink=1.4))
        v = ig.coil_verdict(m)
        self.assertFalse(v["is_coil"])
        self.assertTrue(any("缩量" in f for f in v["fails"]))

    def test_downtrend_rejected(self):
        m = ig.coil_metrics(make_coil_df(drift=-0.006))
        v = ig.coil_verdict(m)
        self.assertFalse(v["is_coil"])
        joined = " ".join(v["fails"])
        self.assertIn("MA20", joined)

    def test_as_of_drops_today_bar(self):
        df = make_coil_df()
        today = df["日期"].iloc[-1].date()
        m = ig.coil_metrics(df, as_of=today)
        self.assertEqual(m["as_of"], df["日期"].iloc[-2].strftime("%Y-%m-%d"))

    def test_dataframe_too_short(self):
        self.assertIsNone(ig.coil_metrics(make_coil_df(n=20)))


class IgnitionTest(unittest.TestCase):
    def coil_item(self, hi5=10.20):
        return {
            "code": "600000", "name": "测试股", "score": 82.0,
            "levels": {"hi5": hi5, "lo5": 9.82, "ma5": 10.02, "ma10": 9.99, "ma20": 9.95},
            "metrics": {"amp20": 1.8, "shrink": 0.71, "spread": 0.8, "pos60": 52.0},
        }

    def test_gap_hold_fires_at_early_pct(self):
        sig = ig.ignition_signal(make_quote(), self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        self.assertTrue(sig["fired"], sig["fails"])
        self.assertEqual(sig["trigger"], "gap_hold")
        self.assertTrue(sig["early"])
        self.assertLess(sig["pct"], 2.0)
        self.assertAlmostEqual(sig["vwap"], 10.0, places=2)
        self.assertLess(sig["stop"], sig["price"])

    def test_vwap_reclaim(self):
        q = make_quote(最新=10.06, 今开=9.98, 最高=10.08, 最低=9.99, 涨幅=0.6, 量比=2.0)
        sig = ig.ignition_signal(q, self.coil_item(hi5=10.30),
                                 now=datetime(2026, 11, 30, 9, 50))
        self.assertTrue(sig["fired"], sig["fails"])
        self.assertIn("vwap_reclaim", sig["triggers"])

    def test_low_volume_rejected(self):
        sig = ig.ignition_signal(make_quote(量比=1.3), self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        self.assertFalse(sig["fired"])
        self.assertTrue(any("量比" in f for f in sig["fails"]))

    def test_too_late_rejected(self):
        # 3.5% 才触发，已经过了低吸/点火区
        sig = ig.ignition_signal(make_quote(最新=10.35, 涨幅=3.5, 最高=10.36),
                                 self.coil_item(hi5=10.20),
                                 now=datetime(2026, 11, 30, 10, 30))
        self.assertFalse(sig["fired"])
        self.assertTrue(any("已过点火区" in f for f in sig["fails"]))

    def test_below_vwap_rejected(self):
        q = make_quote(最新=9.97, 涨幅=-0.3, 今开=9.96, 最高=9.99, 最低=9.94)
        # 成交额 1e8 / 1e5 手 -> 均价 10.0，现价 9.97 在均价下方
        sig = ig.ignition_signal(q, self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        self.assertFalse(sig["fired"])
        self.assertTrue(any("均价下方" in f for f in sig["fails"]))

    def test_upper_retrace_rejected(self):
        q = make_quote(最新=10.05, 最高=10.30, 最低=10.00, 涨幅=0.5)
        sig = ig.ignition_signal(q, self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        self.assertFalse(sig["fired"])
        self.assertTrue(any("上影" in f for f in sig["fails"]))

    def test_open_five_minutes_noise_rejected(self):
        sig = ig.ignition_signal(make_quote(量比=1.9), self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 32))
        self.assertFalse(sig["fired"])
        self.assertTrue(any("噪声" in f for f in sig["fails"]))

    def test_box_break(self):
        q = make_quote(最新=10.25, 最高=10.26, 最低=10.05, 涨幅=2.5, 量比=2.3)
        q["金额"] = 10.25 * 1e5 * 100  # 让均价贴近现价
        sig = ig.ignition_signal(q, self.coil_item(hi5=10.20),
                                 now=datetime(2026, 11, 30, 10, 10))
        self.assertTrue(sig["fired"], sig["fails"])
        self.assertIn("box_break", sig["triggers"])

    def test_message_mentions_low_threshold(self):
        sig = ig.ignition_signal(make_quote(), self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        text = ig.ignition_message(self.coil_item(), sig,
                                   now=datetime(2026, 11, 30, 9, 45))
        self.assertIn("量比 2.1", text)
        self.assertIn("五日蓄势", text)
        self.assertIn("不等 2.5%", text)

    def test_scanner_style_quote_keys(self):
        q = {"name": "测试股", "price": 10.11, "prev_close": 10.0, "open": 10.06,
             "high": 10.12, "low": 10.05, "amount": 1.0e8, "volume": 1.0e5,
             "vr": 2.1, "pct": 1.1}
        sig = ig.ignition_signal(q, self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        self.assertTrue(sig["fired"], sig["fails"])
        self.assertAlmostEqual(sig["vwap"], 10.0, places=2)

    def test_message_forever_low_threshold_hint(self):
        # 文案必须明确「先报再确认」，避免用户以为还是旧的 2.5% 才报
        sig = ig.ignition_signal(make_quote(), self.coil_item(),
                                 now=datetime(2026, 11, 30, 9, 45))
        self.assertTrue(sig["fired"])
        text = ig.ignition_message(self.coil_item(), sig)
        self.assertIn("不等 2.5%", text)


class PoolTest(unittest.TestCase):
    def test_build_rows_and_io(self):
        import tempfile

        good = make_coil_df()
        seen = []
        out = ig.build_rows(
            ["600000", "600001"],
            lambda code: good if code == "600000" else None,
            names={"600000": "甲股份"},
            on_item=seen.append,
        )
        self.assertEqual(out["scanned"], 1)
        self.assertEqual(out["missing"], 1)
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(out["items"][0]["name"], "甲股份")
        self.assertEqual(len(seen), 1)

        path = Path(tempfile.mkdtemp()) / "coil_pool.json"
        ig.save_pool({"for_date": "2026-11-30", "items": out["items"]}, path)
        loaded = ig.load_pool(path)
        self.assertEqual(loaded["for_date"], "2026-11-30")
        self.assertEqual(ig.pool_codes(loaded), ["600000"])
        self.assertEqual(ig.pool_map(loaded)["600000"]["score"], out["items"][0]["score"])
        text = ig.pool_message(loaded, vr=1.8)
        self.assertIn("今日入池 1 只", text)
        self.assertIn("点火即报", text)


if __name__ == "__main__":
    unittest.main()
