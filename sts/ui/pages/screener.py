"""扫描：红榜（买入候选）/ 黑榜（卖出风控）/ 蓄势池，三个 tab 共用一个 URL。

合并自原「红黑榜」页与「蓄势观察池」面板：

- **红榜**：读取扫描器落盘的 ``data/cache/latest_picks.json``，也可手动扫全市场；
- **黑榜**：当前持仓逐只跑 v2（市场状态 + 跌停/公告/相对强度门控）；
- **蓄势池**：盘前五日筛选结果，可手动重建。

任一列表点行可直接进入单股看盘（``?symbol=``），不再需要回侧边栏搜代码。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Tuple

import pandas as pd
import streamlit as st

from sts.core.common import _human_error, _safe_float
from sts.data.portfolio_store import load_portfolio
from sts.paths import DATA_DIR
from sts.strategy import ignition as coil_engine
from sts.strategy import scanner as mkt_scanner
from sts.strategy import signal_engine as sig2
from sts.monitor.pool import _COIL_BUILD, _COIL_BUILD_LOCK, _ensure_coil_pool
from sts.monitor.state import _load_monitor_config, monitor_bot_config
from sts.ui import router
from sts.ui.scan import scan_holdings

LATEST_PICKS_FILE = DATA_DIR / "cache" / "latest_picks.json"

_RANK_LABEL = {
    0: "🔴 卖出/减仓",
    1: "🟠 准备处理",
    2: "🟢 继续持有",
    3: "⚪ 数据缺失",
}


def _fmt(value: Any, digits: int = 2, suffix: str = "") -> str:
    f = _safe_float(value)
    return f"{f:,.{digits}f}{suffix}" if f is not None else "—"


def _load_latest_picks() -> Dict[str, Any]:
    if not LATEST_PICKS_FILE.exists():
        return {}
    try:
        data = json.loads(LATEST_PICKS_FILE.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_latest_picks(picks: List[Dict[str, Any]], stats: Dict[str, Any]) -> None:
    try:
        LATEST_PICKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        LATEST_PICKS_FILE.write_text(json.dumps({
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "stats": stats,
            "picks": picks,
        }, ensure_ascii=False, default=str), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def _regime_caption() -> None:
    try:
        reg = sig2.index_regime()
        state = {
            "risk_on": "🟢 偏强", "neutral": "🟡 震荡",
            "risk_off": "🔴 走弱", "unknown": "⚪ 未知",
        }.get(str(reg.get("state")), "⚪ 未知")
        st.caption(
            f"市场状态：{state} · 上证 {_fmt(reg.get('close'))} / MA20 {_fmt(reg.get('ma20'))}"
            f"（{reg.get('as_of') or '—'}）"
        )
    except Exception:  # noqa: BLE001
        pass


def _is_market_reason(text: str) -> bool:
    """区分「大盘层面的否决」和「这只票自己的问题」。

    大盘 risk_off / 中长期下降会出现在每只持仓的否决里，如果把它当成个股卖点，
    黑榜会变成「所有持仓都要卖」，既误导也没有可执行性。
    """
    if "跑输" in text:  # 相对强度属个股问题
        return False
    return any(k in text for k in ("市场", "中长期下降", "情绪极差", "家，涨停", "家、涨停"))


def _split_vetoes(scan: Dict[str, Any]) -> Tuple[str, str]:
    stock: List[str] = []
    market: List[str] = []
    for part in str(scan.get("否决") or "").split("；"):
        part = part.strip()
        if not part:
            continue
        (market if _is_market_reason(part) else stock).append(part)
    return "；".join(stock), "；".join(market)


def _sell_rank(scan: Dict[str, Any], stock_veto: str = "") -> int:
    if scan.get("错误"):
        return 3
    sig = str(scan.get("本地信号") or "")
    dist = _safe_float(scan.get("距止损%"))
    if sig == "卖点信号" or stock_veto:
        return 0
    if dist is not None and dist <= 0:
        return 0
    if (dist is not None and dist <= 3.0) or sig == "偏空观察":
        return 1
    return 2


def _sell_advice(rank: int, scan: Dict[str, Any]) -> str:
    if rank == 3:
        return "数据缺失，先补行情再判断"
    if rank == 0:
        dist = _safe_float(scan.get("距止损%"))
        if dist is not None and dist <= 0:
            return "已跌破防守位，减仓/清仓"
        if scan.get("否决"):
            return "触发个股风控否决，减仓/清仓"
        return "卖点信号，减仓/清仓"
    if rank == 1:
        dist = _safe_float(scan.get("距止损%"))
        return f"接近防守位（{dist:.1f}%），设好止损" if dist is not None else "偏空，注意防守"
    return "持有，跌破防守位再处理"


def _render_buy_tab() -> None:
    payload = _load_latest_picks()
    picks = payload.get("picks") or []
    generated = str(payload.get("generated_at") or "")

    c1, c2 = st.columns([3, 1])
    with c1:
        if generated:
            st.caption(f"扫描时间：{generated} · 候选 {len(picks)} 只（来自监控扫描或上次手动扫描）")
        else:
            st.caption("还没有扫描结果。可手动扫一次全市场，或等待监控进程下一轮扫描。")
    with c2:
        manual = st.button("扫描全市场", width="stretch", key="board_scan_btn")

    if manual:
        try:
            with st.spinner("正在扫描全市场（约 30–90 秒）…"):
                report: Dict[str, Any] = {}
                picks = mkt_scanner.scan_picks(
                    top=8, shortlist=18, budget_seconds=90, report=report
                )
            _save_latest_picks(picks, report)
            generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            st.success(f"扫描完成，入选 {len(picks)} 只。")
        except Exception as exc:  # noqa: BLE001
            st.error(f"扫描失败：{type(exc).__name__} {str(exc)[:120]}")
            picks = []

    if not picks:
        st.info(
            "暂无买入候选。\n\n"
            "- 点右上角「扫描全市场」立即生成；\n"
            "- 或让监控进程保持运行，它每轮选股后会自动更新本榜。"
        )
        return

    rows: List[Dict[str, Any]] = []
    for rank, pick in enumerate(picks, start=1):
        industry = pick.get("industry") or {}
        position = _safe_float(pick.get("position")) or 0.0
        market_veto = bool(pick.get("market_veto"))
        action = (
            "仅观察" if market_veto
            else ("可小仓" if position > 0 else "等回踩")
        )
        rows.append({
            "排名": rank,
            "名称": pick.get("name") or pick.get("code"),
            "代码": str(pick.get("code") or "").zfill(6),
            "现价": _safe_float(pick.get("price")),
            "今日%": _safe_float(pick.get("pct")),
            "评分": int(pick.get("score") or 0),
            "信号": pick.get("signal") or "—",
            "建议仓位": f"{position * 100:.1f}%",
            "止损": _safe_float(pick.get("stop")),
            "动作": action,
            "理由": pick.get("reason") or "",
        })
    view = pd.DataFrame(rows)
    event = st.dataframe(
        view,
        width="stretch",
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        key="screener_buy_table",
        column_config={
            "排名": st.column_config.NumberColumn("排名", format="%d", width="small"),
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "代码": st.column_config.TextColumn("代码", width="small"),
            "现价": st.column_config.NumberColumn("现价", format="%.3f", width="small"),
            "今日%": st.column_config.NumberColumn("今日%", format="%+.2f", width="small"),
            "评分": st.column_config.NumberColumn("评分", format="%+d", width="small"),
            "信号": st.column_config.TextColumn("信号", width="small"),
            "建议仓位": st.column_config.TextColumn("建议仓位", width="small"),
            "止损": st.column_config.NumberColumn("止损", format="%.3f", width="small"),
            "动作": st.column_config.TextColumn("动作", width="small"),
            "理由": st.column_config.TextColumn("理由", width="medium"),
        },
    )
    picked = _picked_code(event, view)
    if picked:
        router.go("chart", symbol=picked)
    st.caption(
        "红榜只是「通过本地规则的候选」，不是买入指令；"
        "开盘前请再看公告、流动性和大盘状态。点任意一行可进入单股看盘。"
    )


def _render_sell_tab() -> None:
    all_df, _meta = load_portfolio()
    if all_df.empty:
        st.info("当前没有持仓，黑榜为空。")
        return
    holdings = all_df[
        (~all_df["自选"].fillna(False)) & (pd.to_numeric(all_df["持仓数量"], errors="coerce") > 0)
    ].copy()
    if holdings.empty:
        st.info("当前没有持仓，黑榜为空。")
        return

    top_l, top_r = st.columns([3, 1])
    with top_l:
        st.caption(f"对 {len(holdings)} 只持仓跑 v2 风控（结果缓存 60 秒）")
    with top_r:
        refresh = st.button("刷新黑榜", width="stretch", key="board_refresh_sell")

    if refresh:
        scan_holdings.clear()

    codes = tuple(str(c) for c in holdings["代码"].tolist() if str(c).strip())
    with st.spinner("正在评估持仓风险…"):
        scans = scan_holdings(codes)
    scan_map = {str(s.get("代码")): s for s in scans}

    rows: List[Dict[str, Any]] = []
    market_notes: set = set()
    for _, row in holdings.iterrows():
        code = str(row.get("代码") or "").zfill(6)
        scan = scan_map.get(code, {})
        stock_veto, market_veto = _split_vetoes(scan)
        if market_veto:
            market_notes.add(market_veto)
        rank = _sell_rank(scan, stock_veto)
        qty = _safe_float(row.get("持仓数量"))
        cost = _safe_float(row.get("成本价"))
        price = _safe_float(scan.get("最新价")) or _safe_float(row.get("现价"))
        pnl_pct = _safe_float(row.get("盈亏比例"))
        rows.append({
            "_rank": rank,
            "名称": scan.get("名称") or row.get("名称") or code,
            "代码": code,
            "现价": price,
            "今日%": _safe_float(scan.get("今日涨跌")),
            "成本": cost,
            "盈亏%": pnl_pct,
            "持仓": qty,
            "本地信号": scan.get("本地信号") or "—",
            "防守止损": _safe_float(scan.get("防守止损")),
            "距防守位%": _safe_float(scan.get("距止损%")),
            "结论": _RANK_LABEL.get(rank, "⚪ 未知"),
            "建议": _sell_advice(rank, scan),
            "理由": stock_veto or market_veto or scan.get("技术信号") or "",
        })

    rows.sort(key=lambda r: (
        r["_rank"],
        r["距防守位%"] if r["距防守位%"] is not None else 99,
        r["盈亏%"] if r["盈亏%"] is not None else 0,
    ))
    actionable = [r for r in rows if r["_rank"] <= 1]
    counts = {rank: sum(1 for r in rows if r["_rank"] == rank) for rank in (0, 1, 2, 3)}

    if market_notes:
        st.warning(
            "大盘层面风险（不是单只持仓的卖点，但应降低总仓位）：\n\n"
            + "\n".join(f"- {note}" for note in sorted(market_notes))
        )
    m1, m2, m3 = st.columns(3)
    m1.metric("需要处理", f"{counts[0]} 只", "卖点/个股否决/跌破防守位")
    m2.metric("需要观察", f"{counts[1]} 只", "偏空或接近防守位")
    m3.metric("继续持有", f"{counts[2]} 只", "暂无卖出信号")

    only_action = st.checkbox(
        "只看需要处理的（卖点/否决/接近防守位）",
        value=True,
        key="board_only_action",
    )
    display_rows = actionable if only_action else rows
    if not display_rows:
        st.success("当前没有需要卖出的持仓，黑榜为空。")
        return

    view = pd.DataFrame(display_rows).drop(columns=["_rank"])
    event = st.dataframe(
        view,
        width="stretch",
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        key="screener_sell_table",
        column_config={
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "代码": st.column_config.TextColumn("代码", width="small"),
            "现价": st.column_config.NumberColumn("现价", format="%.3f", width="small"),
            "今日%": st.column_config.NumberColumn("今日%", format="%+.2f", width="small"),
            "成本": st.column_config.NumberColumn("成本", format="%.3f", width="small"),
            "盈亏%": st.column_config.NumberColumn("盈亏%", format="%+.2f", width="small"),
            "持仓": st.column_config.NumberColumn("持仓", format="%.0f", width="small"),
            "本地信号": st.column_config.TextColumn("本地信号", width="small"),
            "防守止损": st.column_config.NumberColumn("防守止损", format="%.3f", width="small"),
            "距防守位%": st.column_config.NumberColumn("距防守位%", format="%.1f", width="small"),
            "结论": st.column_config.TextColumn("结论", width="small"),
            "建议": st.column_config.TextColumn("建议", width="medium"),
            "理由": st.column_config.TextColumn("理由", width="large"),
        },
    )
    picked = _picked_code(event, view)
    if picked:
        router.go("chart", symbol=picked)
    st.caption(
        "黑榜按「卖点信号 → 否决/跌破防守位 → 偏空/接近防守位」排序；"
        "只作风险提示，具体减仓比例仍由你决定。点任意一行可进入单股看盘。"
    )


def _picked_code(event: Any, view: pd.DataFrame) -> str | None:
    """把 dataframe 的行选择翻译成 6 位代码；没有选择返回 None。"""
    try:
        rows = list(getattr(event, "selection", {}).get("rows") or [])
    except Exception:  # noqa: BLE001
        return None
    if not rows or view is None or view.empty:
        return None
    idx = int(rows[0])
    if idx < 0 or idx >= len(view):
        return None
    code = str(view.iloc[idx].get("代码") or "").strip()
    return code.zfill(6) if code else None


def _render_coil_tab() -> None:
    """盘前蓄势观察池（原「⚡ 蓄势观察池」面板，之前没有任何入口）。"""
    if coil_engine is None:
        st.warning("策略模块不可用，无法展示蓄势池。")
        return
    st.caption(
        "盘前按「五日位置 + 缩量 + 振幅」筛出的观察池；"
        "盘中启动需要量比与资金配合，池子本身只是候选。"
    )
    pool = coil_engine.load_pool()
    items = pool.get("items") or []
    st.caption(
        f"有效期 {pool.get('for_date') or '—'} · 构建 {pool.get('built_at') or '—'} · "
        f"入池 {len(items)} 只 / 扫描 {pool.get('scanned') or 0} 只"
    )
    with _COIL_BUILD_LOCK:
        build = dict(_COIL_BUILD)
    if build.get("status") == "running":
        st.info(f"后台构建中：已扫描 {build.get('scanned', 0)}/{build.get('total', 0)} 只…")
    elif build.get("status") == "error":
        st.warning("上次构建失败：" + str(build.get("error") or ""))

    if items:
        rows = [
            {
                "代码": it.get("code"),
                "名称": it.get("name") or "—",
                "蓄势分": it.get("score"),
                "MA5偏离%": (it.get("metrics") or {}).get("ma5_dev"),
                "5日位置%": (it.get("metrics") or {}).get("pos5"),
                "缩量天数": (it.get("metrics") or {}).get("pullback_count"),
                "5日振幅%": (it.get("metrics") or {}).get("amp5"),
                "5日高点": (it.get("levels") or {}).get("hi5"),
            }
            for it in items[:30]
        ]
        view = pd.DataFrame(rows)
        event = st.dataframe(
            view,
            width="stretch",
            height=min(420, 40 + 35 * len(rows)),
            row_height=32,
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="screener_coil_table",
            column_config={
                "代码": st.column_config.TextColumn("代码", width="small"),
                "名称": st.column_config.TextColumn("名称", width="medium"),
                "蓄势分": st.column_config.NumberColumn("蓄势分", format="%.1f", width="small"),
                "MA5偏离%": st.column_config.NumberColumn("MA5偏离%", format="%.1f", width="small"),
                "5日位置%": st.column_config.NumberColumn("5日位置%", format="%.0f", width="small"),
                "缩量天数": st.column_config.NumberColumn("缩量天数", format="%d", width="small"),
                "5日振幅%": st.column_config.NumberColumn("5日振幅%", format="%.1f", width="small"),
                "5日高点": st.column_config.NumberColumn("5日高点", format="%.2f", width="small"),
            },
        )
        picked = _picked_code(event, view)
        if picked:
            router.go("chart", symbol=picked)
        st.caption(
            "盘中 09:30–10:30：量比 ≥ 阈值、现价/均价 +0.5%~+1.5%、"
            "涨幅过 1.2×5日振幅 → 启动观察；主力净流出或大盘 risk_off 直接拦截。"
            "点任意一行可进入单股看盘。"
        )
    else:
        st.caption("当前没有入池标的。盘前会自动构建，也可以手动重建。")

    cfg = _load_monitor_config()
    bots = cfg.get("bots", {}) if isinstance(cfg.get("bots"), dict) else {}
    bot = str(cfg.get("active_bot") or "")
    bot_cfg = monitor_bot_config(cfg, bot) if bot else {}
    if st.button("立即重建观察池", width="stretch", key="coil_rebuild"):
        try:
            _ensure_coil_pool(bot_cfg, force=True)
            st.success("已开始后台构建，稍后刷新即可看到结果。")
        except Exception as exc:  # noqa: BLE001
            st.error("重建失败：" + _human_error(exc))


_TABS = {
    "buy": "🔴 红榜 · 买入候选",
    "sell": "⚫ 黑榜 · 卖出候选",
    "coil": "⚡ 蓄势池",
}
_TAB_KEY = {label: key for key, label in _TABS.items()}


def render_screener_page(cfg: Dict[str, Any], *, embedded: bool = False) -> None:
    """扫描页：三个视图共用一个页面，当前视图写进 ``?tab=``。

    ``embedded=True`` 时嵌在「行情 → 大A → 个股」里，不再重复页头。
    """
    current = router.route().tab
    if current not in _TABS:
        current = "buy"

    if not embedded:
        st.subheader("🎯 扫描")
    st.caption(
        "红榜=值得买入的候选（全市场扫描）；黑榜=需要卖出/减仓的持仓（逐只风控）；"
        "蓄势池=盘前五日筛选。三者都是规则输出，不构成投资建议。"
    )
    _regime_caption()

    choice = st.segmented_control(
        "视图",
        list(_TABS.values()),
        default=_TABS[current],
        key=f"screener_tab_{current}",
        label_visibility="collapsed",
    )
    target = _TAB_KEY.get(choice or "", current)
    if target != current:
        router.set_param(tab=target)
        st.rerun()

    if current == "buy":
        _render_buy_tab()
    elif current == "sell":
        _render_sell_tab()
    else:
        _render_coil_tab()
