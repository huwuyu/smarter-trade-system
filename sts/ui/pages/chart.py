"""看盘页：今日盘面 + 单股 K 线/分时、指标卡、AI 技术面诊断（含结构化两阶段）。

页面结构刻意做成"先盘面、后个股"：没有标的时也先给出 A 股主要指数与行业强弱，
而不是默默打开一只与用户无关的股票。
"""
from __future__ import annotations

import html
from typing import Any, Dict, Optional

import streamlit as st

from sts.core.common import (
    DataUnavailable,
    _fmt_amount,
    _fmt_pct,
    _fmt_price,
    _human_error,
    _safe_float,
)
from sts.core.constants import (
    ADJUST_MAP,
    LOOKBACK_DEFAULT,
    LOOKBACK_MAX,
    LOOKBACK_MIN,
    LOOKBACK_STEP,
)
from sts.data.global_market import load_indices, load_industry_boards
from sts.data.market import _fetch_margin_detail
from sts.data.portfolio_store import load_portfolio, normalize_portfolio, save_portfolio
from sts.experience import store as exp_store
from sts.services import ai_diagnosis as ai_diag
from sts.services import llm_router
from sts.services.market import load_market_data
from sts.strategy import pa_structure as pa
from sts.strategy.daily import build_signals
from sts.ui.analysis import (
    SYSTEM_PROMPT,
    build_analysis_prompt,
    build_context,
    call_llm,
    local_analysis,
)
from sts.ui.charts import _lookback_for_period, render_period_chart
from sts.ui.components import symbol_picker
from sts.ui.components.position_actions import render_position_actions, render_position_metrics
from sts.ui.components.report_panel import ReportSpec, render_report_panel
from sts.ui import router
from sts.ui.signals import render_indicator_cards, render_signals, render_trade_signal
from sts.ui.styles import render_metrics

try:
    from sts.strategy import signal_engine as sig2
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

def normalize_symbol(raw: str) -> str:
    """规范化股票代码（实现放在公共组件里，这里保留同名入口）。"""
    return symbol_picker.normalize_symbol(raw)


def _tone(value: Any) -> str:
    number = _safe_float(value)
    if number is None or abs(number) < 1e-9:
        return "flat"
    return "up" if number > 0 else "down"


def _market_strip() -> Dict[str, Optional[float]]:
    """今日盘面：A 股主要指数一行，返回 {指数名: 涨跌幅} 供算相对强弱。"""
    try:
        rows = load_indices()
    except Exception:  # noqa: BLE001
        return {}
    pct_map: Dict[str, Optional[float]] = {
        str(r.get("name") or ""): _safe_float(r.get("pct")) for r in rows
    }
    picked = [r for r in rows if r.get("group") == "A股"]
    if not picked:
        return pct_map
    cells = "".join(
        f'<div class="item"><span class="k">{html.escape(str(r.get("name") or ""))}</span>'
        f'<span class="v {_tone(r.get("pct"))}">{_fmt_price(r.get("price"))} '
        f'{_fmt_pct(r.get("pct"))}</span></div>'
        for r in picked
    )
    st.caption("今日盘面 · A 股主要指数")
    st.markdown(f'<div class="quote-strip">{cells}</div>', unsafe_allow_html=True)
    return pct_map


def _industry_board():
    try:
        return load_industry_boards()
    except Exception:  # noqa: BLE001
        return None


def _industry_of(symbol: str, metrics: Dict[str, Any]) -> str:
    """个股行业名：优先数据源给的（东财口径），缺失时退回本地申万行业表。"""
    name = str(metrics.get("industry") or "").strip()
    if name and name not in ("—", "-", "--"):
        return name
    try:
        from sts.data.industry_map import load_map

        return str((load_map().get(symbol) or {}).get("industry_name") or "")
    except Exception:  # noqa: BLE001
        return ""


def _industry_context(industry: str) -> Optional[Dict[str, Any]]:
    """个股所属行业今天的涨跌与领涨股；名字对不上板块就返回 None。"""
    name = str(industry or "").strip()
    if not name:
        return None
    result = _industry_board()
    if result is None:
        return None
    for row in result.rows:
        board = str(row.get("name") or "")
        if board and board == name:
            return row
    for row in result.rows:
        board = str(row.get("name") or "")
        if board and (board in name or name in board):
            return row
    return None


