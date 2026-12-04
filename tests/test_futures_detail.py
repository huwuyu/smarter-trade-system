"""期货详情：解析、本地指标、规则结论与合约白名单的离线单测。

样本取自新浪真实响应（2026-12-03 抓取）的截断片段，不依赖网络。
"""
from __future__ import annotations

import json
import unittest

from sts.data import futures_detail as fd

NF_DAILY = (
    'var _A=([{"d":"2026-12-02","o":"92990.000","h":"94140.000","l":"92130.000",'
    '"c":"93470.000","v":"156048","p":"194613","s":"93010.000"},'
    '{"d":"2026-12-03","o":"93460.000","h":"95180.000","l":"92910.000",'
    '"c":"94690.000","v":"168574","p":"192021","s":"94110.000"}]);'
)
HF_DAILY = (
    'var _A=([{"date":"2026-12-03","open":"3687.100","high":"3803.600","low":"3662.900",'
    '"close":"3786.400","volume":"0","position":"0","s":"0.000","settlement":"0"}]);'
)
NF_MINUTE = 'var _A=([["21:00","93700.000","93800.296","4399","191756"],["21:01","93650.000","93758.252","2018","191525"]]);'
HF_MINUTE = (
    'var _A=({"minLine_1d":[["2026-12-03","3679.500","cme","","07:00","3687.788","0","0","3687.015","2026-12-03 07:00:00"],'
    '["07:01","3686.200","0","0","3687.006","2026-12-03 07:01:00"]]});'
)
NF_QUOTE = (
    'var hq_str_nf_CU0="铜连续,212433,93660.000,94060.000,93350.000,0.000,93900.000,93910.000,'
    '93910.000,0.000,94110.000,4,4,190943.000,22960,沪,铜,2026-12-03,1";'
)
HF_QUOTE = (
    'var hq_str_hf_GC="3792.208,,3790.400,3790.800,3803.600,3662.900,21:24:32,3679.500,3687.100,0,2,2,'
    '2026-12-03,纽约黄金,0";'
)


def _bars(count: int, start: float = 100.0, step: float = 0.5, kind: str = "nf"):
    out = []
    for i in range(count):
        close = start + step * i
        out.append({
            "date": f"2026-11-{(i % 28) + 1:02d}{i:03d}",
            "open": close - 0.2,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": 1000.0 + i if kind == "nf" else None,
            "position": 5000.0 + i * 10 if kind == "nf" else None,
        })
    return out


class ParseDailyTest(unittest.TestCase):
    def test_nf_daily_maps_fields(self) -> None:
        rows = fd.parse_daily(NF_DAILY, "nf")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["date"], "2026-12-03")
        self.assertEqual(rows[-1]["close"], 94690.0)
        self.assertEqual(rows[-1]["volume"], 168574.0)
        self.assertEqual(rows[-1]["position"], 192021.0)

    def test_hf_daily_treats_zero_volume_as_missing(self) -> None:
        rows = fd.parse_daily(HF_DAILY, "hf")
        self.assertEqual(rows[0]["open"], 3687.1)
        self.assertIsNone(rows[0]["volume"])
        self.assertIsNone(rows[0]["position"])

    def test_invalid_payload_raises(self) -> None:
        with self.assertRaises(ValueError):
            fd.parse_daily("<html>not jsonp</html>", "nf")


class ParseMinuteTest(unittest.TestCase):
    def test_nf_minute(self) -> None:
        rows = fd.parse_minute(NF_MINUTE, "nf")
        self.assertEqual(rows[0]["time"], "21:00")
        self.assertEqual(rows[0]["price"], 93700.0)
        self.assertEqual(rows[0]["avg"], 93800.296)

    def test_hf_minute_handles_nested_first_row(self) -> None:
        rows = fd.parse_minute(HF_MINUTE, "hf")
        self.assertEqual(rows[0]["time"], "07:00")
        self.assertEqual(rows[0]["price"], 3687.788)
        self.assertEqual(rows[0]["avg"], 3687.015)
        self.assertEqual(rows[1]["time"], "07:01")


