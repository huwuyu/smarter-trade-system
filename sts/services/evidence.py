"""AI 诊断的「数值真实性算术反查」。

大模型阶段一允许在 ``evidence`` 里引用具体价格/均线/高低点。它经常编得很像真的，
所以这里把 JSON 里出现的数字抽出来，与本地 DataFrame 的真实数值逐一比对：

- 偏差在 ``tolerance``（默认 2%）以内 → 视为"有据可查"；
- 找不到对应真实值 → 记入 ``unsupported``，按条数扣减置信度；
- 证据造假过多（≥3 条 或 未命中率 > 50%）→ ``force_wait=True``，
  由 ``ai_diagnosis`` 把 ``gate_result`` 强制降级为 ``wait``。

只做"反查"，不做"自然语言理解"：结果可复现、可单测，不引入新依赖。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

DEFAULT_TOLERANCE = 0.02
PENALTY_PER_FACT = 10
MAX_PENALTY = 40
SEVERE_COUNT = 3
SEVERE_RATIO = 0.5

# 数字后面跟这些单位时不是价格（窗口/涨跌幅/倍数），直接跳过
_UNIT_SUFFIXES = ("日", "根", "条", "个交易日", "%", "％", "倍", "次", "成", "手", "股", "亿", "万")
_NUM_RE = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?)(?![\w.])")

_PRICE_WORDS = ("收盘", "现价", "价格", "报收", "站上", "跌破", "突破", "收盘价")
_HIGH_WORDS = ("最高", "高点", "前高", "压力")
_LOW_WORDS = ("最低", "低点", "支撑", "止损", "前低")
_MA_PATTERNS = (
    ("ma60", ("ma60", "60日线", "60 日线", "季线")),
    ("ma20", ("ma20", "20日线", "20 日线", "20日均线", "月线")),
    ("ma10", ("ma10", "10日线", "10 日线", "10日均线")),
    ("ma5", ("ma5", "5日线", "5 日线", "5日均线", "五日线")),
)


def frame_references(df: Optional[pd.DataFrame]) -> Dict[str, float]:
    """从日线 DataFrame 算出可被 evidence 引用的参考数值。"""
    if df is None or getattr(df, "empty", True):
        return {}
    out: Dict[str, float] = {}
    try:
        close = pd.to_numeric(df["收盘"], errors="coerce").dropna()
        if close.empty:
            return {}
        last = float(close.iloc[-1])
        out["close"] = last
        for window in (5, 10, 20, 60):
            if len(close) >= window:
                out[f"ma{window}"] = float(close.iloc[-window:].mean())
        for window in (5, 20):
            if len(df) >= 1:
                high = pd.to_numeric(df["最高"], errors="coerce").dropna()
                low = pd.to_numeric(df["最低"], errors="coerce").dropna()
                if not high.empty:
                    out[f"high{window}"] = float(high.iloc[-window:].max())
                if not low.empty:
                    out[f"low{window}"] = float(low.iloc[-window:].min())
                # "前高/前低" 引用的是不含当根的历史区间
                if window == 20 and len(high) >= 21:
                    out["high20_prev"] = float(high.iloc[-21:-1].max())
                if window == 20 and len(low) >= 21:
                    out["low20_prev"] = float(low.iloc[-21:-1].min())
        # ATR14（绝对值，不是百分比）
        if len(df) >= 15 and {"最高", "最低", "收盘"} <= set(df.columns):
            high = pd.to_numeric(df["最高"], errors="coerce")
            low = pd.to_numeric(df["最低"], errors="coerce")
            prev = close.shift(1)
            tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
            atr = float(tr.iloc[-14:].mean())
            if np.isfinite(atr) and atr > 0:
                out["atr"] = atr
    except Exception:  # noqa: BLE001 - 参考值算不出就不做反查
        return out
    return {k: v for k, v in out.items() if isinstance(v, float) and np.isfinite(v) and v != 0}


def _candidate_contexts(diag: Dict[str, Any]) -> List[str]:
    """收集所有可能引用数值的文本片段。"""
    texts: List[str] = []
    for signal in diag.get("key_signals") or []:
        if isinstance(signal, dict):
            for key in ("what", "evidence"):
                value = signal.get(key)
                if value:
                    texts.append(str(value))
    for key in ("structure_notes",):
        if diag.get(key):
            texts.append(str(diag[key]))
    for key in ("watch_points", "gate_reasons"):
        for item in diag.get(key) or []:
            if item:
                texts.append(str(item))
    return texts


def _select_refs(context: str) -> List[str]:
    """根据数字附近的文字，决定它应该和哪些参考值比。"""
    text = context.lower().replace(" ", "")
    refs: List[str] = []
    for key, words in _MA_PATTERNS:
        if any(w.replace(" ", "") in text for w in words):
            refs.append(key)
            break
    if "atr" in text:
        refs.append("atr")
    if any(w in context for w in _HIGH_WORDS):
        refs.extend(["high5", "high20", "high20_prev"])
    if any(w in context for w in _LOW_WORDS):
        refs.extend(["low5", "low20", "low20_prev"])
    if any(w in context for w in _PRICE_WORDS):
        refs.append("close")
    if not refs:
        refs = ["close", "ma5", "ma10", "ma20", "ma60", "high5", "high20",
                "high20_prev", "low5", "low20", "low20_prev", "atr"]
    return refs


def _extract_facts(text: str) -> List[Tuple[float, str]]:
    facts: List[Tuple[float, str]] = []
    for match in _NUM_RE.finditer(text):
        raw = match.group(1)
        tail = text[match.end(): match.end() + 4].lstrip()
        if tail.startswith(_UNIT_SUFFIXES):
            continue
        if "." not in raw and len(raw.lstrip("-")) < 3:
            # "2 ATR" / "H2" 这类小整数通常是窗口或计数，不当作价格
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if not np.isfinite(value) or value <= 0:
            continue
        context = text[max(0, match.start() - 14): match.end() + 14]
        facts.append((value, context))
    return facts


def validate_evidence_grounding(
    stage1_json: Optional[Dict[str, Any]],
    df: Optional[pd.DataFrame],
    *,
    tolerance: float = DEFAULT_TOLERANCE,
) -> Dict[str, Any]:
    """把阶段一 JSON 里的数值与真实行情比对。

    返回结构（可直接落盘进审计记录）::

        {"checked": 3, "unsupported": [{"value":..., "context":..., "expected":...}],
         "penalty": 20, "adjusted_confidence": 55, "force_wait": False,
         "references": {...}, "notes": [...]}
    """
    references = frame_references(df)
    result: Dict[str, Any] = {
        "checked": 0,
        "grounded": [],
        "unsupported": [],
        "penalty": 0,
        "confidence": None,
        "adjusted_confidence": None,
        "force_wait": False,
        "references": {k: round(v, 3) for k, v in references.items()},
        "notes": [],
    }
    if not isinstance(stage1_json, dict):
        result["notes"].append("没有可反查的诊断 JSON")
        return result
    if not references:
        result["notes"].append("缺少行情数据，跳过数值反查")
        return result

    checked = 0
    grounded: List[Dict[str, Any]] = []
    unsupported: List[Dict[str, Any]] = []
    for text in _candidate_contexts(stage1_json):
        for value, context in _extract_facts(text):
            refs = [references[key] for key in _select_refs(context) if key in references]
            if not refs:
                continue
            checked += 1
            best = min(refs, key=lambda ref: abs(value - ref) / ref)
            deviation = abs(value - best) / best
            if deviation <= tolerance:
                grounded.append({"value": value, "matched": round(best, 3),
                                 "deviation": round(deviation * 100, 2), "context": context})
            else:
                unsupported.append({
                    "value": value,
                    "expected": round(best, 3),
                    "deviation": round(deviation * 100, 1),
                    "context": context,
                })

    result["checked"] = checked
    result["grounded"] = grounded
    result["unsupported"] = unsupported

    if checked == 0:
        result["notes"].append("未提取到可反查的数值（不扣分）")
        return result

    ratio = len(unsupported) / checked
    penalty = min(MAX_PENALTY, PENALTY_PER_FACT * len(unsupported))
    confidence = stage1_json.get("confidence")
    try:
        confidence_f = float(confidence)
    except (TypeError, ValueError):
        confidence_f = 0.0
    adjusted = max(0.0, min(100.0, confidence_f - penalty))
    force_wait = len(unsupported) >= SEVERE_COUNT or (checked >= 2 and ratio > SEVERE_RATIO)

    result.update({
        "penalty": penalty,
        "confidence": confidence_f,
        "adjusted_confidence": adjusted,
        "ratio": round(ratio, 3),
        "force_wait": force_wait,
    })
    if unsupported:
        sample = "；".join(
            f"{u['value']}（真实约 {u['expected']}，偏差 {u['deviation']}%）"
            for u in unsupported[:3]
        )
        result["notes"].append(f"证据与行情不符 {len(unsupported)}/{checked} 条：{sample}")
    if penalty:
        result["notes"].append(f"置信度 {confidence_f:.0f} → {adjusted:.0f}（扣 {penalty}）")
    if force_wait:
        result["notes"].append("证据造假严重，强制降级为 wait")
    return result


def describe_grounding(result: Optional[Dict[str, Any]]) -> str:
    """给 Markdown / 日志用的一句话摘要。"""
    if not result:
        return ""
    checked = int(result.get("checked") or 0)
    if not checked:
        return "数值反查：未提取到可核对数值"
    bad = len(result.get("unsupported") or [])
    return (
        f"数值反查：{checked} 条证据中 {bad} 条与真实行情不符"
        + (f"（置信度扣 {result.get('penalty')}）" if result.get("penalty") else "")
        + ("；已强制等待" if result.get("force_wait") else "")
    )
