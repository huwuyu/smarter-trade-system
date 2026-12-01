from __future__ import annotations

import html
from typing import Any, Dict, List, Optional, Tuple


import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from plotly.subplots import make_subplots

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

from sts.core.common import _fmt_amount, _fmt_pct, _fmt_price, _human_error, _positive_float, _safe_float, _tone
from sts.core.constants import DOWN_COLOR, LOOKBACK_DEFAULT, MA20_COLOR, MA5_COLOR, UP_COLOR
from sts.core.indicators import calculate_indicators, td_sequential
from sts.data.market import _fetch_intraday_cached, _fetch_intraday_fund_flow, _fetch_quote, _prev_close_before, _resample_history
from sts.data.portfolio_store import _clean_stock_code, load_portfolio, load_trade_log
from sts.services.market import load_market_data
from sts.ui import router
from sts.ui.styles import _metric_card

def build_chart_figure(
    df: pd.DataFrame,
    metrics: Dict[str, Any],
    lookback: int,
    period: str = "日线",
    height: int = 900,
) -> go.Figure:
    """构造 K 线 + 成交量 + MACD 三栏图（纯函数，便于测试与移植）。"""
    chart_df = df.tail(lookback).copy()
    x = chart_df["日期"]
    vertical_spacing = 0.12 if height < 500 else 0.07

    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=vertical_spacing,
        row_heights=[0.52, 0.18, 0.30],
        subplot_titles=(
            "",
            "成交量",
            "MACD(12,26,9)",
        ),
    )

    fig.add_trace(
        go.Candlestick(
            x=x, open=chart_df["开盘"], high=chart_df["最高"],
            low=chart_df["最低"], close=chart_df["收盘"],
            name={"日线": "日K", "周线": "周K", "月线": "月K"}.get(period, "日K"),
            increasing_line_color=UP_COLOR, increasing_fillcolor=UP_COLOR,
            decreasing_line_color=DOWN_COLOR, decreasing_fillcolor=DOWN_COLOR,
        ),
        row=1, col=1,
    )
    # 神奇九转：按截图显示 1~9 计数，高9 在上、低9 在下
    td = td_sequential(chart_df)
    for _, td_row in td[td["TD计数"].astype(int) > 0].iterrows():
        is_high = str(td_row["TD方向"]) == "up"
        count = int(td_row["TD计数"])
        fig.add_trace(
            go.Scatter(
                x=[td_row["日期"]],
                y=[float(td_row["最高"]) * 1.012 if is_high else float(td_row["最低"]) * 0.988],
                mode="text",
                text=[str(count)],
                textposition="top center" if is_high else "bottom center",
                textfont=dict(size=11 if count == 9 else 9, color=UP_COLOR if is_high else DOWN_COLOR),
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1, col=1,
        )
    fig.add_trace(go.Scatter(x=x, y=chart_df["MA5"], name="MA5", line=dict(color=MA5_COLOR, width=1.4)), row=1, col=1)
    fig.add_trace(go.Scatter(x=x, y=chart_df["MA20"], name="MA20", line=dict(color=MA20_COLOR, width=1.4)), row=1, col=1)

    vol_colors = [UP_COLOR if c >= o else DOWN_COLOR for c, o in zip(chart_df["收盘"], chart_df["开盘"])]
    fig.add_trace(
        go.Bar(x=x, y=chart_df["成交量"] / 1e4, name="成交量(万手)", marker_color=vol_colors, opacity=0.65),
        row=2, col=1,
    )

    macd_colors = [UP_COLOR if v >= 0 else DOWN_COLOR for v in chart_df["MACD"].fillna(0)]
    fig.add_trace(go.Bar(x=x, y=chart_df["MACD"], name="MACD 柱", marker_color=macd_colors), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=chart_df["DIF"], name="DIF", line=dict(color=MA5_COLOR, width=1.2)), row=3, col=1)
    fig.add_trace(go.Scatter(x=x, y=chart_df["DEA"], name="DEA", line=dict(color=MA20_COLOR, width=1.2)), row=3, col=1)
    fig.add_hline(y=0, line_dash="dot", line_color="rgba(128,128,128,0.6)", row=3, col=1)

    fig.update_layout(
        template="plotly_white",
        height=height,
        hovermode="x unified",
        dragmode="zoom",
        margin=dict(l=70, r=20, t=80, b=50),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1.0),
        xaxis_rangeslider_visible=False,
        xaxis3=dict(title=dict(text="日期"), tickformat="%Y-%m-%d", nticks=8),
        plot_bgcolor="white",
        paper_bgcolor="white",
    )
    # 隐藏周末留白，让 K 线更紧凑
    date_start = chart_df["日期"].min()
    date_end = chart_df["日期"].max()
    fig.update_xaxes(
        range=[date_start, date_end],
        minallowed=date_start,
        maxallowed=date_end,
        fixedrange=False,
        rangebreaks=[dict(bounds=["sat", "mon"])],
        showgrid=True,
        gridcolor="rgba(128,128,128,0.12)",
        tickfont=dict(size=10),
    )
    fig.update_yaxes(
        showgrid=True,
        gridcolor="rgba(128,128,128,0.12)",
        tickfont=dict(size=10),
        fixedrange=True,
        autorange=True,
    )
    price_low = float(chart_df["最低"].min())
    price_high = float(chart_df["最高"].max())
    price_step = (price_high - price_low) / 4 if price_high > price_low else 0.01
    price_ticks = [price_low + price_step * i for i in range(5)]
    fig.update_yaxes(
        range=[price_low, price_high],
        autorange=False,
        fixedrange=True,
        tickmode="array",
        tickvals=price_ticks,
        ticktext=[f"{value:.2f}" for value in price_ticks],
        row=1,
        col=1,
    )
    volume_values = (chart_df["成交量"] / 1e4).fillna(0)
    fig.update_yaxes(
        range=[0, max(float(volume_values.max()) * 1.1, 1.0)],
        autorange=False,
        fixedrange=True,
        row=2,
        col=1,
    )
    macd_values = pd.concat([
        chart_df["MACD"].fillna(0),
        chart_df["DIF"].fillna(0),
        chart_df["DEA"].fillna(0),
    ])
    macd_low = min(float(macd_values.min()), 0.0)
    macd_high = max(float(macd_values.max()), 0.0)
    macd_pad = max((macd_high - macd_low) * 0.06, 0.01)
    fig.update_yaxes(
        range=[macd_low - macd_pad, macd_high + macd_pad],
        autorange=False,
        fixedrange=True,
        row=3,
        col=1,
    )
    fig.update_yaxes(title_text="价格（元）", row=1, col=1)
    fig.update_yaxes(title_text="万手", row=2, col=1)
    return fig