class ParseQuoteTest(unittest.TestCase):
    def test_nf_quote_field_mapping(self) -> None:
        q = fd.parse_quote("nf_CU0", NF_QUOTE)
        self.assertTrue(q["ok"])
        self.assertEqual(q["price"], 93910.0)
        self.assertEqual(q["prev"], 94110.0)
        self.assertEqual(q["open"], 93660.0)
        self.assertEqual(q["high"], 94060.0)
        self.assertEqual(q["low"], 93350.0)
        self.assertEqual(q["position"], 190943.0)
        self.assertEqual(q["volume"], 22960.0)
        self.assertEqual(q["asof"], "2026-12-03 21:24:33")

    def test_hf_quote_open_and_missing_volume(self) -> None:
        q = fd.parse_quote("hf_GC", HF_QUOTE)
        self.assertEqual(q["price"], 3792.208)
        self.assertEqual(q["open"], 3687.1)
        self.assertEqual(q["high"], 3803.6)
        self.assertEqual(q["low"], 3662.9)
        self.assertIsNone(q["volume"])
        self.assertIsNone(q["position"])

    def test_missing_code_is_not_ok(self) -> None:
        self.assertFalse(fd.parse_quote("nf_XX0", NF_QUOTE)["ok"])


class ContractWhitelistTest(unittest.TestCase):
    def test_known_contract_resolves(self) -> None:
        meta = fd.contract_meta("nf_CU0")
        self.assertIsNotNone(meta)
        self.assertEqual(meta["kind"], "nf")
        self.assertEqual(meta["group"], "工业金属")

    def test_unknown_code_rejected(self) -> None:
        self.assertIsNone(fd.contract_meta("nf_NOPE"))
        self.assertIsNone(fd.contract_meta("../../etc"))


class LocalIndicatorTest(unittest.TestCase):
    def test_enough_bars_compute_all_fields(self) -> None:
        bars = _bars(30)
        local = fd.compute_local(bars, {})
        self.assertTrue(local["enough"])
        self.assertIsNotNone(local["ma5"])
        self.assertIsNotNone(local["ma20"])
        self.assertIsNotNone(local["rsi14"])
        self.assertIsNotNone(local["pos20"])
        # 区间位置口径：(收盘 - 20 日最低) / (20 日最高 - 20 日最低)，最高/最低取日 K 的 high/low 列
        window = bars[-20:]
        hi = max(b["high"] for b in window)
        lo = min(b["low"] for b in window)
        expected_pos = (bars[-1]["close"] - lo) / (hi - lo) * 100
        self.assertAlmostEqual(local["pos20"], expected_pos, places=2)
        # MA5 = 最近 5 根收盘均值
        expected_ma5 = sum(b["close"] for b in bars[-5:]) / 5
        self.assertAlmostEqual(local["ma5"], expected_ma5, places=3)
        # 日内振幅 = (最高-最低)/昨收
        last, prev = bars[-1], bars[-2]
        self.assertAlmostEqual(local["range_pct"], (last["high"] - last["low"]) / prev["close"] * 100, places=2)

    def test_oi_change_only_when_position_present(self) -> None:
        local = fd.compute_local(_bars(25, kind="nf"), {})
        self.assertIsNotNone(local["oi_change_pct"])
        local_hf = fd.compute_local(_bars(25, kind="hf"), {})
        self.assertIsNone(local_hf["oi_change_pct"])

    def test_insufficient_bars(self) -> None:
        local = fd.compute_local(_bars(1), {})
        self.assertFalse(local["enough"])
        rules = fd.rule_conclusions(local)
        self.assertEqual(rules[0]["view"], "不足")

    def test_ma20_missing_when_under_20_bars(self) -> None:
        local = fd.compute_local(_bars(10), {})
        self.assertTrue(local["enough"])
        self.assertIsNone(local["ma20"])
        self.assertIsNone(local["pos20"])
        trend = [r for r in fd.rule_conclusions(local) if r["item"] == "趋势"][0]
        self.assertEqual(trend["view"], "数据不足")


