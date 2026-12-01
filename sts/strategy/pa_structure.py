"""PA 结构特征层 —— 把 Al Brooks 价格行为体系里「可计算」的部分落到日线上。

背景：PA_Agent（rosemarycox5334-debug/PA_Agent）把 K 线结构先算成结构化特征再交给
大模型，而不是让模型看截图或自由发挥。本模块移植的是**特征层**，不是它的全部策略：

1. **周期频谱**（market cycle）：尖峰 spike → 紧通道 tight channel → 正常/宽通道
   normal/broad channel → 震荡区间 trading range → 极端区间 extreme TR。趋势与区间
   是连续频谱，不是二值判断。
2. **Always-In 方向**：以 EMA20 与摆动结构（HH/HL、LH/LL）联合判定，回答「现在默认
   该站哪边」。
3. **腿与计数**：摆动腿数量、H1/H2/L1/L2 回撤计数、三推/楔形风险。
4. **突破状态**：区间突破、跟进、失败突破（回到区间内）、缺口、20 根均线缺口棒。
5. **测量移动与磁力位**：测量移动目标、前高前低、整数关口。
6. **交易者方程**：把「胜率 × 回报 vs 败率 × 风险」算成一个可比较的期望值。

设计约束（与 STS 其它模块一致）：
- 纯函数、不联网、不写文件，方便单测与回测复用；
- 输出全部是可解释的 dict，每个结论都带 ``evidence`` 文本；
- 概率锚点只作**定性参考**：A 股没有做过同口径验证，注释里明确标注，禁止当精确胜率用。

用法::

    from sts.strategy import pa_structure as pa
    snap = pa.snapshot(df)          # df 至少 40 根日线，中文列名
    print(snap["regime"], snap["always_in"], snap["h_count"])
    print(snap["text"])             # 可直接拼进大模型 prompt
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from sts.strategy.entry_rules import prepare_frame

# 周期频谱枚举（顺序即「趋势 → 区间」的连续性）
REGIMES = (
    "spike",
    "tight_channel",
    "normal_channel",
    "broad_channel",
    "trading_range",
    "extreme_tr",
    "unknown",
)

REGIME_CN = {
    "spike": "尖峰",
    "tight_channel": "紧通道",
    "normal_channel": "正常通道",
    "broad_channel": "宽通道",
    "trading_range": "震荡区间",
    "extreme_tr": "极端区间",
    "unknown": "结构不明",
}

ALWAYS_IN_CN = {
    "long": "偏多（Always-In Long）",
    "long_weak": "偏多但结构走弱",
    "neutral": "中性（无明确 Always-In）",
    "short_weak": "偏空但结构走弱",
    "short": "偏空（Always-In Short）",
}

MIN_BARS = 40


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _f(value: Any) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _safe_div(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _atr_abs(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat(
        [(high - low), (high - prev).abs(), (low - prev).abs()], axis=1
    ).max(axis=1)
    return tr.rolling(n, min_periods=1).mean()


def _ema(close: pd.Series, span: int = 20) -> pd.Series:
    return close.ewm(span=span, adjust=False).mean()


def _pivots(high: np.ndarray, low: np.ndarray, k: int = 2) -> List[Dict[str, Any]]:
    """分形摆动点：左右各 k 根都不超过它。返回按时间排序的 H/L 序列。"""
    out: List[Dict[str, Any]] = []
    n = len(high)
    for i in range(k, n - k):
        window_h = high[i - k: i + k + 1]
        window_l = low[i - k: i + k + 1]
        if high[i] >= window_h.max() - 1e-9:
            out.append({"i": i, "kind": "H", "price": float(high[i])})
        if low[i] <= window_l.min() + 1e-9:
            out.append({"i": i, "kind": "L", "price": float(low[i])})
    # 同一根既 H 又 L 时按实体方向保留更极端的一侧
    out.sort(key=lambda p: (p["i"], p["kind"]))
    dedup: List[Dict[str, Any]] = []
    for p in out:
        if dedup and dedup[-1]["i"] == p["i"]:
            prev = dedup[-1]
            if p["kind"] == "H" and p["price"] > prev["price"]:
                dedup[-1] = p
            elif p["kind"] == "L" and p["price"] < prev["price"]:
                dedup[-1] = p
            continue
        dedup.append(p)
    return dedup


def _alternate(pivots: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把连续同类摆动点压成一个（只保留更极端的），保证 H/L 交替。"""
    out: List[Dict[str, Any]] = []
    for p in pivots:
        if out and out[-1]["kind"] == p["kind"]:
            if (p["kind"] == "H" and p["price"] > out[-1]["price"]) or (
                p["kind"] == "L" and p["price"] < out[-1]["price"]
            ):
                out[-1] = p
            continue
        out.append(p)
    return out