def _render_autoscale_chart(fig: go.Figure, height: int, min_span_days: int = 7, wheel_zoom: bool = False) -> None:
    """K 线图：X 轴缩放后，按可见区间重算 Y 轴。"""
    payload = fig.to_json().replace("</", "<\\/")
    html = f"""
    <style>
      html, body {{ margin: 0; padding: 0; background: #fff; }}
      #chart {{ width: 100%; height: {height}px; }}
    </style>
    <div id="chart"></div>
    <script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
    <script>
      const fig = {payload};
      const gd = document.getElementById('chart');
      fig.layout.height = {height};
      fig.layout.autosize = true;
      const minSpan = {min_span_days * 86400000};
      let autoTimer = null;
      let wheelTimer = null;
      let wheelZooming = false;
      let lastRangeKey = "";
      const config = {{
        responsive: true,
        scrollZoom: {str(wheel_zoom).lower()},
        displaylogo: false,
        modeBarButtonsToRemove: ['lasso2d', 'select2d']
      }};

      function autoscaleY() {{
        const fullLayout = gd._fullLayout || gd.layout;
        const xr = fullLayout.xaxis && fullLayout.xaxis.range;
        if (!xr || !xr[0] || !xr[1]) return;
        const x0 = new Date(xr[0]).getTime();
        const x1 = new Date(xr[1]).getTime();
        if (!isFinite(x0) || !isFinite(x1)) return;
        const rangeKey = x0 + ":" + x1;
        if (rangeKey === lastRangeKey) return;
        lastRangeKey = rangeKey;

        const full0 = fullLayout.xaxis.minallowed ? new Date(fullLayout.xaxis.minallowed).getTime() : x0;
        const full1 = fullLayout.xaxis.maxallowed ? new Date(fullLayout.xaxis.maxallowed).getTime() : x1;
        if (full1 - full0 > minSpan && x1 - x0 < minSpan) {{
          let center = (x0 + x1) / 2;
          let nx0 = center - minSpan / 2;
          let nx1 = center + minSpan / 2;
          if (nx0 < full0) {{ nx1 += full0 - nx0; nx0 = full0; }}
          if (nx1 > full1) {{ nx0 -= nx1 - full1; nx1 = full1; }}
          Plotly.relayout(gd, {{'xaxis.range': [new Date(nx0).toISOString(), new Date(nx1).toISOString()]}});
          return;
        }}

        function asArray(value) {{
          if (!value) return [];
          return value._inputArray || value;
        }}

        const groups = {{}};
        (gd.data || []).forEach(function(t) {{
          const axis = t.yaxis || 'y';
          if (!groups[axis]) groups[axis] = {{lo: Infinity, hi: -Infinity}};
          const xs = asArray(t.x) || [];
          const lows = t.type === 'candlestick' ? asArray(t.low) : null;
          const highs = t.type === 'candlestick' ? asArray(t.high) : null;
          const ys = t.type === 'candlestick' ? null : asArray(t.y);
          for (let i = 0; i < xs.length; i++) {{
            const time = new Date(xs[i]).getTime();
            if (!(time >= x0 && time <= x1)) continue;
            let values = [];
            if (t.type === 'candlestick') {{
              values = [lows && lows[i], highs && highs[i]];
            }} else if (ys && ys[i] !== null && ys[i] !== undefined) {{
              values = [ys[i]];
            }}
            values.forEach(function(v) {{
              if (v === null || v === undefined || isNaN(v)) return;
              groups[axis].lo = Math.min(groups[axis].lo, v);
              groups[axis].hi = Math.max(groups[axis].hi, v);
            }});
          }}
        }});

        const update = {{}};
        Object.keys(groups).forEach(function(axis) {{
          const g = groups[axis];
          if (!isFinite(g.lo) || !isFinite(g.hi)) return;
          let lo = g.lo;
          let hi = g.hi;
          if (axis === 'y2') {{ lo = 0; hi = hi * 1.1 || 1; }}
          if (axis === 'y3') {{ lo = Math.min(lo, 0); hi = Math.max(hi, 0); }}
          if (hi <= lo) hi = lo + 0.01;
          const step = (hi - lo) / 4;
          const tickvals = [lo, lo + step, lo + step * 2, lo + step * 3, hi];
          const axisKey = axis === 'y' ? 'yaxis' : 'yaxis' + axis.slice(1);
          update[axisKey + '.range'] = [lo, hi];
          update[axisKey + '.tickmode'] = 'array';
          update[axisKey + '.tickvals'] = tickvals;
          update[axisKey + '.ticktext'] = tickvals.map(function(value) {{ return value.toFixed(2); }});
        }});
        if (Object.keys(update).length) Plotly.relayout(gd, update);
      }}

      Plotly.newPlot(gd, fig.data, fig.layout, config).then(function() {{
        autoscaleY();
        gd.addEventListener('wheel', function() {{
          wheelZooming = true;
          if (wheelTimer) clearTimeout(wheelTimer);
          wheelTimer = setTimeout(function() {{
            wheelTimer = null;
            wheelZooming = false;
            autoscaleY();
          }}, 450);
        }}, {{passive: true, capture: true}});
        gd.on('plotly_relayout', function(ev) {{
          if (wheelZooming) return;
          const keys = Object.keys(ev || {{}});
          if (keys.some(function(k) {{
            return k.indexOf('xaxis.range') === 0 || k === 'xaxis.autorange';
          }})) {{
            if (autoTimer) clearTimeout(autoTimer);
            autoTimer = setTimeout(function() {{
              autoTimer = null;
              autoscaleY();
            }}, 250);
          }}
        }});
      }});
    </script>
    """
    components.html(html, height=height + 10, scrolling=False)

def render_chart(
    df: pd.DataFrame, metrics: Dict[str, Any], lookback: int, period: str = "日线"
) -> None:
    fig = build_chart_figure(df, metrics, lookback, period)
    _render_autoscale_chart(
        fig,
        780,
        {"日线": 7, "周线": 28, "月线": 90}.get(period, 7),
        bool(st.session_state.get("kline_wheel_zoom", False)),
    )
    st.caption("默认用鼠标框选区间缩放；勾选侧边栏「K线滚轮缩放」可启用滚轮。")

def _intraday_stats(
    df: pd.DataFrame, metrics: Dict[str, Any], flow: Optional[Dict[str, Any]], days: int
) -> Dict[str, Any]:
    prices = df["价格"].astype(float)
    volumes = df["成交量"].fillna(0).astype(float)
    high = float(prices.max())
    low = float(prices.min())
    last = float(prices.iloc[-1])
    total = float(volumes.sum())
    vwap = float((prices * volumes).sum() / total) if total > 0 else last
    fmt = "%H:%M" if days <= 1 else "%m-%d %H:%M"
    high_time = df.loc[prices.idxmax(), "时间"].strftime(fmt)
    low_time = df.loc[prices.idxmin(), "时间"].strftime(fmt)
    pos = (last - low) / (high - low) * 100 if high > low else 50.0
    return {
        "last": last,
        "high": high,
        "low": low,
        "vwap": vwap,
        "high_time": high_time,
        "low_time": low_time,
        "pos": pos,
        "vol_ratio": _safe_float(metrics.get("volume_ratio")),
        "change_pct": _safe_float(metrics.get("change_pct")),
        "large_total": _safe_float(flow.get("large_total")) if flow else None,
        "main": _safe_float(flow.get("main")) if flow else None,
    }

def evaluate_intraday_signal(stats: Dict[str, Any]) -> Dict[str, Any]:
    score = 0
    reasons: List[str] = []
    price = stats.get("last")
    vwap = stats.get("vwap")
    if price is not None and vwap:
        if price > vwap:
            score += 1
            reasons.append("价在分时均价上方（+1）")
        elif price < vwap:
            score -= 1
            reasons.append("价在分时均价下方（-1）")
    large = stats.get("large_total")
    if large is not None and abs(large) >= 1e7:
        if large > 0:
            score += 1
            reasons.append("大单净流入 " + _fmt_amount(large) + "（+1）")
        else:
            score -= 1
            reasons.append("大单净流出 " + _fmt_amount(abs(large)) + "（-1）")
    vr = stats.get("vol_ratio")
    chg = stats.get("change_pct")
    if vr is not None and vr >= 1.5 and chg is not None:
        if chg > 0:
            score += 1
            reasons.append("放量上涨（+1）")
        elif chg < 0:
            score -= 1
            reasons.append("放量下跌（-1）")
    pos = stats.get("pos")
    if pos is not None:
        if pos >= 85:
            score -= 1
            reasons.append("接近分时高点（-1）")
        elif pos <= 15:
            score += 1
            reasons.append("接近分时低点（+1）")
    if score >= 3:
        signal = "买点信号"
    elif score <= -3:
        signal = "卖点信号"
    elif score >= 1:
        signal = "偏多观察"
    elif score <= -1:
        signal = "偏空观察"
    else:
        signal = "观望"
    return {"signal": signal, "score": score, "reasons": reasons}

def render_intraday_quote_strip(metrics: Dict[str, Any]) -> None:
    high = _fmt_price(metrics.get("high"))
    low = _fmt_price(metrics.get("low"))
    open_price = _fmt_price(metrics.get("open"))
    pe = _fmt_price(metrics.get("pe"), 2)
    volume_ratio = _safe_float(metrics.get("volume_ratio"))
    items = [
        ("高", high, "up"),
        ("低", low, "down"),
        ("开", open_price, "flat"),
        ("市值", str(metrics.get("market_cap") or "—"), "flat"),
        ("流通", str(metrics.get("float_market_cap") or "—"), "flat"),
        ("市盈TTM", pe, "flat"),
        ("量比", _fmt_price(volume_ratio, 2), "up" if (volume_ratio or 0) >= 1.5 else "flat"),
        ("换手", _fmt_pct(metrics.get("turnover"), signed=False), "flat"),
        ("额", _fmt_amount(metrics.get("amount")), "flat"),
    ]
    cells = "".join(
        f'<div class="item"><span class="k">{label}</span>'
        f'<span class="v {tone}">{value}</span></div>'
        for label, value, tone in items
    )
    st.markdown(f'<div class="quote-strip">{cells}</div>', unsafe_allow_html=True)