def _render_empty_state() -> None:
    """没有 URL / 最近浏览 / 持仓 / 自选时：给盘面，而不是随便打开一只票。"""
    st.subheader("📈 行情")
    st.caption(
        "还没有可看的标的。用左侧搜索框输入代码或名称，或在「持仓」「自选」里加一只；"
        "下面先看今天的行业强弱，完整的全球 / 商品 / 行业视图在「市场全景」。"
    )
    result = _industry_board()
    if result and result.rows:
        ranked = sorted(
            result.rows, key=lambda r: _safe_float(r.get("pct")) or 0.0, reverse=True
        )
        lead = "".join(
            f'<span class="chip bull">{html.escape(str(r.get("name") or ""))} '
            f'{_fmt_pct(r.get("pct"))}</span>'
            for r in ranked[:6]
        )
        lag = "".join(
            f'<span class="chip bear">{html.escape(str(r.get("name") or ""))} '
            f'{_fmt_pct(r.get("pct"))}</span>'
            for r in ranked[-5:]
        )
        st.markdown(f'<div class="chips">{lead}{lag}</div>', unsafe_allow_html=True)
        st.caption(f"行业板块 {len(ranked)} 个 · 数据源 {result.source} · 更新 {result.asof or '—'}")
    st.stop()


def _chart_sidebar_context(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """侧边栏图表控件 + 解析标的（URL > 最近浏览 > 持仓 > 自选）。"""
    symbol = symbol_picker.resolve(router.route().symbol) or ""
    with st.sidebar:
        st.markdown("##### 图表")
        lookback = st.slider(
            "图表交易日数",
            min_value=LOOKBACK_MIN, max_value=LOOKBACK_MAX,
            value=LOOKBACK_DEFAULT, step=LOOKBACK_STEP, key="chart_lookback",
        )
        adjust_label = st.selectbox(
            "复权方式", list(ADJUST_MAP.keys()), index=0, key="adjust_label_choice"
        )
        fallback_notice = st.session_state.pop("_chart_period_notice", "")
        if fallback_notice:
            st.warning(fallback_notice)
        period = "1日"
    return {
        **cfg,
        "raw_symbol": symbol,
        "lookback": int(lookback),
        "adjust": ADJUST_MAP.get(adjust_label, "qfq"),
        "adjust_label": adjust_label,
        "period": period,
    }


def _render_watch_action(symbol: str, metrics: Dict[str, Any], industry: str) -> None:
    """个股页加入/移出自选：持仓与自选互不影响，可同时存在。"""
    try:
        df, meta = load_portfolio()
    except Exception:  # noqa: BLE001
        return
    row = df[df["代码"].astype(str).str.zfill(6) == symbol]
    watched = bool(row.iloc[0].get("自选")) if not row.empty else False
    label = "移出自选" if watched else "加入自选"
    if st.button(label, key=f"chart_watch_{symbol}", width="content"):
        try:
            if row.empty:
                new_row = {col: None for col in df.columns}
                new_row.update({
                    "代码": symbol,
                    "名称": str(metrics.get("name") or symbol),
                    "持仓数量": 0.0,
                    "可用数量": 0.0,
                    "成本价": 0.0,
                    "现价": _safe_float(metrics.get("price")),
                    "市值": 0.0,
                    "浮动盈亏": 0.0,
                    "盈亏比例": 0.0,
                    "资产类型": "ETF/基金" if symbol.startswith(("5", "1")) else "股票",
                    "板块": industry or "—",
                    "备注": "",
                    "自选": True,
                })
                df.loc[len(df)] = new_row
            else:
                qty = _safe_float(row.iloc[0].get("持仓数量")) or 0.0
                df.at[row.index[0], "自选"] = not watched
                if watched and qty <= 0:
                    df = df.drop(row.index[0])
            df = normalize_portfolio(df)
            save_portfolio(df, meta)
        except Exception as exc:  # noqa: BLE001
            st.error("更新自选失败：" + _human_error(exc))
        else:
            st.rerun()


def render_chart_page(cfg: Dict[str, Any]) -> None:
    """看盘页：先给盘面与标的切换，再渲染单股；没有上下文时走空态。"""
    cfg = _chart_sidebar_context(cfg)

    index_pct = _market_strip()
    picked = symbol_picker.render(str(cfg.get("raw_symbol") or "") or None)
    if not picked:
        _render_empty_state()

    # 规范化并校验代码
    try:
        symbol = normalize_symbol(picked)
    except ValueError as exc:
        st.error(str(exc))
        st.stop()
    symbol_picker.remember(symbol)

    # 场外基金没有股票 K 线，直接引导到场外基金详情，避免误请求 sz006331 这类基金代码。
    try:
        _pf, _ = load_portfolio()
        _fund_hit = _pf[
            (_pf["代码"].astype(str).str.zfill(6) == symbol)
            & (_pf["资产类型"].astype(str) == "场外基金")
        ]
    except Exception:  # noqa: BLE001
        _fund_hit = None
    if _fund_hit is not None and not _fund_hit.empty:
        from sts.ui.pages.funds import render_fund_detail

        render_fund_detail(symbol, row=_fund_hit.iloc[0], cfg=cfg)
        st.stop()

    # 拉取数据（含异常处理与降级）
    try:
        with st.spinner("正在获取行情与技术指标…"):
            chart_kind = {
                "周K": "weekly", "月K": "monthly",
            }.get(str(st.session_state.get("chart_period_tab", "分时")), "daily")
            chart_lookback = _lookback_for_period(cfg["period"], cfg["lookback"])
            if chart_kind == "weekly":
                chart_lookback = max(chart_lookback, 600)
            elif chart_kind == "monthly":
                chart_lookback = max(chart_lookback, 1200)
            metrics, df, warnings = load_market_data(
                symbol, chart_lookback, cfg["adjust"], kind=chart_kind
            )
            metrics["margin"] = _fetch_margin_detail(symbol)
    except DataUnavailable as exc:
        st.error(str(exc))
        st.info("可尝试：检查网络、稍后重试，或点击右上角「刷新行情」。")
        st.stop()
    except Exception as exc:  # noqa: BLE001
        st.error("加载数据时发生未预期错误：" + _human_error(exc))
        with st.expander("错误详情"):
            st.exception(exc)
        st.stop()

    # 行业名先补齐（缺失时退回本地申万表），标题与行业对比都用它
    industry = _industry_of(symbol, metrics)
    if industry:
        metrics["industry"] = industry

    # 标题区
    st.markdown(
        f"### {html.escape(metrics['name'])}　"
        f"<span style='font-size:0.9rem;opacity:0.6;font-weight:400;'>{html.escape(symbol)} · "
        f"{html.escape(metrics['industry'])}</span>",
        unsafe_allow_html=True,
    )
    st.caption(
        f"行情日期 {metrics['data_date']} · 抓取 {metrics['quote_time']} · "
        f"来源 {metrics['data_source']} · 复权 {cfg['adjust_label']}"
    )
    _render_watch_action(symbol, metrics, industry)

    try:
        _pf, _ = load_portfolio()
        _hold = _pf[_pf["代码"].astype(str).str.zfill(6) == symbol]
    except Exception:  # noqa: BLE001
        _hold = None
    _row = _hold.iloc[0] if _hold is not None and not _hold.empty else None
    if _row is not None and (_safe_float(_row.get("持仓数量")) or 0) > 0:
        _yesterday_pct = None
        try:
            if len(df) >= 3:
                _yesterday_pct = (float(df.iloc[-2]["收盘"]) / float(df.iloc[-3]["收盘"]) - 1) * 100
        except Exception:  # noqa: BLE001
            _yesterday_pct = None
        render_position_metrics(
            _row, kind="stock", daily_pct=metrics.get("change_pct"),
            yesterday_pct=_yesterday_pct,
        )

    context = _industry_context(industry)
    bits = []
    if context:
        bits.append(f"行业 {context.get('name')} 今日 {_fmt_pct(context.get('pct'))}")
        if context.get("leader"):
            bits.append(f"领涨 {context['leader']} {_fmt_pct(context.get('leader_pct'))}")
    bench = _safe_float(index_pct.get("上证指数"))
    own = _safe_float(metrics.get("change_pct"))
    if bench is not None and own is not None:
        bits.append(f"相对上证指数 {own - bench:+.2f}pct")
    if bits:
        st.caption(" · ".join(bits))

    if warnings:
        st.warning(" ".join(warnings))
    if metrics["debug_errors"]:
        with st.expander("数据源返回信息（仅调试用）"):
            for e in metrics["debug_errors"]:
                st.text("- " + e)

    # 指标卡 + 信号
    render_metrics(metrics)
    render_signals(build_signals(metrics))
    render_indicator_cards(metrics)
    render_trade_signal(metrics)

    st.divider()

    # 图表：周期切换在图表上方，副图控制在图下方
    label = str(st.session_state.get("chart_period_tab", "分时"))
    st.subheader(f"📊 {label}图表")
    render_period_chart(symbol, metrics, df, cfg["period"], cfg["lookback"])

    with st.expander("查看最近 20 个交易日明细"):
        margin = metrics.get("margin")
        if margin:
            ratio_txt = ""
            try:
                from sts.data import margin_data as _md

                cap = metrics.get("float_cap")
                info = _md.describe(symbol, (cap or 0) / 1e8 if cap else None,
                                    metrics.get("amount"))
                if info.get("available") and info.get("ratio") is not None:
                    ratio_txt = f"｜{info['label']}"
                    if info.get("free_ratio"):
                        ratio_txt += f"，自由流通比例 {info['free_ratio'] * 100:.0f}%"
            except Exception:  # noqa: BLE001
                ratio_txt = ""
            st.caption(
                f"融资融券 {margin.get('date', '')}："
                f"融资买入 {_fmt_amount(margin.get('buy'))}｜"
                f"融资余额 {_fmt_amount(margin.get('balance'))}｜"
                f"融券余额 {_fmt_amount(margin.get('short_balance'))}"
                f"{ratio_txt}"
            )
        show_df = df.tail(20).sort_values("日期", ascending=False)[
            ["日期", "开盘", "最高", "最低", "收盘", "涨跌幅", "成交量", "换手率", "MA5", "MA20", "DIF", "DEA", "MACD"]
        ].copy()
        st.dataframe(
            show_df,
            width="stretch",
            hide_index=True,
            column_config={
                "日期": st.column_config.DateColumn("日期", format="YYYY-MM-DD"),
                "成交量": st.column_config.NumberColumn("成交量(手)", format="%.0f"),
                "涨跌幅": st.column_config.NumberColumn("涨跌幅(%)", format="%.2f"),
                "换手率": st.column_config.NumberColumn("换手率(%)", format="%.2f"),
            },
        )

    st.divider()
    render_report_panel(
        ReportSpec(
            key="analysis",
            title="🤖 AI 技术面诊断",
            caption="点击按钮，将当前标的的快照、技术指标与近 20 个交易日走势汇总后生成多维度分析报告。",
            run_label="让 AI 诊断盘面",
            stale_key=lambda structured: (
                f"{symbol}|{metrics['data_date']}|{cfg['engine_choice']}|{cfg['adjust']}"
                f"|{'pa' if structured else 'free'}"
            ),
            compute=lambda structured, _ctx: _compute_report(symbol, metrics, df, cfg, structured),
            download_name=f"{symbol}_{metrics['data_date']}_技术面分析.md",
            engine_hint=_engine_hint(cfg),
            structured_label="结构化两阶段诊断（PA）",
            structured_help=(
                "先由特征层算出周期位置/Always-In/回撤计数，让模型只输出受约束的诊断 JSON，"
                "再由确定性闸门决定做不做；每次分析都会落盘到 data/ai_runs/。"
            ),
            structured_default=False,
            gate_title="决策闸门链",
        )
    )

    render_position_actions(
        symbol,
        asset_type=str(_row.get("资产类型") if _row is not None else ("ETF/基金" if symbol.startswith(("5", "1")) else "股票")),
        current_price=metrics.get("price"),
        kind="stock",
    )


def _engine_hint(cfg: Dict[str, Any]) -> str:
    if cfg["engine_choice"] == "仅本地规则":
        return "当前为「仅本地规则」模式。"
    if cfg["api_key"]:
        return f"当前将调用大模型：{cfg['model']}。"
    return "未配置 API Key，将使用本地规则引擎（可在「设置 → AI 模型」配置）。"


def _compute_report(
    symbol: str,
    metrics: Dict[str, Any],
    df: Any,
    cfg: Dict[str, Any],
    structured: bool,
) -> tuple:
    """在后台线程里跑：结构化两阶段优先，失败退回自由报告或本地规则。"""
    use_llm = cfg["engine_choice"] == "自动（优先大模型）" and bool(cfg["api_key"])
    notice = ""

    if structured:
        snap = None
        try:
            snap = pa.snapshot(df, symbol=symbol)
        except Exception as exc:  # noqa: BLE001
            notice = "结构特征计算失败，已退回自由报告：" + _human_error(exc)
        if snap is not None:
            regime = None
            try:
                regime = sig2.index_regime() if SIGNAL_ENGINE_AVAILABLE else None
            except Exception:  # noqa: BLE001
                regime = None
            market_ctx = (
                f"指数状态 {regime.get('state')}｜长期趋势 {regime.get('long_trend')}"
                if regime else "指数状态不可用"
            )
            try:
                v2 = metrics.get("v2") or {}
                cal = (
                    sig2.calibration_for(int(v2.get("score") or 0), regime.get("state"))
                    if (sig2 and regime) else None
                )
                if cal and cal.get("hit_rate") is not None:
                    market_ctx += (
                        f"｜同分信号在 {cal.get('regime') or '全样本'} 状态下"
                        f"历史次日胜率 {cal['hit_rate']}%（n={cal.get('n')}）"
                    )
            except Exception:  # noqa: BLE001
                pass

            llm = (
                llm_router.build_router(cfg["base_url"], cfg["api_key"], cfg["model"])
                if use_llm else None
            )
            exp_text = ""
            try:
                cases = exp_store.query(exp_store.load(), regime=snap.get("regime"), k=5)
                exp_text = exp_store.format_cases(cases)
            except Exception:  # noqa: BLE001
                exp_text = ""

            position = None
            try:
                from sts.data.portfolio_store import load_portfolio

                frame, _meta = load_portfolio()
                hit = frame[frame["代码"].astype(str).str.zfill(6) == str(symbol).zfill(6)]
                if len(hit):
                    qty = float(hit.iloc[0].get("持仓数量") or 0)
                    cost = float(hit.iloc[0].get("成本价") or 0)
                    if qty > 0 and cost > 0:
                        position = {"quantity": qty, "cost": cost}
            except Exception:  # noqa: BLE001 - 持仓读取失败不影响诊断
                position = None

            res = ai_diag.run_two_stage(
                snap, market_context=market_ctx, experience_text=exp_text,
                llm=llm, symbol=symbol, df=df, position=position,
            )
            try:
                if res["decision"].get("action") == "buy_limit":
                    exp_store.append(
                        exp_store.from_analysis(
                            snap, res["diagnosis"], res["decision"], symbol=symbol
                        )
                    )
            except Exception:  # noqa: BLE001
                pass
            engine = (
                f"大模型 · {cfg['model']} · 结构化诊断"
                if use_llm else "本地规则引擎 · 结构化诊断"
            )
            return res["markdown"], engine, notice, {
                "decision": res["decision"],
                "diagnosis": res["diagnosis"],
                "validation": res["validation"],
            }

    if use_llm:
        try:
            prompt = build_analysis_prompt(build_context(metrics, df))
            report = call_llm(
                cfg["api_key"], cfg["base_url"], cfg["model"], prompt,
                system_prompt=SYSTEM_PROMPT,
            )
            return report, f"大模型 · {cfg['model']}", notice, None
        except Exception as exc:  # noqa: BLE001
            detail = "大模型调用失败，已自动降级：" + _human_error(exc)
            notice = f"{notice}；{detail}" if notice else detail
            return local_analysis(metrics), "本地规则引擎（降级）", notice, None

    return local_analysis(metrics), "本地规则引擎", notice, None
