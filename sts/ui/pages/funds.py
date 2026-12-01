"""场外基金：纳入个人持仓，查看净值/盈亏与底层债券构成。"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from sts.core.common import _human_error, _safe_float
from sts.data import funds as fund_data
from sts.data.portfolio_store import load_portfolio
from sts.services import fund_analysis
from sts.services import funds as fund_book
from sts.services import llm_router
from sts.services.trades import TradeBook, TradeError
from sts.ui.components.position_actions import render_position_actions, render_position_metrics


def _fund_table(frame: pd.DataFrame) -> None:
    view = frame.copy()
    view["市值"] = pd.to_numeric(view["市值"], errors="coerce")
    st.dataframe(
        view[["代码", "名称", "持仓数量", "成本价", "现价", "市值", "浮动盈亏", "盈亏比例", "备注"]],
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
            "备注": st.column_config.TextColumn("基金类型", width="medium"),
        },
    )


_RANGES = {"近1月": 1, "近3月": 3, "近6月": 6, "近1年": 12, "近2年": 24}


def _render_fund_performance(code: str, row: pd.Series, basic: Dict[str, Any] | None = None) -> None:
    """场外基金业绩走势：只开放 1/3/6 月、1/3 年五个区间。"""
    st.markdown("##### 业绩走势")
    history = fund_data.fund_nav_history(code)
    if history is None or history.empty:
        st.info("暂无基金净值历史。")
        return
    choice = st.segmented_control(
        "区间", list(_RANGES), default="近1月",
        key=f"fund_range_{code}", label_visibility="collapsed",
    ) or "近1月"
    months = _RANGES.get(choice, 1)
    end = pd.Timestamp(history["日期"].max())
    cutoff = end - pd.DateOffset(months=months)
    view = history[history["日期"] >= cutoff].copy()
    if len(view) < 2:
        st.info("该区间内净值数据不足。")
        return
    base = float(view["净值"].iloc[0])
    if base <= 0:
        return
    view["区间涨幅"] = (view["净值"] / base - 1) * 100
    latest = view.iloc[-1]
    daily = _safe_float(latest.get("日涨幅"))

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=view["日期"], y=view["区间涨幅"], mode="lines", name="本基金",
        line=dict(color="#2563eb", width=1.8),
        hovertemplate="%{x|%Y-%m-%d}<br>本基金 %{y:+.2f}%<extra></extra>",
    ))
    for window, color in ((20, "#f59e0b"), (60, "#8b5cf6")):
        ma = view["净值"].rolling(window, min_periods=window).mean()
        ma_pct = (ma / base - 1) * 100
        if ma_pct.notna().any():
            fig.add_trace(go.Scatter(
                x=view["日期"], y=ma_pct, mode="lines", name=f"MA{window}",
                line=dict(color=color, width=1.0), opacity=0.85,
                hovertemplate=f"%{{x|%Y-%m-%d}}<br>MA{window} %{{y:+.2f}}%<extra></extra>",
            ))
    kind = fund_analysis.classify_fund(
        basic or {}, name=str(row.get("名称") or ""), note=str(row.get("备注") or "")
    )
    bench_info = fund_analysis.benchmark_for_fund(
        str(row.get("名称") or ""), kind
    )
    bench = None
    if bench_info.get("code"):
        bench = fund_data.benchmark_history(
            cutoff.strftime("%Y%m%d"), end.strftime("%Y%m%d"), code=str(bench_info["code"])
        )
    if bench is not None and not bench.empty:
        bench_view = bench[bench["日期"] >= cutoff].copy()
        if len(bench_view) >= 2 and float(bench_view["收盘"].iloc[0]) > 0:
            bench_view["区间涨幅"] = (
                bench_view["收盘"] / float(bench_view["收盘"].iloc[0]) - 1
            ) * 100
            fig.add_trace(go.Scatter(
                x=bench_view["日期"], y=bench_view["区间涨幅"], mode="lines",
                name=str(bench_info.get("name") or "基准"), line=dict(color="#f59e0b", width=1.2),
                hovertemplate="%{x|%Y-%m-%d}<br>沪深300ETF %{y:+.2f}%<extra></extra>",
            ))
    cost = _safe_float(row.get("成本价"))
    if cost and cost > 0:
        cost_pct = (cost / base - 1) * 100
        fig.add_hline(
            y=cost_pct, line_dash="dash", line_color="rgba(107,114,128,0.8)",
            annotation_text=f"成本价 {cost:.4f}", annotation_position="bottom right",
        )
    if kind == "bond":
        st.caption("债券基金不叠加股票基准；重点看净值趋势、回撤与利率/信用环境。")
    elif kind == "qdii":
        st.caption("QDII 无统一 A 股基准；不叠加沪深300，避免错误对比。")
    elif bench is None:
        st.caption(f"基准 {bench_info.get('name') or '未识别'} 暂无行情，仅展示本基金。")
    fig.update_layout(
        height=380, margin=dict(l=10, r=16, t=28, b=20),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        hovermode="x unified", legend=dict(orientation="h", y=1.08, x=0),
        yaxis=dict(ticksuffix="%", showgrid=True, gridcolor="rgba(128,128,128,0.12)"),
        xaxis=dict(showgrid=False),
    )
    st.caption(
        f"{latest['日期']:%Y-%m-%d} · 净值 {float(latest['净值']):.4f} · "
        f"日涨幅 {daily:+.2f}%" if daily is not None else
        f"{latest['日期']:%Y-%m-%d} · 净值 {float(latest['净值']):.4f}"
    )
    st.plotly_chart(fig, width="stretch", config={"displaylogo": False})

    table = view[["日期", "净值", "日涨幅"]].sort_values("日期", ascending=False).copy()
    table["日期"] = table["日期"].dt.strftime("%Y-%m-%d")
    st.dataframe(
        table, width="stretch", hide_index=True, height=260,
        column_config={
            "日期": st.column_config.TextColumn("日期", width="small"),
            "净值": st.column_config.NumberColumn("净值", format="%.4f", width="small"),
            "日涨幅": st.column_config.NumberColumn("日涨幅", format="%.2f%%", width="small"),
        },
    )




def _render_fund_analysis(data: Dict[str, Any], cfg: Optional[Dict[str, Any]]) -> None:
    """净值技术面 + 类型化周期；不重复查询持仓。"""
    code = str(data.get("code") or "")
    m = data.get("metrics") or {}
    st.markdown("##### 技术面与周期")
    _bench = (data.get("benchmark") or {}).get("name") or "—"
    st.caption(
        f"类型：{data.get('kind_label')} · 基准：{_bench}；"
        "基于每日净值，不是场内分时/成交量；债券基金重点看回撤与利率/信用环境。"
    )
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("近1年收益", f"{m.get('return_1y'):+.2f}%" if m.get("return_1y") is not None else "—")
    c2.metric("近1年最大回撤", f"{m.get('max_drawdown_1y'):.2f}%" if m.get("max_drawdown_1y") is not None else "—")
    c3.metric("年化波动率", f"{m.get('volatility_1y'):.2f}%" if m.get("volatility_1y") is not None else "—")
    c4.metric("RSI14", f"{m.get('rsi14'):.1f}" if m.get("rsi14") is not None else "—")

    if data.get("bond"):
        cycle = (data.get("bond") or {}).get("cycle") or {}
        if cycle and not cycle.get("error"):
            b1, b2, b3, b4 = st.columns(4)
            b1.metric("10Y国债", f"{cycle['ten_year']:.2f}%" if cycle.get("ten_year") is not None else "—")
            b2.metric("10Y近20日", f"{cycle['change_20d_bp']:+.1f}bp" if cycle.get("change_20d_bp") is not None else "—")
            b3.metric("10Y-3M", f"{cycle['slope_10y_3m']:+.1f}bp" if cycle.get("slope_10y_3m") is not None else "—")
            b4.metric("AAA利差", f"{cycle['credit_spread_aaa']:+.1f}bp" if cycle.get("credit_spread_aaa") is not None else "—")
            st.caption(f"债券数据日期 {cycle.get('date') or '—'} · 来源 {cycle.get('source') or '—'}（可能滞后）")
        else:
            st.caption("债券收益率数据暂不可用，利率/信用周期结论仅作定性提示。")

    equity = data.get("equity") or {}
    if equity:
        st.caption(f"最近持仓季度：{equity.get('quarter')}；行业暴露按披露的全量持仓聚合。")
        if equity.get("sectors"):
            st.dataframe(
                pd.DataFrame(equity["sectors"]), width="stretch", hide_index=True,
                column_config={
                    "行业": st.column_config.TextColumn("行业", width="medium"),
                    "占净值比例": st.column_config.NumberColumn("占净值%", format="%.2f", width="small"),
                },
            )

def _render_fund_ai(data: Dict[str, Any], cfg: Optional[Dict[str, Any]]) -> None:
    code = str(data.get("code") or "")
    if st.button("AI 技术面诊断", key=f"fund_ai_btn_{code}"):
        prompt = fund_analysis.build_ai_prompt(data)
        text = ""
        if cfg and cfg.get("api_key"):
            try:
                router = llm_router.build_router(
                    cfg.get("base_url", ""), cfg.get("api_key", ""), cfg.get("model", "")
                )
                text = router.complete(
                    "你是基金净值技术面诊断员。必须区分指数/股票/债券/QDII；"
                    "只能基于每日净值和持仓，不要引用分时、成交量、盘口；"
                    "不给出买入/卖出指令，只给周期位置、趋势、风险与观察点。",
                    prompt,
                )
            except Exception:  # noqa: BLE001
                text = ""
        if not text:
            text = fund_analysis.local_report(data)
        st.session_state[f"fund_ai_result_{code}"] = text
    saved = st.session_state.get(f"fund_ai_result_{code}")
    if saved:
        st.markdown(saved)




def _fund_holdings(data: Dict[str, Any]) -> None:
    """展示分析结构里的全量最近持仓，不再重复请求数据源。"""
    st.markdown("##### 最近持仓记录")
    equity = data.get("equity") or {}
    bond = data.get("bond") or {}
    rows = equity.get("holdings") if equity else bond.get("holdings")
    if not rows:
        st.caption("暂无最近持仓披露；不披露的基金不生成空表。")
        return
    frame = pd.DataFrame(rows)
    quarter = (equity or bond).get("quarter") or "—"
    c1, c2, c3 = st.columns(3)
    c1.metric("披露数量", f"{len(frame)}")
    weight_col = "占净值比例"
    c2.metric("前十大占净值", f"{pd.to_numeric(frame[weight_col], errors='coerce').head(10).sum():.2f}%")
    c3.metric("最新季度", str(quarter).replace("股票投资明细", "").replace("债券投资明细", ""))
    st.dataframe(
        frame, width="stretch", hide_index=True,
        column_config={
            "股票代码": st.column_config.TextColumn("股票代码", width="small"),
            "股票名称": st.column_config.TextColumn("股票名称", width="medium"),
            "债券代码": st.column_config.TextColumn("债券代码", width="small"),
            "债券名称": st.column_config.TextColumn("债券名称", width="medium"),
            "占净值比例": st.column_config.NumberColumn("占净值%", format="%.2f", width="small"),
            "持股数": st.column_config.NumberColumn("持股数(万股)", format="%.2f", width="small"),
            "持仓市值": st.column_config.NumberColumn("持仓市值(万元)", format="%.2f", width="small"),
            "季度": st.column_config.TextColumn("季度", width="medium"),
        },
    )
    st.caption("口径：基金定期报告披露的最近季度全量持仓，存在披露滞后，不等于实时持仓。")


def render_funds_panel(cfg: Dict[str, Any], *, show_table: bool = True) -> None:
    st.markdown("### 🧾 场外基金")
    st.caption("按份额 + 成本净值计入个人持仓；基金净值与债券持仓来自定期报告，按季度更新。")

    df, _meta = load_portfolio()
    held = fund_book.positions(df)

    head_l, head_r = st.columns([4, 1])
    with head_l:
        st.caption(
            f"场外基金 {len(held)} 只 · 市值 ¥{held['市值'].fillna(0).sum():,.2f}"
            if not held.empty else "还没有场外基金。"
        )
    with head_r:
        if st.button("刷新净值", width="stretch", key="fund_refresh_nav"):
            try:
                res = fund_book.refresh_navs()
            except Exception as exc:  # noqa: BLE001
                st.error("刷新失败：" + _human_error(exc))
            else:
                st.success(f"已刷新 {res['updated']} 只基金。")
                for err in res["errors"][:5]:
                    st.caption("⚠ " + err)
                st.rerun()

    with st.expander("添加 / 更新场外基金", expanded=held.empty):
        with st.form("fund_add_form"):
            c1, c2, c3, c4 = st.columns([1.2, 1.2, 1.2, 1.8])
            code = c1.text_input("基金代码", placeholder="008764", key="fund_add_code")
            shares = c2.number_input("持有份额", min_value=0.0, step=100.0, format="%.2f", key="fund_add_shares")
            cost = c3.number_input("成本净值", min_value=0.0, step=0.001, format="%.4f", key="fund_add_cost")
            name = c4.text_input("名称（可留空自动获取）", key="fund_add_name")
            submitted = st.form_submit_button("保存基金", type="primary", width="stretch")
        if submitted:
            try:
                fund_book.upsert_fund(code, shares, cost, name=name)
            except Exception as exc:  # noqa: BLE001
                st.error("保存失败：" + _human_error(exc))
            else:
                st.success("场外基金已保存。")
                st.rerun()

    if held.empty:
        st.info("还没有场外基金。用上面的表单添加基金代码、份额和成本净值。")
        return

    if show_table:
        _fund_table(held)

    with st.expander("全部基金合并债券暴露（按个人持仓折算）", expanded=False):
        st.caption("按每只基金的个人市值 × 披露的占净值比例折算；只含定期报告披露的前几大，非全量。")
        if st.button("计算合并债券暴露", key="fund_agg_bonds"):
            pieces = []
            for _, fund_row in held.iterrows():
                code = str(fund_row["代码"])
                info = fund_data.fund_bond_holdings(code)
                rows_i = info["rows"]
                if rows_i is None or rows_i.empty:
                    continue
                latest = rows_i[rows_i["季度"] == fund_data.latest_quarter(rows_i)].copy()
                latest["个人暴露"] = (
                    pd.to_numeric(latest["占净值比例"], errors="coerce").fillna(0.0)
                    / 100.0 * float(fund_row["市值"] or 0.0)
                )
                latest["基金代码"] = code
                pieces.append(latest)
            if not pieces:
                st.info("没有可折算的债券披露。")
            else:
                all_rows = pd.concat(pieces, ignore_index=True)
                agg = (
                    all_rows.groupby(["债券代码", "债券名称"], as_index=False)
                    .agg(个人暴露=("个人暴露", "sum"), 披露基金数=("基金代码", "nunique"))
                    .sort_values("个人暴露", ascending=False)
                )
                st.session_state["fund_bond_agg"] = agg.head(30)
        agg = st.session_state.get("fund_bond_agg")
        if isinstance(agg, pd.DataFrame) and not agg.empty:
            st.dataframe(
                agg, width="stretch", hide_index=True,
                column_config={
                    "债券代码": st.column_config.TextColumn("债券代码", width="small"),
                    "债券名称": st.column_config.TextColumn("债券名称", width="medium"),
                    "个人暴露": st.column_config.NumberColumn("个人暴露(¥)", format="%.2f", width="small"),
                    "披露基金数": st.column_config.NumberColumn("披露基金数", format="%d", width="small"),
                },
            )

    labels = {
        str(row["代码"]): f"{row['名称']}（{row['代码']}）"
        for _, row in held.iterrows()
    }
    picked = st.selectbox("查看基金详情", list(labels), format_func=lambda c: labels.get(c, c), key="fund_detail_pick")
    if picked:
        render_fund_detail(picked, cfg=cfg)


def render_fund_detail(
    code: str, *, row: pd.Series | None = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> None:
    """单只场外基金详情；可被基金页和股票详情页共用。"""
    code = fund_data.normalize_fund_code(code)
    if not code:
        st.error("基金代码必须是 6 位数字。")
        return
    notice = st.session_state.pop("fund_trade_notice", "")
    if notice:
        st.success(notice)
    df, _meta = load_portfolio()
    held = fund_book.positions(df)
    if row is None:
        hit = held[held["代码"].astype(str).str.zfill(6) == code]
        if hit.empty:
            st.info(f"当前没有持有基金 {code}。可先在「交易 → 持仓 → 场外基金」录入。")
            return
        row = hit.iloc[0]
    basic = fund_data.fund_basic(code)
    nav = fund_data.fund_nav(code)
    analysis = fund_analysis.analyze_fund(
        code, basic=basic, name=str(row.get("名称") or ""), note=str(row.get("备注") or "")
    )
    hist = fund_data.fund_nav_history(code)
    yesterday_pct = None
    if hist is not None and len(hist) >= 2:
        yesterday_pct = _safe_float(hist.iloc[-2].get("日涨幅"))
    st.markdown(f"#### {row['名称']}（{code}）")
    st.caption(
        f"{basic.get('type') or row.get('备注') or '—'} · 最新净值 "
        f"{nav.get('nav') or '—'}（{nav.get('date') or '—'}） · 成本净值 {row['成本价']:.4f}"
    )
    render_position_metrics(
        row, kind="fund",
        daily_pct=(analysis.get("metrics") or {}).get("daily_pct"),
        yesterday_pct=yesterday_pct,
    )
    watched = bool(row.get("自选"))
    if st.checkbox("加入自选", value=watched, key=f"fund_watch_{code}"):
        if not watched:
            fund_book.set_watch(code, True)
            st.rerun()
    else:
        if watched:
            fund_book.set_watch(code, False)
            st.rerun()

    _render_fund_performance(code, row, basic)
    _render_fund_analysis(analysis, cfg)
    _fund_holdings(analysis)
    render_position_actions(
        code, asset_type="场外基金",
        current_price=(analysis.get("metrics") or {}).get("nav") or row.get("现价"),
        kind="fund",
    )
    _render_fund_ai(analysis, cfg)



__all__ = ["render_funds_panel", "render_fund_detail"]
