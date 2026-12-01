"""自选：用户自己选的股票 + ETF，以及对应的列表 / 图表。

- 只显示自选，不再区分「交易中」；持仓归交易→持仓。
- URL：``?type=all|stock|offfund|etf&view=list|mini``。
"""
from __future__ import annotations

from typing import Any, Dict

import streamlit as st

from sts.core.constants import (
    ADJUST_MAP,
    LOOKBACK_DEFAULT,
    LOOKBACK_MAX,
    LOOKBACK_MIN,
    LOOKBACK_STEP,
)
from sts.data.portfolio_store import load_portfolio
from sts.services import funds as fund_book
from sts.ui.charts import render_bulk_charts, render_mini_cards
from sts.ui import router

_TYPES = {"all": "全部", "stock": "股票", "offfund": "场外基金", "etf": "场内基金"}
_TYPE_KEY = {label: key for key, label in _TYPES.items()}
_VIEWS = {"list": "列表", "mini": "迷你图"}
_VIEW_KEY = {label: key for key, label in _VIEWS.items()}


def _watch_rows(df):
    if df.empty:
        return df
    return df[df["自选"].fillna(False)].copy()


def _fund_rows(df, *, watch_only: bool = True):
    rows = fund_book.positions(df)
    if rows.empty:
        return rows
    return _watch_rows(rows) if watch_only else rows


def _asset_counts(df) -> Dict[str, int]:
    if df.empty:
        return {"stock": 0, "fund": 0, "etf": 0}
    funds = int((df["资产类型"].astype(str) == "场外基金").sum())
    codes = df["代码"].astype(str).str.zfill(6)
    etf = int(((codes.str.startswith(("5", "1"))) & (df["资产类型"].astype(str) != "场外基金")).sum())
    return {"stock": max(len(df) - funds - etf, 0), "fund": funds, "etf": etf}


def _render_fund_table(df, *, watch_only: bool = True) -> None:
    rows = _fund_rows(df, watch_only=watch_only)
    if rows.empty:
        st.caption("暂无自选场外基金。" if watch_only else "暂无场外基金。")
        return
    st.markdown("##### 场外基金")
    st.dataframe(
        rows[["代码", "名称", "持仓数量", "成本价", "现价", "市值", "浮动盈亏", "盈亏比例", "自选"]],
        width="stretch", hide_index=True,
        column_config={
            "代码": st.column_config.TextColumn("代码", width="small"),
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "持仓数量": st.column_config.NumberColumn("份额", format="%.2f", width="small"),
            "成本价": st.column_config.NumberColumn("成本净值", format="%.4f", width="small"),
            "现价": st.column_config.NumberColumn("最新净值", format="%.4f", width="small"),
            "市值": st.column_config.NumberColumn("市值", format="%.2f", width="small"),
            "浮动盈亏": st.column_config.NumberColumn("浮动盈亏", format="%.2f", width="small"),
            "盈亏比例": st.column_config.NumberColumn("收益率%", format="%.2f", width="small"),
            "自选": st.column_config.CheckboxColumn("自选", width="small"),
        },
    )


def _sidebar_controls() -> Dict[str, Any]:
    with st.sidebar:
        st.markdown("##### 批量图表")
        lookback = st.slider(
            "图表交易日数",
            min_value=LOOKBACK_MIN, max_value=LOOKBACK_MAX,
            value=LOOKBACK_DEFAULT, step=LOOKBACK_STEP, key="bulk_lookback",
        )
        adjust_label = st.selectbox(
            "复权方式", list(ADJUST_MAP.keys()), index=0, key="bulk_adjust_label"
        )
        period = st.radio(
            "图表周期",
            ["1日", "5日", "日线", "周线", "月线"],
            index=0, horizontal=True, key="bulk_period",
        )
    return {
        "lookback": int(lookback),
        "adjust": ADJUST_MAP.get(adjust_label, "qfq"),
        "period": period,
    }


def render_watchlist_page(cfg: Dict[str, Any]) -> None:
    current_type = router.route().type or "all"
    if current_type not in _TYPES:
        current_type = "all"
    current_view = router.route().view or "list"
    if current_view == "charts":
        current_view = "mini"
    if current_view not in _VIEWS:
        current_view = "list"

    all_df, _meta = load_portfolio()
    watch_rows = _watch_rows(all_df)
    counts = _asset_counts(watch_rows)
    funds = fund_book.positions(all_df)

    st.subheader("⭐ 自选")
    st.caption(
        f"自选 {len(watch_rows)} 只 · 股票 {counts['stock']} · 场外基金 {counts['fund']} · "
        f"场内基金 {counts['etf']}；自选与持仓独立，持仓请去「交易 → 持仓」。"
    )

    c1, c2, c3 = st.columns([2.2, 1.2, 1.4])
    with c1:
        type_choice = st.segmented_control(
            "类型",
            list(_TYPES.values()),
            default=_TYPES[current_type],
            key=f"asset_type_{current_type}",
            label_visibility="collapsed",
        )
    with c2:
        st.caption("默认列表")
    with c3:
        view_choice = st.segmented_control(
            "视图",
            list(_VIEWS.values()),
            default=_VIEWS[current_view],
            key=f"asset_view_{current_view}",
            label_visibility="collapsed",
        )

    target_type = _TYPE_KEY.get(type_choice or "", current_type)
    if target_type != current_type:
        router.set_param(type=target_type)
        st.rerun()
    target_view = _VIEW_KEY.get(view_choice or "", current_view)
    if target_view != current_view:
        router.set_param(view=target_view)
        st.rerun()

    controls = _sidebar_controls()
    st.divider()

    if current_type == "offfund":
        _render_fund_table(all_df)
        return

    subset = watch_rows
    if current_type in ("stock", "etf"):
        codes = subset["代码"].astype(str).str.zfill(6)
        is_etf = codes.str.startswith(("5", "1"))
        subset = subset[is_etf] if current_type == "etf" else subset[~is_etf]
    if current_view == "mini":
        render_mini_cards(subset, key_prefix="watch_mini")
        if current_type == "all" and not funds.empty:
            st.divider()
            _render_fund_table(all_df)
    else:
        render_bulk_charts(
            controls["period"], controls["lookback"], controls["adjust"],
            mode="watchlist", kind=current_type, view="list",
        )
        if current_type == "all" and not funds.empty:
            st.divider()
            _render_fund_table(all_df)
