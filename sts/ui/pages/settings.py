"""设置：数据管理 / 监控推送 / AI 模型 / 显示与刷新。

数据管理把「持仓导入、流水导入、备份恢复、手工校正」集中到一个页面，
每次导入前自动备份，导入前必须预览与校验。
"""
from __future__ import annotations

import shutil
from typing import Any, Dict

import pandas as pd
import streamlit as st

from sts.core.common import _human_error, _safe_float
from sts.core.constants import PORTFOLIO_META, TRADE_LOG_CSV
from sts.data.portfolio_store import (
    load_portfolio,
    load_trade_log,
    portfolio_summary,
)
from sts.paths import DATA_DIR
from sts.services import app_settings, importers
from sts.ui import router
from sts.ui.components.import_wizard import render_import_wizard
from sts.ui.components.holding_editor import (
    render_add_new,
    render_edit_existing,
    render_image_import,
)


def _summary_cards(df: pd.DataFrame, meta: Dict[str, Any], trades: pd.DataFrame) -> None:
    summary = portfolio_summary(df, meta) if not df.empty else {}
    holdings = int((~df["自选"].fillna(False)).sum()) if not df.empty and "自选" in df.columns else 0
    watch = int(df["自选"].fillna(False).sum()) if not df.empty and "自选" in df.columns else 0
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("持仓 / 自选", f"{holdings} / {watch}")
    c2.metric("总资产", f"¥{_safe_float(summary.get('total_assets')) or 0:,.2f}")
    c3.metric("交易流水", f"{len(trades)} 笔")
    c4.metric("可用现金", f"¥{_safe_float(meta.get('available_cash')) or 0:,.2f}")


def _render_backup() -> None:
    st.caption("账本文件都在 data/ 下，已加入 .gitignore；导入前会自动备份。")
    if st.button("立即备份当前账本", key="settings_backup_now"):
        try:
            path = importers.backup_ledger()
            st.success(f"已备份到 {path}")
        except Exception as exc:  # noqa: BLE001
            st.error("备份失败：" + _human_error(exc))

    backup_root = DATA_DIR / "backups"
    backups = sorted(
        [p for p in backup_root.glob("*") if p.is_dir()], reverse=True
    )[:20] if backup_root.exists() else []
    if backups:
        st.markdown("**最近备份**")
        st.dataframe(
            pd.DataFrame([
                {"备份时间": p.name, "文件": "、".join(sorted(x.name for x in p.glob("*")))}
                for p in backups
            ]),
            width="stretch", hide_index=True,
        )
        selected = st.selectbox(
            "选择要恢复的备份", [p.name for p in backups], key="settings_restore_pick"
        )
        if st.button("恢复选中的备份", key="settings_restore_btn"):
            target = backup_root / selected
            try:
                importers.backup_ledger()
                for name in ("portfolio.csv", "portfolio_meta.json", "trade_log.csv"):
                    source = target / name
                    if source.exists():
                        shutil.copy2(source, DATA_DIR / name)
                st.success(f"已恢复 {selected}（恢复前已自动备份当前账本）")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error("恢复失败：" + _human_error(exc))
    else:
        st.info("还没有备份。")

    st.markdown("**导出当前数据**")
    d1, d2, d3 = st.columns(3)
    for col, path, label, mime in (
        (d1, DATA_DIR / "portfolio.csv", "持仓 CSV", "text/csv"),
        (d2, TRADE_LOG_CSV, "流水 CSV", "text/csv"),
        (d3, PORTFOLIO_META, "账户 JSON", "application/json"),
    ):
        if path.exists():
            col.download_button(
                label, path.read_bytes(), file_name=path.name, mime=mime,
                key=f"settings_dl_{label}",
            )
        else:
            col.caption(f"{label}：暂无")


