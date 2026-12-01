"""entry_rules 单元测试：覆盖 4 项规格与边界，不联网。

运行：cd sts && .venv/bin/python -m unittest tests.test_entry_rules -v
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import entry_rules as er  # noqa: E402


def make_df(n=40, end=10.0, amp=1.6, bearish=False):
    """构造「均线附近 + 5日中低位 + 最后3日缩量回调」的标准日线。"""
    if bearish:
        closes = np.linspace(end * 1.12, end, n)
    else:
        closes = list(np.linspace(end * 0.95, end * 1.005, n - 3))
        closes += [end * 1.004, end * 0.998, end * 0.994]
        closes = np.asarray(closes, dtype=float)
    highs = closes * (1 + amp / 200)
    lows = closes * (1 - amp / 200)
    vols = np.full(n, 1_000_000.0)
    vols[-5:-3] = 1_200_000.0
    vols[-3:] = [0.55e6, 0.60e6, 0.62e6]
    return pd.DataFrame({
        "日期": pd.date_range("2026-10-01", periods=n, freq="B"),
        "开盘": closes, "收盘": closes, "最高": highs, "最低": lows,
        "成交量": vols, "成交额": vols * 100 * closes,
    })


def with_last_close(df, close):
    d = df.copy()
    d.loc[d.index[-1], "收盘"] = close
    d.loc[d.index[-1], "最高"] = max(float(d.loc[d.index[-1], "最高"]), close * 1.004)
    d.loc[d.index[-1], "最低"] = min(float(d.loc[d.index[-1], "最低"]), close * 0.996)
    return d


def make_quote(**kw):
    q = {
        "名称": "测试股", "最新": 10.25, "昨收": 10.0, "今开": 10.02,
        "最高": 10.28, "最低": 10.12, "金额": 10.16e8, "总手": 1.0e6,
        "量比": 1.7, "涨幅": 2.5,
    }
    q.update(kw)
    return q


def setup_from(df):
    m = er.five_day_metrics(df)
    v = er.five_day_check(m)
    return {"passed": v["passed"], "metrics": m, "levels": v["levels"], "fails": v["fails"]}


RISK_ON = {"state": "risk_on", "long_trend": "up"}
RISK_OFF = {"state": "risk_off", "long_trend": "down"}
FUND_OK = {"main_net": 3e7, "main_pct": 3.0, "amount": 1e9}


class FiveDayTest(unittest.TestCase):
    def test_good_setup_passes(self):
        m = er.five_day_metrics(make_df())
        v = er.five_day_check(m)
        self.assertTrue(v["passed"], v["fails"])
        self.assertGreaterEqual(v["score"], 60)

    def test_ma5_dev_too_high_rejected(self):
        m = er.five_day_metrics(make_df(end=10.0)); m = er.five_day_metrics(with_last_close(make_df(), 10.55))
        v = er.five_day_check(m)
        self.assertFalse(v["passed"])
        self.assertTrue(any("MA5偏离" in f for f in v["fails"]))

    def test_ma5_dev_too_low_rejected(self):
        m = er.five_day_metrics(with_last_close(make_df(), 9.55))
        v = er.five_day_check(m)
        self.assertFalse(v["passed"])
        self.assertTrue(any("MA5偏离" in f for f in v["fails"]))

    def test_pos5_too_high_rejected(self):
        base = make_df()
        hi5 = float(base["最高"].tail(5).max()); lo5 = float(base["最低"].tail(5).min())
        m = er.five_day_metrics(with_last_close(base, lo5 + (hi5 - lo5) * 0.62))
        v = er.five_day_check(m)
        self.assertFalse(v["passed"])
        self.assertTrue(any("5日位置" in f for f in v["fails"]))

    def test_pullback_not_enough_rejected(self):
        df = make_df().copy()
        df.loc[df.index[-1], "收盘"] = float(df["收盘"].iloc[-2]) * 1.01
        df.loc[df.index[-1], "成交量"] = 2.0e6
        df.loc[df.index[-2], "成交量"] = 2.0e6
        m = er.five_day_metrics(df)
        v = er.five_day_check(m)
        self.assertFalse(v["passed"])
        self.assertTrue(any("缩量仅" in f for f in v["fails"]))

    def test_bearish_ma_rejected(self):
        m = er.five_day_metrics(make_df(bearish=True))
        v = er.five_day_check(m)
        self.assertFalse(v["passed"])
        self.assertTrue(any("空头排列" in f for f in v["fails"]) or m["ma5_dev"] < -1)

    def test_as_of_drops_today_bar(self):
        df = make_df()
        today = df["日期"].iloc[-1].date()
        m = er.five_day_metrics(df, as_of=today)
        self.assertEqual(m["as_of"], df["日期"].iloc[-2].strftime("%Y-%m-%d"))


class DynamicThresholdTest(unittest.TestCase):
    def test_low_vol_floor_below_level1_min(self):
        s = setup_from(make_df())
        floor, amp = er.dynamic_floor(s)
        self.assertLess(floor, er.DEFAULT_RULES.l1_min)
        self.assertAlmostEqual(floor, 1.2 * amp, places=2)

    def test_high_vol_floor_above_level1_max(self):
        s = setup_from(make_df(amp=8.0))
        floor, _ = er.dynamic_floor(s)
        self.assertGreater(floor, er.DEFAULT_RULES.l1_max)

    def test_low_vol_triggers_early(self):
        s = setup_from(make_df())
        sig = er.intraday_trigger(make_quote(), s, now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(sig["level"], 1, sig["fails"])
        self.assertLess(sig["pct"], 3.0)

    def test_high_vol_small_move_rejected(self):
        s = setup_from(make_df(amp=8.0))
        sig = er.intraday_trigger(
            make_quote(最新=10.25, 涨幅=2.5), s, now=datetime(2026, 11, 30, 9, 45)
        )
        self.assertEqual(sig["level"], 0)
        self.assertTrue(any("动态阈值" in f for f in sig["fails"]))


class TwoLevelTest(unittest.TestCase):
    def test_level2_on_6pct(self):
        sig = er.intraday_trigger(
            make_quote(最新=10.65, 涨幅=6.5, 最高=10.7),
            setup_from(make_df()), now=datetime(2026, 11, 30, 9, 45),
        )
        self.assertEqual(sig["level"], 2)

    def test_level2_on_upper_shadow(self):
        sig = er.intraday_trigger(
            make_quote(最新=10.2, 涨幅=2.0, 最高=10.6, 最低=10.0),
            setup_from(make_df()), now=datetime(2026, 11, 30, 9, 45),
        )
        self.assertEqual(sig["level"], 2)
        self.assertTrue(any("上影" in r for r in sig["reasons"]))

    def test_level2_any_time(self):
        sig = er.intraday_trigger(
            make_quote(最新=10.65, 涨幅=6.5),
            setup_from(make_df()), now=datetime(2026, 11, 30, 14, 30),
        )
        self.assertEqual(sig["level"], 2)

    def test_past_launch_zone_no_signal(self):
        sig = er.intraday_trigger(
            make_quote(最新=10.45, 涨幅=4.5),
            setup_from(make_df()), now=datetime(2026, 11, 30, 9, 45),
        )
        self.assertEqual(sig["level"], 0)
        self.assertTrue(any("已过启动区" in f for f in sig["fails"]))

    def test_overheat_message(self):
        sig = er.intraday_trigger(
            make_quote(最新=10.65, 涨幅=6.5),
            setup_from(make_df()), now=datetime(2026, 11, 30, 9, 45),
        )
        text = er.entry_message(sig, "600000", "测试股", setup_from(make_df()))
        self.assertIn("严禁新开仓", text)
        self.assertIn("过热", text)


class IntradayGateTest(unittest.TestCase):
    def test_outside_window_rejected(self):
        sig = er.intraday_trigger(
            make_quote(), setup_from(make_df()), now=datetime(2026, 11, 30, 10, 31)
        )
        self.assertEqual(sig["level"], 0)
        self.assertTrue(any("黄金窗口" in f for f in sig["fails"]))

    def test_low_volume_rejected(self):
        sig = er.intraday_trigger(
            make_quote(量比=1.4), setup_from(make_df()),
            now=datetime(2026, 11, 30, 9, 45),
        )
        self.assertTrue(any("量比" in f for f in sig["fails"]))

    def test_vwap_dev_too_high_rejected(self):
        # 金额推高，使现价高于均价 2% 以上
        sig = er.intraday_trigger(
            make_quote(金额=9.9e8), setup_from(make_df()),
            now=datetime(2026, 11, 30, 9, 45),
        )
        self.assertTrue(any("均价" in f for f in sig["fails"]))

    def test_vwap_dev_too_low_rejected(self):
        sig = er.intraday_trigger(
            make_quote(金额=10.26e8), setup_from(make_df()),
            now=datetime(2026, 11, 30, 9, 45),
        )
        self.assertTrue(any("均价" in f for f in sig["fails"]))

    def test_gap_up_hold_is_breakout(self):
        q = make_quote(今开=10.15, 最高=10.27, 最低=10.16)
        sig = er.intraday_trigger(q, setup_from(make_df()), now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(sig["level"], 1, sig["fails"])
        self.assertTrue(sig["breakout"])

    def test_english_quote_keys(self):
        q = {"name": "测试", "price": 10.25, "prev_close": 10.0, "open": 10.02,
             "high": 10.28, "low": 10.12, "amount": 10.16e8, "volume": 1.0e6,
             "vr": 1.7, "pct": 2.5}
        sig = er.intraday_trigger(q, setup_from(make_df()), now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(sig["level"], 1, sig["fails"])


class RiskGateTest(unittest.TestCase):
    def test_main_outflow_rejects(self):
        d = er.decide(make_quote(), setup_from(make_df()),
                      {"main_net": -1e7, "main_pct": -1.0, "amount": 1e9},
                      RISK_ON, now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "reject")
        self.assertEqual(er.entry_message(d, "600000", "测试", setup_from(make_df())), "")

    def test_risk_off_downgrades_to_observe(self):
        d = er.decide(make_quote(), setup_from(make_df()), FUND_OK, RISK_OFF,
                      now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "observe")
        text = er.entry_message(d, "600000", "测试", setup_from(make_df()))
        self.assertIn("禁止开新仓", text)
        self.assertIn("仅观察", text)

    def test_fund_and_risk_off_prefers_reject(self):
        d = er.decide(make_quote(), setup_from(make_df()),
                      {"main_net": -1e7, "amount": 1e9}, RISK_OFF,
                      now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "reject")

    def test_fund_missing_observes(self):
        d = er.decide(make_quote(), setup_from(make_df()), None, RISK_ON,
                      now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "observe")
        self.assertIn("资金数据缺失", " ".join(d["gate"]["reasons"]))

    def test_weak_fund_still_buys_with_warning(self):
        d = er.decide(make_quote(), setup_from(make_df()),
                      {"main_net": 5e6, "main_pct": 0.5, "amount": 1e9}, RISK_ON,
                      now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "buy")
        self.assertFalse(d["gate"]["fund_strong"])
        text = er.entry_message(d, "600000", "测试", setup_from(make_df()))
        self.assertIn("占比偏弱", text)

    def test_buy_message_contains_gate_details(self):
        d = er.decide(make_quote(), setup_from(make_df()), FUND_OK, RISK_ON,
                      now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "buy")
        text = er.entry_message(d, "600000", "测试", setup_from(make_df()))
        self.assertIn("启动买点", text)
        self.assertIn("主力净流入", text)
        self.assertIn("止损", text)

    def test_five_day_fail_downgrades(self):
        bad = dict(setup_from(make_df()))
        bad["passed"] = False
        bad["fails"] = ["MA5偏离 +3.0%，高于 +2.0%"]
        d = er.decide(make_quote(), bad, FUND_OK, RISK_ON,
                      now=datetime(2026, 11, 30, 9, 45))
        self.assertEqual(d["action"], "observe")
        text = er.entry_message(d, "600000", "测试", bad)
        self.assertIn("未通过五日位置", text)


if __name__ == "__main__":
    unittest.main()
