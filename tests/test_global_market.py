"""市场全景数据层测试：解析、分组顺序、行业板块降级。

只跑纯解析与 mock 层，不触网；真实接口的字段布局见
:mod:`sts.data.global_market` 文档字符串。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.data import global_market as gm  # noqa: E402


def _tencent_var(code: str, name: str, price: float, prev: float, pct: float) -> str:
    fields = [""] * 40
    fields[1] = name
    fields[2] = code
    fields[3] = f"{price:.2f}"
    fields[4] = f"{prev:.2f}"
    fields[31] = f"{price - prev:.2f}"
    fields[32] = f"{pct:.2f}"
    return f'v_{code}="{"~".join(fields)}";'


TENCENT_SAMPLE = (
    _tencent_var("sh000001", "上证指数", 3651.21, 3674.49, -0.63)
    + _tencent_var("usDJI", "道琼斯", 47512.83, 47420.11, 0.20)
    + 'v_pv_none_match="1";'
)

SINA_INDEX_SAMPLE = (
    'var hq_str_int_ftse="伦敦指数,9284.83,70.85,0.77";\n'
    'var hq_str_int_dax30="德国DAX指数,23651.42,-120.11,-0.51";\n'
    'var hq_str_int_unknown="";\n'
)

SINA_COMMODITY_SAMPLE = (
    # hf_: 0 最新 4 高 5 低 6 时间 7 昨结 13 中文名
    'var hq_str_hf_GC="3665.136,0,3665.0,3665.4,3669.0,3613.1,'
    '12:01:23,3665.8,3666.0,0,0,0,2026-12-01,纽约黄金,";\n'
    # nf_: 0 名称 1 时间 2 开 3 高 4 低 8 最新 10 昨结
    'var hq_str_nf_RB0="螺纹钢连续,120500,3100.000,3130.000,3080.000,0.000,'
    '3095.000,3096.000,3105.000,0,3110.000,0,0,1234,5678,0,0,0,0,0,";\n'
)


class TencentParseTest(unittest.TestCase):
    def test_extracts_index_fields(self):
        quotes = gm.parse_tencent_quotes(TENCENT_SAMPLE)
        self.assertEqual(set(quotes), {"sh000001", "usDJI"})
        self.assertEqual(quotes["usDJI"][1], "道琼斯")
        self.assertEqual(quotes["sh000001"][3], "3651.21")

    def test_skips_malformed_payloads(self):
        quotes = gm.parse_tencent_quotes('v_pv_none_match="1";garbage;v_sh1="a~b";')
        self.assertEqual(quotes, {})


class SinaParseTest(unittest.TestCase):
    def test_parses_int_and_empty_vars(self):
        quotes = gm.parse_sina_quotes(SINA_INDEX_SAMPLE)
        self.assertIn("int_ftse", quotes)
        self.assertEqual(quotes["int_ftse"][1], "9284.83")
        self.assertEqual(quotes["int_ftse"][3], "0.77")
        self.assertNotIn("int_unknown", quotes)


class SinaIndustryParseTest(unittest.TestCase):
    SAMPLE = (
        'var S_Finance_bankuai_sinaindustry = {"new_blhy":'
        '"new_blhy,玻璃行业,19,18.5,-0.12,-1.3021,123,4567890,'
        'sh600876,2.31,9.87,0.22,洛阳玻璃",'
        '"new_dlhy":"new_dlhy,电力行业,45,6.2,0.33,0.8521,88,987654,'
        'sh600011,1.20,7.10,0.08,华能国际"};'
    )

    def test_parses_boards_in_order(self):
        rows = gm.parse_sina_industries(self.SAMPLE, asof="x")
        self.assertEqual([r["name"] for r in rows], ["玻璃行业", "电力行业"])
        self.assertAlmostEqual(rows[0]["pct"], -1.3021)
        self.assertEqual(rows[0]["leader"], "洛阳玻璃")
        self.assertEqual(rows[0]["source"], "新浪")
        self.assertEqual(rows[0]["asof"], "x")

    def test_rejects_garbage(self):
        with self.assertRaises(ValueError):
            gm.parse_sina_industries("not a json payload")


class BoardBreadthTest(unittest.TestCase):
    def test_counts_and_median(self):
        rows = [{"pct": 1.0}, {"pct": -1.0}, {"pct": 2.0}, {"pct": 0.0},
                {"pct": None}, {}]
        stat = gm.board_breadth(rows)
        self.assertEqual(stat["count"], 4)
        self.assertEqual((stat["up"], stat["down"], stat["flat"]), (2, 1, 1))
        self.assertAlmostEqual(stat["avg"], 0.5)
        self.assertAlmostEqual(stat["median"], 0.5)

    def test_empty(self):
        stat = gm.board_breadth([])
        self.assertEqual(stat["count"], 0)
        self.assertIsNone(stat["avg"])


class LoaderTest(unittest.TestCase):
    def setUp(self):
        gm.load_indices.clear()
        gm.load_commodities.clear()
        gm.load_industry_boards.clear()

    def test_load_indices_keeps_group_order(self):
        def fake_get(url, referer=None):
            return TENCENT_SAMPLE if "gtimg" in url else SINA_INDEX_SAMPLE

        with mock.patch.object(gm, "_get_text", side_effect=fake_get):
            rows = gm.load_indices()

        total = sum(len(items) for items in gm.INDEX_GROUPS.values())
        self.assertEqual(len(rows), total)
        self.assertEqual(rows[0]["name"], "上证指数")
        self.assertEqual(rows[0]["group"], "A股")
        self.assertAlmostEqual(rows[0]["pct"], -0.63)
        # 欧洲/亚太走新浪
        europe = [r for r in rows if r["group"] == "欧洲"]
        self.assertEqual([r["name"] for r in europe], ["英国富时100", "德国DAX"])
        self.assertAlmostEqual(europe[0]["pct"], 0.77)
        self.assertEqual(europe[0]["source"], "新浪")

    def test_load_commodities_computes_change(self):
        with mock.patch.object(gm, "_get_text", return_value=SINA_COMMODITY_SAMPLE):
            rows = gm.load_commodities()

        total = sum(len(items) for items in gm.COMMODITY_GROUPS.values())
        self.assertEqual(len(rows), total)
        gold = next(r for r in rows if r["name"] == "COMEX黄金")
        self.assertAlmostEqual(gold["price"], 3665.136)
        self.assertAlmostEqual(gold["change"], 3665.136 - 3665.8)
        steel = next(r for r in rows if r["name"] == "螺纹钢")
        self.assertAlmostEqual(steel["price"], 3105.0)
        self.assertAlmostEqual(steel["change"], 3105.0 - 3110.0)
        # 拿不到的行保留占位，页面显示 "—"
        self.assertEqual(rows[-1]["price"], None)

    def test_industry_falls_back_to_sina(self):
        rows = [{"name": "A", "pct": 0.1}, {"name": "B", "pct": 1.2}]
        with mock.patch.object(gm, "_fetch_industry_em",
                               side_effect=RuntimeError("Push2RateLimitError")), \
                mock.patch.object(gm, "_fetch_industry_sina", return_value=rows):
            result = gm.load_industry_boards()

        self.assertIn("新浪", result.source)
        self.assertEqual([r["name"] for r in result.rows], ["B", "A"])
        self.assertIn("Push2RateLimitError", result.note)

    def test_industry_both_sources_fail(self):
        with mock.patch.object(gm, "_fetch_industry_em", side_effect=RuntimeError("em")), \
                mock.patch.object(gm, "_fetch_industry_sina", side_effect=RuntimeError("sina")):
            result = gm.load_industry_boards()

        self.assertEqual(result.rows, [])
        self.assertIn("sina", result.note)


if __name__ == "__main__":
    unittest.main()

class IndexCardFieldsTest(unittest.TestCase):
    """大盘页指数卡（R1）：6 张卡的前六个口径 + 成交额换算 + 代码透传。"""

    def test_a_share_leading_six_match_dashboard(self):
        names = [name for _code, name in gm.INDEX_GROUPS["A股"]]
        self.assertEqual(
            names[:6],
            ["上证指数", "深证成指", "沪深300", "创业板指", "科创50", "中证1000"],
        )
        # 中证500 保留在后，供其它页面继续使用
        self.assertIn("中证500", names)

    def test_load_indices_fills_code_and_amount(self):
        gm.load_indices.clear()
        fields = [""] * 40
        fields[1] = "上证指数"
        fields[2] = "000001"
        fields[3] = "3664.02"
        fields[31] = "-3.74"
        fields[32] = "-0.10"
        fields[37] = "72871992"  # 成交额：万元
        sample = 'v_sh000001="' + "~".join(fields) + '";'

        with mock.patch.object(gm, "_get_text", side_effect=lambda url, referer=None: sample if "gtimg" in url else ""):
            rows = gm.load_indices()

        first = rows[0]
        self.assertEqual(first["code"], "sh000001")
        self.assertAlmostEqual(first["amount"], 72871992 * 10_000)


class IndexTrendRoutingTest(unittest.TestCase):
    """指数日线按代码路由到不同数据源，并做脏数据清洗。"""

    def setUp(self):
        gm.load_index_trend.clear()

    def test_us_routes_to_dotted_tencent_code(self):
        with mock.patch.object(gm, "_tencent_daily", return_value=[10.0, 11.0]) as tc:
            self.assertEqual(gm.load_index_trend("usDJI", 20), [10.0, 11.0])
        tc.assert_called_once_with("us.DJI", 20)

    def test_us_falls_back_to_sina_when_tencent_empty(self):
        with mock.patch.object(gm, "_tencent_daily", return_value=[]), \
             mock.patch.object(gm, "_sina_us_daily", return_value=[8.0, 9.0]) as sina:
            self.assertEqual(gm.load_index_trend("usINX", 20), [8.0, 9.0])
        sina.assert_called_once_with(".INX", 20)

    def test_europe_japan_route_to_sina_global(self):
        with mock.patch.object(gm, "_sina_global_daily", return_value=[1.0, 2.0]) as sina:
            self.assertEqual(gm.load_index_trend("int_ftse", 20), [1.0, 2.0])
        sina.assert_called_once_with("UKX", 20)

    def test_a_share_falls_back_to_sina_when_tencent_fails(self):
        with mock.patch.object(gm, "_tencent_daily", side_effect=ValueError("WAF")), \
             mock.patch.object(gm, "_sina_zh_daily", return_value=[3.0, 4.0]) as sina:
            self.assertEqual(gm.load_index_trend("sh000001", 20), [3.0, 4.0])
        sina.assert_called_once_with("sh000001", 20)

    def test_clean_closes_drops_spikes_and_limits_days(self):
        values = [float(i) for i in range(25)] + [999.0, 24.0]
        # 末 20 个为 7..24 + 脏点 999（剔除）+ 24（保留）
        self.assertEqual(gm._clean_closes(values, 20), [float(i) for i in range(7, 25)] + [24.0])

    def test_hk_falls_back_to_sina_when_tencent_fails(self):
        with mock.patch.object(gm, "_tencent_daily", side_effect=ValueError("WAF")), \
             mock.patch.object(gm, "_sina_hk_daily", return_value=[5.0, 6.0]) as sina:
            self.assertEqual(gm.load_index_trend("hkHSI", 20), [5.0, 6.0])
        sina.assert_called_once_with("HSI", 20)
