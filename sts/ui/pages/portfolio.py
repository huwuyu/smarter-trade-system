from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Dict, List, Optional


import pandas as pd
import plotly.graph_objects as go
import streamlit as st

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False

try:
    from pypinyin import Style as PinyinStyle, lazy_pinyin
    PYPINYIN_AVAILABLE = True
except Exception:  # noqa: BLE001
    PinyinStyle = None  # type: ignore
    lazy_pinyin = None  # type: ignore
    PYPINYIN_AVAILABLE = False

try:
    from sts.strategy import scanner as mkt_scanner
    SCANNER_AVAILABLE = True
except Exception:  # noqa: BLE001
    mkt_scanner = None  # type: ignore
    SCANNER_AVAILABLE = False

try:
    from sts.strategy import strategies as stg
    STRATEGIES_AVAILABLE = True
except Exception:  # noqa: BLE001
    stg = None  # type: ignore
    STRATEGIES_AVAILABLE = False

try:
    from sts.strategy import signal_engine as sig2
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

try:
    from sts.strategy import entry_rules as entry
    ENTRY_RULES_AVAILABLE = True
except Exception:  # noqa: BLE001
    entry = None  # type: ignore
    ENTRY_RULES_AVAILABLE = False

try:
    from sts.strategy import ignition as coil_engine
    COIL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    coil_engine = None  # type: ignore
    COIL_ENGINE_AVAILABLE = False

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception as exc:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

from sts.core.common import _fmt_pct, _fmt_price, _human_error, _positive_float, _safe_float, _tone
from sts.core.constants import PORTFOLIO_CSV
from sts.data.market import _fetch_quote
from sts.data.portfolio_store import load_portfolio, load_trade_log, portfolio_summary
from sts.services import cash as cash_book
from sts.services import llm_router as llm_router
from sts.services import portfolio_diagnosis as pf_diag
from sts.services.trades import TradeBook
from sts.strategy.daily import evaluate_trade_signal
from sts.ui.analysis import call_llm
from sts.ui import router
from sts.ui.components.report_panel import ReportSpec, render_report_panel
from sts.ui.scan import load_pa_bars, scan_holdings
from sts.ui.styles import _metric_card

def build_portfolio_context(
    df: pd.DataFrame,
    summary: Dict[str, Any],
    scans: List[Dict[str, Any]],
    today_ops: Optional[List[Dict[str, Any]]] = None,
) -> str:
    weights = summary["weights"]
    rows = []
    for i, r in df.iterrows():
        w = float(weights.get(i, 0)) if len(weights) else 0.0
        code = r["代码"] or "代码待补"
        rows.append(
            f"- {r['名称']}（{code}）｜权重 {w:.2f}%｜盈亏 {_fmt_pct(r['盈亏比例'])}"
            f"｜类型 {r['资产类型']}｜板块 {r['板块']}"
        )
    tech_rows = []
    for s in scans:
        if s.get("错误"):
            tech_rows.append(f"- {s['名称']}（{s['代码']}）：扫描失败（{s['错误']}）")
        else:
            tech_rows.append(
                f"- {s['名称']}（{s['代码']}）：现价 {_fmt_price(s['最新价'])}，"
                f"今日 {_fmt_pct(s['今日涨跌'])}，MA5 {_fmt_price(s['MA5'])}，"
                f"MA20 {_fmt_price(s['MA20'])}，MACD {_fmt_price(s['MACD'], 3)}，"
                f"RSI {_fmt_price(s['RSI14'], 1)}；{s['技术信号']}"
            )
    sector_text = "；".join(
        f"{name} {pct:.1f}%"
        for name, pct in summary["sector_pct"].head(6).items()
        if str(name).strip() not in pf_diag.UNKNOWN_SECTORS
    ) or "无可识别行业（宽基 ETF / 未填板块通常如此）"
    ops_text = "\n".join(
        f"- 卖出 {op['name']}（{op['code']}）@{op['price']:.3f}，"
        f"现价 {_fmt_price(op.get('current'))}，卖后 {_fmt_pct(op.get('after_pct'))}，"
        f"技术信号：{op.get('signal') or '—'}"
        for op in (today_ops or [])
    ) or "- 今日无卖出记录"
    return f"""
【组合概况】数据快照：{summary['as_of']}
- 总仓位：{_fmt_pct(summary['position_ratio'], signed=False)}
- 浮动盈亏率：{_fmt_pct(summary['floating_pnl_pct'])}
- 当日盈亏率：{_fmt_pct(summary['day_pnl_pct'])}
- 前三大持仓集中度：{summary['top3']:.2f}%（第一大 {summary['top1']:.2f}%）
- 赫芬达尔指数 HHI：{summary['hhi']:.3f}
- 板块分布：{sector_text or '—'}
- 现金占比：{summary['cash'] / summary['total_assets'] * 100 if summary['total_assets'] else 0:.2f}%
- 其他资产占比：{summary['other_assets'] / summary['total_assets'] * 100 if summary['total_assets'] else 0:.2f}%

【持仓明细（按市值权重）】
{chr(10).join(rows)}

【已填代码标的技术面】
{chr(10).join(tech_rows) if tech_rows else '- 尚未填写可扫描的股票代码'}

说明：以上仅包含持仓权重、盈亏比例与技术指标，不包含账号、姓名、持仓数量和绝对金额。
""".strip()