# ---------------------------------------------------------------------------
# 单根 K 线：实体 / 影线 / 类型
# ---------------------------------------------------------------------------
def bar_profile(d: pd.DataFrame, i: int) -> Dict[str, Any]:
    """第 i 根 K 线的形状描述（不涉及上下文）。"""
    o = float(d["开盘"].iloc[i])
    h = float(d["最高"].iloc[i])
    l = float(d["最低"].iloc[i])
    c = float(d["收盘"].iloc[i])
    rng = h - l
    body = abs(c - o)
    if rng <= 0:
        return {"type": "flat", "range": 0.0, "body": 0.0, "close_pos": 0.5,
                "upper_tail": 0.0, "lower_tail": 0.0, "direction": 0}

    upper = h - max(o, c)
    lower = min(o, c) - l
    close_pos = (c - l) / rng
    direction = 1 if c > o else (-1 if c < o else 0)

    prev_h = float(d["最高"].iloc[i - 1]) if i > 0 else h
    prev_l = float(d["最低"].iloc[i - 1]) if i > 0 else l
    inside = h <= prev_h and l >= prev_l
    outside = h > prev_h and l < prev_l

    if rng < 1e-9:
        kind = "flat"
    elif inside:
        kind = "inside"
    elif outside:
        kind = "outside"
    elif body <= 0.25 * rng and upper >= 0.3 * rng and lower >= 0.3 * rng:
        kind = "doji"
    elif direction > 0 and close_pos >= 0.7 and body >= 0.55 * rng:
        kind = "trend_bull"
    elif direction < 0 and close_pos <= 0.3 and body >= 0.55 * rng:
        kind = "trend_bear"
    elif close_pos >= 0.66 and lower >= 0.45 * rng and body <= 0.6 * rng:
        kind = "reversal_bull"
    elif close_pos <= 0.34 and upper >= 0.45 * rng and body <= 0.6 * rng:
        kind = "reversal_bear"
    else:
        kind = "normal"

    return {
        "type": kind,
        "range": round(rng, 4),
        "body": round(body, 4),
        "body_ratio": round(body / rng, 3),
        "close_pos": round(close_pos, 3),
        "upper_tail": round(upper / rng, 3),
        "lower_tail": round(lower / rng, 3),
        "direction": direction,
    }


BAR_CN = {
    "trend_bull": "多头趋势棒",
    "trend_bear": "空头趋势棒",
    "reversal_bull": "下影反转棒",
    "reversal_bear": "上影反转棒",
    "doji": "十字星",
    "inside": "内包线",
    "outside": "外包线",
    "normal": "普通棒",
    "flat": "一字棒",
}


# ---------------------------------------------------------------------------
# 周期频谱
# ---------------------------------------------------------------------------
def classify_cycle(d: pd.DataFrame, i: int) -> Dict[str, Any]:
    """判定第 i 根收盘时市场处于频谱何处。

    规则是**可复核的阈值组合**，不是拟合出来的黑箱；每条结论都带 evidence。
    """
    close = d["收盘"].astype(float)
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    atr = _atr_abs(high, low, close)
    ema = _ema(close)

    px = float(close.iloc[i])
    atr_v = float(atr.iloc[i]) or max(px * 0.01, 1e-6)
    ema_v = float(ema.iloc[i])
    slope_bars = min(10, i)
    slope = (ema_v / float(ema.iloc[i - slope_bars]) - 1) * 100 if slope_bars else 0.0

    lo_i = max(0, i - 19)
    hi20 = float(high.iloc[lo_i: i + 1].max())
    lo20 = float(low.iloc[lo_i: i + 1].min())
    width = (hi20 - lo20) / atr_v if atr_v else 0.0

    # 同侧连续收盘（相对 EMA20）
    side = 0
    consec = 0
    for j in range(i, max(-1, i - 30), -1):
        s = 1 if float(close.iloc[j]) > float(ema.iloc[j]) else -1
        if side == 0:
            side = s
        if s != side:
            break
        consec += 1

    # 窗口内趋势棒占比，以及最大回撤深度（ATR 计）
    trend_bars = 0
    for j in range(lo_i, i + 1):
        p = bar_profile(d, j)
        if p["type"] in ("trend_bull", "trend_bear"):
            trend_bars += 1
    trend_ratio = trend_bars / (i - lo_i + 1)

    if side > 0:
        run_max = low.iloc[lo_i: i + 1].cummax()
    else:
        run_max = high.iloc[lo_i: i + 1].cummin()
    pull_atr = 0.0
    if len(run_max):
        if side > 0:
            pull_atr = float((run_max - low.iloc[lo_i: i + 1]).max()) / atr_v
        else:
            pull_atr = float((high.iloc[lo_i: i + 1] - run_max).abs().max()) / atr_v

    move5 = float(close.iloc[i] - close.iloc[max(0, i - 5)])
    net20 = (px - float(close.iloc[max(0, i - 19)])) / atr_v if atr_v else 0.0
    # 尖峰要用「启动前的 ATR」做分母：当前 ATR 已经被尖峰本身放大
    atr_prev = float(atr.iloc[max(0, i - 5)]) or atr_v
    trend_recent = 0
    for j in range(max(0, i - 4), i + 1):
        if bar_profile(d, j)["type"] in ("trend_bull", "trend_bear"):
            trend_recent += 1
    evidence: List[str] = []
    regime = "unknown"

    # 「有方向」要同时满足：EMA 斜率 + 净位移，避免随机游走被误判成通道
    directional = abs(slope) >= 1.0 and abs(net20) >= 2.0

    if abs(move5) >= 3.0 * atr_prev and trend_recent >= 3 and consec >= 4:
        regime = "spike"
        evidence.append(
            f"5 根位移 {move5 / atr_prev:+.1f} 倍启动前 ATR、近 5 根趋势棒 {trend_recent}/5"
        )
    elif consec >= 10 and abs(slope) >= 0.8 and pull_atr <= 1.2 and trend_ratio >= 0.25:
        regime = "tight_channel"
        evidence.append(f"连续 {consec} 根站{('上' if side > 0 else '下')}方、EMA20 10 根斜率 {slope:+.1f}%")
    elif directional:
        if pull_atr > 2.2 or pull_atr > 0.66 * width:
            regime = "broad_channel"
            evidence.append(
                f"顺向斜率 {slope:+.1f}%、净位移 {net20:+.1f} ATR，但回撤深达 {pull_atr:.1f} ATR"
            )
        else:
            regime = "normal_channel"
            evidence.append(
                f"顺向斜率 {slope:+.1f}%、净位移 {net20:+.1f} ATR、回撤 {pull_atr:.1f} ATR"
            )
    elif width >= 2.5:
        regime = "extreme_tr" if width >= 6 else "trading_range"
        evidence.append(
            f"EMA20 斜率 {slope:+.1f}%、净位移 {net20:+.1f} ATR、20 日振幅 {width:.1f} ATR"
        )
    else:
        evidence.append(f"斜率 {slope:+.1f}%、振幅 {width:.1f} ATR，尚未形成清晰结构")

    return {
        "regime": regime,
        "regime_cn": REGIME_CN[regime],
        "direction": 1 if side > 0 else (-1 if side < 0 else 0),
        "slope10": round(slope, 2),
        "width_atr": round(width, 2),
        "pullback_atr": round(pull_atr, 2),
        "consec_side": consec,
        "trend_ratio": round(trend_ratio, 2),
        "evidence": evidence,
    }


