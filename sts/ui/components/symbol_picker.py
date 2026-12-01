"""公共「标的切换」组件：决定"现在看哪只股票"，并为任意页面提供候选池。

每个页面自己写一份默认标的是重复劳动，也容易各页不一致，所以统一到这里：

- **优先级**：URL ``?symbol=`` > 最近浏览 > 持仓（市值降序）> 自选 > 无；
- **候选池**：持仓 / 自选 / 最近浏览，渲染成一个下拉框，切换即写回 URL；
- **不做模糊搜索**：侧边栏的全局搜索框（``st_searchbox``）是唯一搜索入口，
  这里只负责"在已经关注的标的之间切换"，两个职责不混。

页面用法（见 ``sts/ui/pages/chart.py``）::

    current = symbol_picker.resolve(router.route().symbol)
    if current is None:
        ...  # 空态：没有持仓/自选/最近，引导去搜索
    symbol_picker.render(current)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd
import streamlit as st

from sts.core.common import _safe_float
from sts.data.portfolio_store import _clean_stock_code, load_portfolio

RECENT_KEY = "recent_symbols"
RECENT_MAX = 8
SYMBOL_INPUT_KEY = "symbol_input"

GROUP_HOLDING = "持仓"
GROUP_WATCH = "自选"
GROUP_RECENT = "最近"


@dataclass(frozen=True)
class Target:
    """候选池里的一条标的。"""

    code: str
    name: str
    group: str

    @property
    def label(self) -> str:
        return f"{self.group} · {self.name} {self.code}" if self.name else f"{self.group} · {self.code}"


def normalize_symbol(raw: Any) -> str:
    """规范化股票代码：去掉 SH/SZ/BJ 前缀、``.SH`` 后缀与空格，校验 6 位数字。"""
    text = re.sub(r"\s+", "", str(raw or "")).upper()
    text = re.sub(r"^(SH|SZ|BJ)[.:]?", "", text)
    text = re.sub(r"[.](SH|SZ|BJ)$", "", text)
    text = re.sub(r"\.0$", "", text)
    if not re.fullmatch(r"\d{6}", text):
        raise ValueError("请输入 6 位 A 股代码，例如 600519、000001、300750。")
    return text


# ---------------------------------------------------------------------------
# 纯函数（不碰 session_state，方便单测）
# ---------------------------------------------------------------------------
def _market_value(row: pd.Series) -> float:
    for key in ("市值", "market_value", "持仓市值"):
        value = _safe_float(row.get(key))
        if value is not None:
            return float(value)
    return 0.0


def targets_from_portfolio(df: pd.DataFrame) -> List[Target]:
    """持仓在前（按市值降序），自选次之；代码去重，保持首次出现的分组。"""
    if df is None or df.empty:
        return []
    best: Dict[str, Target] = {}
    values: Dict[str, float] = {}
    for _, row in df.iterrows():
        code = _clean_stock_code(row.get("代码"))
        if not code:
            continue
        name = str(row.get("名称") or "").strip()
        raw_watch = row.get("自选")
        is_watch = bool(raw_watch) if not pd.isna(raw_watch) else False
        qty = _safe_float(row.get("持仓数量")) or 0.0
        is_held = qty > 0
        # 0 持仓且已移出自选的残留行不再进候选池，否则会显示成「持仓」。
        if not is_held and not is_watch:
            continue
        values[code] = max(values.get(code, 0.0), _market_value(row))
        prev = best.get(code)
        # 同一代码既在持仓又在自选时，按"持仓"对待
        if prev is None or (prev.group == GROUP_WATCH and is_held):
            best[code] = Target(
                code=code,
                name=name or (prev.name if prev else ""),
                group=GROUP_HOLDING if is_held else GROUP_WATCH,
            )
    held = sorted(
        (t for t in best.values() if t.group == GROUP_HOLDING),
        key=lambda t: values.get(t.code, 0.0),
        reverse=True,
    )
    watched = sorted(
        (t for t in best.values() if t.group == GROUP_WATCH),
        key=lambda t: values.get(t.code, 0.0),
        reverse=True,
    )
    return held + watched


def merge_targets(base: Sequence[Target], recent: Sequence[str]) -> List[Target]:
    """持仓/自选 + 最近浏览（去重，最近浏览排最后）。"""
    out = list(base)
    seen = {t.code for t in out}
    for code in recent:
        clean = str(code or "").strip()
        if not clean or clean in seen:
            continue
        out.append(Target(code=clean, name="", group=GROUP_RECENT))
        seen.add(clean)
    return out


def resolve_from(url_symbol: Any, recent: Sequence[str], targets: Sequence[Target]) -> Optional[str]:
    """按优先级给出默认标的；都没有则返回 ``None``（页面据此走空态）。"""
    for candidate in (url_symbol, *(recent or ()), *((t.code for t in targets) or ())):
        clean = _clean_stock_code(candidate)
        if clean:
            return clean
    return None


def push_recent(recent: Sequence[str], code: str, limit: int = RECENT_MAX) -> List[str]:
    clean = str(code or "").strip()
    if not clean:
        return list(recent)
    rest = [c for c in recent if c != clean]
    return [clean, *rest][:limit]


# ---------------------------------------------------------------------------
# session_state / URL
# ---------------------------------------------------------------------------
def _recent() -> List[str]:
    raw = st.session_state.get(RECENT_KEY)
    if not isinstance(raw, list):
        return []
    return [str(c) for c in raw if str(c).strip()]


def remember(code: str) -> None:
    """把标的推到"最近浏览"队首。"""
    st.session_state[RECENT_KEY] = push_recent(_recent(), code)


def _lookup_name(code: str) -> str:
    """临时标的（不在持仓/自选/最近里）的名称，取不到就留空。"""
    try:
        from sts.data.universe import _stock_universe

        uni = _stock_universe()
        hit = uni.loc[uni["代码"] == code, "名称"]
        if not hit.empty:
            return str(hit.iloc[0])
    except Exception:  # noqa: BLE001
        pass
    return ""


def targets() -> List[Target]:
    """当前可切换的候选池：持仓 → 自选 → 最近浏览。"""
    try:
        df, _ = load_portfolio()
    except Exception:  # noqa: BLE001
        df = pd.DataFrame()
    return merge_targets(targets_from_portfolio(df), _recent())


def resolve(url_symbol: Any = None) -> Optional[str]:
    """页面入口调它拿默认标的；返回 ``None`` 表示没有任何上下文。"""
    return resolve_from(url_symbol or st.session_state.get(SYMBOL_INPUT_KEY), _recent(), targets())


def set_symbol(code: str) -> str:
    """切到某只标的：写 session + URL，返回规范化后的代码。"""
    clean = normalize_symbol(code)
    st.session_state[SYMBOL_INPUT_KEY] = clean
    remember(clean)
    if str(st.query_params.get("symbol") or "") != clean:
        st.query_params["symbol"] = clean
    return clean


def render(current: Optional[str], key: str = "symbol_picker") -> Optional[str]:
    """下拉切换当前标的（持仓 / 自选 / 最近浏览）。"""
    pool = targets()
    codes = [t.code for t in pool]
    labels: Dict[str, str] = {t.code: t.label for t in pool}
    if current and current not in labels:
        codes = [current, *codes]
        labels[current] = f"当前 · {_lookup_name(current)} {current}"
    if not codes:
        return current

    widget_key = f"{key}_select"
    index = codes.index(current) if current in codes else 0
    # 从别处（搜索框 / 链接）跳过来时，让下拉框跟着 URL 走，别停留在上一次的选择
    if current and st.session_state.get(widget_key) not in (None, current):
        st.session_state[widget_key] = current

    def _on_change() -> None:
        picked = str(st.session_state.get(widget_key) or "")
        if picked:
            set_symbol(picked)

    st.selectbox(
        "当前标的",
        codes,
        index=index,
        key=widget_key,
        format_func=lambda code: labels.get(code, code),
        on_change=_on_change,
        help="在持仓 / 自选 / 最近浏览之间切换；要看全市场其它股票，用左侧搜索框输入代码或名称。",
    )
    return str(st.session_state.get(widget_key) or current or "")


__all__ = [
    "Target",
    "normalize_symbol",
    "targets_from_portfolio",
    "merge_targets",
    "resolve_from",
    "push_recent",
    "targets",
    "resolve",
    "remember",
    "set_symbol",
    "render",
]
