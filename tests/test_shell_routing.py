"""外壳路由测试：在 AppTest 里替换 ``st.navigation``，把"点哪个菜单"变成可断言的行为。

``AppTest`` 原生只支持 ``pages/`` 目录的 ``switch_page``，不会驱动 ``st.navigation``，
所以这里用两个替身把路由的**两端**都测掉：

1. 选中页 → 渲染哪个页面、``session_state["_page"]`` 是否一致；
2. 旧链接 ``?page=`` / ``?view=`` → 是否调用 ``st.switch_page`` 跳到正确的页面与参数。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from streamlit.testing.v1 import AppTest  # noqa: E402

_PATCH_PAGE_RUN = '''
from streamlit.navigation.page import Page

def _direct_run(self):
    return self._page()

# 让 Page.run() 直接执行页面函数：AppTest 里没有真正的导航容器
Page.run = _direct_run
'''

_PICK_PAGE = _PATCH_PAGE_RUN + '''
import streamlit as st
from sts.ui import shell

TITLE = "{title}"

def _fake_navigation(pages, **kwargs):
    flat = [p for group in pages.values() for p in group]
    return next(p for p in flat if p.title == TITLE)

st.navigation = _fake_navigation
shell.main()
'''

_LEGACY_REDIRECT = _PATCH_PAGE_RUN + '''
import streamlit as st
from sts.ui import shell

calls = []
st.switch_page = lambda page, **kw: calls.append((page.title, kw.get("query_params")))
st.query_params["{param}"] = "{value}"

def _fake_navigation(pages, **kwargs):
    flat = [p for group in pages.values() for p in group]
    return next(p for p in flat if p.title == "设置")

st.navigation = _fake_navigation
shell.main()
st.session_state["_calls"] = calls
'''


class ShellPageSelectionTest(unittest.TestCase):
    def _run(self, title: str) -> AppTest:
        at = AppTest.from_string(_PICK_PAGE.format(title=title), default_timeout=120)
        at.run()
        self.assertEqual(
            [str(e.value) for e in at.exception], [], f"{title} 渲染异常"
        )
        return at

    def test_settings_page_selected(self):
        at = self._run("设置")
        self.assertEqual(at.session_state.get("_page"), "settings")
        self.assertIn("⚙️ 设置", [s.value for s in at.subheader])

    def test_trades_page_selected(self):
        at = self._run("交易")
        self.assertEqual(at.session_state.get("_page"), "trades")
        self.assertIn("📝 交易", [s.value for s in at.subheader])

    def test_watchlist_page_selected(self):
        at = self._run("自选")
        self.assertEqual(at.session_state.get("_page"), "watchlist")
        self.assertIn("⭐ 自选", [s.value for s in at.subheader])

    def test_market_page_selected(self):
        at = self._run("行情")
        self.assertEqual(at.session_state.get("_page"), "market")
        self.assertIn("🌍 行情", [s.value for s in at.subheader])

    def test_monitor_page_selected(self):
        at = self._run("监控")
        self.assertEqual(at.session_state.get("_page"), "monitor")


class LegacyRedirectTest(unittest.TestCase):
    def _run(self, param: str, value: str) -> AppTest:
        at = AppTest.from_string(
            _LEGACY_REDIRECT.format(param=param, value=value), default_timeout=120
        )
        at.run()
        self.assertEqual([str(e.value) for e in at.exception], [], "重定向时异常")
        return at

    def test_page_board_maps_to_screener(self):
        at = self._run("page", "board")
        calls = at.session_state.get("_calls") or []
        self.assertEqual(calls, [("行情", {"market": "a", "sub": "stocks"})])

    def test_view_maps_to_stock_detail(self):
        at = self._run("view", "600519")
        calls = at.session_state.get("_calls") or []
        self.assertEqual(calls, [("个股详情", {"symbol": "600519"})])

    def test_page_portfolio_maps_to_trades_positions(self):
        at = self._run("page", "portfolio")
        calls = at.session_state.get("_calls") or []
        self.assertEqual(calls, [("交易", {"tab": "positions"})])


if __name__ == "__main__":
    unittest.main()
