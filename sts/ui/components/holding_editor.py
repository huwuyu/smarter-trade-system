"""持仓校正 / 导入 / OCR 识别（从「持仓」页拆出的共享组件）。

设置页的「手工校正」与「导入」都走这里；它只负责界面与校验，
数据落盘仍由 :func:`_save_portfolio_data` 统一处理。
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import streamlit as st

from sts.core.common import _human_error, _positive_float, _safe_float
from sts.core.constants import EDITABLE_PORTFOLIO_COLUMNS, PORTFOLIO_COLUMNS
from sts.data.market import _fetch_quote
from sts.data.portfolio_store import (
    _clean_stock_code,
    _empty_portfolio,
    load_portfolio,
    normalize_portfolio,
    save_portfolio,
)
from sts.data.universe import _stock_search_suggestions, _stock_universe

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False


@st.cache_resource(show_spinner=False)
def _get_ocr_engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()

def _ocr_number(text: str) -> Optional[float]:
    """解析 OCR 数字，兼容 691.464.85 / 219.258.00 这类千分位误识别。"""
    s = str(text).strip().replace("，", ",").replace("−", "-").replace("—", "-")
    s = s.replace("¥", "").replace("%", "").replace(",", "").strip()
    if s.count(".") >= 2:
        parts = s.split(".")
        if len(parts[-1]) == 2:  # 最后一个点后面是两位小数，前面的点是千分位
            s = "".join(parts[:-1]) + "." + parts[-1]
    try:
        return float(s)
    except (TypeError, ValueError):
        return None

def _ocr_meta_from_items(
    items: List[Dict[str, Any]], width: int, height: int
) -> Dict[str, Any]:
    """从 OCR 文本框中提取总资产/市值/浮亏/可用/仓位。"""
    def find_value(label: str, x_min: float, x_max: float, y_limit: float) -> Optional[float]:
        labels = [
            it for it in items
            if label in it["text"] and it["cy"] < y_limit
        ]
        if not labels:
            return None
        lab = min(labels, key=lambda it: it["cy"])
        candidates = [
            it for it in items
            if lab["cy"] < it["cy"] <= lab["cy"] + 130
            and x_min <= it["x"] <= x_max
            and _ocr_number(it["text"]) is not None
        ]
        if not candidates:
            return None
        return _ocr_number(min(candidates, key=lambda it: it["cy"])["text"])

    meta: Dict[str, Any] = {}
    total = find_value("总资产", 0, width * 0.32, height * 0.35)
    if total is not None:
        meta["total_assets"] = total
    market = find_value("总市值", 0, width * 0.32, height * 0.42)
    if market is not None:
        meta["market_value"] = market
    pnl = find_value("浮动盈亏", width * 0.25, width * 0.6, height * 0.35)
    if pnl is not None:
        meta["floating_pnl"] = pnl
    cash = find_value("可用", width * 0.25, width * 0.6, height * 0.42)
    if cash is not None:
        meta["available_cash"] = cash
    for it in items:
        match = re.search(r"仓位\s*([\d.]+)\s*%", it["text"])
        if match:
            meta["position_ratio"] = _ocr_number(match.group(1))
            break
    if all(k in meta for k in ("total_assets", "market_value", "available_cash")):
        meta["other_assets"] = max(
            float(meta["total_assets"]) - float(meta["market_value"]) - float(meta["available_cash"]),
            0.0,
        )
    return meta

def _parse_ocr_holdings(
    result: Any, width: int, height: int, existing: pd.DataFrame
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """把 RapidOCR 结果按列位置还原成持仓表。"""
    items: List[Dict[str, Any]] = []
    for box, text, _score in (result or []):
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        items.append({
            "text": str(text).strip(),
            "x": min(xs), "x2": max(xs), "y": min(ys), "y2": max(ys),
            "cy": (min(ys) + max(ys)) / 2,
        })
    items.sort(key=lambda it: (it["cy"], it["x"]))
    if not items:
        return _empty_portfolio(), {}

    top, bottom = 0.0, float(height)
    for it in items:
        if "持仓股" in it["text"]:
            top = max(top, it["cy"] + 8)
        if "查看已清仓" in it["text"]:
            bottom = min(bottom, it["cy"] - 10)
    if top == 0:
        top = height * 0.25
    if bottom == height:
        bottom = height * 0.92

    stop_words = {
        "持仓股", "市值", "持仓/可用", "成本/现价", "人民币账户A股",
        "总资产", "浮动盈亏", "当日参考盈亏", "总市值", "可用", "可取",
        "逆回购", "转账", "持仓管理", "批量买入", "批量卖出", "止盈止损",
        "持仓资讯", "资产分析", "首页", "行情", "自选", "交易", "资讯", "理财",
    }
    names: List[Dict[str, Any]] = []
    for it in items:
        if not (top < it["cy"] < bottom):
            continue
        if it["x2"] > width * 0.28:
            continue
        text = it["text"]
        if not text or text in stop_words:
            continue
        if re.fullmatch(r"[\d\.,%+\-]+", text):
            continue
        if "查看" in text or "股票" in text:
            continue
        if names and abs(names[-1]["cy"] - it["cy"]) < 8:
            continue
        names.append(it)
    if not names:
        return _empty_portfolio(), _ocr_meta_from_items(items, width, height)

    name_map: Dict[str, pd.Series] = {}
    if existing is not None and not existing.empty:
        for _, row in existing.iterrows():
            key = str(row.get("名称", "")).strip()
            if key:
                name_map[key] = row

    rows: List[Dict[str, Any]] = []
    for index, name_it in enumerate(names):
        y0 = name_it["cy"]
        if index + 1 < len(names):
            y1 = names[index + 1]["cy"] - 5
        else:
            previous_gap = y0 - names[index - 1]["cy"] if index > 0 else 120
            y1 = min(bottom, y0 + max(previous_gap, 120))
        block = [it for it in items if y0 - 8 <= it["cy"] < y1]
        gap = max(60.0, y1 - y0)
        line2_start = y0 + max(35.0, gap * 0.25)

        values: Dict[str, Optional[float]] = {
            "pnl": None, "qty": None, "cost": None,
            "market": None, "pct": None, "avail": None, "price": None,
        }
        for it in block:
            if it is name_it:
                continue
            x = it["x"]
            if it["cy"] < line2_start:
                if 0.25 * width <= x < 0.55 * width:
                    values["pnl"] = _ocr_number(it["text"])
                elif 0.60 * width <= x < 0.78 * width:
                    values["qty"] = _ocr_number(it["text"])
                elif x >= 0.82 * width:
                    values["cost"] = _ocr_number(it["text"])
            else:
                if x < 0.30 * width:
                    values["market"] = _ocr_number(it["text"])
                elif 0.30 * width <= x < 0.55 * width:
                    values["pct"] = _ocr_number(it["text"])
                elif 0.60 * width <= x < 0.78 * width:
                    values["avail"] = _ocr_number(it["text"])
                elif x >= 0.82 * width:
                    values["price"] = _ocr_number(it["text"])

        if values["market"] is None and values["qty"] and values["price"]:
            values["market"] = values["qty"] * values["price"]
        if values["price"] is None and values["market"] and values["qty"]:
            values["price"] = values["market"] / values["qty"]
        if values["qty"] is None and values["market"] and values["price"]:
            values["qty"] = values["market"] / values["price"]
        if values["pnl"] is None and values["market"] and values["qty"] and values["cost"]:
            values["pnl"] = values["market"] - values["qty"] * values["cost"]
        if values["pct"] is None and values["pnl"] and values["qty"] and values["cost"]:
            values["pct"] = values["pnl"] / (values["qty"] * values["cost"]) * 100

        if not values["market"] and not values["qty"]:
            continue
        name = name_it["text"].strip()
        base = name_map.get(name)
        # OCR 偶尔会漏掉较小的数字（例如可用数量 0）；缺失字段用现有持仓补齐。
        if base is not None:
            for key, column in (
                ("qty", "持仓数量"), ("avail", "可用数量"), ("cost", "成本价"),
                ("price", "现价"), ("market", "市值"), ("pnl", "浮动盈亏"),
                ("pct", "盈亏比例"),
            ):
                if values[key] is None:
                    values[key] = _safe_float(base.get(column))
        code = str(base["代码"]) if base is not None else ""
        asset_type = str(base["资产类型"]) if base is not None else "ETF/基金"
        sector = str(base["板块"]) if base is not None else "—"
        rows.append({
            "代码": code,
            "名称": name,
            "持仓数量": values["qty"],
            "可用数量": values["avail"],
            "成本价": values["cost"],
            "现价": values["price"],
            "市值": values["market"],
            "浮动盈亏": values["pnl"],
            "盈亏比例": values["pct"],
            "资产类型": asset_type,
            "板块": sector,
            "备注": "图片识别，需核对",
        })

    return normalize_portfolio(pd.DataFrame(rows)), _ocr_meta_from_items(items, width, height)

@st.cache_data(ttl=3600, show_spinner=False)
def _ocr_holdings_image(image_bytes: bytes) -> Dict[str, Any]:
    try:
        from PIL import Image
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        width, height = image.size
        engine = _get_ocr_engine()
        result, _ = engine(np.array(image))
        existing, _ = load_portfolio()
        df, meta = _parse_ocr_holdings(result, width, height, existing)
        raw_text = "\n".join(str(item[1]) for item in (result or []))
        return {
            "ok": True,
            "df": df,
            "meta": meta,
            "raw": raw_text,
            "count": len(df),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "df": _empty_portfolio(),
            "meta": {},
            "raw": "",
            "count": 0,
            "error": _human_error(exc, "图片识别"),
        }

def _enrich_portfolio(df: pd.DataFrame) -> pd.DataFrame:
    """只填代码/数量/成本时，自动补名称和现价。"""
    out = df.copy()
    for i, row in out.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        out.at[i, "代码"] = code
        data: Dict[str, Any] = {}
        try:
            res = _fetch_quote(code)
            if res.get("ok"):
                data = res.get("data", {})
        except Exception:  # noqa: BLE001
            data = {}
        if not str(row.get("名称") or "").strip():
            out.at[i, "名称"] = str(data.get("名称") or code)
        if _safe_float(row.get("现价")) is None:
            out.at[i, "现价"] = _positive_float(data.get("最新"))
    return out

def _save_portfolio_data(
    new_df: pd.DataFrame, meta: Dict[str, Any], source: str
) -> None:
    new_df = _enrich_portfolio(new_df)
    new_df = normalize_portfolio(new_df)
    if new_df.empty:
        cash = _safe_float(meta.get("available_cash")) or 0.0
        other = _safe_float(meta.get("other_assets")) or 0.0
        updated = dict(meta)
        updated.update({
            "market_value": 0.0,
            "floating_pnl": 0.0,
            "available_cash": cash,
            "other_assets": other,
            "total_assets": cash + other,
            "source": source,
            "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
        save_portfolio(_empty_portfolio(), updated)
        return
    market_value = float(new_df["市值"].fillna(0).sum())
    if new_df["浮动盈亏"].notna().any():
        floating_pnl = float(new_df["浮动盈亏"].fillna(0).sum())
    else:
        floating_pnl = market_value - float(
            (new_df["持仓数量"].fillna(0) * new_df["成本价"].fillna(0)).sum()
        )
    cash = _safe_float(meta.get("available_cash")) or 0.0
    other_assets = _safe_float(meta.get("other_assets"))
    if other_assets is None:
        total_hint = _safe_float(meta.get("total_assets")) or (market_value + cash)
        other_assets = max(total_hint - market_value - cash, 0.0)
    updated = dict(meta)
    updated["market_value"] = market_value
    updated["floating_pnl"] = floating_pnl
    updated["available_cash"] = cash
    updated["other_assets"] = other_assets
    updated["total_assets"] = market_value + cash + other_assets
    updated["source"] = source
    updated["as_of"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    save_portfolio(new_df, updated)

def _editor_config() -> Dict[str, Any]:
    return {
        "代码": st.column_config.TextColumn("代码", help="6 位代码，必填", width="small"),
        "持仓数量": st.column_config.NumberColumn(
            "持仓数量", format="%.0f", min_value=0, width="small"
        ),
        "成本价": st.column_config.NumberColumn(
            "成本价", format="%.3f", min_value=0.0, width="small"
        ),
    }

def render_image_import(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    st.caption(
        "上传券商持仓截图，本地 OCR 自动识别。识别结果会先进入可编辑表格，"
        "核对后再保存；图片不会上传到服务器。"
    )
    uploaded = st.file_uploader(
        "上传持仓截图",
        type=["png", "jpg", "jpeg", "webp"],
        key="portfolio_image_uploader",
    )
    if uploaded is None:
        st.info("支持常见券商 App 的持仓页截图；识别后请核对代码、数量和价格。")
        return

    st.image(uploaded, caption=uploaded.name, width=240)
    with st.spinner("正在识别图片中的持仓…"):
        ocr = _ocr_holdings_image(uploaded.getvalue())
    if not ocr["ok"]:
        st.error("图片识别失败：" + ocr["error"])
        st.info("可以切换到「直接编辑」手动填写，或使用 CSV 导入。")
        return
    if ocr["count"] == 0:
        st.warning("没有从图片中识别出持仓行，请换一张更清晰的截图，或使用手动编辑。")
        with st.expander("查看 OCR 原始文本"):
            st.text(ocr["raw"][:3000] or "（无文本）")
        return

    st.success(f"识别到 {ocr['count']} 行持仓，请核对后导入。")
    edited = st.data_editor(
        ocr["df"].reindex(columns=EDITABLE_PORTFOLIO_COLUMNS),
        num_rows="dynamic",
        width="stretch",
        hide_index=True,
        column_config=_editor_config(),
        key="ocr_portfolio_editor",
    )
    if st.button("导入识别结果", type="primary", key="import_ocr_result"):
        try:
            merged_meta = {**meta, **ocr["meta"]}
            _save_portfolio_data(edited, merged_meta, "图片识别导入")
            st.success("持仓已更新。")
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))
    with st.expander("查看 OCR 原始文本"):
        st.text(ocr["raw"][:4000])

def _classify_position(qty: Any, cost: Any) -> Optional[bool]:
    """True=自选，False=持仓，None=数量/成本只填了一个。"""
    q = _safe_float(qty)
    c = _safe_float(cost)
    if (q is None or q <= 0) and (c is None or c <= 0):
        return True
    if (q is not None and q > 0) and (c is not None and c > 0):
        return False
    return None

def render_edit_existing(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    st.caption("改数量/成本价；数量清空（0）= 自选。删除：点行尾删除按钮，再点「保存修改」生效。")
    if df.empty:
        st.info("还没有持仓或自选，请切到「新增」添加。")
        return
    base = df.reindex(columns=["代码", "名称", "持仓数量", "成本价"]).copy()
    base["持仓数量"] = pd.to_numeric(base["持仓数量"], errors="coerce").fillna(0)
    base["成本价"] = pd.to_numeric(base["成本价"], errors="coerce").fillna(0)
    edited = st.data_editor(
        base,
        num_rows="delete",
        width="stretch",
        hide_index=True,
        column_order=["名称", "持仓数量", "成本价"],
        disabled=["名称"],
        column_config={
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "持仓数量": st.column_config.NumberColumn(
                "持仓数量", format="%.0f", min_value=0.0, width="small"
            ),
            "成本价": st.column_config.NumberColumn(
                "成本价", format="%.3f", min_value=0.0, width="small"
            ),
        },
        key="edit_existing_editor",
    )
    if st.button("保存修改", type="primary", key="save_edit_existing"):
        keep = edited.copy()
        for _, row in keep.iterrows():
            qty = _safe_float(row.get("持仓数量")) or 0.0
            cost = _safe_float(row.get("成本价")) or 0.0
            if qty > 0 and cost <= 0:
                st.error(
                    f"{row.get('名称')}：有持仓数量时必须填成本价；数量清空才是自选。"
                )
                return
        keep["代码"] = base.loc[keep.index, "代码"].values
        keep["名称"] = base.loc[keep.index, "名称"].values
        keep["自选"] = [
            (_safe_float(row.get("持仓数量")) or 0.0) <= 0
            for _, row in keep.iterrows()
        ]
        try:
            _save_portfolio_data(keep, meta, "编辑已有")
            st.success("已保存。")
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))

def render_add_new(df: pd.DataFrame, meta: Dict[str, Any]) -> None:
    flash = st.session_state.pop("portfolio_flash", "")
    if flash:
        st.success(flash)
    st.caption("搜索并选择股票/ETF。勾选「加入自选」只需选代码；不勾选则数量和成本都必须填写。")
    selected: Optional[str] = None
    if SEARCHBOX_AVAILABLE:
        _render_add_stock_searchbox()
        selected = st.session_state.get("add_selected_code")
    else:
        manual = st.text_input("代码或名称", key="add_stock_manual")
        if manual.strip():
            matches = _stock_search_suggestions(manual)
            if matches:
                choice = st.selectbox(
                    "匹配结果", [m[0] for m in matches], key="add_stock_choice"
                )
                selected = dict(matches).get(choice)

    is_watch = st.checkbox(
        "加入自选（不填持仓数量和成本价）",
        value=False,
        key="add_is_watch",
    )
    qty = 0.0
    cost = 0.0
    if not is_watch:
        qty = st.number_input(
            "持仓数量",
            min_value=0.0,
            value=0.0,
            step=100.0,
            key="add_qty",
        )
        cost = st.number_input(
            "成本价",
            min_value=0.0,
            value=0.0,
            step=0.01,
            format="%.3f",
            key="add_cost",
        )

    if st.button("添加", type="primary", key="add_stock_btn"):
        code = _clean_stock_code(selected)
        if not code:
            st.error("请先搜索并选择股票/ETF，或直接输入 6 位代码。")
            return
        if is_watch:
            qty, cost = 0.0, 0.0
        else:
            if qty <= 0:
                st.error("不勾选「加入自选」时，持仓数量必须大于 0。")
                return
            if cost <= 0:
                st.error("不勾选「加入自选」时，成本价必须大于 0。")
                return

        name = code
        universe = _stock_universe()
        matched = universe[universe["代码"] == code]
        if not matched.empty:
            name = str(matched.iloc[0]["名称"])
        elif not df.empty:
            local = df[df["代码"] == code]
            if not local.empty:
                name = str(local.iloc[0]["名称"])

        new_row = {column: "" for column in PORTFOLIO_COLUMNS}
        new_row.update({
            "代码": code,
            "名称": name,
            "持仓数量": float(qty),
            "可用数量": float(qty),
            "成本价": float(cost),
            "现价": None,
            "市值": None if not is_watch else 0.0,
            "浮动盈亏": None if not is_watch else 0.0,
            "盈亏比例": None if not is_watch else 0.0,
            "资产类型": "ETF/基金" if code.startswith(("5", "1")) else "股票",
            "板块": "—",
            "备注": "",
            "自选": bool(is_watch),
        })
        base = df.copy()
        if not base.empty and (base["代码"] == code).any():
            idx = base.index[base["代码"] == code][0]
            for key, value in new_row.items():
                if key == "名称" and str(base.at[idx, "名称"]).strip():
                    continue
                base.at[idx, key] = value
        else:
            base = pd.concat([base, pd.DataFrame([new_row])], ignore_index=True)
        try:
            _save_portfolio_data(base, meta, "新增")
            st.session_state["portfolio_flash"] = (
                f"{'已加入自选' if is_watch else '已加入持仓'}：{name}（{code}）"
            )
            st.session_state.pop("add_selected_code", None)
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.error("保存失败：" + _human_error(exc))

def _render_add_stock_searchbox() -> None:
    def _on_submit(value: Any) -> None:
        st.session_state["add_selected_code"] = str(value).strip()
        st.rerun(scope="app")

    selected = st_searchbox(
        _stock_search_suggestions,
        placeholder="输入代码或名称",
        label="新增股票 / ETF",
        default=None,
        default_options=_stock_search_suggestions(""),
        key="add_stock_searchbox",
        clear_on_submit=False,
        edit_after_submit="option",
        debounce=300,
        min_execution_time=0,
        style_absolute=True,
        rerun_scope="app",
        submit_function=_on_submit,
    )
    if selected:
        st.session_state["add_selected_code"] = str(selected).strip()
    st.markdown("<div style='height: 6px;'></div>", unsafe_allow_html=True)
