"""应用外壳：标题栏、独立搜索、5 个一级侧栏入口 + 隐藏的 ``st.navigation`` 路由。

- 侧栏只显示 **行情 / 自选 / 交易** 三个业务入口，以及 **监控 / 设置** 两个系统工具；
- 个股详情和旧页面仍注册在 ``st.navigation`` 里，但不进侧栏，供搜索、下钻和旧 URL 使用；
- 页面之间一律走 :func:`sts.ui.router.go`；旧 ``?page=`` / ``?view=`` 在
  :func:`_legacy_redirect` 里做一次重定向。

新增页面只需要在 :func:`build_pages` 里加一行。
"""
from __future__ import annotations

import json
from typing import Any, Dict

import streamlit as st
from streamlit_autorefresh import st_autorefresh

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
    AKSHARE_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

from sts.core.calendar import _market_open_now
from sts.core.constants import ADJUST_MAP, APP_TITLE, DEFAULT_SYMBOL, LOOKBACK_DEFAULT, PORTFOLIO_DIR
from sts.data.universe import _stock_search_suggestions
from sts.monitor.loop import _start_monitor
from sts.monitor.state import _load_monitor_config, _monitor_state, monitor_bot_config
from sts.monitor.push import _is_valid_webhook
from sts.services import app_settings
from sts.ui import router
from sts.ui.components import symbol_picker
from sts.ui.pages.chart import render_chart_page
from sts.ui.pages.market_overview import render_market_page
from sts.ui.pages.monitor import render_monitor_page
from sts.ui.pages.overview import render_overview_page
from sts.ui.pages.portfolio import render_portfolio_page
from sts.ui.pages.screener import render_screener_page
from sts.ui.pages.settings import render_settings_page
from sts.ui.pages.trades import render_trades_page
from sts.ui.pages.watchlist import render_watchlist_page
from sts.ui.styles import inject_css

# 旧深链 → 新页面（301 兼容）
_LEGACY_PAGE = {
    "overview": ("trades", {"tab": "analysis"}),
    "portfolio": ("trades", {"tab": "positions"}),
    "board": ("market", {"market": "a", "sub": "stocks"}),
    "watchlist": ("watchlist", {"type": "all"}),
    "settings": ("settings", {}),
    "chart": ("chart", {}),
}
_LEGACY_KEYS = ("page", "view")

# 新的一级业务导航：只展示三个业务入口；个股详情/旧页仍注册，供 URL 与下钻使用。
_NAV_KEYS = ("market", "watchlist", "trades")
_SYSTEM_KEYS = ("monitor", "settings")
_NAV_PARAMS = {
    "market": {"market": "a", "sub": "index"},
    "watchlist": {},
    "trades": {"tab": "positions"},
    "monitor": {},
    "settings": {},
}

# 直接访问旧页面时重定向到新归属
_PAGE_REDIRECT = {
    "overview": ("trades", {"tab": "analysis"}),
    "holdings": ("trades", {"tab": "positions"}),
    "screener": ("market", {"market": "a", "sub": "stocks"}),
}


def _wrap(fn: Any) -> Any:
    """把 ``fn(cfg)`` 适配成 ``st.Page`` 需要的无参页面函数。"""

    def page() -> None:
        fn(_app_cfg())

    page.__name__ = getattr(fn, "__name__", "page")
    page.__doc__ = getattr(fn, "__doc__", None)
    return page


PAGE_SPECS: Dict[str, Dict[str, Any]] = {
    "overview": {
        "fn": render_overview_page, "title": "总览", "icon": "📈",
        "url_path": "overview", "help": "交易分析旧入口（重定向到交易分析）",
    },
    "market": {
        "fn": render_market_page, "title": "行情", "icon": "🌍",
        "url_path": "market", "default": True,
        "help": "全球 / 大A / 期货 / 黄金与大宗",
    },
    "chart": {
        "fn": render_chart_page, "title": "个股详情", "icon": "📊",
        "url_path": "chart", "help": "盘面 + 单股 K 线 / 分时 / AI 诊断",
    },
    "watchlist": {
        "fn": render_watchlist_page, "title": "自选", "icon": "⭐",
        "url_path": "watchlist", "help": "自选股票 / ETF 与图表",
    },
    "holdings": {
        "fn": render_portfolio_page, "title": "持仓", "icon": "💼",
        "url_path": "holdings", "help": "组合概览与 AI 组合诊断",
    },
    "trades": {
        "fn": render_trades_page, "title": "交易", "icon": "📝",
        "url_path": "trades", "help": "持仓（含场外基金）/ 交易记录 / 批量操作 / 分析",
    },
    "screener": {
        "fn": render_screener_page, "title": "扫描", "icon": "🎯",
        "url_path": "screener", "help": "红榜 / 黑榜 / 蓄势池",
    },
    "monitor": {
        "fn": render_monitor_page, "title": "监控", "icon": "🛰️",
        "url_path": "monitor", "help": "机器人启动与推送配置",
    },
    "settings": {
        "fn": render_settings_page, "title": "设置", "icon": "⚙️",
        "url_path": "settings", "help": "数据 / AI / 显示",
    },
}