def local_portfolio_analysis(
    df: pd.DataFrame,
    summary: Dict[str, Any],
    scans: List[Dict[str, Any]],
    today_ops: Optional[List[Dict[str, Any]]] = None,
) -> str:
    lines: List[str] = []
    lines.append("## 一、组合结构")
    lines.append(
        f"- 总仓位约 {_fmt_pct(summary['position_ratio'], signed=False)}，"
        f"持仓 {len(df)} 只；前三大持仓合计占股票市值 {summary['top3']:.1f}%。"
    )
    lines.append(
        f"- 浮动盈亏率 {_fmt_pct(summary['floating_pnl_pct'])}，"
        f"当日盈亏率 {_fmt_pct(summary['day_pnl_pct'])}。"
    )
    if summary["sector_pct"] is not None and len(summary["sector_pct"]):
        top_sector = str(summary["sector_pct"].index[0]).strip()
        if top_sector in pf_diag.UNKNOWN_SECTORS:
            lines.append("- 行业分类缺失（宽基 ETF / 未填板块），不参与行业集中度判断。")
        else:
            lines.append(
                f"- 第一大板块为「{top_sector}」，占股票市值 "
                f"{summary['sector_pct'].iloc[0]:.1f}%。"
            )

    lines.append("\n## 二、集中度与风格")
    lines.append(
        f"- 第一大持仓权重 {summary['top1']:.1f}%，前三大合计 {summary['top3']:.1f}%，"
        f"HHI 约 {summary['hhi']:.3f}。"
    )
    if summary["top3"] >= 70:
        lines.append("- 组合高度集中，净值波动大概率由少数重仓股主导，需重点关注重仓股的技术面与止损纪律。")
    elif summary["top3"] >= 45:
        lines.append("- 组合集中度偏高，建议关注重仓标的的相关性与板块暴露。")
    else:
        lines.append("- 组合集中度相对分散，单一持仓对整体净值影响有限。")
    if summary["sector_pct"] is not None and len(summary["sector_pct"]):
        top_sector = str(summary["sector_pct"].index[0]).strip()
        if (
            top_sector not in pf_diag.UNKNOWN_SECTORS
            and summary["sector_pct"].iloc[0] >= 50
        ):
            lines.append(f"- 「{top_sector}」板块权重超过 50%，存在明显的行业/主题集中风险。")

    lines.append("\n## 三、盈亏结构")
    losers = df[df["盈亏比例"] < 0]
    winners = df[df["盈亏比例"] > 0]
    lines.append(f"- 盈利标的 {len(winners)} 只，亏损标的 {len(losers)} 只。")
    if len(losers):
        worst = losers.sort_values("盈亏比例").iloc[0]
        lines.append(f"- 亏损比例最大的是「{worst['名称']}」，约 {_fmt_pct(worst['盈亏比例'])}。")
    if len(winners):
        best = winners.sort_values("盈亏比例", ascending=False).iloc[0]
        lines.append(f"- 盈利比例最大的是「{best['名称']}」，约 {_fmt_pct(best['盈亏比例'])}。")
    lines.append("- 盈亏比例基于持仓成本计算，未考虑交易费用、分红与税费。")

    lines.append("\n## 四、持仓技术面")
    if scans:
        for s in scans:
            if s.get("错误"):
                lines.append(f"- {s['名称']}（{s['代码']}）：扫描失败，暂无法判断。")
            else:
                lines.append(
                    f"- {s['名称']}（{s['代码']}）：现价 {_fmt_price(s['最新价'])}，"
                    f"今日 {_fmt_pct(s['今日涨跌'])}，RSI {_fmt_price(s['RSI14'], 1)}；"
                    f"{s['技术信号']}。"
                )
    else:
        lines.append("- 当前没有已填写代码的标的，暂无法做技术面扫描。")

    missing = int((df["代码"] == "").sum())
    if missing:
        lines.append(f"- 有 {missing} 只 ETF/基金未填写代码，未纳入技术面扫描。")

    lines.append("\n## 五、今日操作复盘与是否买回")
    if today_ops:
        for op in today_ops:
            after = _safe_float(op.get("after_pct"))
            signal = str(op.get("signal") or "")
            if after is None:
                view = "缺少现价，暂无法判断"
            elif after < -1:
                view = "卖后继续下跌，暂不买回"
            elif after > 1 and ("多头" in signal or "站上" in signal):
                view = "已收回卖出价且技术面偏多，可观察分批"
            else:
                view = "价格在卖出价附近，观察量能和均线确认"
            lines.append(
                f"- {op['name']}（{op['code']}）：卖出 {op['price']:.3f}，"
                f"现价 {_fmt_price(op.get('current'))}，卖后 {_fmt_pct(after)}；{view}。"
            )
    else:
        lines.append("- 今日没有卖出成交记录。")

    lines.append("\n## 六、观察清单")
    lines.append("- 关注前三大重仓股是否跌破 20 日低点，以及下跌时成交量是否放大。")
    lines.append("- 若组合单日跌幅持续大于指数，需检查重仓板块是否发生系统性走弱。")
    lines.append("- 若亏损标的出现 MACD 底背离或放量止跌，可再观察是否具备修复条件。")
    lines.append("- 以上为规则引擎基于当前快照的自动分析，不构成任何投资建议。")

    return "\n".join(lines)