# ---------------------------------------------------------------------------
# Always-In / 摆动结构 / 腿
# ---------------------------------------------------------------------------
def always_in(d: pd.DataFrame, pivots: Sequence[Dict[str, Any]], i: int) -> Dict[str, Any]:
    """EMA20 + 摆动结构联合判定默认方向。"""
    close = d["收盘"].astype(float)
    ema = _ema(close)
    px, ema_v = float(close.iloc[i]), float(ema.iloc[i])
    above = px > ema_v

    recent = [p for p in pivots if p["i"] <= i]
    hs = [p for p in recent if p["kind"] == "H"][-3:]
    ls = [p for p in recent if p["kind"] == "L"][-3:]
    hh = len(hs) >= 2 and hs[-1]["price"] > hs[-2]["price"]
    hl = len(ls) >= 2 and ls[-1]["price"] > ls[-2]["price"]
    lh = len(hs) >= 2 and hs[-1]["price"] < hs[-2]["price"]
    ll = len(ls) >= 2 and ls[-1]["price"] < ls[-2]["price"]

    if above and hh and hl:
        state, note = "long", "价在 EMA20 上方，且高点低点同步抬升"
    elif above and not (lh and ll):
        state, note = "long_weak", "价在 EMA20 上方，但摆动结构未同步抬升"
    elif (not above) and ll and lh:
        state, note = "short", "价在 EMA20 下方，且高点低点同步下移"
    elif (not above) and not (hh and hl):
        state, note = "short_weak", "价在 EMA20 下方，但摆动结构未同步下移"
    else:
        state, note = "neutral", "价格与摆动结构方向冲突"

    return {
        "state": state,
        "state_cn": ALWAYS_IN_CN[state],
        "above_ema20": bool(above),
        "ema20": round(ema_v, 3),
        "dist_ema_pct": round((px / ema_v - 1) * 100, 2) if ema_v else None,
        "hh": hh, "hl": hl, "lh": lh, "ll": ll,
        "note": note,
    }


