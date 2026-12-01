"""校准矩阵测试：一维分数统计 + 二维市场状态统计 + 读取优先级。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.backtest import calibration  # noqa: E402
from sts.strategy import signal_engine as se  # noqa: E402


def _frame() -> pd.DataFrame:
    rows = []
    for regime, score, fwd in [
        ("risk_on", 3, 1.0), ("risk_on", 3, 2.0), ("risk_on", 3, 0.5),
        ("risk_off", 3, -1.0), ("risk_off", 3, -0.5),
        ("risk_off", -3, 2.0),
    ]:
        rows.append({"code": "600000", "date": "2026-01-05", "score": score,
                     "fwd": fwd, "regime": regime})
    return pd.DataFrame(rows)


class CalibrationTest(unittest.TestCase):
    def test_summarize_scores(self):
        scores = calibration.summarize_scores(_frame())
        self.assertEqual(scores["3"]["n"], 5)
        self.assertEqual(scores["3"]["hit_rate"], 60.0)

    def test_build_payload_has_two_dimensional_matrix(self):
        payload = calibration.build_payload(_frame(), ok_codes=1)
        self.assertIn("scores", payload)
        self.assertIn("regimes", payload)
        on = payload["regimes"]["risk_on"]["scores"]["3"]
        self.assertEqual(on["n"], 3)
        self.assertEqual(on["hit_rate"], 100.0)
        off = payload["regimes"]["risk_off"]["scores"]["3"]
        self.assertEqual(off["hit_rate"], 0.0)
        self.assertEqual(payload["regimes"]["risk_off"]["n"], 3)

    def test_empty_frame(self):
        self.assertEqual(calibration.summarize_scores(pd.DataFrame()), {})
        payload = calibration.build_payload(pd.DataFrame())
        self.assertEqual(payload["scores"], {})
        self.assertEqual(payload["regimes"], {})

    def test_calibration_for_prefers_regime(self):
        payload = {
            "window": "w", "sample": 10,
            "scores": {"3": {"n": 999, "hit_rate": 99.0, "avg_fwd": 9.0}},
            "regimes": {"risk_off": {"scores": {"3": {"n": 5, "hit_rate": 38.0,
                                                      "avg_fwd": -0.4}}}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calibration.json"
            path.write_text(json.dumps(payload), "utf-8")
            with mock.patch.object(se, "CALIB_PATH", path), \
                    mock.patch.object(se, "_CALIB", {"ts": 0.0, "data": {}}):
                rec = se.calibration_for(3, "risk_off")
                self.assertEqual(rec["hit_rate"], 38.0)
                self.assertEqual(rec["scope"], "regime:risk_off")
                fallback = se.calibration_for(3, "risk_on")
                self.assertEqual(fallback["hit_rate"], 99.0)
                self.assertEqual(fallback["scope"], "all")
                self.assertIsNone(se.calibration_for(5, "risk_off"))


if __name__ == "__main__":
    unittest.main()
