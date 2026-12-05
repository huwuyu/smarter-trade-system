"""全球市场交易时段与过期规则测试（纯时间注入，不触网）。"""
from __future__ import annotations

import sys
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.core import global_calendar as gc  # noqa: E402


def _local(day: str, hhmm: str, tz: str) -> datetime:
    from zoneinfo import ZoneInfo
    hour, minute = hhmm.split(":")
    d = date.fromisoformat(day)
    return datetime(d.year, d.month, d.day, int(hour), int(minute), tzinfo=ZoneInfo(tz))


class GlobalCalendarTest(unittest.TestCase):
    def setUp(self):
        # 固定各市场最近交易日，避免触网；所有测试日都视为交易日。
        gc._TRADE_DAY_CACHE.clear()
        self.patcher = mock.patch.object(
            gc, "_trading_dates",
            side_effect=lambda group, days=10: [date(2026, 12, 4)],
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_a_share_trading_hours_60s_expiry(self):
        now = _local("2026-12-04", "10:30", "Asia/Shanghai")
        status = gc.market_status("A股", now)
        self.assertEqual(status.phase, "交易中")
        self.assertAlmostEqual(status.expiry - now.timestamp(), 60, delta=1)

    def test_a_share_lunch_break_expires_at_afternoon_open(self):
        now = _local("2026-12-04", "12:00", "Asia/Shanghai")
        status = gc.market_status("A股", now)
        self.assertEqual(status.phase, "午休")
        expected = _local("2026-12-04", "13:00", "Asia/Shanghai").timestamp()
        self.assertAlmostEqual(status.expiry, expected, delta=1)

    def test_a_share_after_close_expires_next_trading_day(self):
        now = _local("2026-12-04", "16:00", "Asia/Shanghai")
        status = gc.market_status("A股", now)
        self.assertEqual(status.phase, "已收盘")
        # 下一个交易日 12-07（模拟数据里 12-05/06 非交易日）
        self.assertGreater(status.expiry - now.timestamp(), 24 * 3600)

    def test_us_dst_uses_new_york_local_time(self):
        # 美东 10:30（夏令时 / 冬令时均为当地交易时段）
        now = _local("2026-12-04", "10:30", "America/New_York")
        status = gc.market_status("美股", now)
        self.assertEqual(status.phase, "交易中")
        self.assertEqual(status.local_time, "10:30")

    def test_us_premarket_expires_at_open(self):
        now = _local("2026-12-04", "08:00", "America/New_York")
        status = gc.market_status("美股", now)
        self.assertEqual(status.phase, "盘前")
        expected = _local("2026-12-04", "09:30", "America/New_York").timestamp()
        self.assertAlmostEqual(status.expiry, expected, delta=1)

    def test_europe_session_uses_london_time(self):
        now = _local("2026-12-04", "10:00", "Europe/London")
        status = gc.market_status("欧洲", now)
        self.assertEqual(status.phase, "交易中")

    def test_japan_before_open_is_premarket(self):
        now = _local("2026-12-04", "08:00", "Asia/Tokyo")
        status = gc.market_status("亚太", now)
        self.assertEqual(status.phase, "盘前")

    def test_global_status_covers_all_groups(self):
        result = gc.global_status()
        self.assertEqual(set(result), {"A股", "港股", "美股", "欧洲", "亚太"})
        for value in result.values():
            self.assertIn("phase", value)
            self.assertIn("expiry", value)


if __name__ == "__main__":
    unittest.main()
