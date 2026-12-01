from __future__ import annotations

import html
from typing import Any, Dict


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

from sts.core.common import _fmt_amount, _fmt_pct, _fmt_price, _fmt_volume, _tone

def inject_css() -> None:
    st.markdown(
        """
        <style>
        .block-container {padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1400px;}
        [data-testid="stAppDeployButton"] {display: none !important;}
        .metrics-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 0.7rem;
            margin: 0.4rem 0 0.8rem 0;
        }
        .metric-card {
            border: 1px solid rgba(128,128,128,0.22);
            border-radius: 12px;
            padding: 0.7rem 0.85rem;
            background: rgba(128,128,128,0.05);
            min-height: 86px;
            display: flex;
            flex-direction: column;
            justify-content: center;
        }
        .quote-strip {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(105px, 1fr));
            gap: 0.2rem 0.9rem;
            margin: 0.2rem 0 0.6rem 0;
            font-size: 0.8rem;
        }
        .quote-strip .item {
            display: flex; justify-content: space-between; gap: 0.35rem;
            border-bottom: 1px solid rgba(128,128,128,0.12);
            padding: 0.18rem 0;
        }
        .quote-strip .k {opacity: 0.6; white-space: nowrap;}
        .quote-strip .v {font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap;}
        .quote-strip .up {color: #e5484d;}
        .quote-strip .down {color: #16a34a;}
        .metric-card .label {font-size: 0.8rem; opacity: 0.7; margin-bottom: 0.2rem;}
        .metric-card .value {font-size: 1.25rem; font-weight: 700; font-variant-numeric: tabular-nums;}
        .metric-card .sub {font-size: 0.78rem; opacity: 0.65; margin-top: 0.15rem;}
        .tone-up {color: #e5484d;}
        .tone-down {color: #16a34a;}
        .tone-flat {color: inherit;}
        .chips {display: flex; flex-wrap: wrap; gap: 0.45rem; margin: 0.2rem 0 0.6rem 0;}
        .chip {
            font-size: 0.8rem; padding: 0.28rem 0.6rem; border-radius: 999px;
            border: 1px solid rgba(128,128,128,0.3); background: rgba(128,128,128,0.06);
        }
        .chip.bull {color: #e5484d; border-color: rgba(229,72,77,0.4); background: rgba(229,72,77,0.08);}
        .chip.bear {color: #16a34a; border-color: rgba(22,163,74,0.4); background: rgba(22,163,74,0.08);}
        .chip.warn {color: #d97706; border-color: rgba(217,119,6,0.4); background: rgba(217,119,6,0.08);}
        .chip.neutral {opacity: 0.85;}
        .holdings-wrap {overflow-x: auto; margin: 0.3rem 0 0.4rem 0;}
        .holdings-app {width: 100%; min-width: 780px; border-collapse: collapse; font-size: 0.86rem;}
        .holdings-app.compact {min-width: 380px;}
        .holdings-app.compact th, .holdings-app.compact td {padding: 7px 10px;}
        .holdings-app th {
            text-align: right; font-weight: 600; opacity: 0.7;
            padding: 8px 10px; border-bottom: 1px solid rgba(128,128,128,0.28);
            white-space: nowrap;
        }
        .holdings-app th:first-child {text-align: left;}
        .holdings-app td {
            padding: 9px 10px; border-bottom: 1px solid rgba(128,128,128,0.12);
            text-align: right; vertical-align: middle; white-space: nowrap;
        }
        .holdings-app td.name {text-align: left;}
        .holdings-app tr:hover {background: rgba(128,128,128,0.06);}
        .holdings-app .n {font-weight: 600; font-size: 0.95rem;}
        .holdings-app .s {font-size: 0.75rem; opacity: 0.65; margin-top: 2px;}
        .holdings-app .v {font-variant-numeric: tabular-nums; font-weight: 600;}
        .holdings-app .up .v, .holdings-app .up .s {color: #e5484d;}
        .holdings-app .down .v, .holdings-app .down .s {color: #16a34a;}
        .holdings-app a.stock-link {color: inherit; text-decoration: none; display: block;}
        .holdings-app a.stock-link:hover .n {color: #3b82f6; text-decoration: underline;}
        .holdings-app tr.grp td {
            text-align: left; padding: 12px 10px 4px; border-bottom: none;
            font-size: 0.8rem; font-weight: 600; opacity: 0.62; letter-spacing: 0.02em;
        }
        .holdings-app tr.grp .dim {font-weight: 400; opacity: 0.8;}
        .holdings-app .pct-cell {text-align: center;}
        .holdings-app .mkt-bar {
            position: relative; height: 4px; width: 92px; margin: 5px auto 0;
            border-radius: 2px; background: rgba(128,128,128,0.16); overflow: hidden;
        }
        .holdings-app .mkt-bar-in {position: absolute; top: 0; height: 4px; border-radius: 2px;}
        </style>
        """,
        unsafe_allow_html=True,
    )

def _metric_card(label: str, value: str, sub: str = "", tone: str = "flat") -> str:
    return (
        f'<div class="metric-card"><div class="label">{html.escape(label)}</div>'
        f'<div class="value tone-{tone}">{html.escape(value)}</div>'
        f'<div class="sub">{html.escape(sub)}</div></div>'
    )

def render_metrics(metrics: Dict[str, Any]) -> None:
    price = metrics["price"]
    change_pct = metrics["change_pct"]
    change = metrics["change"]
    cards = [
        _metric_card(
            "最新价",
            f"¥{_fmt_price(price)}",
            f"涨跌 {_fmt_price(change)} · 昨收 {_fmt_price(metrics['prev_close'])}",
            _tone(change_pct),
        ),
        _metric_card(
            "涨跌幅",
            _fmt_pct(change_pct),
            "较昨收",
            _tone(change_pct),
        ),
        _metric_card(
            "成交量",
            _fmt_volume(metrics["volume_hand"]),
            "今开 " + _fmt_price(metrics["open"]) if metrics["open"] else "—",
            "flat",
        ),
        _metric_card(
            "换手率",
            _fmt_pct(metrics["turnover"], signed=False),
            "量比 " + _fmt_price(metrics["volume_ratio"], 2),
            "flat",
        ),
        _metric_card(
            "成交额",
            _fmt_amount(metrics["amount"]),
            "最高 " + _fmt_price(metrics["high"]) + " · 最低 " + _fmt_price(metrics["low"]),
            "flat",
        ),
        _metric_card(
            "20日位置",
            _fmt_price(metrics["pos20"], 1) + "%" if metrics["pos20"] is not None else "—",
            "区间 " + _fmt_price(metrics["low20"]) + " ~ " + _fmt_price(metrics["high20"]),
            _tone(metrics["pos20"]),
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>", unsafe_allow_html=True)
