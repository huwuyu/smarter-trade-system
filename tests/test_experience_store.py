"""经验库测试：追加去重、检索排序、统计小样本保护、prompt 渲染。

运行：cd sts && .venv/bin/python -m unittest tests.test_experience_store -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.experience import store  # noqa: E402


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "cases.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, **kw):
        defaults = dict(date="2026-11-01", symbol="600000", regime="tight_channel",
                        regime_cn="紧通道", direction="long", entry=10, stop=9.5,
                        target=11.5, outcome=0.03)
        defaults.update(kw)
        return store.append(store.make_case(**defaults), self.path)

    def test_append_and_load(self):
        self.add()
        cases = store.load(self.path)
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["case_type"], "success")
        self.assertTrue(cases[0]["id"])

    def test_dedupe_same_symbol_date(self):
        self.add()
        self.add(outcome=-0.02)
        self.assertEqual(len(store.load(self.path)), 1)

    def test_query_prefers_same_regime(self):
        self.add(date="2026-11-01", symbol="A", regime="trading_range")
        self.add(date="2026-11-02", symbol="B", regime="tight_channel")
        self.add(date="2026-11-03", symbol="C", regime="broad_channel")
        got = store.query(store.load(self.path), regime="tight_channel", direction="long", k=1)
        self.assertEqual(got[0]["symbol"], "B")

    def test_pending_excluded_from_query(self):
        self.add(outcome=None, case_type="pending")
        self.assertEqual(store.query(store.load(self.path), regime="tight_channel"), [])

    def test_stats_small_sample_hides_win_rate(self):
        for i in range(3):
            self.add(date=f"2026-11-0{i + 1}", symbol=f"S{i}", outcome=0.01)
        s = store.stats(store.load(self.path))
        self.assertEqual(s["n"], 3)
        self.assertIsNone(s["win_rate"])

    def test_stats_win_rate(self):
        for i, ret in enumerate([0.01, -0.02, 0.03, 0.01, 0.02, -0.01]):
            self.add(date=f"2026-11-{i + 1:02d}", symbol=f"S{i}", outcome=ret)
        s = store.stats(store.load(self.path), "tight_channel")
        self.assertEqual(s["n"], 6)
        self.assertAlmostEqual(s["win_rate"], 4 / 6, places=3)

    def test_mark_outcome(self):
        case = self.add(outcome=None, case_type="pending")
        hit = store.mark_outcome(case["id"], -0.04, path=self.path)
        self.assertEqual(hit["case_type"], "failure")
        reloaded = store.load(self.path)
        self.assertEqual(reloaded[0]["outcome"], -0.04)

    def test_format_has_labels(self):
        text = store.format_cases([
            store.make_case(date="2026-11-01", symbol="A", outcome=0.05),
            store.make_case(date="2026-11-02", symbol="B", outcome=-0.03),
        ])
        self.assertIn("成功案例", text)
        self.assertIn("失败案例", text)
        self.assertIn("5.00%", text)

    def test_from_analysis(self):
        snap = {"as_of": "2026-11-03", "regime": "tight_channel", "regime_cn": "紧通道"}
        diag = {"cycle_position": "tight_channel", "direction": "long", "structure_notes": "上行"}
        dec = {"action": "buy_limit", "entry": 10, "stop": 9.6, "target": 11.5}
        case = store.from_analysis(snap, diag, dec, symbol="600000")
        self.assertEqual(case["case_type"], "pending")
        self.assertEqual(case["symbol"], "600000")
        self.assertEqual(case["entry"], 10)


if __name__ == "__main__":
    unittest.main()
