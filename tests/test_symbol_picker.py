"""公共标的切换组件（sts/ui/components/symbol_picker.py）的纯函数单测。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.ui.components import symbol_picker as sp  # noqa: E402


class NormalizeSymbolTest(unittest.TestCase):
    def test_accepts_common_forms(self) -> None:
        for raw in ("600519", "sh600519", "SH600519", "600519.SH", "600519.sh", " 600519 ", "600519.0"):
            self.assertEqual(sp.normalize_symbol(raw), "600519")

    def test_rejects_bad_input(self) -> None:
        for raw in ("", "abc", "60051", "6005199", "60051a", "519"):
            with self.assertRaises(ValueError):
                sp.normalize_symbol(raw)


class PortfolioTargetsTest(unittest.TestCase):
    def _df(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {"代码": "600519", "名称": "贵州茅台", "市值": 120000.0, "持仓数量": 100, "自选": False},
                {"代码": "000001", "名称": "平安银行", "市值": 80000.0, "持仓数量": 100, "自选": False},
                {"代码": "300750", "名称": "宁德时代", "市值": 5000.0, "持仓数量": 0, "自选": True},
            ]
        )

    def test_holdings_sorted_by_value_then_watch(self) -> None:
        targets = sp.targets_from_portfolio(self._df())
        self.assertEqual([t.code for t in targets], ["600519", "000001", "300750"])
        self.assertEqual([t.group for t in targets], [sp.GROUP_HOLDING, sp.GROUP_HOLDING, sp.GROUP_WATCH])
        self.assertEqual(targets[0].label, "持仓 · 贵州茅台 600519")

    def test_duplicates_keep_first_group(self) -> None:
        df = pd.DataFrame(
            [
                {"代码": "600519", "名称": "贵州茅台", "市值": 1.0, "持仓数量": 100, "自选": True},
                {"代码": "600519.SH", "名称": "贵州茅台", "市值": 2.0, "持仓数量": 100, "自选": False},
            ]
        )
        targets = sp.targets_from_portfolio(df)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0].group, sp.GROUP_HOLDING)

    def test_zero_position_without_watch_is_not_target(self) -> None:
        df = pd.DataFrame([
            {"代码": "603366", "名称": "日出东方", "市值": 0.0, "持仓数量": 0, "自选": False},
            {"代码": "600519", "名称": "贵州茅台", "市值": 0.0, "持仓数量": 0, "自选": True},
        ])
        targets = sp.targets_from_portfolio(df)
        self.assertEqual([t.code for t in targets], ["600519"])
        self.assertEqual(targets[0].group, sp.GROUP_WATCH)

    def test_offexchange_fund_stays_in_dropdown(self) -> None:
        df = pd.DataFrame([
            {"代码": "006331", "名称": "中银国有企业债C", "市值": 1000.0,
             "持仓数量": 100, "资产类型": "场外基金", "自选": True},
            {"代码": "600519", "名称": "贵州茅台", "市值": 2000.0,
             "持仓数量": 100, "资产类型": "股票", "自选": False},
        ])
        targets = sp.targets_from_portfolio(df)
        self.assertEqual([t.code for t in targets], ["600519", "006331"])
        self.assertEqual(targets[1].group, sp.GROUP_HOLDING)

    def test_empty_and_none(self) -> None:
        self.assertEqual(sp.targets_from_portfolio(pd.DataFrame()), [])
        self.assertEqual(sp.targets_from_portfolio(None), [])  # type: ignore[arg-type]


class MergeAndResolveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = [sp.Target("600519", "贵州茅台", sp.GROUP_HOLDING)]

    def test_merge_appends_recent_without_duplicates(self) -> None:
        merged = sp.merge_targets(self.base, ["000001", "600519", "", "   "])
        self.assertEqual([t.code for t in merged], ["600519", "000001"])
        self.assertEqual(merged[1].group, sp.GROUP_RECENT)

    def test_resolve_priority(self) -> None:
        merged = sp.merge_targets(self.base, ["000001"])
        self.assertEqual(sp.resolve_from("300750", ["000001"], merged), "300750")
        self.assertEqual(sp.resolve_from(None, ["000001"], merged), "000001")
        self.assertEqual(sp.resolve_from("", [], merged), "600519")

    def test_resolve_none_when_nothing(self) -> None:
        self.assertIsNone(sp.resolve_from(None, [], []))
        self.assertIsNone(sp.resolve_from("", [], []))

    def test_push_recent_moves_to_front_and_caps(self) -> None:
        recent = [str(i).zfill(6) for i in range(10)]
        self.assertEqual(sp.push_recent(recent, "000005")[0], "000005")
        self.assertEqual(len(sp.push_recent(recent, "000005")), sp.RECENT_MAX)
        self.assertEqual(sp.push_recent(recent, "000005").count("000005"), 1)
        self.assertEqual(sp.push_recent(recent, ""), recent)


if __name__ == "__main__":
    unittest.main()