def legs(pivots: Sequence[Dict[str, Any]], i: int) -> Dict[str, Any]:
    """最近一段趋势里的腿数与三推风险。"""
    recent = _alternate([p for p in pivots if p["i"] <= i])[-9:]
    if len(recent) < 2:
        return {"count": 0, "legs": [], "third_push": False, "wedge_risk": False}

    seq: List[Dict[str, Any]] = []
    for a, b in zip(recent, recent[1:]):
        seq.append({
            "from": a["price"], "to": b["price"], "kind": a["kind"] + "→" + b["kind"],
            "size": round(abs(b["price"] - a["price"]), 4),
            "bars": b["i"] - a["i"],
        })

    # 三推：同向摆动点连续 3 次创新极值，且最后一段力度弱于前一段
    hs = [p for p in recent if p["kind"] == "H"]
    ls = [p for p in recent if p["kind"] == "L"]
    third_up = len(hs) >= 3 and hs[-1]["price"] > hs[-2]["price"] > hs[-3]["price"]
    third_dn = len(ls) >= 3 and ls[-1]["price"] < ls[-2]["price"] < ls[-3]["price"]
    wedge = False
    if third_up and len(seq) >= 2:
        wedge = seq[-1]["size"] < seq[-2]["size"] * 0.8
    if third_dn and len(seq) >= 2:
        wedge = seq[-1]["size"] < seq[-2]["size"] * 0.8

    return {
        "count": len(seq),
        "legs": seq[-4:],
        "third_push": bool(third_up or third_dn),
        "third_push_side": "up" if third_up else ("down" if third_dn else ""),
        "wedge_risk": bool(wedge),
    }


# ---------------------------------------------------------------------------
# 形态标签：最终旗形 / 主要趋势反转 / 楔形
#
# 这些标签只用于「加严」——出现时拒绝追单或降级观察，**永远不产生买点**。
# 依据 PA_Agent 的实证结论：形态在对照随机基线后大多没有统计优势，所以它们
# 只能当风险描述，不能当交易信号。
# ---------------------------------------------------------------------------
def final_flag(d: pd.DataFrame, pivots: Sequence[Dict[str, Any]], i: int) -> Dict[str, Any]:
    """趋势末端的最终旗形风险：强趋势 + 高位/低位窄幅整理 + 突破失败。"""
    close = d["收盘"].astype(float)
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    atr = _atr_abs(high, low, close)
    px = float(close.iloc[i])
    atr_v = float(atr.iloc[i]) or max(px * 0.01, 1e-6)

    look = 5
    w0 = max(0, i - look)
    w1 = max(w0, i - 1)
    hi5 = float(high.iloc[w0:w1 + 1].max())
    lo5 = float(low.iloc[w0:w1 + 1].min())
    tight = (hi5 - lo5) <= 1.6 * atr_v

    hi20 = float(high.iloc[max(0, i - 19):i + 1].max())
    lo20 = float(low.iloc[max(0, i - 19):i + 1].min())
    pos = (px - lo20) / (hi20 - lo20) if hi20 > lo20 else 0.5
    side = "up" if pos >= 0.75 else ("down" if pos <= 0.25 else "")

    # 前置脉冲：旗形之前的 20 根位移，或最近一条腿，取较大者
    j0, j1 = max(0, i - 25), max(0, i - 5)
    impulse = abs(float(close.iloc[j1]) - float(close.iloc[j0])) / atr_v if j1 > j0 else 0.0
    recent = _alternate([p for p in pivots if p["i"] <= i])[-6:]
    for a, b in zip(recent, recent[1:]):
        impulse = max(impulse, abs(b["price"] - a["price"]) / atr_v)

    # 突破失败：当前 K 线冲出整理区又收回
    failed_up = float(high.iloc[i]) > hi5 and px < hi5
    failed_dn = float(low.iloc[i]) < lo5 and px > lo5
    failed = (side == "up" and failed_up) or (side == "down" and failed_dn)

    is_ff = bool(tight and side and impulse >= 1.8)
    evidence: List[str] = []
    if is_ff:
        evidence.append(f"{look} 根振幅 {(hi5 - lo5) / atr_v:.1f} ATR 的窄幅整理")
        evidence.append(f"此前有 {impulse:.1f} ATR 的脉冲腿")
        evidence.append(f"价格位于 20 日区间 {'上' if side == 'up' else '下'}沿（{pos:.0%}）")
        if failed:
            evidence.append("向突破方向冲出后收回，符合最终旗形的失败特征")

    return {
        "is_final_flag": is_ff,
        "side": side,
        "confirmed": bool(is_ff and failed),
        "impulse_atr": round(impulse, 2),
        "pos20": round(pos, 2),
        "evidence": evidence,
    }


