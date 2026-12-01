from __future__ import annotations

import html
from typing import Any, Dict, List, Tuple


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

from sts.core.common import _fmt_pct, _fmt_price, _safe_float, _tone
from sts.strategy.daily import evaluate_trade_signal
from sts.ui.styles import _metric_card

def render_signals(signals: List[Tuple[str, str]]) -> None:
    chips = "".join(f'<span class="chip {tone}">{html.escape(label)}</span>' for label, tone in signals)
    st.markdown(f'<div class="chips">{chips}</div>', unsafe_allow_html=True)

def render_indicator_cards(metrics: Dict[str, Any]) -> None:
    rsi = _safe_float(metrics.get("rsi14"))
    if rsi is None:
        rsi_zone = "—"
    elif rsi >= 70:
        rsi_zone = "超买区"
    elif rsi <= 30:
        rsi_zone = "超卖区"
    else:
        rsi_zone = "中性区"
    cards = [
        _metric_card(
            "MA5",
            _fmt_price(metrics["ma5"]),
            "偏离 " + _fmt_pct(metrics["price_vs_ma5"]),
            _tone(metrics["price_vs_ma5"]),
        ),
        _metric_card(
            "MA20",
            _fmt_price(metrics["ma20"]),
            "偏离 " + _fmt_pct(metrics["price_vs_ma20"]),
            _tone(metrics["price_vs_ma20"]),
        ),
        _metric_card(
            "MACD 柱",
            _fmt_price(metrics["macd"], 3),
            f"DIF {_fmt_price(metrics['dif'], 3)} · DEA {_fmt_price(metrics['dea'], 3)}",
            _tone(metrics["macd"]),
        ),
        _metric_card(
            "RSI14",
            _fmt_price(metrics["rsi14"], 1),
            rsi_zone,
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)

def ve_trend_down(v2: Dict[str, Any]) -> bool:
    return any("中长期下降" in str(x) for x in (v2.get("vetoes") or []))

def render_trade_signal(metrics: Dict[str, Any]) -> None:
    sig = evaluate_trade_signal(
        metrics.get("price"),
        metrics.get("ma5"),
        metrics.get("ma20"),
        metrics.get("dif"),
        metrics.get("dea"),
        metrics.get("macd"),
        metrics.get("rsi14"),
        metrics.get("change_pct"),
        metrics.get("volume_ratio"),
        metrics.get("high20"),
        metrics.get("low20"),
    )
    v2 = metrics.get("v2") or {}
    color_map = {
        "买点信号": "#e5484d",
        "偏多观察": "#e5484d",
        "卖点信号": "#16a34a",
        "偏空观察": "#16a34a",
    }

    if v2:
        final_signal = v2.get("signal") or sig["signal"]
        color = color_map.get(final_signal, "#9aa0a6")
        extras = [f"基准 {sig['score']:+d}"]
        if v2.get("position"):
            extras.append(f"建议仓位 {v2['position'] * 100:.1f}%（占总资金）")
        if v2.get("stop_loss"):
            extras.append(f"止损 {v2['stop_loss']:.3f}")
        if v2.get("strength") is not None:
            extras.append(f"信号分 {v2['strength']}")
        if not v2.get("stop_loss") and v2.get("defensive_stop"):
            extras.append(f"防守位 {v2['defensive_stop']:.3f}（-{v2['defensive_pct']}%）")
        if v2.get("vol20") and v2.get("vol_scale") not in (None, 1.0):
            extras.append(f"波动率 {v2['vol20']:.0f}% → 仓位×{v2['vol_scale']:.2f}")
        st.markdown(
            f"**🧭 本地买卖点**：<span style='color:{color};font-weight:700;font-size:1.05rem'>"
            f"{html.escape(str(final_signal))}</span>"
            f"　<span style='opacity:.7'>{' · '.join(extras)}</span>",
            unsafe_allow_html=True,
        )
        regime_text = {
            "risk_on": "🟢 指数偏强，可正常做多",
            "neutral": "🟡 指数震荡，买点需更强信号",
            "risk_off": "🔴 指数走弱，买点降级、仓位压到 20% 内",
            "unknown": "⚪ 指数数据不可用",
        }.get(str(v2.get("regime")), "")
        if v2.get("regime") in ("risk_off", "neutral"):
            regime_text += "；中长期趋势：MA60 " + (
                "下行（禁止开新仓）" if ve_trend_down(v2) else "未确认"
            )
        if regime_text:
            st.caption(f"市场状态：{regime_text}")
        hist = v2.get("history")
        if hist:
            st.caption(
                f"同类分数历史（{('市场 ' + str(hist['regime'])) if hist.get('regime') else '全样本'}，"
                f"n={hist.get('n')}）："
                f"次日胜率 {hist.get('hit_rate')}% · 平均 {hist.get('avg_fwd'):+.2f}%"
            )
        if v2.get("invalidate"):
            st.caption(f"失效条件：{v2['invalidate']}")
        mr = metrics.get("mr") or {}
        if mr.get("signal") in ("买点信号", "卖点信号"):
            st.caption(
                f"🔄 均值回归（反转市用）：{mr['signal']}"
                f" · 止损 {mr.get('stop')} · 最多持有 {mr.get('time_stop')} 天"
            )
        if v2.get("vetoes"):
            if int(v2.get("score") or 0) > 0:
                st.warning("⛔ 买点熔断/否决：\n\n" + "\n".join(f"- {v}" for v in v2["vetoes"]))
            else:
                st.caption("⛔ 风险提示：" + "；".join(v2["vetoes"]))
        for warn in v2.get("warnings") or []:
            st.caption("⚠️ " + warn)
        if v2.get("reasons"):
            st.caption("；".join(v2["reasons"]))
        st.caption(
            "⚠️ v2 = 原规则 + 市场状态 / 跌停熔断 / 公告事件 / 相对强度门控；"
            "仓位按「单笔风险 1% ÷ 止损距离」估算，信号分是强度刻度而非概率；"
            "仅为规则输出，不构成投资建议。"
        )
        return

    color = color_map.get(sig["signal"], "#9aa0a6")
    st.markdown(
        f"**🧭 本地买卖点**：<span style='color:{color};font-weight:700;font-size:1.05rem'>"
        f"{html.escape(sig['signal'])}</span>"
        f"　<span style='opacity:.7'>评分 {sig['score']:+d}</span>",
        unsafe_allow_html=True,
    )
    if sig["reasons"]:
        st.caption("；".join(sig["reasons"]))
    st.caption("⚠️ 由 MA / MACD / RSI / 量能规则本地判断，仅供参考，不构成投资建议。")
