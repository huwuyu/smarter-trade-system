"""行情温度 / 涨停复盘 / 板块双口径：纯解析与口径测试（不触网）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.data import concept_boards as cb  # noqa: E402
from sts.data import flows  # noqa: E402
from sts.data import index_bars as ib  # noqa: E402
from sts.data import sentiment as sn  # noqa: E402


class LeguParseTest(unittest.TestCase):
    def test_parse_legu_returns_counts(self):
        kv = {"上涨": "3368", "下跌": "1500", "平盘": "100", "真实涨停": "58", "真实跌停": "7",
              "统计日期": "2026-12-03 15:00:00"}
        out = sn.parse_legu_kv(kv)
        self.assertEqual((out["up"], out["down"], out["limit_up"], out["limit_down"]), (3368, 1500, 58, 7))
        self.assertEqual(out["as_of"], "2026-12-03 15:00")

    def test_zero_advance_and_decline_is_invalid(self):
        self.assertIsNone(sn.parse_legu_kv({"上涨": "0", "下跌": "0"}))

    def test_limits_presence_is_detected(self):
        self.assertTrue(sn.legu_has_limits({"涨停": 1, "跌停": 0}))
        self.assertFalse(sn.legu_has_limits({"上涨": 1}))


class SampleFilterTest(unittest.TestCase):
    def test_st_and_beijing_are_out_of_scope(self):
        self.assertTrue(sn.is_st("*ST康美"))
        self.assertTrue(sn.is_st("ST海航"))
        self.assertFalse(sn.is_st("常山北明"))
        self.assertTrue(sn.is_beijing("830001"))
        self.assertTrue(sn.is_beijing("920001"))
        self.assertFalse(sn.is_beijing("000158"))
        self.assertTrue(sn.is_gem20("300750"))
        self.assertFalse(sn.is_gem20("000158"))


class SummarizeSentimentTest(unittest.TestCase):
    def _zt(self):
        return pd.DataFrame([
            {"代码": "000158", "名称": "常山北明", "连板数": 6},
            {"代码": "002037", "名称": "保利联合", "连板数": 1},
            {"代码": "300001", "名称": "创业甲", "连板数": 2},
            {"代码": "600001", "名称": "ST某某", "连板数": 3},   # ST：剔除
            {"代码": "830001", "名称": "北交某", "连板数": 4},   # 北交所：剔除
            {"代码": "600002", "名称": "普通丙", "连板数": 3},
        ])

    def _zb(self):
        return pd.DataFrame([
            {"代码": "600010", "名称": "炸一"},
            {"代码": "600011", "名称": "ST炸二"},  # ST：剔除
        ])

    def test_counts_ladder_and_blast_rate(self):
        out = sn.summarize_sentiment(self._zt(), self._zb())
        self.assertEqual(out["limit_up"], 4)
        self.assertEqual(out["gem20_count"], 1)
        self.assertEqual(out["blast_count"], 1)
        self.assertEqual(out["max_board"], 6)
        self.assertEqual(out["ladder"], {"1板": 1, "2板": 1, "3板+": 2})
        # 炸板率 = 1 / (4 + 1) = 20%
        self.assertAlmostEqual(out["blast_rate"], 20.0)

    def test_empty_pool_gives_zero_and_no_rate(self):
        out = sn.summarize_sentiment(pd.DataFrame(), pd.DataFrame())
        self.assertEqual(out["limit_up"], 0)
        self.assertEqual(out["max_board"], 0)
        self.assertIsNone(out["blast_rate"])
        self.assertEqual(out["ladder"], {"1板": 0, "2板": 0, "3板+": 0})


class NorthboundParseTest(unittest.TestCase):
    def test_sums_northbound_rows_only(self):
        rows = [
            {"资金方向": "北向", "资金净流入": "120.5"},
            {"资金方向": "北向", "资金净流入": "-20.5"},
            {"资金方向": "南向", "资金净流入": "999"},
        ]
        self.assertEqual(sn.parse_northbound_summary(rows), 100.0)

    def test_undisclosed_day_is_none(self):
        rows = [{"资金方向": "北向", "资金净流入": 0.0}]
        self.assertIsNone(sn.parse_northbound_summary(rows))
        self.assertIsNone(sn.parse_northbound_summary([]))


class SectorFlowParseTest(unittest.TestCase):
    def test_converts_yuan_to_yi_and_maps_names(self):
        rows = [{"名称": "半导体", "主力净流入-净额": 1.5e8}, {"名称": "银行", "主力净流入-净额": -2e8}]
        out = flows.parse_sector_main_flow(rows)
        self.assertEqual(out, {"半导体": 1.5, "银行": -2.0})

    def test_unknown_columns_return_empty(self):
        self.assertEqual(flows.parse_sector_main_flow([{"foo": 1}]), {})


class ConceptParseTest(unittest.TestCase):
    def test_parse_concept_rows_shape(self):
        df = pd.DataFrame([{"板块名称": "AI应用", "涨跌幅": 2.5, "上涨家数": 30, "下跌家数": 5,
                            "领涨股票": "甲", "领涨股票-涨跌幅": 10.0, "总市值": 1e12, "换手率": 3.0}])
        rows = cb.parse_concept_rows(df, "10:00:00")
        self.assertEqual(rows[0]["name"], "AI应用")
        self.assertEqual(rows[0]["pct"], 2.5)
        self.assertEqual(rows[0]["source"], "东方财富")

    def test_empty_frame(self):
        self.assertEqual(cb.parse_concept_rows(pd.DataFrame(), "x"), [])


class IndexBarsParseTest(unittest.TestCase):
    def test_kline_column_order_matches_tencent_sample(self):
        payload = {"data": {"sh000001": {"day": [
            ["2026-12-02", "3655.250", "3667.760", "3682.580", "3649.230", "478782352.000"],
            ["bad", "x"],
        ]}}}
        bars = ib.parse_kline_rows(payload, "sh000001")
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0]["开盘"], 3655.25)
        self.assertEqual(bars[0]["收盘"], 3667.76)
        self.assertEqual(bars[0]["最高"], 3682.58)
        self.assertEqual(bars[0]["最低"], 3649.23)

    def test_minute_volume_is_diff_of_cumulative(self):
        payload = {"data": {"sh000001": {"data": {"data": [
            "0930 3657.99 3744124 6233609466.50",
            "0931 3664.43 18546623 30958725335.00",
        ]}}}}
        rows = ib.parse_minute_rows(payload, "sh000001", "2026-12-03")
        self.assertEqual(rows[0]["时间"], "2026-12-03 09:30:00")
        self.assertEqual(rows[0]["成交量"], 3744124)
        self.assertEqual(rows[1]["成交量"], 18546623 - 3744124)

    def test_previous_close_skips_today(self):
        bars = [{"日期": "2026-12-02", "收盘": 1.0}, {"日期": "2026-12-03", "收盘": 2.0}]
        self.assertEqual(ib.previous_close(bars, "2026-12-03"), 1.0)
        self.assertEqual(ib.previous_close(bars, "2026-12-04"), 2.0)
        self.assertIsNone(ib.previous_close([], "2026-12-03"))


if __name__ == "__main__":
    unittest.main()