def mtr_state(d: pd.DataFrame, pivots: Sequence[Dict[str, Any]], i: int) -> Dict[str, Any]:
    """主要趋势反转（MTR）四组件计数：趋势、均线破位、极点测试失败、结构位移。

    只统计**反向**证据；组件 >=3 才算 MTR，==2 记为观察。这里不做方向预测，
    只是判断「原来的顺势是否已经失效」。
    """
    close = d["收盘"].astype(float)
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    ema = _ema(close)
    atr = _atr_abs(high, low, close)
    px = float(close.iloc[i])
    atr_v = float(atr.iloc[i]) or max(px * 0.01, 1e-6)

    # 趋势看「反转发生之前」的 20 根，而不是含反转的净位移
    a0 = max(0, i - 25)
    a1 = max(a0, i - 5)
    past_move = (float(close.iloc[a1]) - float(close.iloc[a0])) / atr_v if a1 > a0 else 0.0
    up = past_move > 0
    comps: Dict[str, bool] = {}
    comps["trend"] = abs(past_move) >= 2.0

    if i >= 1:
        if up:
            comps["ema_break"] = px < float(ema.iloc[i]) and float(close.iloc[i - 1]) >= float(ema.iloc[i - 1])
        else:
            comps["ema_break"] = px > float(ema.iloc[i]) and float(close.iloc[i - 1]) <= float(ema.iloc[i - 1])
    else:
        comps["ema_break"] = False

    # 极点测试失败：近 10 根创过 20 日极值，随后收盘跌回该极值 K 线的另一端
    win = range(max(0, i - 9), i + 1)
    if up:
        idx = max(win, key=lambda j: float(high.iloc[j]))
        comps["extreme_test"] = float(high.iloc[idx]) >= float(high.iloc[max(0, i - 19):i + 1].max()) and px < float(low.iloc[idx])
        last_low = next((p["price"] for p in reversed(pivots) if p["kind"] == "L" and p["i"] <= i), None)
        comps["structure_shift"] = bool(last_low and px < last_low)
    else:
        idx = min(win, key=lambda j: float(low.iloc[j]))
        comps["extreme_test"] = float(low.iloc[idx]) <= float(low.iloc[max(0, i - 19):i + 1].min()) and px > float(high.iloc[idx])
        last_high = next((p["price"] for p in reversed(pivots) if p["kind"] == "H" and p["i"] <= i), None)
        comps["structure_shift"] = bool(last_high and px > last_high)

    score = sum(1 for v in comps.values() if v)
    label = "mtr" if score >= 3 else ("mtr_watch" if score == 2 else "")
    return {
        "label": label,
        "score": score,
        "side": "down" if up else "up",
        "components": comps,
        "event": "up" if up else "down",
    }


