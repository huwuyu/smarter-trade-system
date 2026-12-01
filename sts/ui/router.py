"""路由表与页面跳转：唯一真源。

设计约束（见 docs/UI结构与跳转逻辑审查报告.md 第 7 节）：

- **页面注册只在** :mod:`sts.ui.shell` **里做一次**，本模块不 import 任何页面，
  避免 shell ↔ pages 循环依赖；
- 页面代码只调 :func:`go` / :func:`route` / :func:`set_param`，不直接读写
  ``session_state`` 里的导航键；
- ``url_path`` 与旧 ``?page=`` slug 保持一致（overview/portfolio/board/watchlist/settings），
  旧链接由 shell 做一次重定向，保证收藏不失效。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict

import streamlit as st


@dataclass(frozen=True)
class Route:
    """当前所在页面的只读快照。"""

    page: str
    symbol: str | None = None
    scope: str = "watchlist"
    tab: str | None = None
    market: str | None = None
    sub: str | None = None
    view: str | None = None
    type: str | None = None


_PAGES: Dict[str, Any] = {}


def bind(pages: Dict[str, Any]) -> None:
    """由 shell 在启动时注入 ``{page_key: st.Page}``。"""
    _PAGES.clear()
    _PAGES.update(pages)


def _clean(**params: Any) -> Dict[str, str]:
    return {k: str(v) for k, v in params.items() if v not in (None, "")}


def go(
    page: str,
    *,
    symbol: str | None = None,
    scope: str | None = None,
    tab: str | None = None,
    market: str | None = None,
    sub: str | None = None,
    view: str | None = None,
    type: str | None = None,
) -> None:
    """切换到 ``page`` 并写入 URL 参数。

    调用后 Streamlit 会立即中断当前脚本（``st.switch_page`` 的语义），
    因此它应放在按钮回调或页面渲染末尾，而不是有条件的地方。
    """
    if not _PAGES:
        raise RuntimeError("router 尚未 bind：请在 shell.main() 里先注册页面")
    st.switch_page(
        _PAGES[page],
        query_params=_clean(
            symbol=symbol, scope=scope, tab=tab,
            market=market, sub=sub, view=view, type=type,
        ),
    )


def set_param(**params: Any) -> None:
    """只更新当前页的 URL 参数（用于 tab / scope 这类同页切换）。"""
    q = st.query_params
    for key, value in params.items():
        if value in (None, ""):
            q.pop(key, None)
        else:
            q[key] = str(value)


def route() -> Route:
    """解析当前路由：页面来自 shell，参数来自 URL。"""
    q = st.query_params
    return Route(
        page=str(st.session_state.get("_page") or "market"),
        symbol=(q.get("symbol") or None),
        scope=str(q.get("scope") or "watchlist"),
        tab=(q.get("tab") or None),
        market=(q.get("market") or None),
        sub=(q.get("sub") or None),
        view=(q.get("view") or None),
        type=(q.get("type") or None),
    )
