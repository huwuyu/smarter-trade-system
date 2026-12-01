"""导入向导：持仓 / 流水共用一套「模板 → 上传 → 预览 → 列映射 → 校验 → 落盘」。

取代原来两条互不一致的导入路径：

- 设置页：映射 → 校验 → 预览 → 合并/覆盖 → 自动备份（**保留，本模块就是它**）；
- 持仓页：直接 ``pd.read_csv`` 覆盖保存（**已删除**，不校验、不备份）。

两者现在共用 :mod:`sts.services.importers` 的校验与备份，行为一致。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

import pandas as pd
import streamlit as st

from sts.core.common import _human_error
from sts.core.constants import TRADE_LOG_CSV
from sts.data.portfolio_store import load_portfolio, load_trade_log
from sts.services import importers

_POSITION_TEMPLATE = pd.DataFrame([
    {"代码": "600519", "名称": "贵州茅台", "持仓数量": 100, "成本价": 1500.0,
     "现价": 1550.0, "板块": "白酒", "自选": False},
    {"代码": "510300", "名称": "沪深300ETF", "持仓数量": 0, "成本价": 0,
     "现价": 4.1, "板块": "宽基", "自选": True},
])

_TRADE_TEMPLATE = pd.DataFrame([
    {"日期": "2026-11-16", "代码": "600519", "名称": "贵州茅台",
     "方向": "买入", "价格": 1500.0, "数量": 100, "手续费": 5.0,
     "实现盈亏": 0, "备注": "首次建仓"},
    {"日期": "2026-11-20", "代码": "600519", "名称": "贵州茅台",
     "方向": "卖出", "价格": 1600.0, "数量": 100, "手续费": 5.0,
     "实现盈亏": 9995.0, "备注": "止盈"},
])


def _mapping_editor(
    frame: pd.DataFrame,
    aliases: Dict[str, tuple],
    mapping: Dict[str, str],
    *,
    key: str,
    required: List[str],
) -> Dict[str, str]:
    """列映射：默认自动识别，识别不到/识别错时可手工改。"""
    columns = ["（不使用）"] + [str(c) for c in frame.columns]
    overrides: Dict[str, str] = {}
    with st.expander("列映射（自动识别不准时再改）", expanded=False):
        st.caption(f"必填：{'、'.join(required)}；其余列可留空。")
        for canonical in aliases:
            current = mapping.get(canonical, "")
            index = columns.index(current) if current in columns else 0
            choice = st.selectbox(
                canonical, columns, index=index, key=f"{key}_map_{canonical}"
            )
            if choice != "（不使用）":
                overrides[canonical] = choice
    merged = dict(mapping)
    merged.update(overrides)
    return merged


def _upload_and_validate(
    *,
    key: str,
    template: pd.DataFrame,
    template_name: str,
    aliases: Dict[str, tuple],
    required: List[str],
    normalize: Callable[[pd.DataFrame, Dict[str, str]], tuple[pd.DataFrame, List[Dict[str, Any]]]],
    hint: str,
) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """模板下载 + 上传 + 原始预览 + 列映射 + 校验，返回 (clean, raw)。"""
    st.caption(hint)
    st.download_button(
        "下载导入模板",
        template.to_csv(index=False).encode("utf-8-sig"),
        file_name=template_name, mime="text/csv",
        key=f"{key}_template",
    )
    uploaded = st.file_uploader(
        "选择文件", type=["csv", "xlsx"], key=f"{key}_file"
    )
    if uploaded is None:
        return None
    try:
        raw = importers.read_table(uploaded, uploaded.name)
    except Exception as exc:  # noqa: BLE001
        st.error("读取失败：" + _human_error(exc))
        return None
    st.markdown("**原始文件预览**")
    st.dataframe(raw.head(10), width="stretch", hide_index=True)

    mapping, _missing = importers.resolve_mapping(raw, aliases)
    mapping = _mapping_editor(raw, aliases, mapping, key=key, required=required)
    missing = [name for name in required if name not in mapping]
    if missing:
        st.error("缺少必填列映射：" + "、".join(missing))
        return None

    clean, issues = normalize(raw, mapping)
    if issues:
        st.warning(f"{len(issues)} 行未通过校验，将跳过：")
        st.dataframe(pd.DataFrame(issues), width="stretch", hide_index=True)
    if clean.empty:
        st.error("没有可导入的有效行。")
        return None
    st.markdown("**标准化预览**")
    st.dataframe(clean, width="stretch", hide_index=True)
    return clean, raw


def _commit_trades(clean: pd.DataFrame) -> None:
    existing = load_trade_log()
    merged, added, duplicates = importers.merge_trades(existing, clean)
    st.caption(f"有效 {len(clean)} 行；预计新增 {added} 行，重复跳过 {duplicates} 行。")
    if not st.button("确认导入流水", type="primary", key="wizard_trade_commit"):
        return
    try:
        backup = importers.backup_ledger()
        merged.to_csv(TRADE_LOG_CSV, index=False, encoding="utf-8")
        st.success(f"流水已导入：新增 {added}，重复 {duplicates}；备份 {backup}")
        st.rerun()
    except Exception as exc:  # noqa: BLE001
        st.error("导入失败：" + _human_error(exc))


def render_positions_import() -> None:
    """导入持仓（合并/覆盖二选一，覆盖前自动备份）。"""
    prepared = _upload_and_validate(
        key="wizard_pos",
        template=_POSITION_TEMPLATE,
        template_name="positions_template.csv",
        aliases=importers.POSITION_ALIASES,
        required=["代码", "持仓数量", "成本价"],
        normalize=importers.normalize_positions,
        hint=(
            "支持券商导出的 CSV/Excel。先预览、校验，再选择「合并」或「覆盖」；"
            "有问题的行不会导入，导入前会自动备份。"
        ),
    )
    if prepared is None:
        return
    clean, _raw = prepared
    mode = st.radio(
        "导入方式", ["合并（推荐）", "覆盖全部"],
        horizontal=True, key="wizard_pos_mode",
        help="合并：按代码更新导入行，未出现的持仓保留；覆盖：以导入文件为准。",
    )
    if not st.button("确认导入持仓", type="primary", key="wizard_pos_commit"):
        return
    try:
        df, meta = load_portfolio()
        backup = importers.backup_ledger()
        merged = importers.merge_positions(
            df, clean, mode="merge" if mode.startswith("合并") else "replace"
        )
        importers.save_positions(merged, meta)
        st.success(f"持仓已导入 {len(clean)} 行，备份目录：{backup}")
        st.rerun()
    except Exception as exc:  # noqa: BLE001
        st.error("导入失败：" + _human_error(exc))


def render_trades_import() -> None:
    """导入历史成交流水（去重追加，不改持仓）。"""
    prepared = _upload_and_validate(
        key="wizard_trade",
        template=_TRADE_TEMPLATE,
        template_name="trades_template.csv",
        aliases=importers.TRADE_ALIASES,
        required=["日期", "代码", "方向", "价格", "数量"],
        normalize=importers.normalize_trades,
        hint=(
            "导入历史成交流水，只追加到 trade_log.csv，**不会自动改持仓**；"
            "重复行按「日期 + 代码 + 方向 + 价格 + 数量」去重。"
        ),
    )
    if prepared is None:
        return
    clean, _raw = prepared
    _commit_trades(clean)


def render_import_wizard(kind: str) -> None:
    """``kind`` 取 ``positions`` 或 ``trades``。"""
    if kind == "positions":
        render_positions_import()
    elif kind == "trades":
        render_trades_import()
    else:  # pragma: no cover - 防御
        raise ValueError(f"未知导入类型：{kind}")
