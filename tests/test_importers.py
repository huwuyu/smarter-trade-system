"""导入层测试：列名映射、校验、去重、合并、备份。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import importers  # noqa: E402


class TradeImportTest(unittest.TestCase):
    def test_alias_mapping_and_normalization(self):
        raw = pd.DataFrame([
            {"成交日期": "2026-11-16", "证券代码": "600519", "证券名称": "贵州茅台",
             "买卖": "买", "成交价": "1,500", "成交数量": "100", "佣金": "5"},
            {"成交日期": "2026-11-20", "证券代码": "600519", "证券名称": "贵州茅台",
             "买卖": "卖", "成交价": "1600", "成交数量": "100", "佣金": "5",
             "盈亏": "9995"},
        ])
        mapping, missing = importers.resolve_mapping(raw, importers.TRADE_ALIASES)
        self.assertNotIn("日期", missing)
        clean, issues = importers.normalize_trades(raw, mapping)
        self.assertEqual(issues, [])
        self.assertEqual(len(clean), 2)
        self.assertEqual(clean.iloc[0]["方向"], "买入")
        self.assertEqual(clean.iloc[1]["方向"], "卖出")
        self.assertAlmostEqual(float(clean.iloc[0]["金额"]), 150000.0)
        self.assertAlmostEqual(float(clean.iloc[1]["实现盈亏"]), 9995.0)

    def test_invalid_rows_reported(self):
        raw = pd.DataFrame([
            {"日期": "", "代码": "abc", "方向": "未知", "价格": "0", "数量": ""},
            {"日期": "2026-11-16", "代码": "600519", "方向": "买入", "价格": "10", "数量": "100"},
        ])
        mapping, _ = importers.resolve_mapping(raw, importers.TRADE_ALIASES)
        clean, issues = importers.normalize_trades(raw, mapping)
        self.assertEqual(len(clean), 1)
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["行"], 2)

    def test_merge_dedupes_same_key(self):
        existing = pd.DataFrame([{
            "日期": "2026-11-16", "代码": "600519", "名称": "A", "方向": "卖出",
            "价格": 10, "数量": 100, "金额": 1000, "手续费": 0,
            "实现盈亏": 0, "备注": "",
        }])
        incoming = pd.DataFrame([
            {"日期": "2026-11-16", "代码": "600519", "名称": "A", "方向": "卖出",
             "价格": 10, "数量": 100, "金额": 1000, "手续费": 0, "实现盈亏": 0, "备注": ""},
            {"日期": "2026-11-17", "代码": "600519", "名称": "A", "方向": "买入",
             "价格": 9, "数量": 100, "金额": 900, "手续费": 0, "实现盈亏": 0, "备注": ""},
        ])
        merged, added, dup = importers.merge_trades(existing, incoming)
        self.assertEqual(added, 1)
        self.assertEqual(dup, 1)
        self.assertEqual(len(merged), 2)


class PositionImportTest(unittest.TestCase):
    def _raw(self):
        return pd.DataFrame([
            {"证券代码": "600519", "证券名称": "贵州茅台", "股票余额": "100", "成本价": "1500"},
            {"证券代码": "510300", "证券名称": "沪深300ETF", "股票余额": "0", "成本价": "0"},
        ])

    def test_normalize_positions(self):
        raw = self._raw()
        mapping, _ = importers.resolve_mapping(raw, importers.POSITION_ALIASES)
        clean, issues = importers.normalize_positions(raw, mapping)
        self.assertEqual(issues, [])
        self.assertEqual(len(clean), 2)
        self.assertFalse(bool(clean.iloc[0]["自选"]))
        self.assertTrue(bool(clean.iloc[1]["自选"]))

    def test_missing_cost_flagged(self):
        raw = pd.DataFrame([{"代码": "600519", "持仓数量": "100", "成本价": ""}])
        mapping, _ = importers.resolve_mapping(raw, importers.POSITION_ALIASES)
        clean, issues = importers.normalize_positions(raw, mapping)
        self.assertEqual(len(clean), 0)
        self.assertIn("成本价", issues[0]["问题"])

    def test_duplicate_code_flagged(self):
        raw = pd.DataFrame([
            {"代码": "600519", "持仓数量": 100, "成本价": 10},
            {"代码": "600519", "持仓数量": 50, "成本价": 11},
        ])
        mapping, _ = importers.resolve_mapping(raw, importers.POSITION_ALIASES)
        clean, issues = importers.normalize_positions(raw, mapping)
        self.assertEqual(len(clean), 1)
        self.assertEqual(len(issues), 1)

    def test_merge_positions_keeps_unlisted(self):
        existing = pd.DataFrame([
            {"代码": "600519", "名称": "茅台", "持仓数量": 100, "成本价": 10,
             "现价": 11, "市值": 1100, "浮动盈亏": 100, "盈亏比例": 10,
             "资产类型": "股票", "板块": "白酒", "备注": "", "自选": False},
            {"代码": "000001", "名称": "平安", "持仓数量": 200, "成本价": 5,
             "现价": 6, "市值": 1200, "浮动盈亏": 200, "盈亏比例": 20,
             "资产类型": "股票", "板块": "银行", "备注": "", "自选": False},
        ])
        incoming = pd.DataFrame([{
            "代码": "600519", "名称": "茅台", "持仓数量": 300, "成本价": 12,
            "现价": 11, "板块": "白酒", "自选": False,
        }])
        merged = importers.merge_positions(existing, incoming, mode="merge")
        self.assertEqual(len(merged), 2)
        row = merged[merged["代码"] == "600519"].iloc[0]
        self.assertEqual(float(row["持仓数量"]), 300)
        self.assertTrue((merged["代码"] == "000001").any())


class BackupTest(unittest.TestCase):
    def test_backup_copies_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "portfolio.csv").write_text("代码\n600519\n", "utf-8")
            (root / "portfolio_meta.json").write_text("{}", "utf-8")
            (root / "trade_log.csv").write_text("日期\n", "utf-8")
            target = importers.backup_ledger(root)
            self.assertTrue((target / "portfolio.csv").exists())
            self.assertTrue((target / "trade_log.csv").exists())


if __name__ == "__main__":
    unittest.main()