class RuleConclusionTest(unittest.TestCase):
    def test_overbought_and_high_range(self) -> None:
        local = {"enough": True, "close": 110, "ma20": 100, "macd": 1.2, "rsi14": 75, "pos20": 90, "bars": 30}
        views = {r["item"]: r["view"] for r in fd.rule_conclusions(local)}
        self.assertIn("MA20 之上", views["趋势"])
        self.assertIn("多头动能", views["动能"])
        self.assertIn("超买", views["强弱"])
        self.assertIn("高位", views["区间"])

    def test_oversold_and_low_range(self) -> None:
        local = {"enough": True, "close": 90, "ma20": 100, "macd": -1.0, "rsi14": 25, "pos20": 10, "bars": 30}
        views = {r["item"]: r["view"] for r in fd.rule_conclusions(local)}
        self.assertIn("MA20 之下", views["趋势"])
        self.assertIn("空头动能", views["动能"])
        self.assertIn("超卖", views["强弱"])
        self.assertIn("低位", views["区间"])


class BuildDetailTest(unittest.TestCase):
    def test_hf_warning_and_shape(self) -> None:
        meta = fd.contract_meta("hf_GC")
        detail = fd.build_detail("hf_GC", meta, _bars(25, kind="hf"), fd.parse_quote("hf_GC", HF_QUOTE))
        self.assertEqual(detail["meta"]["code"], "hf_GC")
        self.assertTrue(any("外盘" in w for w in detail["warnings"]))
        self.assertLessEqual(len(detail["bars"]), 250)
        json.dumps(detail, ensure_ascii=False)  # 结构可序列化

    def test_empty_bars_warns(self) -> None:
        meta = fd.contract_meta("nf_CU0")
        detail = fd.build_detail("nf_CU0", meta, [], {"ok": False})
        self.assertTrue(any("不足" in w for w in detail["warnings"]))


class AIPromptTest(unittest.TestCase):
    def test_prompt_forbids_advice_and_excludes_news(self) -> None:
        meta = fd.contract_meta("nf_CU0")
        detail = fd.build_detail("nf_CU0", meta, _bars(25), fd.parse_quote("nf_CU0", NF_QUOTE))
        system, user = fd.ai_prompt_payload(detail)
        self.assertIn("不构成投资建议", system)
        self.assertIn("不得给出买卖建议", system)
        self.assertNotIn("新闻", user)
        self.assertIn("沪铜", user)


class ChartBarsTest(unittest.TestCase):
    def test_bar_shape_and_indicators(self) -> None:
        bars = _bars(30)
        rows = fd.to_chart_bars(bars)
        self.assertEqual(len(rows), 30)
        first, last = rows[0], rows[-1]
        for key in ("日期", "开盘", "收盘", "最高", "最低", "成交量", "成交额", "涨跌幅", "MA5", "MA20", "DIF", "DEA", "MACD"):
            self.assertIn(key, last)
        self.assertIsNone(first["涨跌幅"])
        self.assertAlmostEqual(last["涨跌幅"], (bars[-1]["close"] - bars[-2]["close"]) / bars[-2]["close"] * 100, places=3)
        self.assertIsNone(rows[3]["MA5"])  # 不足 5 根时 MA5 为空，不伪造
        self.assertIsNotNone(last["MA20"])

    def test_hf_bars_have_no_volume(self) -> None:
        rows = fd.to_chart_bars(_bars(3, kind="hf"))
        self.assertIsNone(rows[-1]["成交量"])
        self.assertIsNone(rows[-1]["成交额"])


class MinuteVolumeTest(unittest.TestCase):
    def test_nf_minute_volume_fields(self) -> None:
        rows = fd.parse_minute(NF_MINUTE, "nf")
        self.assertEqual(rows[0]["volume"], 4399.0)
        self.assertEqual(rows[0]["cum_volume"], 191756.0)

    def test_hf_minute_volume_is_none(self) -> None:
        rows = fd.parse_minute(HF_MINUTE, "hf")
        self.assertIsNone(rows[0]["volume"])
        self.assertIsNone(rows[0]["cum_volume"])


if __name__ == "__main__":
    unittest.main()
