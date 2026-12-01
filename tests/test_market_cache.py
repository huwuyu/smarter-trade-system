"""行情缓存失效规则测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.core import calendar as cal  # noqa: E402
from sts.core import market_cache  # noqa: E402


class MarketExpiryTest(unittest.TestCase):
    def _expiry(self, now: datetime, kind: str = "daily") -> datetime:
        return datetime.fromtimestamp(cal.market_cache_expires_at(now, kind=kind))

    def test_morning_60s(self):
        now = datetime(2026, 12, 1, 10, 0)  # 周二
        self.assertEqual(self._expiry(now), now + timedelta(seconds=60))

    def test_morning_cap_at_1130(self):
        now = datetime(2026, 12, 1, 11, 29)
        self.assertEqual(self._expiry(now), now.replace(hour=11, minute=30, second=0))

    def test_lunch_until_1330(self):
        now = datetime(2026, 12, 1, 12, 0)
        self.assertEqual(self._expiry(now), now.replace(hour=13, minute=30, second=0))

    def test_afternoon_60s(self):
        now = datetime(2026, 12, 1, 14, 0)
        self.assertEqual(self._expiry(now), now + timedelta(seconds=60))

    def test_weekly_and_monthly_ttl(self):
        now = datetime(2026, 12, 1, 10, 0)
        self.assertEqual(self._expiry(now, "weekly"), now + timedelta(minutes=30))
        # 月K 2h 但不能跨午休，10:00 只到 11:30
        self.assertEqual(self._expiry(now, "monthly"), now.replace(hour=11, minute=30))

    def test_after_close_next_trade_day(self):
        now = datetime(2026, 12, 1, 16, 0)
        self.assertEqual(self._expiry(now), datetime(2026, 12, 2, 9, 30))

    def test_friday_after_close_next_monday(self):
        now = datetime(2026, 12, 4, 16, 0)
        self.assertEqual(self._expiry(now), datetime(2026, 12, 7, 9, 30))

    def test_weekend_next_monday(self):
        now = datetime(2026, 12, 5, 10, 0)
        self.assertEqual(self._expiry(now), datetime(2026, 12, 7, 9, 30))

    def test_holiday_skipped(self):
        def fake_trade_day(day):
            return day.weekday() < 5 and day != datetime(2026, 12, 2).date()

        with patch.object(cal, "_is_trade_day", side_effect=fake_trade_day):
            now = datetime(2026, 12, 1, 16, 0)
            self.assertEqual(self._expiry(now), datetime(2026, 12, 3, 9, 30))


class MarketCacheStorageTest(unittest.TestCase):
    def test_put_get_and_expire(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(market_cache, "_CACHE_DIR", Path(tmp)):
                market_cache.put("k", {"a": 1}, expires_at=datetime.now().timestamp() + 60)
                self.assertEqual(market_cache.get("k"), {"a": 1})
                market_cache.put("k", {"a": 2}, expires_at=datetime.now().timestamp() - 1)
                self.assertIsNone(market_cache.get("k"))


if __name__ == "__main__":
    unittest.main()
