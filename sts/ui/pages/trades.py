"""交易：记一笔 + 流水/统计/导出（原「持仓」页顶部的两块内容）。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict

import pandas as pd
import streamlit as st

from sts.core.common import _human_error, _safe_float
from sts.services.trades import TradeBook, TradeError, by_code, by_month, guess_name, summarize
from sts.ui import router
from sts.ui.pages.overview import render_overview_page
from sts.ui.pages.portfolio import render_portfolio_page


def _render_trade_recorder() -> None:
    """买入/卖出记账：持仓、成本、现金、流水一次写全。"""
    st.subheader("📝 记一笔交易")
    flash = st.session_state.pop("trade_flash", "")
    if flash:
        st.success(flash)
    st.caption(
        "记录后自动更新持仓数量、成本价、可用现金和交易流水；"
        "卖出会计算已实现盈亏。日常请用这里记账，不要再手工改持仓表。"
    )
    with st.form("trade_form", clear_on_submit=False):
        c1, c2, c3, c4 = st.columns([1.0, 0.9, 1.0, 1.0])
        code = c1.text_input("代码", placeholder="600519", key="trade_code")
        side = c2.selectbox("方向", ["买入", "卖出"], key="trade_side")
        price = c3.number_input(
            "成交价", min_value=0.0, step=0.001, format="%.3f", key="trade_price"
        )
        qty = c4.number_input(
            "数量（股/份）", min_value=0.0, step=100.0, format="%.0f", key="trade_qty"
        )
        c5, c6, c7, c8 = st.columns([1.0, 0.8, 0.8, 2.0])
        trade_day = c5.date_input("成交日期", value=date.today(), key="trade_day")
        trade_time = c6.text_input("成交时间", placeholder="09:35（可选）", key="trade_time")
        fee = c7.number_input(
            "手续费", min_value=0.0, step=0.01, format="%.2f", key="trade_fee"
        )
        note = c8.text_input("备注", placeholder="例如：突破加仓 / 止损离场", key="trade_note")
        submitted = st.form_submit_button("记录交易", type="primary", width="stretch")
    if not submitted:
        return
    try:
        res = TradeBook().record(
            code, side, price, qty,
            name=guess_name(code), trade_date=trade_day,
            trade_time=trade_time, fee=fee, note=note,
        )
    except TradeError as exc:
        st.error(str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        st.error("记账失败：" + _human_error(exc))
        return
    st.session_state["trade_flash"] = res["message"]
    st.rerun()


def _render_trade_history() -> None:
    """完整的交易流水：筛选、统计、按股票/按月汇总、导出。"""
    book = TradeBook()
    st.subheader("📜 交易记录")
    all_trades = book.history()
    if all_trades.empty:
        st.info("还没有交易记录。用上面的「记一笔交易」开始建立可复盘的流水。")
        return

    f1, f2, f3, f4 = st.columns([1.1, 1.1, 1.0, 1.3])
    default_start = date.today() - timedelta(days=90)
    start = f1.date_input("起始日期", value=default_start, key="trade_filter_start")
    end = f2.date_input("结束日期", value=date.today(), key="trade_filter_end")
    side = f3.selectbox("方向", ["全部", "买入", "卖出"], key="trade_filter_side")
    code = f4.text_input("代码筛选（可选）", key="trade_filter_code")
    trades = book.history(
        start=start, end=end,
        code=code, side="" if side == "全部" else side,
    )
    stats = summarize(trades)

    def _money(value: Any) -> str:
        number = _safe_float(value) or 0.0
        return (f"-¥{abs(number):,.2f}" if number < 0 else f"¥{number:,.2f}")

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("笔数", f"{stats['count']}", f"买 {stats['buy_count']} / 卖 {stats['sell_count']}",
              delta_color="off")
    m2.metric("买入金额", _money(stats["buy_amount"]))
    m3.metric("卖出金额", _money(stats["sell_amount"]))
    m4.metric(
        "已实现盈亏", _money(stats["realized"]),
        f"胜率 {stats['win_rate']}%" if stats["win_rate"] is not None else None,
        delta_color="off",
    )
    m5.metric("手续费", _money(stats["fees"]))

    if trades.empty:
        st.caption("当前筛选条件下没有交易。")
        return

    view = trades.copy()
    view["日期"] = view["日期"].dt.strftime("%Y-%m-%d")
    if "时间" not in view.columns:
        view["时间"] = ""
    st.dataframe(
        view[["日期", "时间", "名称", "代码", "方向", "价格", "数量", "金额", "手续费", "实现盈亏", "备注"]],
        width="stretch",
        hide_index=True,
        column_config={
            "日期": st.column_config.TextColumn("日期", width="small"),
            "时间": st.column_config.TextColumn("时间", width="small"),
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "代码": st.column_config.TextColumn("代码", width="small"),
            "方向": st.column_config.TextColumn("方向", width="small"),
            "价格": st.column_config.NumberColumn("价格", format="%.3f", width="small"),
            "数量": st.column_config.NumberColumn("数量", format="%.0f", width="small"),
            "金额": st.column_config.NumberColumn("金额", format="%.2f", width="small"),
            "手续费": st.column_config.NumberColumn("手续费", format="%.2f", width="small"),
            "实现盈亏": st.column_config.NumberColumn("实现盈亏", format="%.2f", width="small"),
            "备注": st.column_config.TextColumn("备注", width="large"),
        },
    )
    d1, d2 = st.columns(2)
    with d1:
        with st.expander("按股票汇总", expanded=False):
            st.dataframe(
                by_code(trades), width="stretch", hide_index=True,
                column_config={
                    "代码": st.column_config.TextColumn("代码", width="small"),
                    "名称": st.column_config.TextColumn("名称", width="medium"),
                    "买入金额": st.column_config.NumberColumn(format="%.2f"),
                    "卖出金额": st.column_config.NumberColumn(format="%.2f"),
                    "实现盈亏": st.column_config.NumberColumn(format="%.2f"),
                    "笔数": st.column_config.NumberColumn(format="%d", width="small"),
                    "最近交易": st.column_config.DateColumn(format="YYYY-MM-DD", width="small"),
                },
            )
    with d2:
        with st.expander("按月汇总", expanded=False):
            st.dataframe(
                by_month(trades), width="stretch", hide_index=True,
                column_config={
                    "月份": st.column_config.TextColumn("月份", width="small"),
                    "买入金额": st.column_config.NumberColumn(format="%.2f"),
                    "卖出金额": st.column_config.NumberColumn(format="%.2f"),
                    "实现盈亏": st.column_config.NumberColumn(format="%.2f"),
                    "笔数": st.column_config.NumberColumn(format="%d", width="small"),
                },
            )
    st.download_button(
        "下载当前筛选的交易 CSV",
        data=trades.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"trades_{start}_{end}.csv",
        mime="text/csv",
        key="trade_download",
    )


def _render_batch_panel() -> None:
    """批量加减仓：多行录入，全部校验通过后一次性提交。"""
    st.markdown("### 批量操作")
    st.caption("批量加减仓按同一批次提交；任一行失败时整批不落账。")
    tab_trade, tab_sync = st.tabs(["批量加减仓", "批量同步持仓"])

    with tab_trade:
        seed = pd.DataFrame([
            {"代码": "", "方向": "买入", "价格": 0.0, "数量": 0.0,
             "日期": date.today(), "时间": "", "手续费": 0.0, "备注": ""},
        ])
        edited = st.data_editor(
            seed,
            num_rows="dynamic",
            width="stretch",
            hide_index=True,
            key="batch_trade_editor",
            column_config={
                "代码": st.column_config.TextColumn("代码", width="small"),
                "方向": st.column_config.SelectboxColumn("方向", options=["买入", "卖出"], width="small"),
                "价格": st.column_config.NumberColumn("价格", format="%.3f", min_value=0.0, width="small"),
                "数量": st.column_config.NumberColumn("数量", format="%.0f", min_value=0.0, width="small"),
                "日期": st.column_config.DateColumn("日期", format="YYYY-MM-DD", width="small"),
                "时间": st.column_config.TextColumn("时间", help="HH:MM，可选", width="small"),
                "手续费": st.column_config.NumberColumn("手续费", format="%.2f", min_value=0.0, width="small"),
                "备注": st.column_config.TextColumn("备注", width="medium"),
            },
        )
        if st.button("提交批量加减仓", type="primary", key="batch_trade_submit"):
            rows = []
            errors = []
            for i, row in edited.iterrows():
                code = str(row.get("代码") or "").strip()
                side = str(row.get("方向") or "").strip()
                price = row.get("价格")
                qty = row.get("数量")
                if not code and not qty:
                    continue
                if not code:
                    errors.append(f"第 {i + 1} 行：代码为空")
                    continue
                if side not in ("买入", "卖出"):
                    errors.append(f"第 {i + 1} 行：方向必须是买入/卖出")
                    continue
                rows.append({
                    "code": code, "side": side, "price": price, "qty": qty,
                    "trade_date": row.get("日期"), "trade_time": row.get("时间") or None,
                    "fee": row.get("手续费") or 0.0,
                    "note": str(row.get("备注") or "").strip(),
                })
            if errors:
                st.error("；".join(errors[:8]))
            elif not rows:
                st.warning("没有可提交的行。")
            else:
                try:
                    results = TradeBook().record_many(rows)
                except Exception as exc:  # noqa: BLE001
                    st.error("批量提交失败，整批未落账：" + _human_error(exc))
                else:
                    total = sum(abs(float(r["trade"].get("金额") or 0.0)) for r in results)
                    st.success(f"已提交 {len(results)} 笔，成交金额合计 ¥{total:,.2f}。")
                    st.rerun()

    with tab_sync:
        st.info(
            "批量同步持仓：下一步接入手工表格 / 粘贴 / 截图 OCR，"
            "先差异预览再提交。当前可先在「设置 → 数据管理」导入，或使用「批量加减仓」。"
        )
        if st.button("去设置·数据管理", key="trades_batch_settings"):
            router.go("settings", tab="data")


def _render_trade_ledger(cfg: Dict[str, Any]) -> None:
    """交易记录：记账 + 流水/统计/导出。"""
    st.caption(
        "记一笔会自动更新持仓数量、成本价、可用现金与交易流水；"
        "流水是审计记录，支持筛选、汇总与导出。"
    )
    _render_trade_recorder()
    st.divider()
    _render_trade_history()


_TABS = {
    "positions": "持仓",
    "records": "交易记录",
    "batch": "批量操作",
    "analysis": "分析",
}
_TAB_KEY = {label: key for key, label in _TABS.items()}


def render_trades_page(cfg: Dict[str, Any]) -> None:
    """交易：持仓 / 交易记录 / 批量操作 / 分析，一个入口四个 tab。"""
    current = router.route().tab
    if current not in _TABS:
        current = "positions"

    st.subheader("📝 交易")
    st.caption("持仓（含场外基金）、交易记录、批量操作与分析；单笔记账在「交易记录」里。")
    choice = st.segmented_control(
        "分组",
        list(_TABS.values()),
        default=_TABS[current],
        key=f"trades_tab_{current}",
        label_visibility="collapsed",
    )
    target = _TAB_KEY.get(choice or "", current)
    if target != current:
        router.set_param(tab=target)
        st.rerun()

    if current == "positions":
        render_portfolio_page(cfg, embedded=True)
    elif current == "records":
        _render_trade_ledger(cfg)
    elif current == "analysis":
        render_overview_page(cfg)
    else:
        _render_batch_panel()
