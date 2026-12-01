"""总览：交易分析报告（首页）。

视觉参考 PA_Agent 的交易分析首页：KPI 卡片 + 净值/月度收益 + 日历 + 分布 + 明细。
数据全部来自本地 ``data/trade_log.csv`` 与当前持仓，不发网络请求。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from sts.core.common import _safe_float
from sts.data.portfolio_store import load_portfolio, portfolio_summary
from sts.services.trade_analytics import (
    calendar_matrix,
    closed_summary,
    closed_trades,
    enrich,
    metrics as trade_metrics,
    period_filter,
    sells,
)
from sts.services.trades import TradeBook, by_code, by_month
from sts.ui import router
from sts.ui.styles import _metric_card

PROFIT = "#e5484d"
LOSS = "#16a34a"
ACCENT = "#3b82f6"


def _money(value: Any, signed: bool = False) -> str:
    number = _safe_float(value)
    if number is None:
        return "—"
    if signed:
        return (f"-¥{abs(number):,.2f}" if number < 0 else f"+¥{number:,.2f}")
    return (f"-¥{abs(number):,.2f}" if number < 0 else f"¥{number:,.2f}")


def _tone(value: Any) -> str:
    number = _safe_float(value)
    if number is None or number == 0:
        return "flat"
    return "up" if number > 0 else "down"


def _pct(value: Any, digits: int = 1) -> str:
    number = _safe_float(value)
    return f"{number:+.{digits}f}%" if number is not None else "—"


def _short(value: Any) -> str:
    number = _safe_float(value)
    if number is None:
        return "—"
    sign = "+" if number > 0 else ""
    if abs(number) >= 10000:
        return f"{sign}{number / 10000:,.1f}万"
    return f"{sign}{number:,.0f}"


def _empty_state() -> None:
    st.info(
        "还没有交易流水，暂时无法生成交易分析。\n\n"
        "先到「交易」页记一笔买入/卖出，首页会自动汇总。"
    )


def _ratio(value: Any) -> str:
    number = _safe_float(value)
    if number is None:
        return "—"
    if 0 < abs(number) < 0.01:
        return "<0.01"
    return f"{number:.2f}"


def _kpi_cards(m: Dict[str, Any], summary: Dict[str, Any]) -> None:
    win = m.get("win_count") or 0
    loss = m.get("loss_count") or 0
    cards = [
        _metric_card(
            "总收益", _money(m.get("total_pnl"), signed=True),
            f"收益率 {_pct(m.get('return_pct'))}（含当前浮盈）",
            _tone(m.get("total_pnl")),
        ),
        _metric_card(
            "累计已实现", _money(m.get("realized"), signed=True),
            f"卖出 {m.get('sell_count', 0)} 笔 · 买入 {m.get('buy_count', 0)} 笔",
            _tone(m.get("realized")),
        ),
        _metric_card(
            "当前浮盈", _money(m.get("floating"), signed=True),
            f"总资产 {_money(summary.get('total_assets'))}",
            _tone(m.get("floating")),
        ),
        _metric_card(
            "胜率", f"{m.get('win_rate'):.1f}%" if m.get("win_rate") is not None else "—",
            f"盈 {win} / 亏 {loss}",
            "flat",
        ),
        _metric_card(
            "盈利因子", _ratio(m.get("profit_factor")),
            f"总盈利 {_short(m.get('gross_profit'))} / 总亏损 {_short(m.get('gross_loss'))}",
            "flat",
        ),
        _metric_card(
            "平均盈亏比", _ratio(m.get("payoff")),
            f"均盈 {_short(m.get('avg_win'))} / 均亏 {_short(m.get('avg_loss'))}",
            "flat",
        ),
        _metric_card(
            "最大回撤", _pct(m.get("max_drawdown")),
            f"金额 {_money(m.get('max_drawdown_amount'))}",
            _tone(m.get("max_drawdown")),
        ),
        _metric_card(
            "交易次数", f"{m.get('count', 0)}",
            f"手续费 {_money(m.get('fees'))}",
            "flat",
        ),
        _metric_card(
            "最大连续亏损", f"{m.get('max_consecutive_losses', 0)} 笔",
            "按平仓顺序统计",
            "down" if m.get("max_consecutive_losses") else "flat",
        ),
        _metric_card(
            "距上次交易", f"{m.get('days_since_last')} 天" if m.get("days_since_last") is not None else "—",
            f"最近 {m.get('last_trade_date') or '—'}",
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)


def _equity_chart(curve: pd.DataFrame, initial_equity: Optional[float]) -> go.Figure:
    fig = go.Figure()
    if curve is None or curve.empty:
        fig.add_annotation(text="暂无平仓数据", showarrow=False, font=dict(size=14))
        return fig
    y = curve["权益"] if initial_equity else curve["累计盈亏"]
    y_title = "账户权益（反推）" if initial_equity else "累计已实现盈亏"
    fig.add_trace(go.Scatter(
        x=curve["日期"], y=y, mode="lines+markers",
        line=dict(color=ACCENT, width=2), marker=dict(size=5),
        fill="tozeroy", fillcolor="rgba(59,130,246,0.10)",
        name=y_title,
        hovertemplate="%{x|%Y-%m-%d}<br>%{y:,.2f}<extra></extra>",
    ))
    fig.add_hline(y=initial_equity or 0, line_dash="dot",
                  line_color="rgba(128,128,128,0.6)")
    fig.update_layout(
        title=y_title, height=330,
        margin=dict(l=10, r=10, t=48, b=20),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        hovermode="x unified", showlegend=False,
        yaxis=dict(tickformat=",.0f", gridcolor="rgba(128,128,128,0.15)"),
        xaxis=dict(gridcolor="rgba(128,128,128,0.08)"),
    )
    return fig


def _monthly_chart(trades: pd.DataFrame) -> go.Figure:
    data = by_month(trades)
    fig = go.Figure()
    if data.empty:
        fig.add_annotation(text="暂无月度数据", showarrow=False)
        return fig
    data = data.sort_values("月份")
    colors = [PROFIT if float(v) >= 0 else LOSS for v in data["实现盈亏"].fillna(0)]
    fig.add_trace(go.Bar(
        x=data["月份"], y=data["实现盈亏"], marker_color=colors,
        hovertemplate="%{x}<br>%{y:,.2f}<extra></extra>",
    ))
    fig.update_layout(
        title="月度收益（已实现）", height=330,
        margin=dict(l=10, r=10, t=48, b=20),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        yaxis=dict(tickformat=",.0f", gridcolor="rgba(128,128,128,0.15)"),
        xaxis=dict(type="category"),
        showlegend=False,
    )
    return fig


def _calendar_html(closed: pd.DataFrame, year: int, month: int) -> str:
    weeks = calendar_matrix(closed, year, month)
    cells = ['<div class="pnl-cal">']
    for name in ("一", "二", "三", "四", "五", "六", "日"):
        cells.append(f'<div class="pnl-cal-head">{name}</div>')
    for week in weeks:
        for item in week:
            day = item["day"]
            if not day:
                cells.append('<div class="pnl-cal-day empty"></div>')
                continue
            pnl = float(item.get("pnl") or 0.0)
            count = int(item.get("count") or 0)
            if count == 0:
                cells.append(f'<div class="pnl-cal-day"><div class="d">{day}</div></div>')
                continue
            cls = "up" if pnl >= 0 else "down"
            cells.append(
                f'<div class="pnl-cal-day {cls}"><div class="d">{day}</div>'
                f'<div class="v">{_short(pnl)}</div></div>'
            )
    cells.append("</div>")
    return "".join(cells)


def _render_calendar(closed: pd.DataFrame) -> None:
    import calendar as _calendar

    if closed.empty:
        st.caption("暂无平仓记录")
        return
    dates = pd.to_datetime(closed["日期"], errors="coerce").dropna()
    if dates.empty:
        st.caption("暂无平仓记录")
        return
    months = sorted({(d.year, d.month) for d in dates}, reverse=True)
    labels = {f"{y}年{m}月": (y, m) for y, m in months}
    options = list(labels.keys())
    choice = st.selectbox("月份", options, index=0, key="overview_cal_month",
                          label_visibility="collapsed")
    year, month = labels[choice]
    st.markdown(_calendar_html(closed, year, month), unsafe_allow_html=True)
    st.caption("只统计卖出流水的已实现盈亏；无卖出日期留空，当前持仓浮盈不计入。🔴 盈利 / 🟢 亏损。")


def _donut(m: Dict[str, Any]) -> go.Figure:
    win = int(m.get("win_count") or 0)
    loss = int(m.get("loss_count") or 0)
    fig = go.Figure(go.Pie(
        labels=["盈利平仓", "亏损平仓"], values=[win, loss], hole=0.65,
        marker_colors=[PROFIT, LOSS],
        textinfo="label+value", hovertemplate="%{label}：%{value} 笔<extra></extra>",
    ))
    fig.update_layout(
        title="盈亏笔数", height=270, showlegend=False,
        margin=dict(l=10, r=10, t=48, b=10),
        annotations=[dict(
            text=f"胜率<br><b>{m.get('win_rate') or 0:.1f}%</b>",
            x=0.5, y=0.5, showarrow=False, font=dict(size=13),
        )],
    )
    return fig


def _contributors(sell_rows: pd.DataFrame) -> go.Figure:
    data = by_code(sell_rows)
    fig = go.Figure()
    if data.empty:
        fig.add_annotation(text="暂无平仓数据", showarrow=False)
        return fig
    data = data.sort_values("实现盈亏")
    colors = [PROFIT if float(v) >= 0 else LOSS for v in data["实现盈亏"]]
    labels = [f"{n} {c}" for n, c in zip(data["名称"], data["代码"])]
    fig.add_trace(go.Bar(
        x=data["实现盈亏"], y=labels, orientation="h",
        marker_color=colors, hovertemplate="%{y}<br>%{x:,.2f}<extra></extra>",
    ))
    fig.update_layout(
        title="个股已实现盈亏", height=300,
        margin=dict(l=10, r=10, t=48, b=20),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        xaxis=dict(tickformat=",.0f", gridcolor="rgba(128,128,128,0.15)"),
        yaxis=dict(automargin=True),
        showlegend=False,
    )
    return fig


def _distribution(sell_rows: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    if sell_rows.empty:
        fig.add_annotation(text="暂无平仓数据", showarrow=False)
        return fig
    values = pd.to_numeric(sell_rows["实现盈亏"], errors="coerce").dropna()
    fig.add_trace(go.Histogram(
        x=values, nbinsx=min(12, max(4, len(values))),
        marker_color=ACCENT, opacity=0.8,
        hovertemplate="盈亏 %{x:,.0f}<br>笔数 %{y}<extra></extra>",
    ))
    fig.add_vline(x=0, line_dash="dot", line_color="rgba(128,128,128,0.7)")
    fig.update_layout(
        title="单笔盈亏分布", height=300,
        margin=dict(l=10, r=10, t=48, b=20),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        xaxis=dict(tickformat=",.0f", gridcolor="rgba(128,128,128,0.15)"),
        yaxis=dict(title="笔数", gridcolor="rgba(128,128,128,0.15)"),
        showlegend=False, bargap=0.15,
    )
    return fig


def _recent_trades(trades: pd.DataFrame) -> None:
    if trades.empty:
        return
    view = trades.sort_values("日期", ascending=False).head(15).copy()
    view["日期"] = pd.to_datetime(view["日期"]).dt.strftime("%Y-%m-%d")
    st.dataframe(
        view[["日期", "名称", "代码", "方向", "价格", "数量", "金额", "手续费", "实现盈亏", "备注"]],
        width="stretch", hide_index=True,
        column_config={
            "日期": st.column_config.TextColumn("日期", width="small"),
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "代码": st.column_config.TextColumn("代码", width="small"),
            "方向": st.column_config.TextColumn("方向", width="small"),
            "价格": st.column_config.NumberColumn("价格", format="%.3f", width="small"),
            "数量": st.column_config.NumberColumn("数量", format="%.0f", width="small"),
            "金额": st.column_config.NumberColumn("金额", format="%.2f", width="small"),
            "手续费": st.column_config.NumberColumn("手续费", format="%.2f", width="small"),
            "实现盈亏": st.column_config.NumberColumn("实现盈亏", format="%.2f", width="small"),
            "备注": st.column_config.TextColumn("备注", width="medium"),
        },
    )


def _inject_calendar_css() -> None:
    st.markdown(
        """
        <style>
        .pnl-cal {display:grid; grid-template-columns:repeat(7,1fr); gap:4px; margin-top:2px;}
        .pnl-cal-head {text-align:center; font-size:0.75rem; opacity:.55; padding:2px 0;}
        .pnl-cal-day {min-height:46px; border:1px solid rgba(128,128,128,.14);
                      border-radius:8px; padding:4px 5px; font-size:0.72rem;}
        .pnl-cal-day.empty {border:0; background:transparent;}
        .pnl-cal-day .d {opacity:.6;}
        .pnl-cal-day .v {font-weight:600; margin-top:2px;}
        .pnl-cal-day.up {background:rgba(229,72,77,.10);}
        .pnl-cal-day.up .v {color:#e5484d;}
        .pnl-cal-day.down {background:rgba(22,163,74,.10);}
        .pnl-cal-day.down .v {color:#16a34a;}
        </style>
        """,
        unsafe_allow_html=True,
    )



def _execution_panel(m: Dict[str, Any], closed: pd.DataFrame) -> None:
    sells_count = int(m.get("sell_count") or 0)
    avg_trade = (m.get("realized") or 0.0) / sells_count if sells_count else None
    values = pd.to_numeric(closed["实现盈亏"], errors="coerce").dropna() if not closed.empty else pd.Series(dtype=float)
    best = float(values.max()) if not values.empty else None
    worst = float(values.min()) if not values.empty else None
    fee_ratio = (
        (m.get("fees") or 0.0) / (m.get("sell_amount") or 0.0) * 100
        if m.get("sell_amount") else None
    )
    rows = [
        ("平均单笔盈亏", _money(avg_trade, signed=True), "已实现 / 卖出笔数"),
        ("最大单笔盈利", _money(best, signed=True), "单笔已实现"),
        ("最大单笔亏损", _money(worst, signed=True), "单笔已实现"),
        ("手续费占卖出额", f"{fee_ratio:.2f}%" if fee_ratio is not None else "—", _money(m.get("fees"))),
    ]
    st.markdown(
        '<div class="metrics-grid">' + "".join(
            _metric_card(label, value, sub, _tone(_safe_float(value.replace("¥", "").replace(",", "").replace("+", ""))))
            for label, value, sub in rows
        ) + "</div>",
        unsafe_allow_html=True,
    )
    st.caption("当前流水缺少完整的买入开仓记录，持仓天数/多空方向暂不计算。")

def render_overview_page(cfg: Dict[str, Any]) -> None:
    _inject_calendar_css()
    st.subheader("📈 交易分析报告")
    st.caption(
        "已实现盈亏来自交易流水，当前浮盈来自持仓；净值/回撤用「当前总资产 - 累计已实现」反推，"
        "仅用于分析，不是真实历史净值。"
    )

    all_df, meta = load_portfolio()
    summary = portfolio_summary(all_df, meta) if not all_df.empty else {
        "total_assets": _safe_float(meta.get("total_assets")) or 0.0,
        "floating_pnl": 0.0, "market_value": 0.0,
    }
    book = TradeBook()
    all_trades = book.history()

    c1, c2, c3 = st.columns([3.2, 1.1, 1.1])
    with c2:
        period = st.selectbox(
            "统计区间", ["全部", "近30天", "近90天", "今年"],
            index=0, key="overview_period", label_visibility="collapsed",
        )
    with c3:
        if st.button("去记一笔交易", width="stretch", key="overview_trade_btn"):
            router.go("trades", tab="records")

    if all_trades.empty:
        _empty_state()
        return

    trades = period_filter(all_trades, period)
    if trades.empty:
        st.info(f"{period}内没有交易记录。")
        return

    m = trade_metrics(
        trades,
        total_assets=summary.get("total_assets"),
        floating_pnl=summary.get("floating_pnl"),
    )
    _kpi_cards(m, summary)

    closed = sells(enrich(trades))
    row1_left, row1_right = st.columns([2.1, 1.15])
    with row1_left:
        with st.container(border=True):
            st.plotly_chart(
                _equity_chart(m.get("equity_curve"), m.get("initial_equity")),
                width="stretch", config={"displaylogo": False},
            )
    with row1_right:
        with st.container(border=True):
            st.plotly_chart(_monthly_chart(trades), width="stretch", config={"displaylogo": False})

    row2_left, row2_mid, row2_right = st.columns([1.35, 1.0, 1.55])
    with row2_left:
        with st.container(border=True):
            st.markdown("##### 🗓️ 已实现盈亏日历")
            _render_calendar(closed)
    with row2_mid:
        with st.container(border=True):
            st.plotly_chart(_donut(m), width="stretch", config={"displaylogo": False})
    with row2_right:
        with st.container(border=True):
            st.plotly_chart(_contributors(closed), width="stretch", config={"displaylogo": False})

    row3_left, row3_right = st.columns([1.15, 1.85])
    with row3_left:
        with st.container(border=True):
            st.plotly_chart(_distribution(closed), width="stretch", config={"displaylogo": False})
    with row3_right:
        with st.container(border=True):
            st.markdown("##### 执行质量")
            _execution_panel(m, closed)

    st.markdown("##### 单笔交易胜负（FIFO）")
    fifo = closed_trades(all_trades)
    if period != "全部" and not fifo.empty:
        tmp = fifo.rename(columns={"卖出日": "日期"})
        fifo = period_filter(tmp, period).drop(columns=["日期"])
    if fifo.empty:
        st.caption("当前流水不足以配对出单笔平仓。")
    else:
        cs = closed_summary(fifo)
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("平仓笔数", f"{cs['count']}")
        c2.metric("胜率", f"{cs['win_rate']}%" if cs["win_rate"] is not None else "—")
        c3.metric("平均盈利", _money(cs["avg_win"]) if cs["avg_win"] is not None else "—")
        c4.metric("平均亏损", _money(cs["avg_loss"]) if cs["avg_loss"] is not None else "—")
        c5.metric("平均持有", f"{cs['avg_holding_days']} 天" if cs["avg_holding_days"] is not None else "—")
        view = fifo.copy()
        view["买入日"] = pd.to_datetime(view["买入日"]).dt.strftime("%Y-%m-%d")
        view["卖出日"] = pd.to_datetime(view["卖出日"]).dt.strftime("%Y-%m-%d")
        st.dataframe(
            view[["代码", "名称", "买入日", "卖出日", "数量", "买入价", "卖出价",
                  "持有天数", "实现盈亏", "收益率", "结果"]],
            width="stretch", hide_index=True,
            column_config={
                "代码": st.column_config.TextColumn("代码", width="small"),
                "名称": st.column_config.TextColumn("名称", width="medium"),
                "买入日": st.column_config.TextColumn("买入日", width="small"),
                "卖出日": st.column_config.TextColumn("卖出日", width="small"),
                "数量": st.column_config.NumberColumn(format="%.0f", width="small"),
                "买入价": st.column_config.NumberColumn(format="%.3f", width="small"),
                "卖出价": st.column_config.NumberColumn(format="%.3f", width="small"),
                "持有天数": st.column_config.NumberColumn(format="%.1f", width="small"),
                "实现盈亏": st.column_config.NumberColumn(format="%.2f", width="small"),
                "收益率": st.column_config.NumberColumn(format="%.2f", width="small"),
                "结果": st.column_config.TextColumn("结果", width="small"),
            },
        )
        st.caption("口径：每笔卖出按 FIFO 匹配最早未匹配买入，手续费计入；未匹配卖出不计入胜率。")

    st.markdown("##### 最近交易")
    with st.container(border=True):
        _recent_trades(trades)

    if st.button("查看完整交易记录", key="overview_all_trades"):
        router.go("trades", tab="records")
