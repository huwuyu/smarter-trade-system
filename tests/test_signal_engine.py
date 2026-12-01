"""signal_engine 单元测试：不依赖网络，全部用合成数据。

运行：cd sts && .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.strategy import signal_engine as se  # noqa: E402


def make_df(closes, volumes=None, highs=None, lows=None):
    n = len(closes)
    closes = np.asarray(closes, dtype=float)
    if volumes is None:
        volumes = np.full(n, 10000.0)
    if highs is None:
        highs = closes * 1.01
    if lows is None:
        lows = closes * 0.99
    df = pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=n, freq="B"),
        "收盘": closes, "最高": highs, "最低": lows,
        "成交量": np.asarray(volumes, dtype=float),
    })
    close = df["收盘"]
    df["MA5"] = close.rolling(5).mean()
    df["MA20"] = close.rolling(20).mean()
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    df["DIF"], df["DEA"], df["MACD"] = dif, dea, 2 * (dif - dea)
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    df["RSI14"] = 100 - 100 / (1 + rs)
    return df


class RegimeTest(unittest.TestCase):
    def test_risk_off(self):
        # 阴跌 120 天：价格在 MA20 下方，MA20 下行
        closes = list(np.linspace(100, 70, 120))
        df = pd.DataFrame({
            "date": pd.date_range("2026-01-01", periods=120, freq="B"),
            "close": closes, "high": np.array(closes) * 1.01,
            "low": np.array(closes) * 0.99,
        })
        res = se._regime_from_frame(df)
        self.assertEqual(res["state"], "risk_off")

    def test_risk_on(self):
        closes = list(np.linspace(70, 100, 120))
        df = pd.DataFrame({
            "date": pd.date_range("2026-01-01", periods=120, freq="B"),
            "close": closes, "high": np.array(closes) * 1.01,
            "low": np.array(closes) * 0.99,
        })
        self.assertEqual(se._regime_from_frame(df)["state"], "risk_on")


class LimitGuardTest(unittest.TestCase):
    def test_two_limit_downs_trigger(self):
        # 先涨到 13，再连续两个 -10%
        closes = list(np.linspace(8, 13, 40)) + [11.7, 10.53]
        df = make_df(closes)
        reasons = se.limit_guard(df, len(df) - 1)
        joined = " ".join(reasons)
        self.assertIn("跌停", joined)
        self.assertIn("两日累计", joined)

    def test_normal_pullback_not_triggered(self):
        closes = list(np.linspace(10, 12, 40)) + [11.8]
        df = make_df(closes)
        self.assertEqual(se.limit_guard(df, len(df) - 1), [])


class EvaluateTest(unittest.TestCase):
    def test_crash_stock_buy_is_vetoed(self):
        # 连续跌停的票，即使 v1 给出买点，v2 也必须否决
        closes = list(np.linspace(8, 14, 60)) + [12.6, 11.34, 10.21, 9.19]
        df = make_df(closes, volumes=[1e4] * 60 + [3e4] * 4)
        fake_buy = lambda *a, **k: {"signal": "买点信号", "score": 3, "reasons": ["测试"]}
        res = se.evaluate(df, len(df) - 1, code="603366", base_fn=fake_buy,
                          regime={"state": "neutral"}, index_df=None, use_events=False)
        self.assertEqual(res["base_signal"], "买点信号")
        self.assertNotEqual(res["signal"], "买点信号")
        self.assertTrue(res["vetoes"])
        self.assertIn("跌停", " ".join(res["vetoes"]))

    def test_uptrend_buy_allowed_risk_on(self):
        closes = list(np.linspace(10, 12, 60)) + [12.1, 12.4, 12.7]
        df = make_df(closes, volumes=[1e4] * 62 + [2e4])
        res = se.evaluate(df, len(df) - 1, code=None,
                          regime={"state": "risk_on"}, index_df=None, use_events=False)
        self.assertIn(res["signal"], ("买点信号", "偏多观察"))
        if res["signal"] == "买点信号":
            self.assertGreater(res["position"], 0)
            self.assertLess(res["stop_loss"], float(df["收盘"].iloc[-1]))

    def test_risk_off_caps_position(self):
        closes = list(np.linspace(12, 14, 60)) + [14.2]
        df = make_df(closes, volumes=[1e4] * 60 + [2e4])
        fake_buy = lambda *a, **k: {"signal": "买点信号", "score": 5, "reasons": ["测试"]}
        res = se.evaluate(df, len(df) - 1, code=None, base_fn=fake_buy,
                          regime={"state": "risk_off"}, index_df=None, use_events=False)
        self.assertLessEqual(res["position"], se.MAX_SINGLE_WEIGHT["risk_off"])
        self.assertGreater(res["position"], 0)

    def test_position_shrinks_with_wider_stop(self):
        closes = list(np.linspace(10, 12, 60)) + [12.1]
        tight = make_df(closes, lows=np.array(closes) * 0.998)
        wide = make_df(closes, lows=np.array(closes) * 0.94, highs=np.array(closes) * 1.06)
        fake_buy = lambda *a, **k: {"signal": "买点信号", "score": 5, "reasons": ["测试"]}
        kw = dict(base_fn=fake_buy, regime={"state": "risk_on"}, index_df=None, use_events=False)
        p_tight = se.evaluate(tight, len(tight) - 1, **kw)["position"]
        p_wide = se.evaluate(wide, len(wide) - 1, **kw)["position"]
        self.assertGreater(p_tight, p_wide)

    def test_strength_and_history_fields(self):
        closes = list(np.linspace(10, 12, 60)) + [12.1]
        df = make_df(closes)
        res = se.evaluate(df, len(df) - 1, code=None,
                          regime={"state": "risk_on"}, index_df=None, use_events=False)
        self.assertGreaterEqual(res["strength"], 0)
        self.assertLessEqual(res["strength"], 100)
        self.assertIn("history", res)

    def test_base_signal_matches_app(self):
        from sts.data.portfolio_store import normalize_portfolio
        from sts.strategy.daily import evaluate_trade_signal
        from sts.monitor.pool import _chg_alert_reason, _vol_threshold
        vec = dict(price=10.5, ma5=10.2, ma20=9.8, dif=0.2, dea=0.1, macd=0.2,
                   rsi=45, change_pct=1.2, volume_ratio=1.6, high20=11.0, low20=9.0)
        a = evaluate_trade_signal(vec["price"], vec["ma5"], vec["ma20"],
                                      vec["dif"], vec["dea"], vec["macd"], vec["rsi"],
                                      vec["change_pct"], vec["volume_ratio"],
                                      vec["high20"], vec["low20"])
        b = se.base_signal(**vec)
        self.assertEqual((a["signal"], a["score"]), (b["signal"], b["score"]))


class NewFiltersTest(unittest.TestCase):
    def test_long_trend_down_blocks_buy(self):
        closes = list(np.linspace(10, 12, 60)) + [12.1]
        df = make_df(closes)
        fake_buy = lambda *a, **k: {"signal": "买点信号", "score": 5, "reasons": ["测试"]}
        res = se.evaluate(df, len(df) - 1, code=None, base_fn=fake_buy,
                          regime={"state": "risk_on", "long_trend": "down"},
                          index_df=None, use_events=False)
        self.assertEqual(res["signal"], "偏多观察")
        self.assertTrue(any("中长期下降" in v for v in res["vetoes"]))

    def test_vol_targeting_shrinks_high_vol(self):
        base = list(np.linspace(10, 12, 60)) + [12.1]
        low = make_df(base)
        # 每天 ±6% 来回震荡，实现波动率远高于低波动样本
        high = make_df([10 * (1.06 if i % 2 else 0.94) for i in range(len(base))])
        fake_buy = lambda *a, **k: {"signal": "买点信号", "score": 5, "reasons": ["测试"]}
        kw = dict(base_fn=fake_buy, regime={"state": "risk_on", "long_trend": "up"},
                  index_df=None, use_events=False)
        p_low = se.evaluate(low, len(low) - 1, **kw)
        p_high = se.evaluate(high, len(high) - 1, **kw)
        self.assertLess(p_high["position"], p_low["position"])


class MeanReversionTest(unittest.TestCase):
    def test_oversold_generates_buy_with_stop_and_hold(self):
        from sts.strategy import strategies
        closes = [10.0] * 30 + [9.2]   # 单日急跌，跌破布林下轨
        df = make_df(closes)
        df.loc[df.index[-1], "RSI14"] = 22.0
        last = strategies.build_mr_signals(df)[-1]
        self.assertEqual(last["signal"], "买点信号")
        self.assertLess(last["stop"], closes[-1])
        self.assertAlmostEqual(last["stop"], round(closes[-1] * 0.97, 3), places=3)
        self.assertEqual(last["time_stop"], 3)

    def test_rebound_generates_sell(self):
        from sts.strategy import strategies
        df = make_df([10.0] * 40)
        df.loc[df.index[-1], "RSI14"] = 62.0
        self.assertEqual(strategies.build_mr_signals(df)[-1]["signal"], "卖点信号")


class ScannerTest(unittest.TestCase):
    def test_board_filter_excludes_star_and_bse(self):
        from sts.strategy import scanner
        self.assertFalse(scanner._allowed("688001"))
        self.assertFalse(scanner._allowed("689009"))
        self.assertFalse(scanner._allowed("830799"))
        self.assertTrue(scanner._allowed("600000"))
        self.assertTrue(scanner._allowed("000001"))
        # 创业板默认排除，显式放开才可用
        self.assertFalse(scanner._allowed("300750"))
        self.assertTrue(scanner._allowed("300750", exclude_gem=False))

    def test_screen_thresholds(self):
        from sts.strategy import scanner
        quotes = {
            "600000": {"name": "A", "price": 10.0, "pct": 3.0, "amount": 5e8, "vr": 2.0},
            "000001": {"name": "B", "price": 10.0, "pct": 0.5, "amount": 5e8, "vr": 2.0},
            "600001": {"name": "C", "price": 10.0, "pct": 3.0, "amount": 1e7, "vr": 2.0},
        }
        rows = scanner.screen(quotes, top=5)
        codes = [r["code"] for r in rows]
        self.assertIn("600000", codes)
        self.assertNotIn("000001", codes)   # 涨幅不够
        self.assertNotIn("600001", codes)   # 成交额不够


class MarginTest(unittest.TestCase):
    def test_classify_levels(self):
        from sts.data import margin_data as md
        self.assertEqual(md.classify(9e8, 100.0)["level"], "high")   # 9%
        self.assertEqual(md.classify(6e8, 100.0)["level"], "mid")    # 6%
        self.assertEqual(md.classify(1e8, 100.0)["level"], "low")    # 1%
        self.assertIsNone(md.classify(None, 100.0)["ratio"])

    def test_free_float_basis_thresholds(self):
        from sts.data import margin_data as md
        # 自由流通口径阈值更高：9% 只算中等，13% 才算偏重
        self.assertEqual(md.classify(9e8, 100.0, "free")["level"], "mid")
        self.assertEqual(md.classify(13e8, 100.0, "free")["level"], "high")
        self.assertEqual(md.classify(2e8, 100.0, "free")["level"], "low")

    def test_free_float_cap(self):
        from sts.data import free_float
        self.assertIsNone(free_float.free_float_cap("600030", None))
        q = free_float._quarter_ends(4)
        self.assertEqual(len(q), 4)
        self.assertTrue(all(len(x) == 8 and x.endswith(("0331", "0630", "0930", "1231")) for x in q))

    def test_position_multiplier(self):
        from sts.data import margin_data as md
        self.assertEqual(md.position_multiplier({"level": "high"}, None), 0.6)
        self.assertEqual(md.position_multiplier({"level": "mid"}, None), 0.8)
        self.assertEqual(md.position_multiplier({"level": "low"}, 25.0), 0.8)  # 融资快速加仓
        self.assertEqual(md.position_multiplier({"level": "low"}, None), 1.0)


class IndustryMapTest(unittest.TestCase):
    def test_map_loaded(self):
        from sts.data import industry_map as im
        m = im.load_map()
        self.assertGreater(len(m), 3000)
        sample = next(iter(m.values()))
        self.assertIn("industry_name", sample)

    def test_industry_daily_and_strength(self):
        from sts.data import industry_map as im
        m = im.load_map()
        codes = list(m.keys())[:2]
        q = {c: {"pct": 3.0} for c in codes}
        stats = im.industry_daily(q)
        self.assertTrue(stats)
        res = im.strength(codes[0], q, 1.0)
        self.assertTrue(res["available"])
        self.assertGreater(res["excess"], 0)
        self.assertTrue(res["resonance"])


class FundFlowTest(unittest.TestCase):
    def test_describe(self):
        from sts.data import fund_flow as ff
        txt = ff.describe({"main_net": 1.2e8, "main_pct": 8.5})
        self.assertIn("净流入", txt)
        self.assertIn("+1.20 亿", txt)
        self.assertIn("暂无数据", ff.describe(None))

    def test_high_vr_outflow_is_skipped(self):
        from sts.strategy import scanner
        base = {"name": "双鹭药业", "price": 5.11, "pct": 4.29, "amount": 5e8,
                "vr": 5.0, "float_mv": 100.0, "high": 5.2, "low": 5.0,
                "volume": 9e6, "retrace": 0.2, "vwap": 5.0}
        self.assertIsNone(scanner.analyze("002038", base, fund={"main_net": -1e8}))
        ok = scanner.analyze("002038", base, fund={"main_net": 1e8})
        self.assertIsNotNone(ok)
        self.assertIn("fund", ok)


class AlertReasonTest(unittest.TestCase):
    def test_volume_aware_reason(self):
        from sts.monitor.pool import _chg_alert_reason, _vol_threshold
        self.assertIn("放量下跌", _chg_alert_reason(-4.2, 2.1))
        self.assertIn("缩量下跌", _chg_alert_reason(-4.2, 0.8))
        self.assertIn("缩量上涨", _chg_alert_reason(4.2, 0.7))
        self.assertNotIn("缩量", _chg_alert_reason(4.2, 1.9))
        self.assertEqual(_chg_alert_reason(-3.1, None), "跌幅 -3.10%")
        self.assertIn("阈值 6.1%", _chg_alert_reason(-6.2, 2.0, 6.1))
        th = _vol_threshold("510360")
        self.assertGreaterEqual(th, 2.0)
        self.assertLessEqual(th, 12.0)


class PortfolioTest(unittest.TestCase):
    def test_zero_qty_rows_are_cleared(self):
        from sts.data.portfolio_store import normalize_portfolio
        df = pd.DataFrame([{
            "代码": "002384", "名称": "东山精密", "持仓数量": 0, "成本价": 0,
            "现价": 84.37, "市值": 219362.0, "浮动盈亏": -80106.0, "盈亏比例": -26.7,
            "自选": True, "可用数量": 0, "资产类型": "股票", "板块": "—", "备注": "",
        }])
        out = normalize_portfolio(df)
        row = out.iloc[0]
        self.assertEqual(float(row["市值"]), 0.0)
        self.assertEqual(float(row["浮动盈亏"]), 0.0)


if __name__ == "__main__":
    unittest.main()
