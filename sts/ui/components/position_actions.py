"""详情页持仓摘要 + 修改持仓 / 买卖流水 / 删除流水。"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

import pandas as pd
import streamlit as st

from sts.core.common import _human_error, _safe_float
from sts.data.portfolio_store import load_portfolio, load_trade_log
from sts.services.positions import PositionError, update_position
from sts.services.trades import TradeBook, TradeError


def _holding_days(code: str) -> Optional[int]:
    log = load_trade_log()
    if log.empty:
        return None
    buys = log[(log["代码"].astype(str).str.zfill(6) == code) & (log["方向"] == "买入")]
    if buys.empty:
        return None
    first = buys["日期"].min()
    if pd.isna(first):
        return None
    return max(0, (date.today() - first.date()).days)


def render_position_metrics(
    row: pd.Series, *, kind: str = "stock",
    daily_pct: Any = None, yesterday_pct: Any = None,
) -> None:
    """持仓摘要：金额/份额/收益/成本/当日/昨日/持有天数/持仓成本。"""
    qty = _safe_float(row.get("持仓数量")) or 0.0
    if qty <= 0:
        return
    mv = _safe_float(row.get("市值")) or 0.0
    cost = _safe_float(row.get("成本价")) or 0.0
    pnl = _safe_float(row.get("浮动盈亏")) or 0.0
    pnl_pct = _safe_float(row.get("盈亏比例")) or 0.0
    d = _safe_float(daily_pct)
    y = _safe_float(yesterday_pct)
    day_pnl = mv * d / (100 + d) if d is not None and (100 + d) != 0 else None
    yesterday_pnl = mv * y / (100 + y) if y is not None and (100 + y) != 0 else None
    days = _holding_days(str(row.get("代码") or ""))

    is_fund = kind == "fund" or str(row.get("资产类型") or "") == "场外基金"
    labels = {
        "amount": "持有金额" if is_fund else "持仓市值",
        "qty": "持有份额" if is_fund else "持仓数量",
        "pnl": "持有收益" if is_fund else "浮动盈亏",
        "pct": "收益率",
        "cost": "成本净值" if is_fund else "成本价",
        "day": "当日收益" if is_fund else "当日盈亏",
        "yesterday": "昨日收益" if is_fund else "昨日盈亏",
        "days": "持有天数",
        "total_cost": "持仓成本",
    }
    values = [
        (labels["amount"], f"¥{mv:,.2f}"),
        (labels["qty"], f"{qty:,.2f}" if is_fund else f"{qty:,.0f}"),
        (labels["pnl"], f"{pnl:+,.2f}"),
        (labels["pct"], f"{pnl_pct:+.2f}%"),
        (labels["cost"], f"{cost:.4f}" if is_fund else f"{cost:.3f}"),
        (labels["day"], f"{day_pnl:+,.2f}" if day_pnl is not None else "—"),
        (labels["yesterday"], f"{yesterday_pnl:+,.2f}" if yesterday_pnl is not None else "—"),
        (labels["days"], f"{days}" if days is not None else "—"),
        (labels["total_cost"], f"¥{qty * cost:,.2f}"),
    ]
    st.markdown("##### 持仓数据")
    for start in range(0, len(values), 4):
        cols = st.columns(4)
        for col, (label, value) in zip(cols, values[start:start + 4]):
            col.metric(label, value)


def render_position_actions(
    code: str, *, asset_type: str, current_price: Any = None,
    kind: str = "stock",
) -> None:
    """底部操作：修改持仓、增加买卖记录、删除流水。"""
    notice = st.session_state.pop("position_action_notice", "")
    if notice:
        st.success(notice)
    df, _ = load_portfolio()
    hit = df[df["代码"].astype(str).str.zfill(6) == str(code).zfill(6)]
    row = hit.iloc[0] if not hit.empty else None
    price = _safe_float(current_price) or (_safe_float(row.get("现价")) if row is not None else 0.0) or 0.0

    st.markdown("##### 持仓操作")
    if row is not None:
        with st.expander("修改持仓（不生成交易记录、不改现金）", expanded=False):
            c1, c2, c3 = st.columns(3)
            qty = c1.number_input(
                "持仓数量 / 份额", min_value=0.0, step=1.0,
                value=float(_safe_float(row.get("持仓数量")) or 0.0),
                format="%.2f", key=f"pos_qty_{code}",
            )
            cost = c2.number_input(
                "成本价 / 成本净值", min_value=0.0, step=0.001,
                value=float(_safe_float(row.get("成本价")) or 0.0),
                format="%.4f", key=f"pos_cost_{code}",
            )
            watch = c3.checkbox("加入自选", value=bool(row.get("自选")), key=f"pos_watch_{code}")
            reason = st.selectbox(
                "修改原因", ["对账", "录入错误", "拆并仓", "其他"], key=f"pos_reason_{code}"
            )
            note = st.text_input("备注", key=f"pos_note_{code}")
            if st.button("保存修改", type="primary", key=f"pos_save_{code}"):
                try:
                    update_position(code, quantity=qty, cost=cost, watch=watch, reason=reason, note=note)
                except (PositionError, Exception) as exc:  # noqa: BLE001
                    st.error(str(exc) if isinstance(exc, PositionError) else _human_error(exc))
                else:
                    st.session_state["position_action_notice"] = "持仓已修改；现金和交易记录未变。"
                    st.rerun()

    with st.expander("增加交易记录（买入 / 卖出）", expanded=False):
        side = st.radio("方向", ["买入", "卖出"], horizontal=True, key=f"trade_side_{code}")
        c1, c2, c3, c4 = st.columns(4)
        tx_price = c1.number_input(
            "成交价 / 净值", min_value=0.0, step=0.001, format="%.4f",
            value=float(price), key=f"trade_price_{code}",
        )
        tx_qty = c2.number_input("数量 / 份额", min_value=0.0, step=1.0, format="%.2f", key=f"trade_qty_{code}")
        tx_day = c3.date_input("成交日期", value=date.today(), key=f"trade_day_{code}")
        fee = c4.number_input("手续费", min_value=0.0, step=0.01, format="%.2f", key=f"trade_fee_{code}")
        tx_time = st.text_input("成交时间（可选 HH:MM）", key=f"trade_time_{code}")
        note = st.text_input("备注", key=f"trade_note_{code}")
        if st.button("写入交易记录", type="primary", key=f"trade_submit_{code}"):
            try:
                res = TradeBook().record(
                    code, side, tx_price, tx_qty, name=str(row.get("名称") if row is not None else ""),
                    trade_date=tx_day, trade_time=tx_time or None, fee=fee,
                    note=note, asset_type=asset_type,
                )
            except (TradeError, Exception) as exc:  # noqa: BLE001
                st.error(str(exc) if isinstance(exc, TradeError) else _human_error(exc))
            else:
                st.session_state["position_action_notice"] = (
                    f"已记录{side}，当前持仓 {res['position']:g}，现金 ¥{res['cash']:,.2f}"
                )
                st.rerun()

    with st.expander("删除交易记录（仅流水）", expanded=False):
        st.caption("只删除选中的流水，不会自动回滚持仓和现金；如需纠正持仓，请用上方「修改持仓」。")
        log = load_trade_log()
        mine = log[log["代码"].astype(str).str.zfill(6) == str(code).zfill(6)].copy()
        if mine.empty:
            st.caption("该标的还没有交易记录。")
        else:
            options = list(mine.index)
            def _label(i: int) -> str:
                r = mine.loc[i]
                return f"{r['日期']:%Y-%m-%d} {str(r.get('时间') or '')} {r['方向']} {r['价格']:.4f} × {r['数量']:g}"
            picked = st.selectbox("选择要删除的记录", options, format_func=_label, key=f"del_trade_{code}")
            if st.button("删除选中流水", key=f"del_trade_btn_{code}"):
                try:
                    TradeBook().delete_trade(int(picked))
                except Exception as exc:  # noqa: BLE001
                    st.error(_human_error(exc))
                else:
                    st.session_state["position_action_notice"] = "交易流水已删除；持仓和现金未变。"
                    st.rerun()


__all__ = ["render_position_metrics", "render_position_actions"]