def build_pages() -> Dict[str, st.Page]:
    """页面注册表：新增页面只改 :data:`PAGE_SPECS` 一处。"""
    pages: Dict[str, st.Page] = {}
    for key, spec in PAGE_SPECS.items():
        kwargs: Dict[str, Any] = {
            "title": spec["title"],
            "icon": spec["icon"],
            "url_path": spec["url_path"],
            "help": spec.get("help"),
        }
        if spec.get("default"):
            kwargs["default"] = True
        pages[key] = st.Page(_wrap(spec["fn"]), **kwargs)
    return pages


def _nav_link(pages: Dict[str, st.Page], key: str, current: str) -> None:
    """自定义侧栏导航：只展示一级业务，详情页靠搜索/下钻进入。"""
    spec = PAGE_SPECS[key]
    mark = "● " if current == key else ""
    st.page_link(
        pages[key],
        label=f"{mark}{spec['title']}",
        icon=spec["icon"],
        width="stretch",
        query_params=_NAV_PARAMS.get(key, {}),
    )


def _sidebar_nav(pages: Dict[str, st.Page], current: str) -> None:
    for key in _NAV_KEYS:
        _nav_link(pages, key, current)
    st.divider()
    st.caption("系统")
    for key in _SYSTEM_KEYS:
        _nav_link(pages, key, current)


def _page_redirect(current: str) -> None:
    """直接访问旧页面时跳到新归属，避免两个页面回答同一个问题。"""
    target = _PAGE_REDIRECT.get(current)
    if target:
        page, params = target
        router.go(page, **params)
    if current == "watchlist" and str(st.query_params.get("scope") or "") == "holdings":
        router.go("trades", tab="positions", view="charts")


def _app_cfg() -> Dict[str, Any]:
    """页面共用上下文（引擎配置 + 图表偏好）。"""
    ai = app_settings.effective_ai_config()
    adjust_label = str(st.session_state.get("adjust_label_choice", "前复权"))
    return {
        "engine_choice": ai["engine_choice"],
        "api_key": ai["api_key"],
        "base_url": ai["base_url"],
        "model": ai["model"],
        "lookback": int(st.session_state.get("chart_lookback", LOOKBACK_DEFAULT)),
        "adjust": ADJUST_MAP.get(adjust_label, "qfq"),
        "adjust_label": adjust_label,
        "period": str(st.session_state.get("chart_period", "1日")),
        "raw_symbol": str(st.session_state.get("symbol_input", DEFAULT_SYMBOL)),
    }


def _clear_legacy_state() -> None:
    """清掉旧版导航留在 session 里的键（升级后的首次运行）。"""
    for key in ("page_mode", "bulk_view", "nav_choice", "_pending_nav", "_bulk_searchbox_cleared"):
        st.session_state.pop(key, None)


def legacy_target(page: Any, view: Any) -> tuple[str, Dict[str, Any]] | None:
    """旧链接解析（纯函数，便于单测）。

    - ``?view=600519``（持仓表里的 <a href>）→ ``/chart?symbol=600519``
    - ``?page=board`` → ``/screener?tab=buy``
    """
    view_text = str(view or "").strip()
    # 旧持仓表链接是 ?view=600519；新页面也用 view=list|charts|screener 这类布局参数，
    # 因此只把 6 位数字当作旧股票链接，避免把 view=screener 误判成代码。
    if view_text.isdigit() and len(view_text) == 6:
        return "chart", {"symbol": view_text}
    page = str(page or "").strip()
    if page in _LEGACY_PAGE:
        target, params = _LEGACY_PAGE[page]
        return target, dict(params)
    return None


def _legacy_redirect(current: str) -> None:
    """把旧链接翻译成新路由；命中同页时只清参数，避免自己跳自己。"""
    q = st.query_params
    resolved = legacy_target(q.get("page"), q.get("view"))
    if resolved is None:
        return
    target, params = resolved
    if target == current:
        # 同页旧参数：清掉 page/view，写入目标 tab 参数，避免"清了又跳回"。
        st.query_params.clear()
        for key, value in params.items():
            if key == "symbol":
                st.session_state["symbol_input"] = value
            else:
                st.query_params[key] = str(value)
        st.rerun()
    router.go(target, **params)


