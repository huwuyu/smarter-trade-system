"""交易记账测试：成本、现金、T+1 可用、流水与统计。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services.trades import (  # noqa: E402
    TradeBook,
    TradeError,
    by_code,
    by_month,
    summarize,
)


def _book(rows=None, cash=10000.0, other=0.0) -> TradeBook:
    root = Path(tempfile.mkdtemp())
    rows = rows or []
    df = pd.DataFrame([{
        "代码": r[0], "名称": r[1], "持仓数量": r[2], "可用数量": r[2],
        "成本价": r[3], "现价": r[4] if len(r) > 4 else r[3],
        "市值": r[2] * (r[4] if len(r) > 4 else r[3]),
        "浮动盈亏": 0.0, "盈亏比例": 0.0, "资产类型": "股票",
        "板块": "银行", "备注": "", "自选": r[2] <= 0,
    } for r in rows])
    df.to_csv(root / "portfolio.csv", index=False)
    (root / "portfolio_meta.json").write_text(
        json.dumps({"available_cash": cash, "other_assets": other}), "utf-8"
    )
    return TradeBook(root=root)


class BuyTest(unittest.TestCase):
    def test_buy_new_position(self):
        book = _book(cash=10000)
        res = book.record("600000", "买入", 10, 100, name="浦发银行")
        self.assertTrue(res["ok"])
        self.assertEqual(res["position"], 100)
        self.assertAlmostEqual(res["cost"], 10.0)
        self.assertAlmostEqual(res["cash"], 9000.0)
        df, meta = book.load()
        row = df[df["代码"] == "600000"].iloc[0]
        self.assertEqual(float(row["持仓数量"]), 100)
        self.assertFalse(bool(row["自选"]))
        self.assertAlmostEqual(meta["available_cash"], 9000.0)

    def test_buy_averages_cost_with_fee(self):
        book = _book([("600000", "浦发银行", 100, 10.0, 10.0)], cash=10000)
        res = book.record("600000", "买入", 12, 100, fee=5)
        self.assertAlmostEqual(res["position"], 200)
        self.assertAlmostEqual(res["cost"], (100 * 10 + 100 * 12 + 5) / 200, places=4)
        self.assertAlmostEqual(res["cash"], 10000 - 1205.0)

    def test_today_buy_not_available(self):
        book = _book(cash=10000)
        book.record("600000", "买入", 10, 100)
        df, _ = book.load()
        row = df[df["代码"] == "600000"].iloc[0]
        self.assertEqual(float(row["可用数量"]), 0.0)
        # 当日买入不可卖
        with self.assertRaises(TradeError):
            book.record("600000", "卖出", 11, 100)

    def test_historical_buy_is_available(self):
        book = _book(cash=10000)
        day = (date.today() - timedelta(days=3)).isoformat()
        book.record("600000", "买入", 10, 100, trade_date=day)
        df, _ = book.load()
        row = df[df["代码"] == "600000"].iloc[0]
        self.assertEqual(float(row["可用数量"]), 100.0)
        book.record("600000", "卖出", 11, 100, trade_date=date.today().isoformat())

    def test_buy_existing_position_without_cost_is_rejected(self):
        book = _book([("600000", "浦发银行", 100, 0.0, 10.0)], cash=10000)
        with self.assertRaises(TradeError):
            book.record("600000", "买入", 10, 100)


class SellTest(unittest.TestCase):
    def test_sell_realized_and_cash(self):
        book = _book([("600000", "浦发银行", 200, 10.0, 12.0)], cash=1000)
        res = book.record("600000", "卖出", 13, 100, fee=5)
        self.assertAlmostEqual(res["realized"], (13 - 10) * 100 - 5)
        self.assertAlmostEqual(res["cash"], 1000 + 1300 - 5)
        self.assertAlmostEqual(res["position"], 100)
        df, _ = book.load()
        row = df[df["代码"] == "600000"].iloc[0]
        self.assertEqual(float(row["可用数量"]), 100.0)

    def test_oversell_blocked(self):
        book = _book([("600000", "浦发银行", 100, 10.0, 10.0)])
        with self.assertRaises(TradeError):
            book.record("600000", "卖出", 10, 200)

    def test_unknown_code_sell_blocked(self):
        book = _book([])
        with self.assertRaises(TradeError):
            book.record("600001", "卖出", 10, 100)

    def test_sold_out_moves_to_watchlist(self):
        book = _book([("600000", "浦发银行", 100, 10.0, 12.0)])
        res = book.record("600000", "卖出", 12, 100)
        self.assertEqual(res["position"], 0)
        df, _ = book.load()
        row = df[df["代码"] == "600000"].iloc[0]
        self.assertEqual(float(row["持仓数量"]), 0)
        self.assertEqual(float(row["成本价"]), 0)
        self.assertTrue(bool(row["自选"]))
        self.assertIn("已清仓", str(row["备注"]))

    def test_sell_respects_available(self):
        book = _book([("600000", "浦发银行", 100, 10.0, 10.0)])
        df, meta = book.load()
        df.loc[0, "可用数量"] = 50
        book._save(df, meta)
        with self.assertRaises(TradeError):
            book.record("600000", "卖出", 10, 80)


class HistoryTest(unittest.TestCase):
    def _seeded(self) -> TradeBook:
        book = _book([("600000", "浦发银行", 200, 10.0, 12.0)], cash=10000)
        book.record("600000", "买入", 10, 100, trade_date="2026-01-05", fee=1)
        book.record("600000", "卖出", 12, 100, trade_date="2026-02-05", fee=1)
        book.record("000001", "买入", 8, 200, name="平安银行", trade_date="2026-02-06")
        return book

    def test_history_filters(self):
        book = self._seeded()
        self.assertEqual(len(book.history()), 3)
        self.assertEqual(len(book.history(code="600000")), 2)
        self.assertEqual(len(book.history(side="卖出")), 1)
        self.assertEqual(len(book.history(start="2026-02-01", end="2026-02-28")), 2)

    def test_summary(self):
        book = self._seeded()
        stats = summarize(book.history())
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["buy_count"], 2)
        self.assertEqual(stats["sell_count"], 1)
        # 买入时的手续费计入成本：300 股总成本 3001，均价 10.00333
        cost = (200 * 10 + 100 * 10 + 1) / 300
        self.assertAlmostEqual(stats["realized"], (12 - cost) * 100 - 1, places=2)
        self.assertEqual(stats["win_rate"], 100.0)

    def test_by_code_and_month(self):
        book = self._seeded()
        trades = book.history()
        code = by_code(trades)
        self.assertEqual(len(code), 2)
        month = by_month(trades)
        self.assertIn("2026-02", list(month["月份"]))
        self.assertIn("2026-01", list(month["月份"]))

    def test_settle_available_keeps_today_buy_locked(self):
        book = _book(cash=10000)
        book.record("600000", "买入", 10, 100)
        self.assertEqual(book.settle_available(), 0)
        df, _ = book.load()
        self.assertEqual(float(df.iloc[0]["可用数量"]), 0.0)

    def test_settle_available_releases_previous_days(self):
        book = _book(cash=10000)
        day = (date.today() - timedelta(days=1)).isoformat()
        book.record("600000", "买入", 10, 100, trade_date=day)
        df, meta = book.load()
        df.loc[0, "可用数量"] = 0.0
        book._save(df, meta)
        self.assertEqual(book.settle_available(), 1)
        df, _ = book.load()
        self.assertEqual(float(df.iloc[0]["可用数量"]), 100.0)

    def test_trade_log_has_fee_column_and_legacy_rows(self):
        book = _book([("600000", "浦发银行", 100, 10.0, 10.0)], cash=1000)
        # 模拟旧版没有「手续费」列的文件
        (book.root / "trade_log.csv").write_text(
            "日期,代码,名称,方向,价格,数量,金额,实现盈亏,备注\n"
            "2026-01-02,600000,浦发银行,买入,10,100,1000,,旧记录\n",
            "utf-8",
        )
        book.record("600000", "卖出", 11, 50, fee=2)
        df = book.history()
        self.assertEqual(len(df), 2)
        self.assertIn("手续费", df.columns)
        self.assertTrue((df["日期"].notna()).all())
        self.assertAlmostEqual(float(df.iloc[0]["手续费"]), 2.0)


class BatchTradeTest(unittest.TestCase):
    def test_record_many_all_or_nothing(self):
        book = _book(cash=10000)
        day = (date.today() - timedelta(days=3)).isoformat()
        book.record("600000", "买入", 10, 100, trade_date=day)
        res = book.record_many([
            {"code": "600000", "side": "买入", "price": 11, "qty": 100, "trade_date": day},
            {"code": "600001", "side": "买入", "price": 5, "qty": 100, "trade_date": day},
        ])
        self.assertEqual(len(res), 2)
        df, meta = book.load()
        self.assertEqual(float(df[df["代码"] == "600000"].iloc[0]["持仓数量"]), 200)
        self.assertEqual(float(df[df["代码"] == "600001"].iloc[0]["持仓数量"]), 100)
        self.assertEqual(len(book.history()), 3)

        before_df, before_meta = book.load()
        with self.assertRaises(TradeError):
            book.record_many([
                {"code": "600000", "side": "买入", "price": 12, "qty": 100, "trade_date": day},
                {"code": "600001", "side": "卖出", "price": 5, "qty": 99999, "trade_date": day},
            ])
        after_df, after_meta = book.load()
        self.assertEqual(len(after_df), len(before_df))
        self.assertEqual(len(book.history()), 3)
        self.assertEqual(after_meta["available_cash"], before_meta["available_cash"])


if __name__ == "__main__":
    unittest.main()


class FundTradeRecordTest(unittest.TestCase):
    def test_fund_buy_and_sell_write_trade_log(self):
        import json
        import tempfile

        import pandas as pd
        from sts.services.trades import TradeBook

        root = Path(tempfile.mkdtemp())
        (root / "portfolio.csv").write_text("", "utf-8")
        (root / "portfolio_meta.json").write_text(json.dumps({"available_cash": 10000}), "utf-8")
        book = TradeBook(root=root)
        book.record(
            "006331", "买入", 1.2, 1000, name="中银国有企业债C",
            trade_date="2026-11-01", asset_type="场外基金",
        )
        book.record(
            "006331", "卖出", 1.25, 200, name="中银国有企业债C",
            trade_date="2026-11-02", asset_type="场外基金",
        )
        log = book.history()
        self.assertEqual(len(log), 2)
        self.assertEqual(log.iloc[0]["代码"], "006331")
        self.assertEqual(log.iloc[0]["资产类型"] if "资产类型" in log else "", "")
        df, _ = book.load()
        self.assertEqual(float(df.iloc[0]["持仓数量"]), 800)
        self.assertEqual(str(df.iloc[0]["资产类型"]), "场外基金")



class DeleteTradeTest(unittest.TestCase):
    def test_delete_only_log(self):
        import json
        import tempfile

        from sts.services.trades import TradeBook

        root = Path(tempfile.mkdtemp())
        (root / "portfolio.csv").write_text("", "utf-8")
        (root / "portfolio_meta.json").write_text(json.dumps({"available_cash": 1000}), "utf-8")
        book = TradeBook(root=root)
        book.record("600000", "买入", 10, 100, trade_date="2026-11-01")
        self.assertEqual(len(book.history()), 1)
        book.delete_trade(0)
        self.assertEqual(len(book.history()), 0)