PORTFOLIO_SYSTEM_PROMPT = (
    "你是一名严谨的 A 股组合风险与技术面分析助手。"
    "只依据用户提供的持仓权重、盈亏比例、板块分布和技术指标进行分析，"
    "严禁编造基本面、资金流向或未提供的数据。"
    "重点分析集中度、风格暴露、亏损结构、技术面强弱与风险，"
    "并对今日已卖出标的判断是否具备买回条件，区分“暂不买回 / 观察 / 可分批买回”。"
    "不要给出确定性收益承诺或具体买卖指令，用“观察 / 若…则…”的表述。"
    "输出中文 Markdown，并注明“不构成投资建议”。"
)

def _asset_counts(df: pd.DataFrame) -> Dict[str, int]:
    funds = int((df["资产类型"].astype(str) == "场外基金").sum()) if not df.empty else 0
    codes = df["代码"].astype(str).str.zfill(6)
    etf = int(((codes.str.startswith(("5", "1"))) & (df["资产类型"].astype(str) != "场外基金")).sum()) if not df.empty else 0
    stock = max(len(df) - funds - etf, 0)
    return {"stock": stock, "fund": funds, "etf": etf}


def _render_cash_editor(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    """现金校准：单独设置实际余额，生成现金调整记录。"""
    before = _safe_float(meta.get("available_cash")) or 0.0
    with st.expander(f"💰 现金 ¥{before:,.2f} · 设置现金 / 对账", expanded=False):
        st.caption(
            "这里只校准现金余额，不改变持仓、不生成交易记录；"
            "加仓/减仓会自动影响现金。"
        )
        with st.form("cash_set_form"):
            target = st.number_input(
                "实际可用现金",
                value=float(before),
                step=100.0,
                format="%.2f",
                key="cash_set_target",
            )
            reason = st.selectbox(
                "原因", ["对账", "入金", "出金", "其他"], key="cash_set_reason"
            )
            note = st.text_input("备注（可选）", key="cash_set_note")
            submitted = st.form_submit_button("保存现金", type="primary", width="stretch")
        if submitted:
            try:
                res = cash_book.set_cash(target, reason=reason, note=note)
            except Exception as exc:  # noqa: BLE001
                st.error("设置现金失败：" + _human_error(exc))
            else:
                st.success(
                    f"现金已更新：{res['before']:,.2f} → {res['after']:,.2f}"
                    f"（差额 {res['delta']:+,.2f}）"
                )
                st.rerun()
        hist = cash_book.history()
        if not hist.empty:
            st.markdown("**现金调整记录**")
            st.dataframe(
                hist.sort_values("日期", ascending=False).head(12),
                width="stretch", hide_index=True,
                column_config={
                    "日期": st.column_config.DateColumn("日期", format="YYYY-MM-DD"),
                    "调整前": st.column_config.NumberColumn(format="%.2f"),
                    "调整后": st.column_config.NumberColumn(format="%.2f"),
                    "差额": st.column_config.NumberColumn(format="%+.2f"),
                },
            )


def render_portfolio_page(cfg: Dict[str, Any], *, embedded: bool = False) -> None:
    if not embedded:
        st.subheader("💼 持仓")
        head_l, head_r = st.columns([3.0, 1.6])
        with head_l:
            st.caption("组合概览、持仓表、技术扫描与 AI 组合诊断；记账与流水在「交易」页。")
        with head_r:
            b1, b2 = st.columns(2)
            if b1.button("📊 批量看盘", width="stretch", key="portfolio_bulk_btn"):
                router.go("watchlist", scope="holdings")
            if b2.button("📝 去记账", width="stretch", key="portfolio_trade_btn"):
                router.go("trades", tab="records")

    # T+1 结转：昨天及更早买入的部分恢复为可卖（只上调可用数量）
    try:
        TradeBook().settle_available()
    except Exception as exc:  # noqa: BLE001 - 结转失败不阻塞页面
        st.caption("可用数量结转失败：" + _human_error(exc))

    all_df, meta = load_portfolio()
    watch_count = int(all_df["自选"].fillna(False).sum()) if "自选" in all_df.columns else 0
    df = all_df[~all_df["自选"].fillna(False)].copy() if "自选" in all_df.columns else all_df

    if df.empty:
        st.divider()
        st.info(
            "当前没有持仓。到「交易」页记一笔买入后，这里会显示组合分析；"
            "已清仓标的会自动进入「自选」。"
        )
        return

    st.divider()
    counts = _asset_counts(df)
    st.caption(
        f"持仓 {len(df)} 只 · 股票 {counts['stock']} · 场外基金 {counts['fund']} · "
        f"场内基金 {counts['etf']} · 自选 {watch_count}"
    )

    # 用实时快照刷新现价/市值/浮盈，避免展示 11/16 的旧快照
    chg_map: Dict[str, float] = {}
    for idx_row, row in df.iterrows():
        code = str(row.get("代码") or "").strip()
        if not code or str(row.get("资产类型") or "") == "场外基金":
            continue
        try:
            quote = _fetch_quote(code)
        except Exception:  # noqa: BLE001
            continue
        if not quote.get("ok"):
            continue
        data = quote.get("data") or {}
        price = _positive_float(data.get("最新"))
        qty = _safe_float(row.get("持仓数量")) or 0.0
        if price:
            df.at[idx_row, "现价"] = price
            df.at[idx_row, "市值"] = price * qty
            cost = _safe_float(row.get("成本价")) or 0.0
            df.at[idx_row, "浮动盈亏"] = (price - cost) * qty
            df.at[idx_row, "盈亏比例"] = ((price / cost - 1) * 100) if cost else 0.0
        chg = _safe_float(data.get("涨幅"))
        if chg is not None:
            chg_map[code] = chg

    summary = portfolio_summary(df, meta)
    if chg_map:
        day_pnl = 0.0
        for _, row in df.iterrows():
            code = str(row.get("代码") or "").strip()
            chg = chg_map.get(code)
            mv = _safe_float(row.get("市值")) or 0.0
            if chg is None or not mv or (100 + chg) == 0:
                continue
            day_pnl += mv * chg / 100.0 / (1 + chg / 100.0)
        summary["day_pnl"] = day_pnl
        prev_value = summary["market_value"] - day_pnl
        summary["day_pnl_pct"] = day_pnl / prev_value * 100 if prev_value else None
    st.caption(
        f"数据快照：{summary['as_of']} · 来源：{summary['source']} · "
        "仅保存在本机 sts/data 目录"
    )
    st.info(
        "隐私说明：持仓文件不会上传到服务器；AI 组合诊断只发送权重、盈亏比例和技术指标，"
        "不发送账号、姓名、持仓数量和绝对金额。"
    )

    cards = [
        _metric_card(
            "总资产",
            f"¥{_fmt_price(summary['total_assets'])}",
            f"市值 ¥{_fmt_price(summary['market_value'])} · 可用 ¥{_fmt_price(summary['cash'])}",
        ),
        _metric_card(
            "浮动盈亏",
            f"¥{_fmt_price(summary['floating_pnl'])}",
            f"{_fmt_pct(summary['floating_pnl_pct'])} · 成本 ¥{_fmt_price(summary['cost_value'])}",
            _tone(summary["floating_pnl"]),
        ),
        _metric_card(
            "当日盈亏",
            f"¥{_fmt_price(summary['day_pnl'])}",
            _fmt_pct(summary["day_pnl_pct"]),
            _tone(summary["day_pnl"]),
        ),
        _metric_card(
            "仓位",
            _fmt_pct(summary["position_ratio"], signed=False),
            f"其他/逆回购 ¥{_fmt_price(summary['other_assets'])}",
        ),
        _metric_card(
            "前三大集中度",
            f"{summary['top3']:.1f}%",
            f"第一大 {summary['top1']:.1f}% · HHI {summary['hhi']:.3f}",
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)
    _render_cash_editor(df, meta)
    with st.expander("场外基金（添加 / 债券穿透）", expanded=False):
        from sts.ui.pages.funds import render_funds_panel

        render_funds_panel(cfg, show_table=False)

    regime_ctx = ""
    if sig2 is not None:
        try:
            reg = sig2.index_regime()
            regime_ctx = f"指数状态 {reg.get('state')}｜{reg.get('note') or ''}"
            state_txt = {
                "risk_on": "🟢 偏强",
                "neutral": "🟡 震荡",
                "risk_off": "🔴 走弱",
                "unknown": "⚪ 未知",
            }.get(str(reg.get("state")), "⚪ 未知")
            breadth = sig2.fetch_breadth()
            b_txt = (
                f" · 涨 {breadth['up']}/跌 {breadth['down']}，涨停 {breadth['limit_up']}/跌停 {breadth['limit_down']}"
                if breadth else ""
            )
            st.caption(
                f"市场状态：{state_txt} · 上证 {reg.get('close') or 0:.2f} / MA20 {reg.get('ma20') or 0:.2f}"
                f" · {reg.get('note') or ''}{b_txt}（{reg.get('as_of') or '—'}）"
            )
        except Exception:  # noqa: BLE001
            pass

    if summary["top3"] >= 70:
        st.warning(
            f"前三大持仓合计占股票市值 {summary['top3']:.1f}%，集中度较高；"
            "组合波动可能主要由少数重仓股驱动。"
        )
    if summary["sector_pct"] is not None and len(summary["sector_pct"]):
        top_sector = str(summary["sector_pct"].index[0]).strip()
        if (
            top_sector not in pf_diag.UNKNOWN_SECTORS
            and summary["sector_pct"].iloc[0] >= 50
        ):
            st.warning(
                f"「{top_sector}」板块占股票市值 {summary['sector_pct'].iloc[0]:.1f}%，"
                "存在明显的行业/主题集中风险。"
            )

    fund_codes = set(
        df.loc[df["资产类型"].astype(str) == "场外基金", "代码"].astype(str)
    )
    codes_for_scan = tuple(
        code for code in df["代码"].tolist()
        if code and str(code) not in fund_codes
    )
    scans = []
    if codes_for_scan:
        with st.spinner("正在扫描持仓技术指标…"):
            scans = scan_holdings(codes_for_scan)
    change_map = {
        s.get("代码"): s.get("今日涨跌")
        for s in scans
        if not s.get("错误") and s.get("代码")
    }

    today_trades = load_trade_log()
    today_ops: List[Dict[str, Any]] = []
    if not today_trades.empty:
        today_trades = today_trades[
            today_trades["日期"].dt.normalize() == pd.Timestamp.now().normalize()
        ]
    if not today_trades.empty:
        sold_codes = tuple(dict.fromkeys(today_trades["代码"].tolist()))
        with st.spinner("正在复盘今日卖出标的…"):
            sold_scans = {s.get("代码"): s for s in scan_holdings(sold_codes)}
        for _, trade in today_trades.iterrows():
            code = str(trade["代码"])
            scan = sold_scans.get(code, {})
            current = _safe_float(scan.get("最新价"))
            sell_price = _safe_float(trade["价格"])
            after_pct = (
                (current / sell_price - 1) * 100
                if current is not None and sell_price
                else None
            )
            today_ops.append({
                "date": trade["日期"].date(),
                "code": code,
                "name": str(trade["名称"]),
                "side": str(trade["方向"]),
                "price": sell_price,
                "qty": _safe_float(trade["数量"]),
                "amount": _safe_float(trade["金额"]),
                "pnl": _safe_float(trade["实现盈亏"]),
                "current": current,
                "change": _safe_float(scan.get("今日涨跌")),
                "after_pct": after_pct,
                "signal": str(scan.get("技术信号") or ""),
            })

        st.markdown("**📌 今日操作**")
        st.dataframe(
            pd.DataFrame([
                {
                    "日期": op["date"],
                    "名称": op["name"],
                    "代码": op["code"],
                    "方向": op["side"],
                    "成交价": op["price"],
                    "数量": op["qty"],
                    "金额": op["amount"],
                    "实现盈亏": op["pnl"],
                    "现价": op["current"],
                    "卖后涨跌%": op["after_pct"],
                    "技术信号": op["signal"],
                }
                for op in today_ops
            ]),
            width="stretch",
            hide_index=True,
            column_config={
                "日期": st.column_config.DateColumn("日期", format="YYYY-MM-DD"),
                "成交价": st.column_config.NumberColumn("成交价", format="%.3f"),
                "数量": st.column_config.NumberColumn("数量", format="%.0f"),
                "金额": st.column_config.NumberColumn("金额", format="%.2f"),
                "实现盈亏": st.column_config.NumberColumn("实现盈亏", format="%.2f"),
                "现价": st.column_config.NumberColumn("现价", format="%.3f"),
                "卖后涨跌%": st.column_config.NumberColumn("卖后涨跌%", format="%.2f"),
            },
        )
        total_pnl = sum(op["pnl"] or 0.0 for op in today_ops)
        st.caption(
            f"今日 {len(today_ops)} 笔卖出，实现盈亏 {total_pnl:+,.2f}；"
            "AI 诊断会据此判断是否具备买回条件。"
        )

    view_left, view_right = st.columns([4.2, 1.2])
    with view_left:
        st.caption("持仓视图：默认列表；右侧切换迷你图")
    with view_right:
        view_mode = st.segmented_control(
            "视图", ["列表", "迷你图"], default="列表",
            key="portfolio_view", label_visibility="collapsed",
        )
    if (view_mode or "列表") == "列表":
        def _fmt_amt(value: Any, signed: bool = False) -> str:
            f = _safe_float(value)
            if f is None:
                return "—"
            return f"{f:+,.2f}" if signed else f"{f:,.2f}"

        rows_html: List[str] = []
        for i, row in df.iterrows():
            code = str(row["代码"]).strip()
            name = html.escape(str(row["名称"]))
            mv = _safe_float(row["市值"])
            pnl = _safe_float(row["浮动盈亏"])
            pnl_pct = _safe_float(row["盈亏比例"])
            qty = _safe_float(row["持仓数量"])
            avail = _safe_float(row["可用数量"])
            cost = _safe_float(row["成本价"])
            price = _safe_float(row["现价"])
            weight = float(summary["weights"].get(i, 0.0))
            sector = html.escape(str(row["板块"]))
            chg = _safe_float(change_map.get(code))
            today_pnl = None
            if chg is not None and mv and (100.0 + chg) != 0:
                today_pnl = mv * (chg / 100.0) / (1.0 + chg / 100.0)
            pnl_cls = "up" if (pnl is not None and pnl >= 0) else ("down" if pnl is not None else "")
            today_cls = "up" if (chg is not None and chg >= 0) else ("down" if chg is not None else "")
            name_inner = (
                f'<div class="n">{name}</div><div class="s">{html.escape(code)}</div>'
            )
            is_fund = str(row.get("资产类型") or "") == "场外基金"
            if code and not is_fund:
                name_cell = (
                    f'<a class="stock-link" href="?view={html.escape(code)}" target="_self">'
                    f"{name_inner}</a>"
                )
            else:
                name_cell = name_inner
            rows_html.append(
                "<tr>"
                f'<td class="name">{name_cell}</td>'
                f'<td class="num"><div class="v">{_fmt_amt(mv)}</div><div class="s">市值</div></td>'
                f'<td class="num {pnl_cls}"><div class="v">{_fmt_amt(pnl, signed=True)}</div>'
                f'<div class="s">{_fmt_pct(pnl_pct)}</div></td>'
                f'<td class="num"><div class="v">{_fmt_price(qty, 0)}</div><div class="s">{_fmt_price(avail, 0)}</div></td>'
                f'<td class="num"><div class="v">{_fmt_price(cost)}</div><div class="s">{_fmt_price(price)}</div></td>'
                f'<td class="num {today_cls}"><div class="v">{_fmt_amt(today_pnl, signed=True)}</div>'
                f'<div class="s">{_fmt_pct(chg)}</div></td>'
                f'<td class="num"><div class="v">{weight:.2f}%</div><div class="s">{sector}</div></td>'
                "</tr>"
            )
        table_html = (
            '<div class="holdings-wrap"><table class="holdings-app"><thead><tr>'
            "<th>名称 / 代码</th><th>市值</th><th>盈亏 / 盈亏%</th>"
            "<th>持仓 / 可用</th><th>成本 / 现价</th><th>当日盈亏 / %</th><th>仓位 / 板块</th>"
            "</tr></thead><tbody>" + "".join(rows_html) + "</tbody></table></div>"
        )
        st.markdown(table_html, unsafe_allow_html=True)
        st.caption("💡 涨红跌绿；股票/ETF 点击名称进入个股详情，场外基金在「交易 → 场外基金」查看。")

        if scans:
            st.markdown("**技术指标明细**")

            def _fmt_ind(value: Any, digits: int) -> str:
                f = _safe_float(value)
                return f"{f:.{digits}f}" if f is not None else "—"

            def _reading(row: pd.Series) -> str:
                price = _safe_float(row.get("最新价"))
                ma5 = _safe_float(row.get("MA5"))
                ma20 = _safe_float(row.get("MA20"))
                macd = _safe_float(row.get("MACD"))
                rsi = _safe_float(row.get("RSI14"))
                parts: List[str] = []
                if price is not None and ma5 is not None:
                    parts.append("价在MA5" + ("上" if price >= ma5 else "下"))
                if price is not None and ma20 is not None:
                    parts.append("MA20" + ("上" if price >= ma20 else "下"))
                if macd is not None:
                    parts.append("MACD" + ("多头" if macd > 0 else "空头"))
                if rsi is not None:
                    if rsi >= 70:
                        parts.append("RSI超买")
                    elif rsi <= 30:
                        parts.append("RSI超卖")
                    else:
                        parts.append("RSI中性")
                return "；".join(parts) if parts else "—"

            def _advice(row: pd.Series) -> str:
                sig = evaluate_trade_signal(
                    _safe_float(row.get("最新价")),
                    _safe_float(row.get("MA5")),
                    _safe_float(row.get("MA20")),
                    None,
                    None,
                    _safe_float(row.get("MACD")),
                    _safe_float(row.get("RSI14")),
                    _safe_float(row.get("今日涨跌")),
                )
                return sig["signal"]

            scan_df = pd.DataFrame(scans)
            view = pd.DataFrame({
                "名称": scan_df["名称"].astype(str),
                "MA5": scan_df["MA5"].map(lambda v: _fmt_ind(v, 2)),
                "MA20": scan_df["MA20"].map(lambda v: _fmt_ind(v, 2)),
                "MACD": scan_df["MACD"].map(lambda v: _fmt_ind(v, 3)),
                "RSI14": scan_df["RSI14"].map(lambda v: _fmt_ind(v, 1)),
                "解读": scan_df.apply(_reading, axis=1),
                "本地信号": scan_df.get("本地信号", scan_df.apply(_advice, axis=1)),
                "建议仓位": scan_df.get("建议仓位", 0.0).map(lambda v: f"{float(v or 0) * 100:.1f}%"),
                "买入止损": scan_df.get("止损", pd.Series([None] * len(scan_df))).map(
                    lambda v: _fmt_ind(v, 3)
                ),
                "防守止损": scan_df.get("防守止损", pd.Series([None] * len(scan_df))).map(
                    lambda v: _fmt_ind(v, 3)
                ),
                "距防守位": scan_df.get("距止损%", pd.Series([None] * len(scan_df))).map(
                    lambda v: f"-{v:.1f}%" if pd.notna(v) else "—"
                ),
            })
            st.dataframe(
                view,
                width="stretch",
                hide_index=True,
                column_config={
                    "名称": st.column_config.TextColumn("名称", width="small"),
                    "MA5": st.column_config.TextColumn("MA5", width="small"),
                    "MA20": st.column_config.TextColumn("MA20", width="small"),
                    "MACD": st.column_config.TextColumn("MACD", width="small"),
                    "RSI14": st.column_config.TextColumn("RSI14", width="small"),
                    "解读": st.column_config.TextColumn("解读", width="large"),
                    "本地信号": st.column_config.TextColumn("本地信号", width="small"),
                    "建议仓位": st.column_config.TextColumn("建议仓位", width="small"),
                    "买入止损": st.column_config.TextColumn("买入止损", width="small"),
                    "防守止损": st.column_config.TextColumn("防守止损", width="small"),
                    "距防守位": st.column_config.TextColumn("距防守位", width="small"),
                },
            )
            market_reasons: set = set()
            stock_lines: List[str] = []
            only_market: List[str] = []
            for s in scans:
                if not s.get("否决"):
                    continue
                reasons = [x.strip() for x in str(s["否决"]).split("；") if x.strip()]
                specific = [x for x in reasons if not any(k in x for k in ("市场", "中长期"))]
                for x in reasons:
                    if any(k in x for k in ("市场", "中长期")):
                        market_reasons.add(x)
                if specific:
                    stock_lines.append(f"- **{s['名称']}（{s['代码']}）**：" + "；".join(specific))
                else:
                    only_market.append(f"{s['名称']}（{s['代码']}）")
            if market_reasons or stock_lines or only_market:
                lines_ = [f"- 市场层面：{m}" for m in sorted(market_reasons)]
                lines_ += stock_lines
                if only_market:
                    lines_.append(f"- 仅受市场限制：{'、'.join(only_market)}")
                st.warning("⛔ 熔断/否决：\n\n" + "\n".join(lines_))
            st.caption(
                "⚠️ 本地信号 = 原规则 + 市场状态 / 跌停熔断 / 公告事件 / 相对强度门控；仅供参考。"
            )
            failed = [s for s in scans if s.get("错误")]
            for s in failed:
                st.text(f"{s['名称']}（{s['代码']}）：{s['错误']}")

    else:
        from sts.ui.charts import render_mini_cards
        from sts.ui.pages.watchlist import _render_fund_table

        render_mini_cards(df, key_prefix="hold_mini")
        _render_fund_table(df, watch_only=False)

    total_mv = float(df["市值"].fillna(0).sum())
    sector_rows = []
    for sector_name, group in df.groupby("板块"):
        mv = float(group["市值"].fillna(0).sum())
        valid = group.copy()
        valid["_chg"] = valid["代码"].map(change_map)
        valid = valid.dropna(subset=["_chg"])
        weights = valid["市值"].fillna(0)
        chg = (
            float((valid["_chg"] * weights).sum() / weights.sum())
            if weights.sum() > 0
            else None
        )
        sector_rows.append({
            "板块": sector_name,
            "权重(%)": mv / total_mv * 100 if total_mv else 0.0,
            "今日涨跌(%)": chg,
        })
    sector_change = pd.DataFrame(sector_rows).sort_values("权重(%)", ascending=False)

    sector = summary["sector_pct"].copy()
    if len(sector) > 1:
        small = sector[sector < 2]
        if len(small):
            sector = sector[sector >= 2]
            sector.loc["其他"] = float(small.sum())
    fig_sector = go.Figure(
        go.Pie(
            labels=list(sector.index),
            values=[float(v) for v in sector.values],
            hole=0.55,
            textinfo="label+percent",
            hovertemplate="%{label}：%{percent}<extra></extra>",
        )
    )
    fig_sector.update_layout(
        title="板块分布（占股票市值）",
        height=430,
        margin=dict(l=20, r=20, t=50, b=30),
        showlegend=False,
        plot_bgcolor="white",
        paper_bgcolor="white",
        template="plotly_white",
    )

    chart_cols = st.columns([1.1, 1])
    with chart_cols[0]:
        st.plotly_chart(fig_sector, width="stretch", config={"displaylogo": False})
    with chart_cols[1]:
        st.markdown("**板块整体涨跌**")
        st.caption("按持仓市值加权的当日涨跌")
        st.dataframe(
            sector_change,
            width="stretch",
            hide_index=True,
            column_config={
                "板块": st.column_config.TextColumn("板块", width="medium"),
                "权重(%)": st.column_config.NumberColumn(
                    "权重(%)", format="%.2f", width="small"
                ),
                "今日涨跌(%)": st.column_config.NumberColumn(
                    "今日涨跌(%)", format="%.2f", width="small"
                ),
            },
        )

    st.divider()

    def _prepare(structured: bool):
        """主线程预取日线：带 st.cache_data 的函数不能在线程里调。"""
        if not structured:
            return None
        codes = tuple(sorted({
            str(code).strip()
            for code in df["代码"].tolist()
            if pd.notna(code) and str(code).strip()
        }))
        with st.spinner("正在计算持仓的 PA 结构…"):
            return load_pa_bars(codes) if codes else {}

    def _compute(structured: bool, bars_by_code) -> tuple:
        use_llm = cfg["engine_choice"] == "自动（优先大模型）" and bool(cfg["api_key"])
        notice = ""
        if structured:
            try:
                holdings = pf_diag.build_holdings(
                    df, summary.get("weights"), bars_by_code or {}
                )
                stats = pf_diag.build_stats(summary)
                llm = (
                    llm_router.build_router(cfg["base_url"], cfg["api_key"], cfg["model"])
                    if use_llm else None
                )
                res = pf_diag.run_portfolio_two_stage(
                    holdings, stats, llm=llm, market_context=regime_ctx
                )
                source = str(res["diagnosis"].get("_source") or "")
                if use_llm and source == "llm":
                    engine = f"大模型 · {cfg['model']} · 结构化组合诊断"
                elif use_llm:
                    engine = "本地规则引擎 · 结构化组合诊断（大模型诊断失败，已降级）"
                    reason = "；".join(
                        str(x) for x in (res["diagnosis"].get("_fallback_reason") or [])[:2]
                    )
                    notice = "大模型诊断未通过校验，已降级为本地规则"
                    if reason:
                        notice += "：" + reason
                else:
                    engine = "本地规则引擎 · 结构化组合诊断"
                return res["markdown"], engine, notice, res["decision"]
            except Exception as exc:  # noqa: BLE001 - 结构化失败不能让整页白屏
                return (
                    local_portfolio_analysis(df, summary, scans, today_ops),
                    "本地规则引擎（结构化诊断失败，已降级）",
                    "结构化组合诊断失败，已降级：" + _human_error(exc),
                    None,
                )

        context = build_portfolio_context(df, summary, scans, today_ops)
        prompt = (
            "请基于以下持仓组合数据，输出一份组合结构与风险诊断报告，包含：\n"
            "## 一、组合结构\n## 二、集中度与风格暴露\n## 三、盈亏结构\n"
            "## 四、持仓技术面\n## 五、今日操作复盘与是否买回\n"
            "## 六、风险清单与观察点\n\n"
            "不要编造数据，不要给出确定性买卖指令，结尾注明不构成投资建议。\n\n"
            + context
        )
        if use_llm:
            try:
                report = call_llm(
                    cfg["api_key"], cfg["base_url"], cfg["model"], prompt,
                    system_prompt=PORTFOLIO_SYSTEM_PROMPT,
                )
                return report, f"大模型 · {cfg['model']}", notice, None
            except Exception as exc:  # noqa: BLE001
                return (
                    local_portfolio_analysis(df, summary, scans, today_ops),
                    "本地规则引擎（降级）",
                    "大模型调用失败，已降级：" + _human_error(exc),
                    None,
                )
        return local_portfolio_analysis(df, summary, scans, today_ops), "本地规则引擎", notice, None

    render_report_panel(
        ReportSpec(
            key="portfolio",
            title="🤖 AI 组合诊断",
            caption="只发送持仓权重、盈亏比例、板块分布和技术指标；不发送账号、姓名、数量和绝对金额。",
            run_label="让 AI 诊断组合",
            stale_key=lambda structured: (
                f"{PORTFOLIO_CSV.stat().st_mtime if PORTFOLIO_CSV.exists() else 0}"
                f"|{cfg['engine_choice']}|{'pa' if structured else 'free'}"
            ),
            compute=_compute,
            prepare=_prepare,
            download_name=f"portfolio_{datetime.now().strftime('%Y%m%d')}_诊断.md",
            engine_hint=(
                "当前为「仅本地规则」模式。"
                if cfg["engine_choice"] == "仅本地规则"
                else (f"当前将调用大模型：{cfg['model']}。" if cfg["api_key"]
                      else "未配置 API Key，将使用本地规则引擎。")
            ),
            structured_label="结构化两阶段诊断（PA）",
            structured_help=(
                "逐只算 PA 结构（周期 / Always-In / 回撤 / 突破 / 2×ATR），组合层用确定性闸门定调；"
                "模型只输出受约束的诊断 JSON，不产出仓位与价格，最多调用 1 次。"
            ),
            structured_default=True,
            gate_title="组合决策闸门链",
        )
    )
