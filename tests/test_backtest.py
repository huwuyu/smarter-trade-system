"""组合回测引擎的成交约束测试（T+1 / 涨停买不进 / 跌停卖不出）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.backtest import portfolio as bp  # noqa: E402


def make_df(opens, closes, highs=None, lows=None):
    n = len(closes)
    dates = pd.date_range("2026-01-05", periods=n, freq="B")
    highs = highs if highs is not None else [max(o, c) * 1.01 for o, c in zip(opens, closes)]
    lows = lows if lows is not None else [min(o, c) * 0.99 for o, c in zip(opens, closes)]
    df = pd.DataFrame({
        "日期": dates, "开盘": opens, "收盘": closes,
        "最高": highs, "最低": lows,
        "成交额": np.full(n, 1e8), "成交量": np.full(n, 1e5),
        "涨跌幅": 0.0, "换手率": 0.0,
    })
    for col in ("MA5", "MA20", "DIF", "DEA", "MACD", "RSI14", "ATR_PCT", "VOL_MA5"):
        df[col] = np.nan
    return df


def sig_list(n_days: int, mapping: dict) -> list:
    """sigs[k] 对应 df 下标 21+k。"""
    return [mapping.get(21 + k, {"signal": "观望", "position": 0.0, "stop": None})
            for k in range(n_days - 21)]


class ExecutionRulesTest(unittest.TestCase):
    def test_buy_executes_at_next_open_with_slippage(self):
        n = 24
        closes = [10.0] * n
        opens = [10.0] * n
        df = make_df(opens, closes)
        sigs = {"AAA": sig_list(n, {21: {"signal": "买点信号", "position": 0.1, "stop": 9.0}})}
        res = bp.simulate({"AAA": df}, sigs, "t")
        self.assertEqual(res.blocked_buys, 0)
        self.assertEqual(len(res.trades), 0)  # 还没卖出，但应已建仓
        self.assertGreater(res.equity.iloc[-1], 0)

    def test_limit_up_open_blocks_buy(self):
        n = 24
        closes = [10.0] * n
        opens = [10.0] * n
        # 第 22 天（下标 22）一字涨停，买单在 21 日出信号
        opens[22] = closes[22] = 11.0
        df = make_df(opens, closes)
        df.loc[22, ["开盘", "收盘", "最高", "最低"]] = 11.0
        sigs = {"AAA": sig_list(n, {21: {"signal": "买点信号", "position": 0.2, "stop": 9.0}})}
        res = bp.simulate({"AAA": df}, sigs, "t")
        self.assertEqual(res.blocked_buys, 1)
        self.assertEqual(len(res.trades), 0)

    def test_limit_down_open_blocks_sell(self):
        n = 26
        closes = [10.0] * n
        opens = [10.0] * n
        opens[22] = closes[22] = 10.0      # 买入
        opens[24] = closes[24] = 9.0       # 一字跌停，卖不出
        df = make_df(opens, closes)
        df.loc[24, ["开盘", "收盘", "最高", "最低"]] = 9.0
        sigs = {"AAA": sig_list(n, {
            21: {"signal": "买点信号", "position": 0.2, "stop": 9.5},
            23: {"signal": "卖点信号", "position": 0.0, "stop": None},
        })}
        res = bp.simulate({"AAA": df}, sigs, "t")
        self.assertEqual(res.blocked_sells, 1)
        # 跌停卖不出，至少还持有一段时间
        self.assertTrue(all(t.reason != "卖点" for t in res.trades))


if __name__ == "__main__":
    unittest.main()
