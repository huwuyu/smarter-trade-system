"""预注册工具测试：卡片落盘、代码哈希、分半、安慰剂 p、三分判定。

运行：cd sts && .venv/bin/python -m unittest tests.test_prereg -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.backtest import prereg  # noqa: E402


class RegisterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_register_writes_card(self):
        card = prereg.register(
            hypothesis="缩量回调后放量突破，5 日收益为正",
            sample="沪深 300，2022-2025",
            metric="5 日均值收益",
            success="IS/OOS 同号且 p<0.05",
            root=self.root,
        )
        path = Path(card["path"])
        self.assertTrue(path.exists())
        saved = json.loads(path.read_text("utf-8"))
        self.assertEqual(saved["status"], "registered")
        self.assertEqual(saved["id"], card["id"])

    def test_register_keeps_extra(self):
        card = prereg.register(
            "h", "s", "m", "ok", root=self.root,
            extra={"subset": ["spike"], "expected_sign": "+", "universe_n": 300},
        )
        saved = json.loads(Path(card["path"]).read_text("utf-8"))
        self.assertEqual(saved["extra"]["universe_n"], 300)
        self.assertEqual(saved["extra"]["subset"], ["spike"])

    def test_verify_code_stable(self):
        card = prereg.register("h", "s", "m", "ok", root=self.root)
        ok, msg = prereg.verify_code(card)
        self.assertTrue(ok, msg)

    def test_verify_code_detects_tamper(self):
        card = prereg.register("h", "s", "m", "ok", root=self.root)
        card["code_hash"] = "deadbeef"
        ok, msg = prereg.verify_code(card)
        self.assertFalse(ok)
        self.assertIn("代码已变", msg)


class SplitTest(unittest.TestCase):
    def test_consistent(self):
        out = prereg.split_half([0.01, 0.02, 0.03, 0.01])
        self.assertTrue(out["consistent"])
        self.assertGreater(out["is"], 0)
        self.assertGreater(out["oos"], 0)

    def test_sign_flip(self):
        out = prereg.split_half([0.03, 0.02, -0.01, -0.02])
        self.assertFalse(out["consistent"])

    def test_too_few(self):
        self.assertFalse(prereg.split_half([0.01, 0.02])["consistent"])


class PlaceboTest(unittest.TestCase):
    def test_strong_effect(self):
        null = prereg.demo_placebo(200)
        out = prereg.placebo_p(0.05, null)
        self.assertLess(out["p"], 0.05)
        self.assertGreater(out["z"], 2)

    def test_null_effect(self):
        null = prereg.demo_placebo(200)
        out = prereg.placebo_p(0.0, null)
        self.assertGreater(out["p"], 0.05)

    def test_empty(self):
        self.assertIsNone(prereg.placebo_p(0.01, [])["p"])


class VerdictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.card = prereg.register("h", "s", "m", "ok", root=Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_confirmed(self):
        v = prereg.verdict(self.card, real=0.02, is_value=0.02, oos_value=0.015, p_value=0.01)
        self.assertEqual(v["verdict"], "confirmed")

    def test_overfit(self):
        v = prereg.verdict(self.card, real=0.03, is_value=0.03, oos_value=-0.01, p_value=0.01)
        self.assertEqual(v["verdict"], "overfit")

    def test_not_found_without_placebo(self):
        v = prereg.verdict(self.card, real=0.02, is_value=0.02, oos_value=0.01, p_value=None)
        self.assertEqual(v["verdict"], "not_found")

    def test_not_found_when_placebo_matches(self):
        v = prereg.verdict(self.card, real=0.02, is_value=0.02, oos_value=0.01, p_value=0.4)
        self.assertEqual(v["verdict"], "not_found")

    def test_record_result_marks_completed(self):
        v = prereg.verdict(self.card, real=0.02, is_value=0.02, oos_value=0.01, p_value=0.01)
        card = prereg.record_result(self.card, v)
        self.assertEqual(card["status"], "completed")
        saved = json.loads(Path(self.card["path"]).read_text("utf-8"))
        self.assertEqual(saved["verdict"], "confirmed")


if __name__ == "__main__":
    unittest.main()
