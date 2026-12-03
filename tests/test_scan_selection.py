"""全市场精选：排除持仓/自选、过热排序与推送闸门。

运行：cd sts && .venv/bin/python -m unittest tests.test_scan_selection -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))


def _cand(code: str, pct: float) -> dict:
    return {
        "code": code, "name": code, "price": 10.0, "pct": pct,
        "amount": 5e8, "vr": 2.0, "high": 10.2, "low": 9.8,
        "volume": 500000, "score": pct * 2, "retrace": 0.1, "vwap": 9.9,
    }


class ScreenExcludeTest(unittest.TestCase):
    def test_exclude_codes_are_dropped(self):
        from sts.strategy import scanner

        quotes = {
            "600001": {"name": "A", "price": 10.0, "pct": 3.0, "amount": 5e8,
                       "vr": 2.0, "high": 10.004, "low": 9.99, "volume": 500000},
            "600002": {"name": "B", "price": 10.0, "pct": 3.0, "amount": 5e8,
                       "vr": 2.0, "high": 10.004, "low": 9.99, "volume": 500000},
        }
        rows = scanner.screen(quotes, top=5, exclude={"600001"})
        self.assertEqual([r["code"] for r in rows], ["600002"])


class ScanPicksTest(unittest.TestCase):
    def test_excludes_watchlist_and_puts_actionable_first(self):
        from sts.strategy import scanner

        seen = {}

        def fake_screen(quotes, top=15, exclude=None):
            seen["exclude"] = set(exclude or ())
            return [_cand("600010", 8.0), _cand("600011", 3.0), _cand("600012", 4.5)]

        def fake_analyze(code, quote, **kwargs):
            return {
                "code": code, "name": code, "price": 10.0,
                "pct": quote["pct"], "signal": "偏多观察",
                "base_signal": "买点信号", "score": int(quote["pct"] * 10),
                "strength": 1, "retrace": 0.1, "fund": {"main_net": 1e7},
            }

        report = {}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(scanner, "load_universe", return_value=[
                    {"code": "600010", "name": "A"}, {"code": "600011", "name": "B"}]):
                with mock.patch.object(scanner, "fetch_quotes", return_value={}):
                    with mock.patch.object(scanner, "screen", side_effect=fake_screen):
                        with mock.patch.object(scanner, "analyze", side_effect=fake_analyze):
                            with mock.patch.object(scanner, "_index_pct", return_value=0.0):
                                with mock.patch("sts.data.fund_flow.fetch", return_value=None):
                                    with mock.patch.object(
                                        scanner, "LATEST_PICKS_FILE",
                                        Path(tmp) / "latest_picks.json",
                                    ):
                                        picks = scanner.scan_picks(
                                            top=5, shortlist=5, overheat_pct=6.0,
                                            exclude_codes=["600010"], report=report,
                                        )
        self.assertEqual(seen["exclude"], {"600010"})
        # 非过热（4.5 / 3.0）按分数排前面；8.0 的仍保留但垫底，不会被静默丢掉
        self.assertEqual([p["code"] for p in picks], ["600012", "600011", "600010"])
        self.assertEqual(report["selected"], 3)
        self.assertEqual(report["analyzed"], 3)
        self.assertEqual(report["shortlist"], 3)
        self.assertEqual(report["overheat_pct"], 6.0)


class PickGateTest(unittest.TestCase):
    def _gate(self, **overrides):
        from sts.monitor.loop import _pick_gate

        pick = {"code": "600001", "pct": 3.0, "retrace": 0.1,
                "fund": {"main_net": 1e7}}
        pick.update(overrides)
        return _pick_gate(pick, 1.5, 6.0, 0.45)

    def test_actionable_pick_passes(self):
        self.assertEqual(self._gate(), (True, ""))

    def test_below_min_pct_blocked(self):
        ok, why = self._gate(pct=1.0)
        self.assertFalse(ok)
        self.assertIn("低于", why)

    def test_overheat_blocked(self):
        ok, why = self._gate(pct=6.0)
        self.assertFalse(ok)
        self.assertIn("已拉升", why)

    def test_upper_shadow_blocked(self):
        ok, why = self._gate(retrace=0.5)
        self.assertFalse(ok)
        self.assertIn("上影回吐", why)

    def test_fund_outflow_blocked(self):
        ok, why = self._gate(fund={"main_net": -1.0})
        self.assertFalse(ok)
        self.assertIn("主力净流出", why)

    def test_missing_fund_is_not_blocked(self):
        # 资金数据缺失时按中性处理，不能误杀
        self.assertTrue(self._gate(fund={})[0])


class RulesInvariantTest(unittest.TestCase):
    def test_impossible_band_is_clamped(self):
        from sts.strategy import entry_rules as er

        rules = er.rules_from_config({"entry_l1_max": 2.0, "entry_l2_chg": 4.0})
        self.assertGreater(rules.l1_max, rules.l1_min)
        self.assertGreater(rules.l2_chg, rules.l1_max)

    def test_valid_config_is_untouched(self):
        from sts.strategy import entry_rules as er

        rules = er.rules_from_config({"entry_l1_max": 3.8, "entry_l2_chg": 6.0})
        self.assertEqual((rules.l1_max, rules.l2_chg), (3.8, 6.0))


if __name__ == "__main__":
    unittest.main()
