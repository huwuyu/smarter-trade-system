"""路由与页面注册表的回归测试（不联网、不开浏览器）。

覆盖三件事：

1. 旧深链（``?page=``）与新页面的映射表完整、目标存在；
2. 页面注册表本身自洽（唯一 ``url_path``、都有标题、默认页唯一）；
3. 关键页面能在无异常的情况下渲染（``AppTest``，数据全部打桩）。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from streamlit.testing.v1 import AppTest  # noqa: E402

from sts.ui import router  # noqa: E402
from sts.ui.shell import _LEGACY_PAGE, PAGE_SPECS, legacy_target  # noqa: E402


class PageRegistryTest(unittest.TestCase):
    def test_url_paths_unique_and_titled(self):
        urls = [spec["url_path"] for spec in PAGE_SPECS.values()]
        self.assertEqual(len(urls), len(set(urls)))
        for key, spec in PAGE_SPECS.items():
            self.assertTrue(spec["title"], f"{key} 缺少标题")
            self.assertTrue(spec["url_path"], f"{key} 缺少 url_path")
            self.assertTrue(callable(spec["fn"]), f"{key} 缺少页面函数")

    def test_exactly_one_default_page(self):
        defaults = [key for key, spec in PAGE_SPECS.items() if spec.get("default")]
        self.assertEqual(defaults, ["market"])

    def test_legacy_pages_all_resolve(self):
        for old, (target, params) in _LEGACY_PAGE.items():
            self.assertIn(target, PAGE_SPECS, f"旧链接 ?page={old} 指向不存在的页面 {target}")
            self.assertTrue(isinstance(params, dict))
        self.assertEqual(_LEGACY_PAGE["board"], ("market", {"market": "a", "sub": "stocks"}))
        self.assertEqual(_LEGACY_PAGE["portfolio"], ("trades", {"tab": "positions"}))

    def test_legacy_target_parsing(self):
        self.assertEqual(legacy_target(None, None), None)
        self.assertEqual(legacy_target("", ""), None)
        self.assertEqual(legacy_target(None, "600519"), ("chart", {"symbol": "600519"}))
        self.assertEqual(legacy_target("board", None), ("market", {"market": "a", "sub": "stocks"}))
        self.assertEqual(legacy_target("portfolio", None), ("trades", {"tab": "positions"}))
        self.assertEqual(legacy_target("unknown", None), None)
        # 新页面布局参数 view=screener 不能当成旧股票代码
        self.assertIsNone(legacy_target(None, "screener"))
        # view 优先于 page：两者同时出现时不丢股票参数
        self.assertEqual(legacy_target("portfolio", "600519"), ("chart", {"symbol": "600519"}))

    def test_router_bind_requires_pages(self):
        router.bind({})
        with self.assertRaises(RuntimeError):
            router.go("overview")


class RouteDefaultsTest(unittest.TestCase):
    def test_route_defaults_without_query_params(self):
        route = router.route()
        self.assertEqual(route.page, "market")
        self.assertEqual(route.scope, "watchlist")
        self.assertIsNone(route.symbol)


class PageRenderTest(unittest.TestCase):
    """页面级 smoke：只验证能渲染出预期区块，不验证业务数值。"""

    def _run(self, script: str) -> AppTest:
        at = AppTest.from_string(script, default_timeout=120)
        at.run()
        self.assertEqual(
            [str(e.value) for e in at.exception], [], "页面渲染抛出异常"
        )
        return at

    def test_trades_page_renders(self):
        at = self._run(
            "import streamlit as st\n"
            "st.query_params['tab'] = 'records'\n"
            "from sts.ui.pages.trades import render_trades_page\n"
            "render_trades_page({})\n"
        )
        self.assertIn("📝 记一笔交易", [s.value for s in at.subheader])

    def test_settings_page_renders(self):
        at = self._run(
            "from sts.ui.pages.settings import render_settings_page\n"
            "render_settings_page({})\n"
        )
        self.assertIn("⚙️ 设置", [s.value for s in at.subheader])

    def test_screener_page_renders_without_market_call(self):
        at = self._run(
            "from sts.strategy import signal_engine as se\n"
            "se.index_regime = lambda: {}\n"
            "from sts.ui.pages.screener import render_screener_page\n"
            "render_screener_page({})\n"
        )
        self.assertIn("🎯 扫描", [s.value for s in at.subheader])


if __name__ == "__main__":
    unittest.main()