def _render_data_tab() -> None:
    df, meta = load_portfolio()
    trades = load_trade_log()
    _summary_cards(df, meta, trades)
    tab_pos, tab_trade, tab_backup, tab_edit = st.tabs(
        ["导入持仓", "导入流水", "备份与导出", "手工校正"]
    )
    with tab_pos:
        render_import_wizard("positions")
    with tab_trade:
        render_import_wizard("trades")
    with tab_backup:
        _render_backup()
    with tab_edit:
        st.caption(
            "仅用于首次建账、券商对账或修正历史数据；日常买卖请用「持仓」页的「记一笔交易」。"
        )
        mode = st.radio(
            "校正方式", ["表格校正", "新增", "图片识别"],
            horizontal=True, key="settings_edit_mode",
        )
        if mode == "表格校正":
            render_edit_existing(df, meta)
        elif mode == "新增":
            render_add_new(df, meta)
        else:
            render_image_import(df, meta)


def _render_ai_tab() -> None:
    current = app_settings.effective_ai_config()
    engine = st.radio(
        "分析引擎", ["自动（优先大模型）", "仅本地规则"],
        index=0 if current["engine_choice"].startswith("自动") else 1,
        horizontal=True, key="settings_engine_choice",
    )
    st.divider()
    api_key = st.text_input(
        "API Key", value=current["api_key"], type="password",
        key="settings_api_key_input",
        help="保存到 .streamlit/secrets.toml；支持 AI_API_KEY / DEEPSEEK_API_KEY / OPENAI_API_KEY。",
    )
    base_url = st.text_input(
        "Base URL", value=current["base_url"], key="settings_base_url_input",
        help="OpenAI 兼容接口地址，默认 DeepSeek。",
    )
    model = st.text_input(
        "模型", value=current["model"], key="settings_model_input"
    )
    if st.button("保存 AI 设置", type="primary", key="settings_ai_save"):
        try:
            app_settings.save_ai_secrets(api_key, base_url, model)
            st.session_state["settings_api_key"] = api_key.strip()
            st.session_state["settings_base_url"] = base_url.strip().rstrip("/")
            st.session_state["settings_model"] = model.strip()
            st.session_state["settings_engine_choice"] = engine
            st.success("已保存到 .streamlit/secrets.toml。")
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))
    st.caption(
        "多供应商/本地 Ollama 可在 secrets.toml 里配置 AI_PROVIDERS 或 "
        "AI_FALLBACK_* / AI_OLLAMA_*，诊断会自动切换。"
    )


def _render_display_tab() -> None:
    st.caption("这些是全局界面偏好，保存在当前浏览器会话。")
    st.selectbox(
        "自动刷新", ["关闭", "30秒", "60秒", "120秒"],
        index=2, key="auto_refresh_choice",
        help="仅交易时段生效；非交易时段不轮询。",
    )
    st.checkbox(
        "K线滚轮缩放（可能卡）", key="kline_wheel_zoom",
        help="默认关闭，用鼠标拖拽框选区间缩放；开启后可用滚轮。",
    )
    st.checkbox(
        "批量K线缩放重算Y（较卡）", key="bulk_k_autoscale",
        help="关闭时批量页缩放更流畅，但Y轴保持全区间；单股页始终自适应。",
    )
    st.caption("侧边栏由 Streamlit 原生导航提供，可折叠、可拖拽调宽。")


_TABS = {
    "data": "📦 数据管理",
    "ai": "🤖 AI 模型",
    "display": "🖥️ 显示与刷新",
}
_TAB_KEY = {label: key for key, label in _TABS.items()}


def render_settings_page(cfg: Dict[str, Any]) -> None:
    """设置：数据/AI/显示三块；监控已独立成「监控」页。"""
    current = router.route().tab
    if current not in _TABS:
        current = "data"

    st.subheader("⚙️ 设置")
    st.caption(
        "数据导入/备份、AI 模型与界面偏好集中在这里；"
        "机器人启动、推送配置与监控范围在「监控」页。"
    )
    st.warning(
        "迁移中：日常记账、持仓同步、现金设置请去「交易」；"
        "本页导入/校正入口会在对应功能迁移完成后移除。"
    )
    choice = st.segmented_control(
        "分组",
        list(_TABS.values()),
        default=_TABS[current],
        key=f"settings_tab_{current}",
        label_visibility="collapsed",
    )
    target = _TAB_KEY.get(choice or "", current)
    if target != current:
        router.set_param(tab=target)
        st.rerun()

    if current == "data":
        _render_data_tab()
    elif current == "ai":
        _render_ai_tab()
    else:
        _render_display_tab()