def _monitor_status_line() -> None:
    try:
        hb = json.loads((PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json").read_text("utf-8"))
        phase = str(hb.get("phase") or "")
        icon = "🟢" if phase else "⚪"
        st.caption(f"{icon} 监控：{phase or '—'} · {hb.get('bot') or '—'}")
    except Exception:  # noqa: BLE001
        st.caption("⚪ 监控：离线")


def _external_monitor_lock_held() -> bool:
    """独立 monitor_runner 进程是否持有单实例锁。"""
    try:
        import fcntl

        path = PORTFOLIO_DIR / "cache" / "monitor.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
        return False
    except Exception:  # noqa: BLE001
        return False


def _auto_start_monitor() -> None:
    """上次点过「启动」的机器人，进程重启后自动恢复。"""
    try:
        cfg = _load_monitor_config()
        if not (cfg.get("auto_start") and cfg.get("active_bot")):
            return
        bot = str(cfg["active_bot"])
        bot_cfg = monitor_bot_config(cfg, bot)
        state = _monitor_state()
        if (
            bot_cfg
            and bot_cfg.get("tested")
            and _is_valid_webhook(bot_cfg.get("webhook"))
            and not state.running
            and not _external_monitor_lock_held()
        ):
            _start_monitor(bot_cfg)
    except Exception:  # noqa: BLE001
        pass


def _current_symbol() -> str:
    """当前标的：URL > 最近浏览 > 持仓（市值降序）> 自选，与行情页同一套优先级。"""
    return symbol_picker.resolve(router.route().symbol) or DEFAULT_SYMBOL


@st.fragment
def _search_box() -> None:
    """全局搜索：任意页面输入代码/名称，直接进单股行情。"""
    current = _current_symbol()

    def _on_submit(value: Any) -> None:
        code = str(value).strip()
        if not code:
            return
        st.session_state["symbol_input"] = code
        router.go("chart", symbol=code)

    if SEARCHBOX_AVAILABLE:
        st_searchbox(
            _stock_search_suggestions,
            placeholder="代码 / 名称 / 拼音",
            label="全市场搜索",
            default=current,
            default_options=_stock_search_suggestions(""),
            key="stock_searchbox",
            clear_on_submit=False,
            edit_after_submit="option",
            debounce=500,
            min_execution_time=0,
            style_absolute=False,
            rerun_scope="fragment",
            submit_function=_on_submit,
            help="搜索股票/ETF，点联想结果进入个股详情。",
        )
    else:
        manual = st.text_input("股票/ETF 代码（搜索组件不可用）", value=current, key="symbol_fallback")
        if st.button("打开个股详情", key="symbol_fallback_go"):
            code = str(manual).strip()
            if code:
                st.session_state["symbol_input"] = code
                router.go("chart", symbol=code)


def _header() -> None:
    if "last_refresh_at" not in st.session_state:
        st.session_state["last_refresh_at"] = ""
    head_left, head_right = st.columns([4.8, 2.8])
    with head_left:
        st.title("📈 " + APP_TITLE)
        st.caption(
            "Smarter Trade System · 本地看盘 · AI 技术面分析　|　"
            "A 股日线 · 实时快照 · Streamlit + AkShare + Plotly"
        )
    with head_right:
        st.markdown("<div style='height: 1.6rem;'></div>", unsafe_allow_html=True)
        btn_col, time_col = st.columns([1, 1.5])
        with btn_col:
            if st.button("🔄 刷新", width="stretch", key="top_refresh"):
                st.cache_data.clear()
                from datetime import datetime

                st.session_state["last_refresh_at"] = datetime.now().strftime("%H:%M:%S")
                st.rerun()
        with time_col:
            st.markdown(
                "<div style='display:flex;align-items:center;height:2.5rem;"
                "gap:6px;font-size:0.8rem;color:#6b7280;white-space:nowrap;'>"
                "刷新时间 <span style='color:#111827;font-weight:600;'>"
                f"{st.session_state['last_refresh_at'] or '—'}</span></div>",
                unsafe_allow_html=True,
            )
    auto_choice = str(st.session_state.get("auto_refresh_choice", "60秒"))
    auto_seconds = {"30秒": 30, "60秒": 60, "120秒": 120}.get(auto_choice, 0)
    if auto_seconds and _market_open_now():
        st_autorefresh(interval=auto_seconds * 1000, key="sts_auto_refresh")


def main() -> None:
    st.set_page_config(
        page_title=APP_TITLE, page_icon="📈", layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_css()
    _auto_start_monitor()
    _clear_legacy_state()

    pages = build_pages()
    router.bind(pages)

    if not AKSHARE_AVAILABLE:
        st.error("缺少依赖 akshare，无法运行。")
        st.code("pip install -U akshare", language="bash")
        if AKSHARE_IMPORT_ERROR:
            with st.expander("导入错误详情"):
                st.text(AKSHARE_IMPORT_ERROR)
        st.stop()

    # 隐藏 Streamlit 原生菜单，侧栏由下面的 5 个一级入口 + 搜索组成；
    # 个股详情/旧页仍注册，保证旧 URL、搜索和列表下钻可达。
    pg = st.navigation(
        {
            "看盘": [pages["overview"], pages["market"], pages["chart"], pages["watchlist"]],
            "组合": [pages["holdings"], pages["trades"]],
            "机会": [pages["screener"]],
            "系统": [pages["monitor"], pages["settings"]],
        },
        position="hidden",
    )
    current = next(key for key, obj in pages.items() if obj is pg)
    st.session_state["_page"] = current

    _legacy_redirect(current)
    _page_redirect(current)

    _header()

    with st.sidebar:
        _search_box()
        st.divider()
        _sidebar_nav(pages, current)
        st.divider()
        _monitor_status_line()
        st.caption("数据源：AkShare（腾讯 / 东方财富 / 新浪）")
        st.caption("⚠️ 仅供学习研究，不构成投资建议。")

    pg.run()