def pattern_labels(
    legs_info: Dict[str, Any],
    flag: Dict[str, Any],
    mtr: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """把形态收敛成「加严标签」列表；``block=True`` 表示直接拒绝新开仓。"""
    labels: List[Dict[str, Any]] = []
    if flag.get("is_final_flag"):
        labels.append({
            "key": "final_flag",
            "cn": "最终旗形",
            "side": flag.get("side"),
            "tighten_for": "long" if flag.get("side") == "up" else "short",
            "block": bool(flag.get("confirmed")),
            "evidence": "；".join(flag.get("evidence") or []),
        })
    if mtr.get("label") == "mtr":
        labels.append({
            "key": "mtr",
            "cn": "主要趋势反转",
            "side": mtr.get("side"),
            "tighten_for": "long" if mtr.get("side") == "down" else "short",
            "block": True,
            "evidence": "；".join(k for k, v in (mtr.get("components") or {}).items() if v),
        })
    elif mtr.get("label") == "mtr_watch":
        labels.append({
            "key": "mtr_watch",
            "cn": "反转观察",
            "side": mtr.get("side"),
            "tighten_for": "long" if mtr.get("side") == "down" else "short",
            "block": False,
            "evidence": "；".join(k for k, v in (mtr.get("components") or {}).items() if v),
        })
    if legs_info.get("wedge_risk"):
        side = legs_info.get("third_push_side") or ""
        labels.append({
            "key": "wedge",
            "cn": "三推楔形",
            "side": side,
            "tighten_for": "long" if side == "up" else "short",
            "block": True,
            "evidence": "三推且最后一段力度衰减",
        })
    return labels


# ---------------------------------------------------------------------------
# H1/H2、L1/L2 计数
# ---------------------------------------------------------------------------
def h_l_count(d: pd.DataFrame, pivots: Sequence[Dict[str, Any]], i: int) -> Dict[str, Any]:
    """顺势回撤里的 H1/H2（多）与 L1/L2（空）计数。

    近似 Brooks 口径：从一个摆动极值开始回撤，回撤期间第一根「高点超过前一根高点」
    的 K 线记为 H1，第二根记 H2；空头对称。计数只统计当前这段回撤。
    """
    close = d["收盘"].astype(float)
    ema = _ema(close)
    recent = [p for p in pivots if p["i"] <= i]
    if len(recent) < 2:
        return {"h": 0, "l": 0, "label": "", "start": None}

    last_h = next((p for p in reversed(recent) if p["kind"] == "H"), None)
    last_l = next((p for p in reversed(recent) if p["kind"] == "L"), None)
    if not last_h or not last_l:
        return {"h": 0, "l": 0, "label": "", "start": None}

    up_ctx = float(ema.iloc[i]) < float(close.iloc[i]) and last_h["i"] > last_l["i"]
    if up_ctx:
        start = last_h["i"]
        cnt = 0
        for j in range(start + 1, i + 1):
            if j <= 0:
                continue
            if float(d["最高"].iloc[j]) > float(d["最高"].iloc[j - 1]) and \
                    float(d["收盘"].iloc[j]) > float(d["收盘"].iloc[j - 1]):
                cnt += 1
        n = min(cnt, 4)
        return {
            "h": n, "l": 0, "label": f"H{n}" if n else "",
            "start": start,
            "note": f"自 {d['日期'].iloc[start].strftime('%m-%d')} 高点开始回撤，已完成 {n} 次反弹尝试",
        }

    start = last_l["i"]
    cnt = 0
    for j in range(start + 1, i + 1):
        if j <= 0:
            continue
        if float(d["最低"].iloc[j]) < float(d["最低"].iloc[j - 1]) and \
                float(d["收盘"].iloc[j]) < float(d["收盘"].iloc[j - 1]):
            cnt += 1
    n = min(cnt, 4)
    return {
        "h": 0, "l": n, "label": f"L{n}" if n else "",
        "start": start,
        "note": f"自 {d['日期'].iloc[start].strftime('%m-%d')} 低点开始反弹，已完成 {n} 次回落尝试",
    }


# ---------------------------------------------------------------------------
# 突破 / 跟进 / 缺口
# ---------------------------------------------------------------------------
def breakout_state(d: pd.DataFrame, i: int, lookback: int = 20) -> Dict[str, Any]:
    """相对前 N 根区间的突破状态：突破 / 跟进 / 失败 / 区间内。"""
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    close = d["收盘"].astype(float)
    open_ = d["开盘"].astype(float)
    atr = _atr_abs(high, low, close)

    lo = max(0, i - lookback)
    ref_hi = float(high.iloc[lo:i].max()) if i > lo else float(high.iloc[i])
    ref_lo = float(low.iloc[lo:i].min()) if i > lo else float(low.iloc[i])
    px = float(close.iloc[i])
    atr_v = float(atr.iloc[i]) or max(px * 0.01, 1e-6)

    state = "inside"
    side = 0
    margin_atr = 0.0
    if px > ref_hi:
        state, side, margin_atr = "breakout_up", 1, (px - ref_hi) / atr_v
    elif px < ref_lo:
        state, side, margin_atr = "breakout_down", -1, (ref_lo - px) / atr_v

    # 失败突破：上一根在区间外、这一根收回区间内
    failed = False
    if i >= 1:
        prev_close = float(close.iloc[i - 1])
        if prev_close > ref_hi and px <= ref_hi:
            failed, state, side = True, "failed_breakout_up", 1
        elif prev_close < ref_lo and px >= ref_lo:
            failed, state, side = True, "failed_breakout_down", -1

    # 跟进：突破后连续两根收在突破位之外
    follow = False
    if state == "breakout_up" and i >= 1:
        follow = float(close.iloc[i - 1]) > ref_hi and px > float(close.iloc[i - 1])
    if state == "breakout_down" and i >= 1:
        follow = float(close.iloc[i - 1]) < ref_lo and px < float(close.iloc[i - 1])

    gap = 0.0
    if i >= 1:
        prev_hi = float(high.iloc[i - 1])
        prev_lo = float(low.iloc[i - 1])
        if float(open_.iloc[i]) > prev_hi * 1.002:
            gap = (float(open_.iloc[i]) / prev_hi - 1) * 100
        elif float(open_.iloc[i]) < prev_lo * 0.998:
            gap = (float(open_.iloc[i]) / prev_lo - 1) * 100

    return {
        "state": state,
        "side": side,
        "ref_high": round(ref_hi, 3),
        "ref_low": round(ref_lo, 3),
        "margin_atr": round(margin_atr, 2),
        "follow_through": bool(follow),
        "failed": bool(failed),
        "gap_pct": round(gap, 2),
    }


def gap_bars(d: pd.DataFrame, i: int) -> Dict[str, Any]:
    """连续多少根 K 线没有触碰 EMA20（Brooks 的 gap bar / 20GB）。"""
    close = d["收盘"].astype(float)
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    ema = _ema(close)
    cnt = 0
    for j in range(i, max(-1, i - 25), -1):
        e = float(ema.iloc[j])
        touches = float(low.iloc[j]) <= e <= float(high.iloc[j])
        if touches:
            break
        cnt += 1
    return {"count": cnt, "is_20gb": cnt >= 20}


# ---------------------------------------------------------------------------
# 测量移动 / 磁力位
# ---------------------------------------------------------------------------
def measured_move(d: pd.DataFrame, pivots: Sequence[Dict[str, Any]], i: int) -> Dict[str, Any]:
    """用最近一条腿的高度做测量移动，返回上/下两个投影目标。"""
    recent = _alternate([p for p in pivots if p["i"] <= i])
    if len(recent) < 2:
        return {"up": None, "down": None, "leg": None}
    a, b = recent[-2], recent[-1]
    height = abs(b["price"] - a["price"])
    px = float(d["收盘"].iloc[i])
    up = round(px + height, 3)
    down = round(px - height, 3)
    return {
        "up": up,
        "down": down,
        "leg": {"from": round(a["price"], 3), "to": round(b["price"], 3),
                "height": round(height, 3)},
    }


def magnets(
    d: pd.DataFrame, pivots: Sequence[Dict[str, Any]], i: int, limit: int = 4
) -> Dict[str, Any]:
    """价格附近的磁力位：前高前低、测量移动、整数关口。"""
    px = float(d["收盘"].iloc[i])
    levels: List[Dict[str, Any]] = []
    for p in _alternate([p for p in pivots if p["i"] <= i])[-6:]:
        levels.append({"price": round(p["price"], 3),
                       "kind": "前高" if p["kind"] == "H" else "前低",
                       "above": p["price"] > px})
    mm = measured_move(d, pivots, i)
    for key, label in (("up", "测量移动上沿"), ("down", "测量移动下沿")):
        if mm.get(key):
            levels.append({"price": mm[key], "kind": label, "above": mm[key] > px})

    # 20 日高低点永远是可复核的结构参考，避免「一条腿都没有」时无位可用
    hi20 = float(d["最高"].iloc[max(0, i - 19): i + 1].max())
    lo20 = float(d["最低"].iloc[max(0, i - 19): i + 1].min())
    levels.append({"price": round(hi20, 3), "kind": "20日高", "above": hi20 > px})
    levels.append({"price": round(lo20, 3), "kind": "20日低", "above": lo20 > px})

    # 整数关口：按价格量级取最近的一档
    step = 1.0 if px >= 10 else (0.5 if px >= 5 else 0.1)
    round_level = round(px / step) * step
    levels.append({"price": round(round_level, 3), "kind": "整数关口",
                   "above": round_level > px})

    levels.sort(key=lambda x: abs(x["price"] - px))
    seen, unique = set(), []
    for lv in levels:
        key = round(float(lv["price"]), 2)
        if key in seen:
            continue
        seen.add(key)
        unique.append(lv)
    return {"near": unique[:limit], "nearest": unique[0] if unique else None}


# ---------------------------------------------------------------------------
# 交易者方程
# ---------------------------------------------------------------------------
def trader_equation(
    entry: Optional[float],
    stop: Optional[float],
    target: Optional[float],
    win_rate: float,
) -> Dict[str, Any]:
    """胜率 × 回报 vs 败率 × 风险。win_rate 只是输入假设，不是承诺。"""
    e, s, t = _f(entry), _f(stop), _f(target)
    if not e or not s or not t or e <= 0:
        return {"ok": False, "rr": None, "expectancy_R": None, "note": "三价不全"}
    risk = abs(e - s)
    reward = abs(t - e)
    if risk <= 0:
        return {"ok": False, "rr": None, "expectancy_R": None, "note": "止损距离为 0"}
    rr = reward / risk
    p = max(0.0, min(1.0, float(win_rate)))
    # 期望（以 R 为单位）：p×RR - (1-p)×1
    expectancy = p * rr - (1 - p)
    return {
        "ok": expectancy > 0,
        "rr": round(rr, 2),
        "risk": round(risk, 3),
        "reward": round(reward, 3),
        "win_rate": round(p, 3),
        "expectancy_R": round(expectancy, 3),
        "note": "期望为正才值得下单；RR < 1 时需要更高胜率补偿",
    }


# ---------------------------------------------------------------------------
# 汇总快照
# ---------------------------------------------------------------------------
def snapshot(
    df: Optional[pd.DataFrame],
    as_of: Optional[date] = None,
    symbol: str = "",
) -> Optional[Dict[str, Any]]:
    """把上面所有特征汇总成一个 dict；数据不足返回 None。"""
    d = prepare_frame(df)
    if d is None:
        return None
    if as_of is not None:
        d = d[d["日期"].dt.date < as_of].reset_index(drop=True)
        if len(d) < MIN_BARS:
            return None
    if len(d) < MIN_BARS:
        return None
    d = d.reset_index(drop=True)

    i = len(d) - 1
    piv = _pivots(d["最高"].to_numpy(float), d["最低"].to_numpy(float), k=2)
    cycle = classify_cycle(d, i)
    ai = always_in(d, piv, i)
    lg = legs(piv, i)
    hl = h_l_count(d, piv, i)
    br = breakout_state(d, i)
    micro = breakout_state(d, i, lookback=5)
    gb = gap_bars(d, i)
    mm = measured_move(d, piv, i)
    mg = magnets(d, piv, i)
    bar = bar_profile(d, i)
    flag = final_flag(d, piv, i)
    mtr = mtr_state(d, piv, i)
    patterns = pattern_labels(lg, flag, mtr)

    snap = {
        "symbol": symbol,
        "as_of": d["日期"].iloc[i].strftime("%Y-%m-%d"),
        "close": round(float(d["收盘"].iloc[i]), 3),
        "low5": round(float(d["最低"].iloc[max(0, i - 4): i + 1].min()), 3),
        "high5": round(float(d["最高"].iloc[max(0, i - 4): i + 1].max()), 3),
        "atr_pct": round(
            float(_atr_abs(d["最高"], d["最低"], d["收盘"]).iloc[i])
            / float(d["收盘"].iloc[i]) * 100, 2
        ),
        "regime": cycle["regime"],
        "regime_cn": cycle["regime_cn"],
        "cycle": cycle,
        "always_in": ai["state"],
        "always_in_cn": ai["state_cn"],
        "always_in_detail": ai,
        "legs": lg,
        "h": hl["h"],
        "l": hl["l"],
        "h_label": hl["label"],
        "h_detail": hl,
        "breakout": br,
        "micro_breakout": micro,
        "gap_bars": gb,
        "measured_move": mm,
        "magnets": mg,
        "bar": bar,
        "final_flag": flag,
        "mtr": mtr,
        "patterns": patterns,
    }
    snap["text"] = to_text(snap)
    return snap


def to_text(snap: Dict[str, Any]) -> str:
    """把人看的摘要压成 prompt 友好的多行文本（结构先行，结论后置）。"""
    c = snap.get("cycle") or {}
    ai = snap.get("always_in_detail") or {}
    br = snap.get("breakout") or {}
    lg = snap.get("legs") or {}
    hl = snap.get("h_detail") or {}
    mm = snap.get("measured_move") or {}
    lines = [
        f"【结构】{snap.get('regime_cn')}（{snap.get('regime')}）｜"
        f"Always-In {snap.get('always_in_cn')}｜收盘 {snap.get('close')}｜ATR {snap.get('atr_pct')}%",
        f"- 周期证据：{('；'.join(c.get('evidence') or [])) or '—'}",
        f"- 均线：EMA20 {ai.get('ema20')}，偏离 {ai.get('dist_ema_pct')}%，"
        f"{'上方' if ai.get('above_ema20') else '下方'}；{ai.get('note', '')}",
        f"- 摆动：腿数 {lg.get('count')}，三推 {('是' if lg.get('third_push') else '否')}，"
        f"楔形风险 {('有' if lg.get('wedge_risk') else '无')}；回撤计数 {hl.get('label') or '—'}",
        f"- 突破：{br.get('state')}（参考区间 {br.get('ref_low')}–{br.get('ref_high')}，"
        f"越界 {br.get('margin_atr')} ATR，跟进 {('有' if br.get('follow_through') else '无')}，"
        f"失败 {('是' if br.get('failed') else '否')}）",
        f"- 均线缺口棒：连续 {snap['gap_bars'].get('count')} 根未触 EMA20"
        f"{'（20GB）' if snap['gap_bars'].get('is_20gb') else ''}",
        f"- 测量移动：上 {mm.get('up')} / 下 {mm.get('down')}",
        f"- 磁力位：{', '.join(str(m['price']) + '(' + m['kind'] + ')' for m in (snap.get('magnets') or {}).get('near', [])) or '—'}",
        f"- 形态标签：{('、'.join(p.get('cn', '') for p in (snap.get('patterns') or []))) or '无'}",
        f"- 当根：{BAR_CN.get((snap.get('bar') or {}).get('type'), '—')}，"
        f"实体占比 {(snap.get('bar') or {}).get('body_ratio')}，收盘位于区间 {(snap.get('bar') or {}).get('close_pos')}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 选股否决器：只做减法，不加分
# ---------------------------------------------------------------------------
STOP_MAX_PCT = 7.0


def entry_veto(
    snap: Optional[Dict[str, Any]], max_stop_pct: float = STOP_MAX_PCT
) -> Dict[str, Any]:
    """对「准备入场」的结构做否决判断。

    只否决两类情况，都是风险约束而不是收益预测：

    1. 周期为 unknown / extreme_tr：结构不可识别或过度混乱；
    2. 2×ATR 的结构止损超过上限：波动太大，日线止损装不下。

    形态标签**不参与**否决（两次预注册检验均未通过），只作提示。
    """
    if not snap:
        return {"veto": False, "reasons": ["结构数据不足"], "stop_pct": None}
    reasons: List[str] = []
    if snap.get("regime") in ("unknown", "extreme_tr"):
        reasons.append(f"周期为{snap.get('regime_cn') or snap.get('regime')}，不适合按趋势入场")
    atr = _f(snap.get("atr_pct"))
    stop_pct = round(2 * atr, 2) if atr is not None else None
    if stop_pct is not None and stop_pct > max_stop_pct:
        reasons.append(f"2×ATR 止损 {stop_pct:.1f}% 超过 {max_stop_pct:.0f}% 上限")
    return {"veto": bool(reasons), "reasons": reasons, "stop_pct": stop_pct}


def main() -> int:
    """命令行预览：``python -m sts.strategy.pa_structure 600406``。"""
    import sys

    args = sys.argv[1:]
    if not args:
        print("用法：python -m sts.strategy.pa_structure 600406 [交易日数]")
        return 1
    symbol = args[0]
    lookback = int(args[1]) if len(args) > 1 else 120
    from sts.services.market import load_market_data

    _metrics, df, _notes = load_market_data(symbol, lookback, "qfq")
    snap = snapshot(df, symbol=symbol)
    if not snap:
        print("K 线不足 40 根，无法计算结构。")
        return 1
    print(to_text(snap))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