def render_intraday_panel(
    stats: Dict[str, Any], flow: Optional[Dict[str, Any]], days: int
) -> None:
    vr = stats.get("vol_ratio")
    large = stats.get("large_total")
    vwap = stats.get("vwap")
    diff = (stats["last"] / vwap - 1) * 100 if vwap else None
    cards = [
        _metric_card(
            "量比",
            _fmt_price(vr, 2),
            "≥1.5 放量" if (vr or 0) >= 1.5 else "≤1.5 平量",
            "up" if (vr or 0) >= 1.5 else "flat",
        ),
        _metric_card(
            "大单净量",
            _fmt_amount(large),
            ("主力 " + _fmt_amount(flow.get("main"))) if flow else "资金流不可用",
            _tone(large),
        ),
        _metric_card(
            "分时均价",
            _fmt_price(vwap),
            "偏离 " + _fmt_pct(diff),
            _tone(diff),
        ),
        _metric_card(
            "分时顶底" if days <= 1 else "5日顶底",
            f"{_fmt_price(stats['low'])} ~ {_fmt_price(stats['high'])}",
            f"位置 {stats['pos']:.0f}% · 高 {stats['high_time']} · 低 {stats['low_time']}",
            "flat",
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)

    sig = evaluate_intraday_signal(stats)
    color = {
        "买点信号": "#e5484d",
        "偏多观察": "#e5484d",
        "卖点信号": "#16a34a",
        "偏空观察": "#16a34a",
    }.get(sig["signal"], "#9aa0a6")
    st.markdown(
        f"**🧭 分时买卖点**：<span style='color:{color};font-weight:700;font-size:1.05rem'>"
        f"{html.escape(sig['signal'])}</span>"
        f"　<span style='opacity:.7'>评分 {sig['score']:+d}</span>",
        unsafe_allow_html=True,
    )
    if sig["reasons"]:
        st.caption("；".join(sig["reasons"]))
    st.caption("⚠️ 分时信号由均价、量比、大单净量、分时位置规则判断，仅供参考。")

def _td9_markers(prices: np.ndarray) -> Tuple[List[int], List[int]]:
    """简化版九转序列：连续 9 根低于/高于 4 根前收盘。"""
    buy: List[int] = []
    sell: List[int] = []
    count = 0
    for i in range(4, len(prices)):
        if prices[i] < prices[i - 4]:
            count = count + 1 if count > 0 else 1
        elif prices[i] > prices[i - 4]:
            count = count - 1 if count < 0 else -1
        else:
            count = 0
        if count >= 9 and count % 9 == 0:
            buy.append(i)
        elif count <= -9 and count % 9 == 0:
            sell.append(i)
    return buy, sell


def build_intraday_price_figure(
    df: pd.DataFrame,
    prev_close: Optional[float],
    title: str,
    *,
    pct_base: Optional[float] = None,
) -> go.Figure:
    """分时主图：只画价格/均价/昨收/高低温/九转，副图由调用方单独排列。"""
    frame = df.copy()
    minutes = frame["时间"].dt.hour * 60 + frame["时间"].dt.minute
    frame = frame.loc[
        ((minutes >= 570) & (minutes <= 690)) | ((minutes >= 780) & (minutes <= 900))
    ].reset_index(drop=True)

    def _display(ts: pd.Timestamp) -> float:
        mins = ts.hour * 60 + ts.minute
        value = float(mins - 570) if mins <= 690 else float(120 + (mins - 780))
        return max(0.0, min(240.0, value))

    x = [_display(ts) for ts in frame["时间"]]
    price = frame["价格"].astype(float)
    volume = frame["成交量"].fillna(0).astype(float)
    cum_vol = np.cumsum(volume)
    cum_vol[cum_vol == 0] = np.nan
    vwap = np.cumsum(price * volume) / cum_vol
    base = pct_base or prev_close or float(price.iloc[0])
    pct = (price / base - 1) * 100
    high, low = float(price.max()), float(price.min())
    max_abs = max(abs(float(pct.max())), abs(float(pct.min())), 0.5)

    fig = make_subplots(specs=[[{"secondary_y": True}]])
    color = UP_COLOR if float(price.iloc[-1]) >= base else DOWN_COLOR
    fig.add_trace(go.Scatter(
        x=x, y=price, mode="lines", name="价格",
        line=dict(color=color, width=1.6),
        hovertemplate="%{y:.3f}<extra></extra>", showlegend=False,
    ), secondary_y=False)
    fig.add_trace(go.Scatter(
        x=x, y=vwap, mode="lines", name="均价",
        line=dict(color="#f59e0b", width=1.2), showlegend=False,
    ), secondary_y=False)
    fig.add_trace(go.Scatter(
        x=x, y=pct, mode="lines", opacity=0.0,
        showlegend=False, hoverinfo="skip",
    ), secondary_y=True)
    if prev_close:
        fig.add_hline(y=prev_close, line_dash="dot", line_color="rgba(128,128,128,0.6)", row=1, col=1)
    for label, value, color_text, direction in (
        ("高", high, UP_COLOR, "up"), ("低", low, DOWN_COLOR, "down"),
    ):
        fig.add_annotation(
            x=x[int(price.idxmax() if direction == "up" else price.idxmin())],
            y=value, text=f"{label} {value:.2f}", showarrow=False,
            font=dict(size=10, color=color_text),
            yshift=10 if direction == "up" else -10,
        )
    buy_marks, sell_marks = _td9_markers(price.to_numpy())
    for marks, color_text, direction in ((buy_marks, DOWN_COLOR, "down"), (sell_marks, UP_COLOR, "up")):
        for i in marks:
            fig.add_annotation(
                x=x[i], y=price.iloc[i], text="9", showarrow=False,
                font=dict(size=12, color=color_text),
                bgcolor="rgba(255,255,255,0.8)", bordercolor=color_text, borderwidth=1,
                yshift=-14 if direction == "down" else 14,
            )
    fig.update_xaxes(
        range=[0, 240], tickvals=[0, 30, 60, 90, 120, 150, 180, 210, 240],
        ticktext=["09:30", "10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00"],
        showgrid=False, zeroline=False,
    )
    fig.update_yaxes(title_text="价格（元）", secondary_y=False, side="left")
    fig.update_yaxes(
        title_text="涨跌幅", secondary_y=True, side="right",
        range=[-max_abs * 1.08, max_abs * 1.08],
        tickvals=[-max_abs, 0, max_abs],
        ticktext=[f"-{max_abs:.2f}%", "0", f"+{max_abs:.2f}%"],
    )
    fig.update_layout(
        height=420, margin=dict(l=10, r=56, t=30, b=28),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        title=dict(text=title, x=0.5, font=dict(size=13)),
        showlegend=False,
    )
    return fig


def build_intraday_figure(
    df: pd.DataFrame,
    prev_close: Optional[float],
    title: str,
    days: int,
    height: int = 780,
    flow: Optional[Dict[str, Any]] = None,
    sub_indicator: str = "成交量",
    pct_base: Optional[float] = None,
    volume_ratio: Optional[float] = None,
) -> go.Figure:
    sub_title = {
        "大单净量": "大单净量（元）",
        "资金博弈": "资金博弈（元）",
        "分时顶底": "分时顶底（位置%）",
    }.get(sub_indicator, "成交量（手）")
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.06,
        row_heights=[0.72, 0.28],
        subplot_titles=(title, sub_title),
        specs=[[{"secondary_y": True}], [{}]],
    )
    if not df.empty:
        minutes = df["时间"].dt.hour * 60 + df["时间"].dt.minute
        in_session = ((minutes >= 9 * 60 + 30) & (minutes <= 11 * 60 + 30)) | (
            (minutes >= 13 * 60) & (minutes <= 15 * 60)
        )
        df = df.loc[in_session].reset_index(drop=True)
    times = df["时间"]
    price_series = df["价格"].astype(float)
    time_text = times.dt.strftime("%H:%M" if days <= 1 else "%m-%d %H:%M")

    if days <= 1:
        def _display(ts: pd.Timestamp) -> float:
            mins = ts.hour * 60 + ts.minute
            if mins <= 11 * 60 + 30:
                value = float(mins - (9 * 60 + 30))
            else:
                value = float(120 + (mins - 13 * 60))
            return max(0.0, min(240.0, value))

        x_vals = [_display(ts) for ts in times]
        tickvals = [0, 30, 60, 90, 120, 150, 180, 210, 240]
        ticktext = [
            "09:30", "10:00", "10:30", "11:00", "11:30",
            "13:30", "14:00", "14:30", "15:00",
        ]
        min_allowed, max_allowed = 0.0, 240.0
    else:
        dates = list(dict.fromkeys(times.dt.normalize()))
        day_index = {day: i for i, day in enumerate(dates)}
        x_vals = []
        for ts in times:
            mins = ts.hour * 60 + ts.minute
            intraday = float(mins - (9 * 60 + 30)) if mins <= 11 * 60 + 30 else float(120 + (mins - 13 * 60))
            intraday = max(0.0, min(240.0, intraday))
            x_vals.append(day_index[ts.normalize()] * 240 + intraday)
        tickvals, ticktext = [], []
        for i, day in enumerate(dates):
            tickvals.append(i * 240)
            ticktext.append(f"{day:%m-%d}")
        min_allowed, max_allowed = 0.0, float((len(dates) - 1) * 240 + 240)

    price_values = df["价格"].astype(float).to_numpy()
    volumes = df["成交量"].fillna(0).astype(float).to_numpy()
    pct_values = (
        (price_values / pct_base - 1) * 100
        if pct_base and pct_base > 0
        else np.zeros(len(price_values))
    )
    time_labels = list(time_text)
    if days <= 1:
        group_positions = [list(range(len(df)))]
    else:
        day_values = list(dict.fromkeys(times.dt.normalize().tolist()))
        day_series = times.dt.normalize()
        group_positions = [
            [i for i, value in enumerate(day_series) if value == day]
            for day in day_values
        ]

    last_price = float(df["价格"].iloc[-1])
    color = UP_COLOR if (prev_close is None or last_price >= prev_close) else DOWN_COLOR
    vwap_values = np.full(len(df), np.nan, dtype=float)
    for positions in group_positions:
        prices_part = price_values[positions]
        volumes_part = volumes[positions]
        cum_vol = np.cumsum(volumes_part)
        cum_vol[cum_vol == 0] = np.nan
        vwap_values[positions] = np.cumsum(prices_part * volumes_part) / cum_vol
        fig.add_trace(
            go.Scatter(
                x=[x_vals[i] for i in positions],
                y=prices_part,
                mode="lines",
                name="价格",
                line=dict(color=color, width=1.6),
                showlegend=False,
                customdata=[
                    [time_labels[i], float(price_values[i]), float(pct_values[i])]
                    for i in positions
                ],
                hovertemplate=(
                    "%{customdata[0]}<br>价格 %{customdata[1]:.2f}"
                    "<br>涨跌 %{customdata[2]:+.2f}%<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=[x_vals[i] for i in positions],
                y=vwap_values[positions],
                mode="lines",
                name="分时均价",
                line=dict(color="#f59e0b", width=1.2),
                showlegend=False,
                customdata=[
                    [
                        time_labels[i],
                        float(vwap_values[i]),
                        float((vwap_values[i] / pct_base - 1) * 100)
                        if pct_base and pct_base > 0 and not np.isnan(vwap_values[i])
                        else 0.0,
                    ]
                    for i in positions
                ],
                hovertemplate=(
                    "%{customdata[0]}<br>均价 %{customdata[1]:.2f}"
                    "<br>涨跌 %{customdata[2]:+.2f}%<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )
    hi_pos = int(np.argmax(price_values))
    lo_pos = int(np.argmin(price_values))
    price_span = max(float(price_values.max() - price_values.min()), 0.01)
    label_offset = price_span * 0.075
    nine_offset = price_span * 0.075
    text_gap = price_span * 0.03

    def _offset_label(
        x_value: float,
        base_y: float,
        text: str,
        color_value: str,
        direction: str,
        offset: float,
        size: int = 11,
    ) -> None:
        target_y = base_y + offset if direction == "up" else base_y - offset
        text_y = target_y + text_gap if direction == "up" else target_y - text_gap
        text_x = x_value
        ratio = (x_value - min_allowed) / max(max_allowed - min_allowed, 1.0)
        if ratio <= 0.08:
            text_position = "middle right"
        elif ratio >= 0.92:
            text_position = "middle left"
        else:
            text_position = "middle center"
        fig.add_trace(
            go.Scatter(
                x=[x_value, text_x],
                y=[base_y, target_y],
                mode="lines",
                line=dict(color=color_value, width=1, dash="dash"),
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=[text_x],
                y=[text_y],
                mode="text",
                text=[text],
                textposition=text_position,
                textfont=dict(color=color_value, size=size),
                cliponaxis=False,
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )

    high_direction = "up"
    _offset_label(
        x_vals[hi_pos],
        price_values[hi_pos],
        f"高 {price_values[hi_pos]:.2f}",
        UP_COLOR,
        high_direction,
        label_offset,
    )
    low_direction = "down"
    _offset_label(
        x_vals[lo_pos],
        price_values[lo_pos],
        f"低 {price_values[lo_pos]:.2f}",
        DOWN_COLOR,
        low_direction,
        label_offset,
    )

    buy_marks, sell_marks = _td9_markers(price_values)
    for marks, mark_color, direction in (
        (buy_marks, DOWN_COLOR, "down"),
        (sell_marks, UP_COLOR, "up"),
    ):
        if not marks:
            continue
        line_x: List[Optional[float]] = []
        line_y: List[Optional[float]] = []
        text_x: List[float] = []
        text_y: List[float] = []
        for i in marks:
            base_y = float(price_values[i])
            target_y = base_y - nine_offset if direction == "down" else base_y + nine_offset
            line_x.extend([x_vals[i], x_vals[i], None])
            line_y.extend([base_y, target_y, None])
            text_x.append(x_vals[i])
            text_y.append(target_y + text_gap if direction == "up" else target_y - text_gap)
        fig.add_trace(
            go.Scatter(
                x=line_x,
                y=line_y,
                mode="lines",
                line=dict(color=mark_color, width=0.8, dash="dash"),
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=text_x,
                y=text_y,
                mode="text",
                text=["9"] * len(text_x),
                textposition="middle center",
                textfont=dict(color=mark_color, size=10),
                cliponaxis=False,
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
        )

    zero_line = pct_base if pct_base else prev_close
    if zero_line:
        fig.add_hline(
            y=zero_line,
            line_dash="dot",
            line_color="rgba(128,128,128,0.7)",
            row=1,
            col=1,
        )
    used_flow = False
    if sub_indicator == "MACDFS":
        macd_df = pd.DataFrame({"价格": price_values})
        dif_values = np.full(len(df), np.nan, dtype=float)
        dea_values = np.full(len(df), np.nan, dtype=float)
        hist_values = np.full(len(df), np.nan, dtype=float)
        for positions in group_positions:
            prices_part = pd.Series(price_values[positions])
            ema12 = prices_part.ewm(span=12, adjust=False).mean()
            ema26 = prices_part.ewm(span=26, adjust=False).mean()
            dif_part = ema12 - ema26
            dea_part = dif_part.ewm(span=9, adjust=False).mean()
            hist_part = (dif_part - dea_part) * 2
            dif_values[positions] = dif_part.to_numpy()
            dea_values[positions] = dea_part.to_numpy()
            hist_values[positions] = hist_part.to_numpy()
        hist_colors = [UP_COLOR if value >= 0 else DOWN_COLOR for value in hist_values]
        fig.add_trace(
            go.Bar(
                x=x_vals, y=hist_values, name="MACDFS 柱",
                marker_color=hist_colors, opacity=0.55,
                hovertemplate="MACDFS %{y:.4f}<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=x_vals, y=dif_values, mode="lines", name="DIF",
                line=dict(color="#3b82f6", width=1.2),
                hovertemplate="DIF %{y:.4f}<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=x_vals, y=dea_values, mode="lines", name="DEA",
                line=dict(color="#f59e0b", width=1.2),
                hovertemplate="DEA %{y:.4f}<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_hline(y=0, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1)
        used_flow = True
    elif sub_indicator == "量比":
        ratio_value = _safe_float(volume_ratio)
        if ratio_value is not None:
            fig.add_trace(
                go.Scatter(
                    x=x_vals,
                    y=[ratio_value] * len(x_vals),
                    mode="lines",
                    name="量比",
                    line=dict(color="#8b5cf6", width=1.4),
                    hovertemplate="量比 %{y:.2f}<extra></extra>",
                ),
                row=2, col=1,
            )
            fig.add_hline(
                y=1, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1
            )
        used_flow = True
    elif sub_indicator == "成交对比":
        avg_volume = float(volumes[volumes > 0].mean()) if (volumes > 0).any() else 0.0
        if avg_volume > 0:
            ratio_series = volumes / avg_volume
            ratio_colors = [UP_COLOR if value >= 1 else DOWN_COLOR for value in ratio_series]
            fig.add_trace(
                go.Bar(
                    x=x_vals,
                    y=ratio_series,
                    name="成交对比",
                    marker_color=ratio_colors,
                    opacity=0.6,
                    hovertemplate="成交对比 %{y:.2f}倍<extra></extra>",
                ),
                row=2, col=1,
            )
            fig.add_hline(
                y=1, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1
            )
        used_flow = True
    elif sub_indicator in ("大单净量", "资金博弈", "大单金额") and days <= 1 and flow and "series" in flow:
        flow_df = flow["series"]
        flow_x = [_display(ts) for ts in flow_df["时间"]]
        if sub_indicator == "大单金额":
            large_amount = (
                flow_df["大单"].fillna(0).astype(float)
                + flow_df["超大单"].fillna(0).astype(float)
            ) / 1e8
            fig.add_trace(
                go.Scatter(
                    x=flow_x, y=large_amount, mode="lines", name="大单金额",
                    line=dict(color="#e5484d", width=1.4),
                    hovertemplate="大单金额 %{y:.2f}亿<extra></extra>",
                ),
                row=2, col=1,
            )
        elif sub_indicator == "大单净量":
            large_net = flow_df["大单"].fillna(0).astype(float) + flow_df["超大单"].fillna(0).astype(float)
            fig.add_trace(
                go.Scatter(
                    x=flow_x, y=large_net, mode="lines", name="大单净量",
                    line=dict(color="#e5484d", width=1.4),
                    hovertemplate="大单净量 %{y:,.0f}<extra></extra>",
                ),
                row=2, col=1,
            )
        else:
            for col_name, color in [
                ("超大单", "#e5484d"), ("大单", "#f59e0b"),
                ("中单", "#3b82f6"), ("小单", "#16a34a"),
            ]:
                fig.add_trace(
                    go.Scatter(
                        x=flow_x, y=flow_df[col_name].fillna(0).astype(float),
                        mode="lines", name=col_name,
                        line=dict(color=color, width=1.1),
                        hovertemplate=f"{col_name} %{{y:,.0f}}<extra></extra>",
                    ),
                    row=2, col=1,
                )
        fig.add_hline(
            y=0, line_dash="dot", line_color="rgba(128,128,128,0.5)", row=2, col=1
        )
        used_flow = True
    if not used_flow and sub_indicator == "分时顶底":
        running_high = price_series.cummax()
        running_low = price_series.cummin()
        pos = (price_series - running_low) / (running_high - running_low).replace(0, np.nan) * 100
        fig.add_trace(
            go.Scatter(
                x=x_vals, y=pos, mode="lines", name="分时位置",
                line=dict(color="#8b5cf6", width=1.2),
                hovertemplate="位置 %{y:.1f}%<extra></extra>",
            ),
            row=2, col=1,
        )
        fig.add_hline(y=80, line_dash="dot", line_color="rgba(229,72,77,0.5)", row=2, col=1)
        fig.add_hline(y=20, line_dash="dot", line_color="rgba(22,163,74,0.5)", row=2, col=1)
        fig.update_yaxes(range=[0, 100], row=2, col=1)
    elif not used_flow:
        price_list = price_series.tolist()
        vol_colors = []
        for i, price_value in enumerate(price_list):
            if i == 0:
                reference = prev_close if prev_close else price_value
            else:
                reference = price_list[i - 1]
            vol_colors.append(UP_COLOR if price_value >= reference else DOWN_COLOR)
        fig.add_trace(
            go.Bar(
                x=x_vals,
                y=df["成交量"],
                name="成交量",
                marker_color=vol_colors,
                opacity=0.6,
                showlegend=False,
                customdata=[
                    [time_labels[i], float(volumes[i]), float(pct_values[i])]
                    for i in range(len(time_labels))
                ],
                hovertemplate=(
                    "%{customdata[0]}<br>成交量 %{customdata[1]:,.0f}"
                    "<br>涨跌 %{customdata[2]:+.2f}%<extra></extra>"
                ),
            ),
            row=2, col=1,
        )
    fig.update_layout(
        template="plotly_white",
        height=height,
        hovermode="closest",
        hoverdistance=25,
        margin=dict(l=65, r=20, t=70, b=40),
        showlegend=True,
        legend=dict(orientation="h", y=1.12, x=1, xanchor="right", font=dict(size=10)),
        plot_bgcolor="white",
        paper_bgcolor="white",
    )
    fig.update_xaxes(
        type="linear",
        range=[min_allowed, max_allowed],
        minallowed=min_allowed,
        maxallowed=max_allowed,
        showgrid=True,
        gridcolor="rgba(128,128,128,0.12)",
        tickmode="array",
        tickvals=tickvals,
        ticktext=ticktext,
        tickangle=0 if days <= 1 else -30,
    )
    price_series = pd.Series(price_values)
    vwap_series = pd.Series(vwap_values).dropna()
    display_pct: Optional[float] = None
    if pct_base and pct_base > 0:
        max_abs_pct = float(np.nanmax(np.abs(price_values / pct_base - 1)) * 100)
        if not vwap_series.empty:
            max_abs_pct = max(
                max_abs_pct,
                float(np.nanmax(np.abs(vwap_series / pct_base - 1)) * 100),
            )
        max_abs_pct = max(max_abs_pct, 0.01)
        display_pct = max_abs_pct
        axis_pct = max(display_pct * 1.25, display_pct + 0.8)
        fig.update_yaxes(
            range=[
                pct_base * (1 - axis_pct / 100),
                pct_base * (1 + axis_pct / 100),
            ],
            row=1,
            col=1,
        )
    elif not price_series.empty and not vwap_series.empty:
        y_low = float(min(price_series.min(), vwap_series.min()))
        y_high = float(max(price_series.max(), vwap_series.max()))
        pad = max((y_high - y_low) * 0.10, 0.01)
        fig.update_yaxes(range=[y_low - pad, y_high + pad], row=1, col=1)
    fig.update_yaxes(
        showgrid=True, gridcolor="rgba(128,128,128,0.12)", fixedrange=True, row=1, col=1
    )
    fig.update_yaxes(
        showgrid=True, gridcolor="rgba(128,128,128,0.12)", fixedrange=True, row=2, col=1
    )
    fig.update_yaxes(title_text="价格（元）", row=1, col=1)
    if sub_indicator == "MACDFS":
        fig.update_yaxes(title_text="MACDFS", row=2, col=1)
    elif sub_indicator == "量比":
        fig.update_yaxes(title_text="量比", row=2, col=1)
    elif sub_indicator == "成交对比":
        fig.update_yaxes(title_text="倍数", row=2, col=1)
    elif sub_indicator == "大单金额":
        fig.update_yaxes(title_text="亿元", row=2, col=1)
    elif sub_indicator in ("大单净量", "资金博弈") and used_flow:
        fig.update_yaxes(title_text="元", row=2, col=1)
    elif sub_indicator == "分时顶底":
        fig.update_yaxes(title_text="位置%", row=2, col=1)
    else:
        fig.update_yaxes(title_text="手", row=2, col=1)

    if pct_base and display_pct:
        fig.add_trace(
            go.Scatter(
                x=[x_vals[0], x_vals[-1]],
                y=[-axis_pct, axis_pct],
                mode="lines",
                opacity=0,
                showlegend=False,
                hoverinfo="skip",
            ),
            row=1,
            col=1,
            secondary_y=True,
        )
        mid_pct = display_pct / 2
        left_ticks = [
            pct_base * (1 - display_pct / 100),
            pct_base * (1 - mid_pct / 100),
            pct_base,
            pct_base * (1 + mid_pct / 100),
            pct_base * (1 + display_pct / 100),
        ]
        fig.update_yaxes(
            tickmode="array",
            tickvals=left_ticks,
            ticktext=[f"{value:.2f}" for value in left_ticks],
            range=[
                pct_base * (1 - axis_pct / 100),
                pct_base * (1 + axis_pct / 100),
            ],
            row=1,
            col=1,
        )
        fig.update_yaxes(
            title_text="涨跌幅",
            tickmode="array",
            tickvals=[-display_pct, -mid_pct, 0, mid_pct, display_pct],
            ticktext=[
                f"-{display_pct:.1f}%",
                f"-{mid_pct:.1f}%",
                "0%",
                f"+{mid_pct:.1f}%",
                f"+{display_pct:.1f}%",
            ],
            range=[-axis_pct, axis_pct],
            showgrid=False,
            showline=True,
            linewidth=1,
            linecolor="rgba(128,128,128,0.6)",
            tickfont=dict(size=9),
            fixedrange=True,
            zeroline=False,
            automargin=True,
            secondary_y=True,
            row=1,
            col=1,
        )
        fig.update_layout(margin=dict(l=65, r=90, t=70, b=40))
    return fig

def _lookback_for_period(period: str, base: int) -> int:
    """周线/月线需要更长的历史数据。"""
    if period == "周线":
        return max(base, 250)
    if period == "月线":
        return max(base, 750)
    return base

def render_bulk_charts(
    period: str = "1日",
    lookback: int = LOOKBACK_DEFAULT,
    adjust: str = "qfq",
    mode: str = "watchlist",
    kind: str = "all",
    view: str = "both",
) -> None:
    if mode not in ("holdings", "watchlist"):
        return
    if kind not in ("all", "stock", "etf", "offfund"):
        kind = "all"
    if view not in ("both", "list", "charts"):
        view = "both"
    df, _ = load_portfolio()
    if df.empty:
        st.info("暂无持仓或自选。")
        return
    if mode == "holdings":
        subset = df[~df["自选"].fillna(False)] if "自选" in df.columns else df
        title = "全部持仓"
    else:
        subset = df[df["自选"].fillna(False)] if "自选" in df.columns else df.iloc[0:0]
        title = "全部自选"
    if "资产类型" in subset.columns:
        subset = subset[subset["资产类型"].astype(str) != "场外基金"]
    if subset.empty:
        st.info(f"暂无{title}股票/场内基金数据。")
        return
    if kind == "offfund":
        st.info("场外基金用净值估值，不提供 K 线；请在基金列表里查看。")
        return
    if kind in ("stock", "etf"):
        codes = subset["代码"].astype(str).str.zfill(6)
        is_etf = codes.str.startswith(("5", "1"))
        subset = subset[is_etf] if kind == "etf" else subset[~is_etf]
        if subset.empty:
            st.info(f"暂无{title}{'ETF' if kind == 'etf' else '股票'}数据。")
            return

    if mode == "holdings":
        today_log = load_trade_log()
        if not today_log.empty:
            today_log = today_log[
                today_log["日期"].dt.normalize() == pd.Timestamp.now().normalize()
            ]
        if not today_log.empty:
            ops = "、".join(
                f"{row['名称']} {row['方向']}@{float(row['价格']):.3f}"
                for _, row in today_log.iterrows()
            )
            total_pnl = float(today_log["实现盈亏"].fillna(0).sum())
            st.caption(f"今日操作：{ops}；合计实现盈亏 {total_pnl:+,.2f}")

    stat_rows: List[Dict[str, Any]] = []
    for _, row in subset.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        quote = _fetch_quote(code)
        data = quote.get("data", {}) if quote.get("ok") else {}

        def _yi(key: str) -> Optional[float]:
            value = _safe_float(data.get(key))
            return round(value / 1e8, 2) if value is not None else None

        stat_rows.append({
            "名称": str(row.get("名称") or code),
            "代码": code,
            "最新": _safe_float(data.get("最新")),
            "涨跌%": _safe_float(data.get("涨幅")),
            "高": _safe_float(data.get("最高")),
            "低": _safe_float(data.get("最低")),
            "开": _safe_float(data.get("今开")),
            "市值(亿)": _yi("总市值"),
            "流通(亿)": _yi("流通市值"),
            "市盈": _safe_float(data.get("市盈率")),
            "量比": _safe_float(data.get("量比")),
            "换手%": _safe_float(data.get("换手")),
            "额(亿)": _yi("金额"),
        })
    if stat_rows and view in ("both", "list"):
        st.markdown(f"**{title} · 盘口数据**")
        st.dataframe(
            pd.DataFrame(stat_rows),
            width="stretch",
            height=40 + 35 * len(stat_rows),
            row_height=35,
            hide_index=True,
            column_config={
                "名称": st.column_config.TextColumn("名称", width="medium"),
                "代码": st.column_config.TextColumn("代码", width="small"),
                "最新": st.column_config.NumberColumn("最新", format="%.2f", width="small"),
                "涨跌%": st.column_config.NumberColumn("涨跌%", format="%.2f", width="small"),
                "高": st.column_config.NumberColumn("高", format="%.2f", width="small"),
                "低": st.column_config.NumberColumn("低", format="%.2f", width="small"),
                "开": st.column_config.NumberColumn("开", format="%.2f", width="small"),
                "市值(亿)": st.column_config.NumberColumn("市值(亿)", format="%.2f", width="small"),
                "流通(亿)": st.column_config.NumberColumn("流通(亿)", format="%.2f", width="small"),
                "市盈": st.column_config.NumberColumn("市盈", format="%.2f", width="small"),
                "量比": st.column_config.NumberColumn("量比", format="%.2f", width="small"),
                "换手%": st.column_config.NumberColumn("换手%", format="%.2f", width="small"),
                "额(亿)": st.column_config.NumberColumn("额(亿)", format="%.2f", width="small"),
            },
        )

    if view == "list":
        return

    st.markdown(f"**{title} · {period}**")
    for _, row in subset.iterrows():
        code = _clean_stock_code(row.get("代码"))
        name = str(row.get("名称") or code)
        if not code:
            continue
        if period in ("1日", "5日"):
            days = 1 if period == "1日" else 5
            intra = _fetch_intraday_cached(code, days)
            if intra.empty:
                st.warning(f"{name}（{code}）分时不可用")
                continue
            quote = _fetch_quote(code)
            quote_data = quote.get("data", {}) if quote.get("ok") else {}
            prev_close = _safe_float(quote_data.get("昨收"))
            last = float(intra["价格"].iloc[-1])
            chg = (last / prev_close - 1) * 100 if prev_close else None
            if days == 1:
                pct_base = _positive_float(quote_data.get("昨收")) or float(
                    intra["价格"].iloc[0]
                )
            else:
                first_day = intra["时间"].iloc[0].normalize().date()
                pct_base = _prev_close_before(code, first_day, adjust) or float(
                    intra["价格"].iloc[0]
                )
            st.markdown(
                f"<div style='text-align:center;font-size:0.85rem;opacity:0.75;"
                f"margin:0.2rem 0 0.35rem 0;'>{html.escape(name)}（{code}）　"
                f"{_fmt_price(last)}　{_fmt_pct(chg)}</div>",
                unsafe_allow_html=True,
            )
            fig = build_intraday_figure(
                intra, prev_close, "", days, height=480, pct_base=pct_base
            )
            fig.update_xaxes(fixedrange=True)
            st.plotly_chart(
                fig,
                width="stretch",
                config={"displaylogo": False, "scrollZoom": False},
                key=f"bulk_{code}",
            )
        else:
            try:
                metrics_i, daily_i, _ = load_market_data(
                    code, _lookback_for_period(period, lookback), adjust
                )
            except Exception as exc:  # noqa: BLE001
                st.warning(f"{name}（{code}）K线不可用：{_human_error(exc)}")
                continue
            chart_i = daily_i
            if period in ("周线", "月线"):
                chart_i = calculate_indicators(_resample_history(daily_i, period))
            bulk_lookback = lookback
            if period == "周线":
                bulk_lookback = max(40, lookback // 3)
            elif period == "月线":
                bulk_lookback = max(24, lookback // 6)
            st.markdown(
                f"<div style='text-align:center;font-size:0.85rem;opacity:0.75;"
                f"margin:0.2rem 0 0.35rem 0;'>{html.escape(name)}（{code}）　"
                f"{_fmt_price(metrics_i.get('price'))}　"
                f"{_fmt_pct(metrics_i.get('change_pct'))}</div>",
                unsafe_allow_html=True,
            )
            fig = build_chart_figure(
                chart_i, metrics_i, bulk_lookback, period, height=620
            )
            if st.session_state.get("bulk_k_autoscale"):
                _render_autoscale_chart(
                    fig,
                    620,
                    {"日线": 7, "周线": 28, "月线": 90}.get(period, 7),
                    bool(st.session_state.get("kline_wheel_zoom", False)),
                )
            else:
                st.plotly_chart(
                    fig,
                    width="stretch",
                    config={
                        "displaylogo": False,
                        "scrollZoom": bool(st.session_state.get("kline_wheel_zoom", False)),
                    },
                    key=f"bulk_k_{code}",
                )


def _mini_stats_html(row: pd.Series, metrics: Dict[str, Any], price: float, change: float) -> str:
    """迷你卡片顶部：持仓看盈亏/持仓/成本现价；自选看最新/涨跌。"""
    qty = _safe_float(row.get("持仓数量")) or 0.0
    cost = _safe_float(row.get("成本价")) or 0.0
    if qty > 0:
        pnl = _safe_float(row.get("浮动盈亏")) or 0.0
        pnl_pct = _safe_float(row.get("盈亏比例")) or 0.0
        cls = "up" if pnl >= 0 else "down"
        return (
            f'<div style="display:flex;gap:14px;flex-wrap:wrap;font-size:0.78rem;line-height:1.5;">'
            f'<span>盈亏 <b class="{cls}">{pnl:+,.2f}（{pnl_pct:+.2f}%）</b></span>'
            f'<span>持仓 <b>{qty:,.0f}</b></span>'
            f'<span>成本/现价 <b>{cost:.3f} / {price:.3f}</b></span>'
            f'</div>'
        )
    cls = "up" if change >= 0 else "down"
    return (
        f'<div style="display:flex;gap:14px;flex-wrap:wrap;font-size:0.78rem;line-height:1.5;">'
        f'<span>最新 <b>{price:.3f}</b></span>'
        f'<span>当日 <b class="{cls}">{change:+.2f}%</b></span>'
        f'</div>'
    )


def _add_mini_trade_markers(fig: go.Figure, trades: pd.DataFrame, *, daily: bool) -> None:
    """把带时间/日期的交易标到主图上；分时只标当天有时间的记录。"""
    if trades is None or trades.empty:
        return
    today = pd.Timestamp.now().normalize()
    for _, trade in trades.iterrows():
        marker = "B" if str(trade.get("方向")) == "买入" else "S"
        price = _positive_float(trade.get("价格"))
        if not price:
            continue
        try:
            if daily:
                x = trade["日期"]
                if pd.isna(x):
                    continue
            else:
                if pd.isna(trade.get("日期")) or pd.Timestamp(trade["日期"]).normalize() != today:
                    continue
                time_text = str(trade.get("时间") or "").strip()
                if not time_text:
                    continue
                hh, mm = time_text.split(":")[:2]
                mins = int(hh) * 60 + int(mm)
                if mins <= 690:
                    x = float(max(0, min(120, mins - 570)))
                else:
                    x = float(max(120, min(240, 120 + mins - 780)))
            fig.add_trace(go.Scatter(
                x=[x], y=[price], mode="markers+text", text=[marker],
                textposition="top center",
                marker=dict(size=11, color=UP_COLOR if marker == "B" else "#3b82f6"),
                textfont=dict(size=9, color="#111827"),
                showlegend=False, hoverinfo="skip",
            ), row=1, col=1)
        except Exception:  # noqa: BLE001
            continue


def render_mini_cards(df: pd.DataFrame, *, key_prefix: str = "mini") -> None:
    """上下排列的完整分时图；底部切换日线，和详情页大图同一套绘制逻辑。"""
    if df is None or df.empty:
        st.info("暂无可显示的股票/场内基金。")
        return
    subset = df[df["资产类型"].astype(str) != "场外基金"] if "资产类型" in df.columns else df
    if subset.empty:
        st.info("暂无可显示的股票/场内基金。")
        return
    all_trades = load_trade_log()
    for _, row in subset.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        name = str(row.get("名称") or code)
        with st.container(border=True):
            try:
                metrics, daily, _ = load_market_data(code, 80, "qfq")
                price = _positive_float(metrics.get("price")) or 0.0
                change = _safe_float(metrics.get("change_pct")) or 0.0
                if st.button(f"{name} {code}", key=f"{key_prefix}_open_{code}", width="stretch"):
                    router.go("chart", symbol=code)
                st.markdown(_mini_stats_html(row, metrics, price, change), unsafe_allow_html=True)
                mode_key = f"{key_prefix}_mode_{code}"
                show_daily = bool(st.session_state.get(mode_key, False))
                trades = all_trades[
                    all_trades["代码"].astype(str).str.zfill(6) == code
                ] if not all_trades.empty else all_trades
                if show_daily:
                    fig = build_chart_figure(daily, metrics, 60, "日线", height=700)
                    _add_mini_trade_markers(fig, trades, daily=True)
                else:
                    intra = _fetch_intraday_cached(code, 1)
                    if intra.empty:
                        st.caption("分时不可用")
                        continue
                    prev_close = _positive_float(metrics.get("prev_close")) or float(intra["价格"].iloc[0])
                    fig = build_intraday_figure(
                        intra, prev_close, f"{name}（{code}）1日分时", 1,
                        height=700, pct_base=prev_close,
                    )
                    _add_mini_trade_markers(fig, trades, daily=False)
                cost_text = ""
                if (_safe_float(row.get("持仓数量")) or 0) > 0:
                    cost_text = f'均价 {(_safe_float(row.get("成本价")) or 0):.3f} · '
                cls = "up" if change >= 0 else "down"
                st.markdown(
                    f'<div style="font-size:0.78rem;color:#6b7280;margin:0 0 2px 0;">'
                    f'{cost_text}最新 {price:.3f} · '
                    f'<span class="{cls}">{change:+.2f}%</span></div>',
                    unsafe_allow_html=True,
                )
                st.plotly_chart(fig, width="stretch", config={"displaylogo": False},
                                key=f"{key_prefix}_chart_{code}_{'daily' if show_daily else 'intra'}")
                if st.button("● 日线" if not show_daily else "● 分时", key=f"{key_prefix}_toggle_{code}"):
                    st.session_state[mode_key] = not show_daily
                    st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.caption("迷你图不可用：" + _human_error(exc))


def build_intraday_subfigure(
    df: pd.DataFrame,
    indicator: str,
    *,
    flow: Optional[Dict[str, Any]] = None,
    days: int = 1,
    title: str = "",
) -> go.Figure:
    """单独的副图（用于第 2/3 个分时副图）。"""
    frame = df.copy()
    minutes = frame["时间"].dt.hour * 60 + frame["时间"].dt.minute
    frame = frame.loc[
        ((minutes >= 570) & (minutes <= 690)) | ((minutes >= 780) & (minutes <= 900))
    ].reset_index(drop=True)

    def _display(ts: pd.Timestamp) -> float:
        mins = ts.hour * 60 + ts.minute
        value = float(mins - 570) if mins <= 690 else float(120 + (mins - 780))
        return max(0.0, min(240.0, value))

    x = [_display(ts) for ts in frame["时间"]]
    price = frame["价格"].astype(float)
    volume = frame["成交量"].fillna(0).astype(float)
    fig = go.Figure()
    if indicator == "MACDFS":
        dif = price.ewm(span=12, adjust=False).mean() - price.ewm(span=26, adjust=False).mean()
        dea = dif.ewm(span=9, adjust=False).mean()
        macd = 2 * (dif - dea)
        fig.add_trace(go.Bar(x=x, y=macd, name="MACD", marker_color=[UP_COLOR if v >= 0 else DOWN_COLOR for v in macd]))
        fig.add_trace(go.Scatter(x=x, y=dif, name="DIFF", line=dict(color="#111827", width=1.1)))
        fig.add_trace(go.Scatter(x=x, y=dea, name="DEA", line=dict(color="#d97706", width=1.1)))
        fig.add_hline(y=0, line_dash="dot", line_color="rgba(128,128,128,0.5)")
    elif indicator == "量比":
        avg = float(volume.mean()) if len(volume) else 0.0
        fig.add_trace(go.Scatter(x=x, y=(volume / avg) if avg else volume * 0, name="量比",
                                 line=dict(color="#8b5cf6", width=1.2)))
        fig.add_hline(y=1, line_dash="dot", line_color="rgba(128,128,128,0.5)")
    elif indicator == "成交对比":
        avg = float(volume[volume > 0].mean()) if (volume > 0).any() else 0.0
        fig.add_trace(go.Bar(x=x, y=(volume / avg) if avg else volume * 0, name="成交对比",
                             marker_color=UP_COLOR, opacity=0.6))
        fig.add_hline(y=1, line_dash="dot", line_color="rgba(128,128,128,0.5)")
    elif indicator == "分时顶底":
        high = price.cummax()
        low = price.cummin()
        pos = (price - low) / (high - low).replace(0, np.nan) * 100
        fig.add_trace(go.Scatter(x=x, y=pos, name="位置%", line=dict(color="#8b5cf6", width=1.2)))
        fig.add_hline(y=50, line_dash="dot", line_color="rgba(128,128,128,0.5)")
    elif indicator in ("大单净量", "资金博弈", "大单金额") and flow and "series" in flow:
        fd = flow["series"]
        fx = [_display(ts) for ts in fd["时间"]]
        if indicator == "大单金额":
            y = (fd["大单"].fillna(0).astype(float) + fd["超大单"].fillna(0).astype(float)) / 1e8
            fig.add_trace(go.Scatter(x=fx, y=y, name="大单金额", line=dict(color=UP_COLOR, width=1.2)))
        elif indicator == "大单净量":
            y = fd["大单"].fillna(0).astype(float) + fd["超大单"].fillna(0).astype(float)
            fig.add_trace(go.Scatter(x=fx, y=y, name="大单净量", line=dict(color=UP_COLOR, width=1.2)))
        else:
            for col_name, color in (("超大单", UP_COLOR), ("大单", "#f59e0b"), ("中单", "#3b82f6"), ("小单", DOWN_COLOR)):
                fig.add_trace(go.Scatter(x=fx, y=fd[col_name].fillna(0).astype(float), name=col_name,
                                         line=dict(color=color, width=1.0)))
        fig.add_hline(y=0, line_dash="dot", line_color="rgba(128,128,128,0.5)")
    else:
        prev = price.shift(1).fillna(price)
        fig.add_trace(go.Bar(
            x=x, y=volume, name="成交量",
            marker_color=[UP_COLOR if p >= q else DOWN_COLOR for p, q in zip(price, prev)],
        ))
    fig.update_layout(
        height=170, margin=dict(l=6, r=46, t=24 if title else 6, b=16),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        title=dict(text=title, x=0.01, font=dict(size=11)) if title else None,
        showlegend=False, bargap=0.15,
        xaxis=dict(range=[0, 240], showgrid=False, tickvals=[0, 120, 240],
                   ticktext=["09:30", "11:30", "15:00"] if days <= 1 else []),
        yaxis=dict(showgrid=True, gridcolor="rgba(128,128,128,0.12)", side="right"),
    )
    return fig


_PERIOD_TABS = {"分时": "1日", "日K": "日线", "周K": "周线", "月K": "月线", "五日": "5日"}


def render_period_chart(
    symbol: str,
    metrics: Dict[str, Any],
    daily_df: pd.DataFrame,
    period: str,
    lookback: int,
) -> None:
    """周期切换在图表上方；分时副图控制在图表下方，最多 3 个。"""
    fallback = st.session_state.pop("_chart_period_fallback", None)
    if fallback in _PERIOD_TABS:
        st.session_state["chart_period_tab"] = fallback
    current_label = str(st.session_state.get("chart_period_tab", "分时"))
    if current_label not in _PERIOD_TABS:
        current_label = "分时"
    label = st.segmented_control(
        "图表周期",
        list(_PERIOD_TABS),
        default=current_label,
        key="chart_period_tab",
        label_visibility="collapsed",
    )
    label = label or current_label
    period = _PERIOD_TABS.get(label, "1日")

    if period in ("1日", "5日"):
        days = 1 if period == "1日" else 5
        intra = _fetch_intraday_cached(symbol, days)
        if intra.empty:
            st.session_state["_chart_period_fallback"] = "日K"
            st.session_state["_chart_period_notice"] = "分时数据暂不可用，已自动切换到日线。"
            st.rerun()
        flow = _fetch_intraday_fund_flow(symbol)
        options = ["成交量", "MACDFS", "量比", "成交对比", "分时顶底"]
        if days == 1 and flow:
            options += ["资金博弈", "大单净量", "大单金额"]
        stats = _intraday_stats(intra, metrics, flow, days)
        render_intraday_quote_strip(metrics)
        render_intraday_panel(stats, flow, days)
        pct_base: Optional[float]
        if days == 1:
            pct_base = _positive_float(metrics.get("prev_close")) or float(
                intra["价格"].iloc[0]
            )
        else:
            first_day = intra["时间"].iloc[0].normalize().date()
            previous_days = daily_df[daily_df["日期"].dt.date < first_day]
            pct_base = (
                _positive_float(previous_days.iloc[-1]["收盘"])
                if not previous_days.empty
                else None
            ) or _positive_float(metrics.get("prev_close")) or float(
                intra["价格"].iloc[0]
            )
        price_fig = build_intraday_price_figure(
            intra,
            metrics.get("prev_close"),
            f"{metrics.get('name', symbol)}（{symbol}）{label}分时",
            pct_base=pct_base,
        )
        price_fig.update_xaxes(fixedrange=True)
        st.plotly_chart(
            price_fig, width="stretch",
            config={"displaylogo": False, "scrollZoom": False},
            key=f"intra_price_{days}",
        )

        # 三个副图固定在主图下方；选项在副图上方，选择写入 session_state 记住
        st.markdown("##### 分时副图（3 个）")
        c1, c2, c3 = st.columns(3)
        defaults = ("成交量", "MACDFS", "量比")
        selected = []
        for idx, (col, default) in enumerate(zip((c1, c2, c3), defaults), start=1):
            key = f"intra_sub_{idx}_{days}"
            value = str(st.session_state.get(key, default))
            if value not in options:
                value = default
            selected.append(col.selectbox(
                f"副图 {idx}", options, index=options.index(value), key=key,
            ))
        for idx, sub in enumerate(selected, start=1):
            st.plotly_chart(
                build_intraday_subfigure(
                    intra, sub, flow=flow, days=days,
                    title=f"副图 {idx} · {sub}",
                ),
                width="stretch",
                config={"displaylogo": False, "scrollZoom": False},
                key=f"intra_sub_chart_{days}_{idx}",
            )
        base_note = "昨日收盘" if days == 1 else "5日窗口前收"
        st.caption(f"橙线为分时均价，灰虚线为昨收；右轴 0% = {base_note}。")
        return

    chart_df = _resample_history(daily_df, period)
    chart_df = calculate_indicators(chart_df)
    if period == "周线":
        lookback = max(40, lookback // 3)
    elif period == "月线":
        lookback = max(24, lookback // 6)
    render_chart(chart_df, metrics, lookback, period)
