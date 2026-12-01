"""数据接入层测试：重试、熔断、切源、单位归一化。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.data import feed as fd  # noqa: E402


def _df(close: float = 10.0) -> pd.DataFrame:
    return pd.DataFrame({
        "日期": ["2026-01-05"], "开盘": [close], "收盘": [close],
        "最高": [close * 1.01], "最低": [close * 0.99], "成交量": [1000.0],
    })


class _Flaky(fd.BaseDataFeed):
    name = "flaky"

    def __init__(self, failures: int = 1) -> None:
        self.failures = failures
        self.calls = 0

    def history(self, symbol, start, end, adjust=""):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("boom")
        return _df()

    def quote(self, symbol):
        return {"名称": "X", "最新": 10.0}


class _Dead(fd.BaseDataFeed):
    name = "dead"

    def __init__(self) -> None:
        self.calls = 0

    def history(self, symbol, start, end, adjust=""):
        self.calls += 1
        raise RuntimeError("down")

    def quote(self, symbol):
        self.calls += 1
        raise RuntimeError("down")


class _Cache(fd.BaseDataFeed):
    name = "本地缓存"
    is_cache = True

    def history(self, symbol, start, end, adjust=""):
        return _df(9.0)

    def quote(self, symbol):
        raise fd.EmptyData("无快照")


class RouterTest(unittest.TestCase):
    def test_exponential_retry_then_success(self):
        flaky = _Flaky(failures=1)
        router = fd.DataFeedRouter([flaky], attempts=2, base_delay=0.0,
                                   sleep=lambda s: None)
        res = router.history("000001", "20260101", "20260110", "qfq")
        self.assertTrue(res.ok)
        self.assertEqual(flaky.calls, 2)
        self.assertEqual(res.source, "flaky")

    def test_breaker_opens_after_threshold_and_skips(self):
        dead = _Dead()
        breaker = fd.CircuitBreaker(fail_threshold=3, cooldown=600, clock=lambda: 0.0)
        router = fd.DataFeedRouter([dead], breaker=breaker, attempts=1,
                                   sleep=lambda s: None)
        for _ in range(6):
            router.history("000001", "20260101", "20260110", "qfq")
        # 前 3 次真正请求，之后进入 10 分钟冷却，不再打接口
        self.assertEqual(dead.calls, 3)
        status = router.status()["breaker"]
        self.assertTrue(status["dead|history"]["open"])

    def test_cooldown_then_half_open(self):
        dead = _Dead()
        now = {"t": 0.0}
        breaker = fd.CircuitBreaker(fail_threshold=2, cooldown=10,
                                    clock=lambda: now["t"])
        router = fd.DataFeedRouter([dead], breaker=breaker, attempts=1,
                                   sleep=lambda s: None)
        router.history("000001", "20260101", "20260110", "qfq")
        router.history("000001", "20260101", "20260110", "qfq")
        self.assertEqual(dead.calls, 2)
        now["t"] = 11.0
        breaker.allow("dead|history")  # 半开
        self.assertEqual(breaker.cooldown_left("dead|history"), 0.0)

    def test_falls_back_to_local_cache(self):
        dead = _Dead()
        router = fd.DataFeedRouter([dead, _Cache()], attempts=1, sleep=lambda s: None)
        res = router.history("000001", "20260101", "20260110", "qfq")
        self.assertTrue(res.ok)
        self.assertTrue(res.degraded)
        self.assertEqual(res.source, "本地缓存")
        self.assertIn("dead", res.error)

    def test_quote_fallback(self):
        dead = _Dead()

        class QuoteFeed(fd.BaseDataFeed):
            name = "q"

            def history(self, *a, **k):
                raise fd.EmptyData("x")

            def quote(self, symbol):
                return {"名称": "平安", "最新": 12.5}

        router = fd.DataFeedRouter([dead, QuoteFeed()], attempts=1, sleep=lambda s: None)
        res = router.quote("000001")
        self.assertTrue(res.ok)
        self.assertEqual(res.source, "q")
        snap = fd.QuoteSnapshot.from_mapping("000001", res.data, res.source)
        self.assertEqual(snap.price, 12.5)
        self.assertEqual(snap.name, "平安")


class CanonicalizeTest(unittest.TestCase):
    def test_volume_and_turnover_units(self):
        raw = pd.DataFrame({
            "date": ["2026-01-05"], "open": [10], "close": [11], "high": [11.2],
            "low": [9.9], "volume": [123400.0], "turnover": [0.0123],
        })
        df = fd._canonicalize_fallback(raw, "腾讯")
        self.assertAlmostEqual(float(df["成交量"].iloc[0]), 1234.0)
        self.assertAlmostEqual(float(df["换手率"].iloc[0]), 1.23)

    def test_missing_columns_raise(self):
        with self.assertRaises(ValueError):
            fd._canonicalize_fallback(pd.DataFrame({"date": ["2026-01-05"]}), "腾讯")

    def test_exchange_prefix(self):
        self.assertEqual(fd._exchange_prefix("600519"), "sh600519")
        self.assertEqual(fd._exchange_prefix("000001"), "sz000001")
        self.assertEqual(fd._exchange_prefix("920001"), "bj920001")


if __name__ == "__main__":
    unittest.main()
