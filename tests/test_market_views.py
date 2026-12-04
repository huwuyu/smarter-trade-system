"""行情视图聚合：逐项降级、整卡降级、概念降级、资金流整列隐藏；缓存单飞与负缓存。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.api import cache  # noqa: E402
from sts.data.global_market import BoardResult  # noqa: E402
from sts.services import market_views as mv  # noqa: E402

NOW = datetime(2026, 12, 3, 15, 0)
LEGU = {"上涨": "3368", "下跌": "1500", "平盘": "100", "真实涨停": "58", "真实跌停": "7",
        "统计日期": "2026-12-03 15:00:00"}
INDICES = [
    {"name": "上证指数", "amount": 6.0e11, "asof": "15:00:00"},
    {"name": "深证成指", "amount": 4.0e11, "asof": "15:00:00"},
]


def _boom(*_a, **_k):
    raise RuntimeError("upstream down")


class TemperatureViewTest(unittest.TestCase):
    def test_all_ok_except_main_net_placeholder(self):
        view = mv.temperature_view(legu=lambda: LEGU, indices=lambda: INDICES,
                                   northbound=lambda: 88.8, now=NOW)
        items = view["items"]
        self.assertEqual(items["advance_decline"]["value"], {"up": 3368, "down": 1500})
        self.assertEqual(items["limit"]["value"], {"limit_up": 58, "limit_down": 7})
        self.assertEqual(items["turnover"]["value"], 10000.0)  # 1e12 元 = 10000 亿元
        self.assertEqual(items["turnover"]["unit"], "亿元")
        self.assertEqual(items["northbound"]["value"], 88.8)
        self.assertEqual(items["main_net"]["status"], mv.UNAVAILABLE)
        self.assertFalse(mv.temperature_all_unavailable(view))

    def test_northbound_failure_only_affects_its_cell(self):
        view = mv.temperature_view(legu=lambda: LEGU, indices=lambda: INDICES,
                                   northbound=_boom, now=NOW)
        self.assertEqual(view["items"]["northbound"]["status"], mv.UNAVAILABLE)
        self.assertIn("RuntimeError", view["items"]["northbound"]["reason"])
        self.assertEqual(view["items"]["limit"]["status"], mv.OK)
        self.assertEqual(view["items"]["turnover"]["status"], mv.OK)

    def test_missing_one_index_amount_does_not_fake_turnover(self):
        view = mv.temperature_view(legu=lambda: LEGU, indices=lambda: INDICES[:1],
                                   northbound=lambda: 1.0, now=NOW)
        self.assertEqual(view["items"]["turnover"]["status"], mv.UNAVAILABLE)
        self.assertIsNone(view["items"]["turnover"]["value"])

    def test_legu_missing_limits_marks_only_limit_cell(self):
        kv = {k: v for k, v in LEGU.items() if "涨停" not in k and "跌停" not in k}
        view = mv.temperature_view(legu=lambda: kv, indices=lambda: INDICES,
                                   northbound=lambda: 1.0, now=NOW)
        self.assertEqual(view["items"]["limit"]["status"], mv.UNAVAILABLE)
        self.assertEqual(view["items"]["advance_decline"]["status"], mv.OK)

    def test_everything_down_is_negative_cache_candidate(self):
        view = mv.temperature_view(legu=_boom, indices=_boom, northbound=_boom, now=NOW)
        self.assertTrue(mv.temperature_all_unavailable(view))


class SentimentViewTest(unittest.TestCase):
    def _pools(self, zt_rows, zb_rows=()):
        import pandas as pd

        def fetch(_date):
            return {"zt": pd.DataFrame(list(zt_rows)), "zbgc": pd.DataFrame(list(zb_rows))}
        return fetch

    def test_ok_with_scope_footnote(self):
        view = mv.sentiment_view(
            pools=self._pools([{"代码": "300001", "名称": "甲", "连板数": 2}]),
            date_text="20261203", now=NOW,
        )
        self.assertEqual(view["status"], mv.OK)
        self.assertIn("20cm", view["scope"])
        self.assertEqual(view["metrics"]["limit_up"], 1)

    def test_zero_limit_up_is_empty_state(self):
        view = mv.sentiment_view(pools=self._pools([]), date_text="20261203", now=NOW)
        self.assertEqual(view["status"], mv.EMPTY)

    def test_any_pool_failure_degrades_whole_card(self):
        view = mv.sentiment_view(pools=_boom, date_text="20261203", now=NOW)
        self.assertEqual(view["status"], mv.UNAVAILABLE)
        self.assertIsNone(view["metrics"])
        self.assertTrue(mv.sentiment_unavailable(view))


class BoardsViewTest(unittest.TestCase):
    def _industry(self):
        return BoardResult(rows=[{"name": "银行", "pct": -1.0}, {"name": "电子", "pct": 2.0}],
                           source="东方财富", asof="10:00")

    def _concept(self):
        return BoardResult(rows=[{"name": "AI", "pct": 5.0}], source="东方财富", asof="10:00")

    def test_industry_default_sorted_and_flow_hidden_when_missing(self):
        view = mv.boards_view("industry", False, industry=self._industry)
        self.assertEqual(view["kind"], "industry")
        self.assertEqual([r["name"] for r in view["rows"]], ["电子", "银行"])
        self.assertFalse(view["flow_available"])

    def test_concept_ok(self):
        view = mv.boards_view("concept", False, concept=self._concept, industry=self._industry)
        self.assertEqual(view["kind"], "concept")
        self.assertEqual(view["rows"][0]["name"], "AI")

    def test_concept_failure_falls_back_to_industry_with_note(self):
        failed = lambda: BoardResult(rows=[], source="—", note="Push2RateLimitError: x")  # noqa: E731
        view = mv.boards_view("concept", False, concept=failed, industry=self._industry)
        self.assertEqual(view["kind"], "industry")
        self.assertEqual(view["requested_kind"], "concept")
        self.assertIn("降级", view["note"])
        self.assertTrue(view["rows"])

    def test_flow_merged_when_available(self):
        flows = lambda _t: {"电子": 3.2}  # noqa: E731
        view = mv.boards_view("industry", True, industry=self._industry, flows=flows)
        electronics = next(r for r in view["rows"] if r["name"] == "电子")
        self.assertEqual(electronics["main_net"], 3.2)
        self.assertTrue(view["flow_available"])

    def test_flow_failure_hides_column_without_breaking_rows(self):
        view = mv.boards_view("industry", True, industry=self._industry, flows=_boom)
        self.assertFalse(view["flow_available"])
        self.assertTrue(view["rows"])
        self.assertTrue(all(r["main_net"] is None for r in view["rows"]))


class SingleFlightCacheTest(unittest.TestCase):
    def setUp(self):
        cache.invalidate()

    def test_concurrent_misses_call_producer_once(self):
        calls = []
        gate = threading.Event()

        def producer():
            calls.append(1)
            gate.wait(0.5)
            return {"ok": True}

        results = []
        threads = [threading.Thread(target=lambda: results.append(
            cache.cached("sf:key", 30, producer))) for _ in range(5)]
        for t in threads:
            t.start()
        time.sleep(0.05)
        gate.set()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 5)

    def test_failed_value_uses_short_ttl(self):
        calls = []

        def producer():
            calls.append(1)
            return {"rows": []}

        cache.cached("neg:key", 60, producer, failed=lambda v: not v["rows"], fail_ttl=0.05)
        time.sleep(0.1)
        cache.cached("neg:key", 60, producer, failed=lambda v: not v["rows"], fail_ttl=0.05)
        self.assertEqual(len(calls), 2)

    def test_success_keeps_long_ttl(self):
        calls = []

        def producer():
            calls.append(1)
            return {"rows": [1]}

        cache.cached("pos:key", 60, producer, failed=lambda v: not v["rows"], fail_ttl=0.05)
        time.sleep(0.1)
        cache.cached("pos:key", 60, producer, failed=lambda v: not v["rows"], fail_ttl=0.05)
        self.assertEqual(len(calls), 1)


class RouterContractTest(unittest.TestCase):
    """直接调用路由函数（无需 httpx/TestClient），校验返回结构与参数透传。"""

    def setUp(self):
        cache.invalidate()

    def test_temperature_route_shape(self):
        from sts.api.routers import market as router

        original = mv.temperature_view
        mv.temperature_view = lambda **_: {"as_of": "x", "source": "y", "items": {}}
        try:
            out = router.temperature()
        finally:
            mv.temperature_view = original
        self.assertEqual(set(out), {"as_of", "source", "items"})

    def test_boards_route_defaults_keep_legacy_keys(self):
        from sts.api.routers import market as router

        original = mv.boards_view
        mv.boards_view = lambda kind, with_flow: {
            "kind": "industry", "requested_kind": kind, "rows": [{"name": "a", "pct": 1.0}],
            "all": [{"name": "a", "pct": 1.0}], "source": "s", "asof": "t", "note": "",
            "breadth": {"count": 1}, "flow_available": False,
        }
        try:
            out = router.boards(limit=60, kind="industry", with_flow=False)
        finally:
            mv.boards_view = original
        for key in ("rows", "all", "source", "asof", "note", "breadth", "kind", "flow_available"):
            self.assertIn(key, out)


if __name__ == "__main__":
    unittest.main()
