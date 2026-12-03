"""两阶段结构化诊断 —— 移植 PA_Agent 的「先读懂市场，再决定做不做」。

PA_Agent 的核心不是让大模型写一篇分析，而是：

1. **阶段一（诊断）**：模型只回答「市场在周期频谱的哪个位置、默认方向是哪边、
   处在稳定期还是切换期、有没有高潮风险」，输出**受 schema 约束的 JSON**，
   并给出可复核的 K 线证据；不给出三价。
2. **阶段二（决策）**：由**确定性闸门**在没有模型的参与下决定做不做、做哪边、
   止损放哪、目标在哪。模型不能直接下单，只能提供结构化判断。

STS 原本是一段自由发挥的 7 段式 Markdown，本模块把它改成：

    K 线 → pa_structure 特征层 → （大模型诊断 JSON | 本地规则诊断）
         → 校验 + 一致性交叉检查 → 确定性决策树（带 gate_trace）→ Markdown

这样做的三个好处：
- **可校验**：JSON 有 schema、枚举、数值范围；不一致会重试并回填错误；
- **可审计**：每次诊断的 prompt、原始响应、校验结果、闸门链全部落盘；
- **可降级**：没有 API Key 时用 ``local_diagnosis``，页面永远有报告，不会白屏。

免责：本模块的所有「先验胜率」都是保守假设，**不是**实测概率；A 股没有做过
PA_Agent 那种对照随机基线的验证，因此它们只用于「期望值为负时拒绝下单」，
不用于宣称胜率。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from sts.paths import DATA_DIR
from sts.services import evidence as ev
from sts.strategy import pa_structure as pa

REGIMES = pa.REGIMES
DIRECTIONS = ("long", "short", "neutral")
CLIMAX = ("none", "warning", "triggered")
PHASES = ("stable", "transitioning")
GATE_RESULTS = ("proceed", "wait")

AUDIT_DIR = DATA_DIR / "ai_runs"

# 保守先验：只有「让期望值为负的假设更容易被拒绝」这一个用途。
# 标注为 prior 而不是 win_rate，避免被误读成统计结论。
WIN_RATE_PRIOR = {
    "spike": 0.45,
    "tight_channel": 0.45,
    "normal_channel": 0.45,
    "broad_channel": 0.40,
    "trading_range": 0.38,
    "extreme_tr": 0.35,
    "unknown": 0.35,
}
DEFAULT_PRIOR = 0.40

# 形态标签是否硬拦截。2026-11-29 的预注册检验（60 只股票、12,971 个样本、
# blocked 1,464 个，卡片 7958637994）结论是 not_found：
#   未来 5 日收益差 +0.045%，IS -0.28% / OOS +0.33%，安慰剂 p=0.86。
# 因此默认降级为「提示」；若要重新启用，必须先用新的预注册卡片证明方向。
# 见 reports/pa_n3b_study.md。
PATTERN_BLOCK_ENABLED = False

STAGE1_SYSTEM = (
    "你是一名价格行为（Price Action）结构诊断员，不是预测者，也不是下单员。\n"
    "你的唯一任务：根据给定的结构化 K 线特征，判断市场处在周期频谱的哪个位置、"
    "默认方向（Always-In）是哪边、处在稳定期还是切换期、是否存在高潮风险。\n"
    "硬性要求：\n"
    "1. 只输出一个 JSON 对象，不要 Markdown、不要代码块、不要解释文字。\n"
    "2. 每个结论都必须能对应到给定的特征或 K 线（写在 evidence 里），不得编造数据。\n"
    "3. 你看不到分时、公告、资金流；不要对这些内容发表判断。\n"
    "4. 不确定就降低 confidence，并把 gate_result 设为 wait；默认值是 wait。\n"
    "5. 禁止给出买入价、止损价、目标价或仓位——那些由程序在阶段二用规则计算。\n"
)

STAGE1_USER_TMPL = """请诊断下面这只 A 股当前的结构状态，输出 JSON。

{snapshot_text}

【市场背景】
{market_context}

【历史相似案例（只作对照，不得因相似就直接改变判断；成功/失败标签是结果，不是原因）】
{experience}

【输出 JSON 的字段约束】
- cycle_position: 必须是 {regimes} 之一
- direction: long / short / neutral（你判断的当下主导方向）
- always_in: long / short / neutral（默认该站哪边）
- confidence: 0-100 的整数；证据不足必须低于 50
- market_phase: stable / transitioning
- climax_risk: none / warning / triggered（急涨急跌后的追单风险）
- key_signals: 最多 5 条，每条 {{"bar": "K3", "what": "简短标签", "evidence": "来自给定特征的具体依据"}}
- structure_notes: 一句话概括结构演化
- watch_points: 1-4 条「出现什么才算结构改变」，必须带价格或位置
- gate_result: proceed / wait（不确定就 wait）
- gate_reasons: 支持 gate_result 的理由，1-4 条

只输出 JSON。"""


# ---------------------------------------------------------------------------
# JSON 提取与修复
# ---------------------------------------------------------------------------
def extract_json(text: str) -> Optional[Dict[str, Any]]:
    """从模型输出里尽量捞出一个 JSON 对象：去代码围栏、截取首个平衡花括号、修尾逗号。"""
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)

    def _loads(candidate: str) -> Optional[Dict[str, Any]]:
        for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
            try:
                obj = json.loads(attempt)
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                continue
        return None

    obj = _loads(s)
    if obj is not None:
        return obj

    start = s.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for idx in range(start, len(s)):
        ch = s[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return _loads(s[start: idx + 1])
    return None


# ---------------------------------------------------------------------------
# 归一化：把模型常见的「同义说法」拉回枚举，再交给校验
# ---------------------------------------------------------------------------
_DIR_MAP = {
    "long": "long", "bullish": "long", "bull": "long", "ail": "long", "多": "long",
    "偏多": "long", "上涨": "long", "多头": "long", "long_weak": "long",
    "short": "short", "bearish": "short", "bear": "short", "ais": "short", "空": "short",
    "偏空": "short", "下跌": "short", "空头": "short", "short_weak": "short",
    "neutral": "neutral", "range": "neutral", "中性": "neutral", "震荡": "neutral",
    "无": "neutral", "none": "neutral",
}
_REGIME_MAP = {v: k for k, v in pa.REGIME_CN.items()}
_PHASE_MAP = {"stable": "stable", "稳定": "stable", "stable_trend": "stable",
              "transitioning": "transitioning", "切换": "transitioning", "过渡": "transitioning"}
_CLIMAX_MAP = {"none": "none", "无": "none", "warning": "warning", "警告": "warning",
               "triggered": "triggered", "触发": "triggered", "是": "triggered"}
_GATE_MAP = {"proceed": "proceed", "放行": "proceed", "wait": "wait", "等待": "wait", "reject": "wait"}


def normalize_diagnosis(diag: Optional[Dict[str, Any]], snap: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """把同义说法/大小写/中文枚举拉回契约；无法拉回的原样留给校验报错。"""
    if not isinstance(diag, dict):
        return diag, []
    d = dict(diag)
    notes: List[str] = []

    for key in ("direction", "always_in"):
        raw = str(d.get(key) or "").strip()
        hit = _DIR_MAP.get(raw.lower(), _DIR_MAP.get(raw))
        if hit:
            if hit != raw:
                notes.append(f"{key} 由「{raw}」归一化为「{hit}」")
            d[key] = hit

    raw_reg = str(d.get("cycle_position") or "").strip()
    hit_reg = raw_reg.lower() if raw_reg.lower() in REGIMES else _REGIME_MAP.get(raw_reg)
    if hit_reg:
        if hit_reg != raw_reg:
            notes.append(f"cycle_position 由「{raw_reg}」归一化为「{hit_reg}」")
        d["cycle_position"] = hit_reg

    for key, table in (("market_phase", _PHASE_MAP), ("climax_risk", _CLIMAX_MAP), ("gate_result", _GATE_MAP)):
        raw = str(d.get(key) or "").strip()
        hit = table.get(raw.lower()) or table.get(raw)
        if hit:
            if hit != raw:
                notes.append(f"{key} 由「{raw}」归一化为「{hit}」")
            d[key] = hit

    conf = d.get("confidence")
    if isinstance(conf, str):
        try:
            d["confidence"] = float(conf.strip().rstrip("%"))
            notes.append("confidence 由字符串转为数字")
        except ValueError:
            pass

    if isinstance(d.get("key_signals"), dict):
        d["key_signals"] = [d["key_signals"]]
        notes.append("key_signals 由对象转为数组")
    if isinstance(d.get("watch_points"), str):
        d["watch_points"] = [d["watch_points"]]
    if notes:
        d["_normalize_notes"] = notes
    return d, notes


# ---------------------------------------------------------------------------
# 本地诊断（无模型 / 模型失败时的确定性回退）
# ---------------------------------------------------------------------------
def local_diagnosis(snap: Dict[str, Any]) -> Dict[str, Any]:
    """不用大模型，直接由特征层给出同 schema 的诊断。"""
    regime = snap.get("regime") or "unknown"
    ai_state = snap.get("always_in") or "neutral"
    direction = "long" if ai_state.startswith("long") else (
        "short" if ai_state.startswith("short") else "neutral"
    )
    if ai_state in ("long", "short"):
        conf = 60
    elif ai_state in ("long_weak", "short_weak"):
        conf = 50
    else:
        conf = 40
    br = snap.get("breakout") or {}
    if br.get("failed"):
        conf -= 15
    if regime in ("extreme_tr", "unknown"):
        conf -= 20
    conf = max(0, min(100, conf))

    signals: List[Dict[str, str]] = []
    if br.get("state") in ("breakout_up", "breakout_down"):
        signals.append({
            "bar": "K1",
            "what": "区间突破" if not br.get("failed") else "突破失败",
            "evidence": f"收盘越界 {br.get('margin_atr')} ATR，跟进 {br.get('follow_through')}",
        })
    if snap.get("h") or snap.get("l"):
        signals.append({
            "bar": "K1",
            "what": f"回撤计数 {snap.get('h_label') or ('L%d' % snap.get('l'))}",
            "evidence": (snap.get("h_detail") or {}).get("note", ""),
        })
    bar = snap.get("bar") or {}
    if bar.get("type") in ("reversal_bull", "reversal_bear", "trend_bull", "trend_bear"):
        signals.append({
            "bar": "K1",
            "what": pa.BAR_CN.get(bar.get("type"), bar.get("type")),
            "evidence": f"实体占比 {bar.get('body_ratio')}，收盘位于区间 {bar.get('close_pos')}",
        })

    gate = "proceed" if (conf >= 50 and regime not in ("extreme_tr", "unknown")
                         and direction != "neutral") else "wait"
    reasons = [f"特征层判定为{snap.get('regime_cn')}"]
    if direction == "neutral":
        reasons.append("没有明确 Always-In 方向")
    if regime in ("extreme_tr", "unknown"):
        reasons.append("结构不可识别或过度混乱，默认等待")
    if any(p.get("tighten_for") == direction for p in (snap.get("patterns") or [])):
        reasons.append("存在末端形态，仅作提示（预注册检验未支持硬拦截）")

    return {
        "cycle_position": regime,
        "direction": direction,
        "always_in": direction,
        "confidence": conf,
        "market_phase": "transitioning" if br.get("failed") else "stable",
        "climax_risk": "warning" if regime == "spike" else "none",
        "key_signals": signals[:5],
        "structure_notes": "；".join((snap.get("cycle") or {}).get("evidence") or []) or "—",
        "watch_points": [
            f"跌破 {br.get('ref_low') or snap.get('low5')} 视为结构转弱",
            f"站上 {br.get('ref_high') or snap.get('high5')} 视为结构转强",
        ],
        "gate_result": gate,
        "gate_reasons": reasons,
        "_source": "local",
    }


# ---------------------------------------------------------------------------
# 校验：schema → 枚举 → 范围 → 与特征层的一致性
# ---------------------------------------------------------------------------
def validate_diagnosis(
    diag: Optional[Dict[str, Any]], snap: Dict[str, Any]
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(diag, dict):
        return {"ok": False, "errors": ["parse: 未解析出 JSON 对象"], "warnings": [],
                "conflicts": [], "confidence": 0}

    def need(key: str, typ: Any) -> Any:
        val = diag.get(key)
        if key not in diag:
            errors.append(f"schema: 缺少字段 {key}")
            return None
        if not isinstance(val, typ):
            errors.append(f"schema: 字段 {key} 类型应为 {getattr(typ, '__name__', typ)}")
            return None
        return val

    if (regime := need("cycle_position", str)) is not None and regime not in REGIMES:
        errors.append(f"schema: cycle_position 非法：{regime}")
    direction = need("direction", str)
    if direction is not None and direction not in DIRECTIONS:
        errors.append(f"schema: direction 非法：{direction}")
    always = need("always_in", str)
    if always is not None and always not in DIRECTIONS:
        errors.append(f"schema: always_in 非法：{always}")
    phase = need("market_phase", str)
    if phase is not None and phase not in PHASES:
        errors.append(f"schema: market_phase 非法：{phase}")
    climax = need("climax_risk", str)
    if climax is not None and climax not in CLIMAX:
        errors.append(f"schema: climax_risk 非法：{climax}")
    gate = need("gate_result", str)
    if gate is not None and gate not in GATE_RESULTS:
        errors.append(f"schema: gate_result 非法：{gate}")

    conf = diag.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool):
        errors.append("schema: confidence 必须是数字")
        conf = 0
    elif not (0 <= float(conf) <= 100):
        errors.append("schema: confidence 必须在 0-100")
        conf = max(0.0, min(100.0, float(conf)))

    signals = diag.get("key_signals")
    if not isinstance(signals, list):
        errors.append("schema: key_signals 必须是数组")
        signals = []
    else:
        for idx, s in enumerate(signals[:5]):
            if not isinstance(s, dict):
                errors.append(f"schema: key_signals[{idx}] 必须是对象")
                continue
            if not str(s.get("evidence") or "").strip():
                warnings.append(f"key_signals[{idx}] 没有 evidence，证据不足")

    notes = diag.get("structure_notes")
    if not isinstance(notes, str) or not notes.strip():
        warnings.append("structure_notes 为空")
    watch = diag.get("watch_points")
    if not isinstance(watch, list) or not watch:
        warnings.append("watch_points 为空：等待必须带触发条件")

    for note in diag.get("_normalize_notes") or []:
        warnings.append(f"已归一化：{note}")

    # ---- 一致性：模型诊断 vs 特征层 ----
    conflicts: List[str] = []
    computed = snap.get("regime")
    if computed and diag.get("cycle_position") and diag["cycle_position"] != computed:
        conflicts.append(f"模型判断 {diag['cycle_position']}，特征层计算 {computed}")
    computed_ai = snap.get("always_in")
    if computed_ai and diag.get("always_in"):
        base_map = {"long_weak": "long", "short_weak": "short"}
        if base_map.get(diag["always_in"], diag["always_in"]) != base_map.get(computed_ai, computed_ai):
            conflicts.append(f"Always-In 模型 {diag['always_in']}，特征层 {computed_ai}")

    # ---- 硬禁令 ----
    if diag.get("climax_risk") == "triggered" and gate == "proceed":
        errors.append("safety: 高潮风险已触发却给出 proceed（禁止追高潮）")
    if direction and always and direction != "neutral" and always != "neutral" and direction != always:
        errors.append("safety: 方向与 Always-In 相反（禁止逆势）")
    if gate == "proceed" and float(conf or 0) < 50 and not signals:
        warnings.append("置信度低于 50 且无关键信号，却给出 proceed")

    ok = not errors
    return {
        "ok": ok,
        "errors": errors,
        "warnings": warnings,
        "conflicts": conflicts,
        "confidence": float(conf or 0),
        "effective_confidence": max(0.0, float(conf or 0) - 15 * len(conflicts)),
    }


# ---------------------------------------------------------------------------
# 阶段二：确定性决策树（模型不参与）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DecisionRules:
    max_stop_pct: float = 7.0        # 日线结构止损上限
    min_rr: float = 1.2             # 目标/止损最小比
    min_expectancy: float = 0.02    # 期望值下限（R）
    require_confidence: float = 50.0
    allow_range_trade: bool = False  # 区间中部默认不交易


RULES = DecisionRules()


def _step(trace: List[Dict[str, Any]], node: str, name: str, passed: bool, detail: str) -> bool:
    trace.append({"node": node, "name": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # 过滤 NaN


def _reference_plan(
    snap: Dict[str, Any],
    direction: str,
    regime: str,
    rules: DecisionRules = RULES,
) -> Optional[Dict[str, Any]]:
    """结构三价（入场 / 止损 / 目标 / RR）：只算价位，不判断闸门放不放行。

    止损取「更近的结构位」（2×ATR 与 5 日低点取更贴近现价者，不拿 20 日低点去兜），
    目标只取结构上真实存在、且至少 ``min_rr`` 倍风险的磁力位；没有才用 R 倍数兜底并
    写明。返回值带 ``within_rules``，供 UI 标注「参考止损偏宽 / RR 不足」。
    """
    close = _num(snap.get("close")) or 0.0
    if close <= 0 or direction not in ("long", "short"):
        return None
    atr_pct = _num(snap.get("atr_pct")) or 1.0
    lo5 = _num(snap.get("low5"))
    br = snap.get("breakout") or {}
    ref_hi = _num(br.get("ref_high")) or 0.0
    magnets = (snap.get("magnets") or {}).get("near") or []
    entry = close

    if direction == "long":
        atr_stop = close * (1 - 2 * atr_pct / 100)
        stop = max(atr_stop, (lo5 * 0.997) if lo5 else atr_stop)
        targets = sorted([m["price"] for m in magnets if m.get("above") and m["price"] > entry])
    else:
        atr_stop = close * (1 + 2 * atr_pct / 100)
        stop = min(atr_stop, (ref_hi * 1.003) if ref_hi else atr_stop)
        targets = sorted(
            [m["price"] for m in magnets if (not m.get("above")) and m["price"] < entry],
            reverse=True,
        )

    risk = abs(entry - float(stop))
    if direction == "long":
        targets = [x for x in targets if x >= entry + rules.min_rr * risk]
    else:
        targets = [x for x in targets if x <= entry - rules.min_rr * risk]
    target, basis = (targets[0], "结构目标") if targets else (None, "R倍数兜底")
    if target is None:
        target = entry + 2 * risk if direction == "long" else entry - 2 * risk

    stop_pct = abs(entry - float(stop)) / entry * 100 if entry else 99.0
    eq = pa.trader_equation(entry, stop, target, WIN_RATE_PRIOR.get(regime, DEFAULT_PRIOR))
    return {
        "direction": direction,
        "entry": round(entry, 3),
        "stop": round(float(stop), 3),
        "target": round(float(target), 3),
        "rr": eq.get("rr"),
        "expectancy_R": eq.get("expectancy_R"),
        "stop_pct": round(stop_pct, 2),
        "target_basis": basis,
        "win_rate_prior": eq.get("win_rate"),
        "within_rules": {
            "stop_pct_ok": stop_pct <= rules.max_stop_pct,
            "rr_ok": (_num(eq.get("rr")) or 0) >= rules.min_rr,
            "expectancy_ok": (_num(eq.get("expectancy_R")) or -1) >= rules.min_expectancy,
        },
    }


_HOLDING_VIEW_CN = {
    "hold": "持有观察",
    "add": "按计划加仓",
    "trim": "减仓观察",
    "exit_watch": "离场复核",
    "observe": "暂不动作",
}


def _position_view(
    position: Optional[Dict[str, Any]],
    snap: Dict[str, Any],
    decision: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """已持仓视角：成本、浮动盈亏、结构防守位，以及确定性动作建议。

    只做「事实 + 规则」的翻译，不引入新的预测；没有持仓（数量 ≤ 0）时返回 None。
    """
    qty = _num((position or {}).get("quantity"))
    cost = _num((position or {}).get("cost"))
    if not qty or qty <= 0 or not cost or cost <= 0:
        return None
    close = _num(snap.get("close"))
    ref = decision.get("reference") or {}
    stop = _num(ref.get("stop")) or _num(decision.get("stop"))
    pnl_pct = (close / cost - 1) * 100 if close else None
    stop_vs_cost = (stop / cost - 1) * 100 if stop else None
    below_stop = bool(close and stop and close <= stop)
    always_in = str(snap.get("always_in") or "")
    breakout_failed = bool((snap.get("breakout") or {}).get("failed"))
    action = str(decision.get("action") or "")

    if below_stop:
        view = "exit_watch"
        advice = f"收盘已跌破结构止损 {stop}，按纪律先减仓 / 离场复核"
    elif always_in == "short":
        view = "exit_watch"
        advice = "Always-In 转空，结构走弱，考虑离场"
    elif always_in == "short_weak" or breakout_failed:
        view = "trim"
        advice = "价格跌破 EMA20 或突破失败，先减仓观察"
    elif action == "buy_limit":
        view = "add"
        advice = f"闸门放行，可按计划加仓；结构止损 {stop}"
    elif action in ("wait", "no_trade"):
        view = "observe"
        advice = "闸门未放行：不加仓，持有观察即可"
    else:
        view = "hold"
        advice = f"结构尚可，持有观察；跌破 {stop} 视为转弱"

    return {
        "held": True,
        "quantity": round(qty, 2),
        "cost": round(cost, 3),
        "close": round(close, 3) if close else None,
        "pnl_pct": round(pnl_pct, 2) if pnl_pct is not None else None,
        "pnl_amount": round((close - cost) * qty, 2) if close else None,
        "stop": round(stop, 3) if stop else None,
        "stop_vs_cost_pct": round(stop_vs_cost, 2) if stop_vs_cost is not None else None,
        "below_stop": below_stop,
        "view": view,
        "view_cn": _HOLDING_VIEW_CN.get(view, view),
        "advice": advice,
    }


def decide(
    diag: Dict[str, Any],
    snap: Dict[str, Any],
    validation: Optional[Dict[str, Any]] = None,
    rules: DecisionRules = RULES,
    position: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按 PA_Agent 的闸门顺序做确定性决策，返回带 gate_trace 的结果。

    ``position``（持仓数量 / 成本价）可选：给了就额外产出 ``position`` 持仓视角，
    但闸门本身仍然只按结构判定，不因为「已经持仓」就放宽放行条件。
    """
    trace: List[Dict[str, Any]] = []
    val = validation or validate_diagnosis(diag, snap)
    regime = diag.get("cycle_position") or snap.get("regime") or "unknown"
    direction = diag.get("direction") or "neutral"
    conf = float(val.get("effective_confidence", diag.get("confidence") or 0))
    plan: Optional[Dict[str, Any]] = None

    def plan_direction() -> Optional[str]:
        """诊断方向中性时，退回特征层的 Always-In，保证参考三价始终有方向。"""
        if direction in ("long", "short"):
            return direction
        always_in = str((snap or {}).get("always_in") or "")
        if always_in.startswith("long"):
            return "long"
        if always_in.startswith("short"):
            return "short"
        return None

    def reference() -> Optional[Dict[str, Any]]:
        """只算一次：闸门阻断时也要给出「若触发」的参考三价。"""
        nonlocal plan
        if plan is None and snap:
            plan = _reference_plan(snap, plan_direction() or "", regime, rules)
        return plan

    def finish(result: Dict[str, Any]) -> Dict[str, Any]:
        result["position"] = _position_view(position, snap, result)
        return result

    def terminal(node: str, action: str, label: str, reasons: List[str]) -> Dict[str, Any]:
        trace.append({"node": f"{node}·终止", "name": "终态", "passed": False, "detail": label})
        ref = reference()
        return finish({
            "action": action,
            "label": label,
            "node": node,
            "reasons": reasons,
            "trace": trace,
            "regime": regime,
            "direction": direction,
            "confidence": conf,
            "entry": None, "stop": None, "target": None,
            "rr": None, "expectancy_R": None,
            "plan_kind": "reference" if ref else "none",
            "reference": ref,
        })

    # N0 数据
    if not snap:
        return terminal("N0", "no_trade", "无结构数据", ["特征层没有足够 K 线"])
    if not _step(trace, "N0", "数据与结构可用", True, f"共 {snap.get('as_of')} 收盘结构"):
        pass

    # N1 结构可识别
    if not _step(trace, "N1", "周期可识别且非极端混乱", regime not in ("unknown", "extreme_tr"),
                 f"cycle={regime}"):
        return terminal("N1", "wait", "结构不可识别，等待", ["extreme_tr / unknown 一律不交易"])
    if not _step(trace, "N1b", "硬禁令：无相反方向", not val.get("errors"),
                 f"{len(val.get('errors') or [])} 条硬错误"):
        return terminal("N1b", "wait", "诊断未通过校验", val.get("errors") or [])

    # N1c 闸门短路：模型自己说 wait，就不再往下走（省一次决策、也断掉在噪音里编交易）
    if not _step(trace, "N1c", "阶段一放行", diag.get("gate_result") == "proceed",
                 f"gate_result={diag.get('gate_result')}"):
        return terminal("N1c", "wait", "阶段一判定等待", list(diag.get("gate_reasons") or [])[:3])

    # N2 方向
    if not _step(trace, "N2", "方向明确且与 Always-In 一致",
                 direction != "neutral" and diag.get("always_in") == direction,
                 f"direction={direction}, always_in={diag.get('always_in')}"):
        return terminal("N2", "wait", "没有可交易方向", ["方向中性或与 Always-In 冲突"])

    # N2b A 股只做多：空头诊断只保留观察价值，不生成做空计划
    if not _step(trace, "N2b", "方向可执行（A 股只做多）", direction == "long",
                 f"direction={direction}"):
        return terminal("N2b", "observe", "空头结构，仅观察不做空", ["A 股无便捷做空工具"])

    # N3 高潮
    if not _step(trace, "N3", "无高潮追单风险", diag.get("climax_risk") != "triggered",
                 f"climax_risk={diag.get('climax_risk')}"):
        return terminal("N3", "wait", "高潮风险，禁止追单", ["等回撤后的二次入场，不追"])

    # N3b 末端形态：默认只提示。硬拦截需要 PATTERN_BLOCK_ENABLED 且经过新的预注册检验。
    danger = [p for p in (snap.get("patterns") or [])
              if p.get("block") and p.get("tighten_for") == direction]
    if PATTERN_BLOCK_ENABLED and danger:
        trace.append({"node": "N3b", "name": "末端形态拦截", "passed": False,
                      "detail": "、".join(str(p.get("cn")) for p in danger)})
        return terminal(
            "N3b", "observe", "末端形态，不追单",
            [f"{p.get('cn')}：{str(p.get('evidence') or '')[:80]}" for p in danger],
        )
    _step(trace, "N3b", "末端形态（仅提示）", True,
          "、".join(str(p.get("cn")) for p in danger) if danger else "无")

    # N4 置信度
    if not _step(trace, "N4", "诊断置信度达标", conf >= rules.require_confidence,
                 f"effective_confidence={conf:.0f} < {rules.require_confidence:.0f}" if conf < rules.require_confidence else f"{conf:.0f}"):
        return terminal("N4", "wait", "证据不足，等待", ["低置信度不构成下单理由"])

    # N5 形态质量：顺势回撤需要 H/L 计数，突破需要跟进
    br = snap.get("breakout") or {}
    micro = snap.get("micro_breakout") or {}
    hl = int(snap.get("h") or 0) if direction == "long" else int(snap.get("l") or 0)
    want = "breakout_" + ("up" if direction == "long" else "down")
    follow = bool(br.get("follow_through"))
    micro_ok = micro.get("state") == want and not micro.get("failed")
    quality = hl >= 1 or (br.get("state") == want and follow) or micro_ok
    if not _step(trace, "N5", "入场结构成立（H/L 计数、突破跟进或 5 根突破）", quality,
                 f"回撤计数={hl}, 20根突破={br.get('state')}(跟进{follow}), 5根突破={micro.get('state')}"):
        return terminal("N5", "observe", "结构尚未给出入场触发", ["等二次入场或突破后的跟进"])

    # N6 三价：结构止损 + 结构目标（与参考计划同一套算法，避免两处漂移）
    ref = reference()
    if ref is None:
        return terminal("N6", "observe", "无法给出结构三价", ["缺少收盘价或方向"])
    entry = ref["entry"]
    stop = ref["stop"]
    target = ref["target"]
    basis = ref["target_basis"]
    stop_pct = ref["stop_pct"]
    if not _step(trace, "N6", "止损幅度在可接受范围", stop_pct <= rules.max_stop_pct,
                 f"结构止损 {stop_pct:.1f}% ≤ {rules.max_stop_pct:.1f}%" if stop_pct <= rules.max_stop_pct else f"{stop_pct:.1f}% 过大"):
        return terminal("N6", "observe", "止损过宽，放弃", [f"结构止损 {stop_pct:.1f}% 超过上限"])

    if not _step(trace, "N7", "盈亏比达标", (_num(ref.get("rr")) or 0) >= rules.min_rr,
                 f"RR={ref.get('rr')}"):
        return terminal("N7", "observe", "盈亏比不足", [f"RR {ref.get('rr')} < {rules.min_rr}"])
    if not _step(trace, "N8", "交易者方程为正", (_num(ref.get("expectancy_R")) or -1) >= rules.min_expectancy,
                 f"期望 {ref.get('expectancy_R')} R（先验胜率 {ref.get('win_rate_prior')}，非实测）"):
        return terminal("N8", "observe", "期望值不足", ["先验胜率下期望为负或过薄"])

    trace.append({"node": "N9", "name": "终态", "passed": True, "detail": "通过全部闸门"})
    return finish({
        "action": "buy_limit" if direction == "long" else "sell_short",
        "label": "给出条件单计划（非自动执行）",
        "node": "N9",
        "reasons": [f"{snap.get('regime_cn')} 结构 + {snap.get('h_label') or ''} 触发".strip()],
        "trace": trace,
        "regime": regime,
        "direction": direction,
        "confidence": conf,
        "entry": ref["entry"],
        "stop": ref["stop"],
        "target": ref["target"],
        "rr": ref["rr"],
        "expectancy_R": ref["expectancy_R"],
        "stop_pct": ref["stop_pct"],
        "target_basis": basis,
        "win_rate_prior": ref["win_rate_prior"],
        "plan_kind": "executable",
        "reference": ref,
    })


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def render_markdown(
    diag: Dict[str, Any],
    decision: Dict[str, Any],
    snap: Dict[str, Any],
    validation: Optional[Dict[str, Any]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> str:
    meta = meta or {}
    val = validation or {}
    lines: List[str] = []
    lines.append("## 一、结构定位")
    lines.append(f"- 周期位置：**{snap.get('regime_cn')}**（{snap.get('regime')}）｜"
                 f"诊断置信度 {diag.get('confidence', 0)}"
                 f"{'（与特征层冲突，已扣分）' if val.get('conflicts') else ''}")
    lines.append(f"- 结构演化：{diag.get('structure_notes') or '—'}")
    lines.append(f"- 证据：{('；'.join((snap.get('cycle') or {}).get('evidence') or [])) or '—'}")

    lines.append("\n## 二、方向与惯性")
    lines.append(f"- 阶段一方向：{diag.get('direction')}｜Always-In：{diag.get('always_in')}")
    lines.append(f"- EMA20 {snap.get('always_in_detail', {}).get('ema20')}，"
                 f"偏离 {snap.get('always_in_detail', {}).get('dist_ema_pct')}%")
    lines.append(f"- 阶段：{diag.get('market_phase')}｜高潮风险：{diag.get('climax_risk')}")

    lines.append("\n## 三、关键信号")
    sigs = diag.get("key_signals") or []
    if sigs:
        for s in sigs:
            lines.append(f"- {s.get('bar', 'K?')}｜{s.get('what', '')}：{s.get('evidence', '')}")
    else:
        lines.append("- 没有可复核的关键信号。")
    if val.get("conflicts"):
        lines.append("\n> ⚠️ 与特征层计算不一致：" + "；".join(val["conflicts"]))
    grounding = diag.get("_grounding") or {}
    if grounding:
        lines.append("\n> 🔎 " + ev.describe_grounding(grounding))
        for item in (grounding.get("unsupported") or [])[:3]:
            lines.append(
                f"> - 「{item.get('context')}」中的 {item.get('value')} "
                f"与真实值约 {item.get('expected')} 不符（偏差 {item.get('deviation')}%）"
            )

    lines.append("\n## 四、决策（确定性闸门，模型不参与）")
    lines.append(f"- 动作：**{decision.get('label')}**（node {decision.get('node')}）")
    if decision.get("entry"):
        lines.append(
            f"- 计划：入场 {decision.get('entry')}｜止损 {decision.get('stop')}"
            f"（{decision.get('stop_pct')}%）｜目标 {decision.get('target')}"
            f"｜RR {decision.get('rr')}（目标来源：{decision.get('target_basis', '结构目标')}）"
            f"｜先验期望 {decision.get('expectancy_R')} R"
        )
        lines.append("- 说明：三价是**计划**不是指令，程序不会自动下单；先验胜率不是实测概率。")
    else:
        ref = decision.get("reference") or {}
        if ref:
            plan_dir = ref.get("direction")
            dir_note = (
                f"，按结构方向 {plan_dir} 计算"
                if plan_dir and plan_dir != decision.get("direction") else ""
            )
            lines.append(
                f"- 参考计划（闸门未放行{dir_note}，若触发才成立）：入场 {ref.get('entry')}"
                f"｜止损 {ref.get('stop')}（{ref.get('stop_pct')}%）"
                f"｜目标 {ref.get('target')}（{ref.get('target_basis', '结构目标')}）"
                f"｜RR {ref.get('rr')}｜先验期望 {ref.get('expectancy_R')} R"
            )
            bad = []
            gate = ref.get("within_rules") or {}
            if gate.get("stop_pct_ok") is False:
                bad.append(f"参考止损 {ref.get('stop_pct')}% 超过上限")
            if gate.get("rr_ok") is False:
                bad.append(f"参考 RR {ref.get('rr')} 低于下限")
            if bad:
                lines.append("- ⚠️ 参考计划本身不达标：" + "；".join(bad))
            lines.append("- 说明：参考计划只用于对照持仓与观察，**不是**可执行指令。")
    holding = decision.get("position") or {}
    if holding:
        base = (
            f"- 持仓对照：持有 {holding.get('quantity')} 股｜成本 {holding.get('cost')}"
            f"｜浮动盈亏 {holding.get('pnl_pct')}%"
        )
        if holding.get("stop") is not None:
            base += (
                f"｜结构防守位 {holding.get('stop')}"
                f"（相对成本 {holding.get('stop_vs_cost_pct')}%）"
            )
        else:
            base += "｜结构防守位暂缺（方向中性或数据不足）"
        lines.append(base)
        lines.append(f"- 持仓建议：**{holding.get('view_cn')}**——{holding.get('advice')}")
    lines.append("")
    lines.append("| 节点 | 检查 | 结果 | 依据 |")
    lines.append("|---|---|---|---|")
    for t in decision.get("trace") or []:
        mark = "✅" if t.get("passed") else "⛔"
        lines.append(f"| {t.get('node')} | {t.get('name')} | {mark} | {t.get('detail')} |")

    lines.append("\n## 五、风险与观察点")
    for w in diag.get("watch_points") or []:
        lines.append(f"- {w}")
    for p in snap.get("patterns") or []:
        level = "强提示" if p.get("block") else "弱提示"
        lines.append(f"- 形态提示（{level}，仅描述不作拦截）：{p.get('cn')}——{p.get('evidence') or '—'}")
    for r in decision.get("reasons") or []:
        lines.append(f"- 决策依据：{r}")
    if val.get("warnings"):
        for w in val["warnings"]:
            lines.append(f"- ⚠️ {w}")

    lines.append("\n## 六、数据与免责")
    lines.append(f"- 数据截至 {snap.get('as_of')}；结构特征由本地规则计算，"
                 f"诊断来源：{meta.get('source', '大模型')}；"
                 f"生成时间 {meta.get('at', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))}")
    lines.append("- 本报告是研究工具输出，不构成投资建议；技术分析存在滞后与失效风险。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 编排：调用 → 校验 → 重试 → 决策 → 落盘
# ---------------------------------------------------------------------------
def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if any(s in str(k).lower() for s in ("key", "token", "secret", "password")):
                out[k] = "***"
            else:
                out[k] = _sanitize(v)
        return out
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    return obj


def _source_label(diag: Dict[str, Any], llm: Optional[Callable[..., str]]) -> str:
    source = str(diag.get("_source") or "")
    if source == "local_fallback":
        return "大模型诊断失败，已降级为本地规则"
    if source == "local" or llm is None:
        return "本地规则"
    return "大模型"


def audit_write(payload: Dict[str, Any], root: Optional[Path] = None) -> Optional[str]:
    """把一次完整分析落盘，便于事后复盘「为什么当时这样判断」。"""
    try:
        base = Path(root) if root else AUDIT_DIR
        day = datetime.now().strftime("%Y-%m-%d")
        folder = base / day
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S_%f")
        symbol = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(payload.get("symbol") or "unknown"))[:24]
        path = folder / f"{stamp}_{symbol}.json"
        path.write_text(json.dumps(_sanitize(payload), ensure_ascii=False, indent=2), "utf-8")
        return str(path)
    except Exception:  # noqa: BLE001
        return None


def http_llm(base_url: str, api_key: str, model: str, timeout: int = 60) -> Callable[[str, str], str]:
    """返回一个 (system, user) -> 文本 的调用器，便于测试时替换。"""

    def call(system: str, user: str) -> str:
        base = (base_url or "https://api.deepseek.com").rstrip("/")
        endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.2,
            "max_tokens": 1200,
            "stream": False,
        }
        resp = requests.post(
            endpoint, json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=(10, timeout),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"大模型接口 {resp.status_code}：{resp.text[:160]}")
        data = resp.json()
        return ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")

    return call


def run_two_stage(
    snap: Dict[str, Any],
    market_context: str = "",
    experience_text: str = "",
    llm: Optional[Callable[[str, str], str]] = None,
    symbol: str = "",
    audit: bool = True,
    audit_root: Optional[Path] = None,
    retries: int = 1,
    df: Optional["pd.DataFrame"] = None,
    grounding: bool = True,
    position: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """完整两阶段流程。``llm`` 为空时走本地诊断（不联网）。

    ``df`` 给定时，对**大模型**输出的 evidence 做数值反查（见
    :mod:`sts.services.evidence`）：编造价格的条目会扣置信度，严重时强制 wait。
    本地规则诊断不做反查（它引用的本来就是特征层算出的值）。
    """
    started = time.time()
    attempts: List[Dict[str, Any]] = []
    diag: Optional[Dict[str, Any]] = None
    raw = ""
    errors: List[str] = []

    if llm is None:
        diag = local_diagnosis(snap)
        val = validate_diagnosis(diag, snap)
    else:
        user = STAGE1_USER_TMPL.format(
            snapshot_text=snap.get("text", ""),
            market_context=market_context or "未提供指数状态，按中性处理",
            experience=experience_text or "无",
            regimes=" / ".join(REGIMES),
        )
        frozen: Dict[str, Any] = {}
        call_error = ""
        val: Dict[str, Any] = {"ok": False, "errors": [], "warnings": [],
                               "conflicts": [], "confidence": 0}
        for attempt in range(retries + 1):
            prompt = user
            if errors:
                prompt += (
                    "\n\n【上一次输出未通过校验，请修正后重发】\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\n只输出修正后的完整 JSON；不得为了让校验通过而改动 cycle_position / direction。"
                )
            try:
                raw = llm(STAGE1_SYSTEM, prompt)
            except Exception as exc:  # noqa: BLE001
                # 网络/额度问题不重试：直接走本地诊断，页面不能因为接口抖动而白屏
                call_error = str(exc)[:160]
                attempts.append({"attempt": attempt + 1, "ok": False,
                                 "errors": [f"call: {call_error}"], "conflicts": []})
                break

            diag, _notes = normalize_diagnosis(extract_json(raw), snap)
            val = validate_diagnosis(diag, snap)

            # 反作弊：重试时篡改结论（而不是修格式）一律视为不可信
            if diag and attempt == 0:
                frozen = {k: diag.get(k) for k in ("cycle_position", "direction")}
            elif diag and frozen:
                changed = [k for k, v in frozen.items() if diag.get(k) != v]
                if changed:
                    val = dict(val)
                    val["errors"] = list(val.get("errors") or []) + [
                        "safety: 重试后篡改了不可变字段 " + "、".join(changed)
                    ]
                    val["ok"] = False

            attempts.append({"attempt": attempt + 1, "ok": val["ok"],
                             "errors": val["errors"], "conflicts": val.get("conflicts")})
            if val["ok"]:
                break
            errors = val["errors"]
            # 语义/安全错误不做「再问一次」：重试只会教模型绕过校验
            if any(not e.startswith(("schema:", "parse:")) for e in errors):
                break

        if diag is None or not val["ok"]:
            reason = list(val.get("errors") or [])[:4] or ([f"call: {call_error}"] if call_error else [])
            diag = local_diagnosis(snap)
            diag["_source"] = "local_fallback"
            diag["_fallback_reason"] = reason
            val = validate_diagnosis(diag, snap)

    grounding_result: Optional[Dict[str, Any]] = None
    if llm is not None and grounding and df is not None and diag.get("_source") != "local_fallback":
        grounding_result = ev.validate_evidence_grounding(diag, df)
        if grounding_result.get("checked"):
            diag["_grounding"] = grounding_result
            diag["confidence"] = grounding_result["adjusted_confidence"]
            if grounding_result.get("force_wait"):
                diag["gate_result"] = "wait"
                diag["gate_reasons"] = list(diag.get("gate_reasons") or []) + [
                    "证据与真实行情不符，强制等待"
                ]
            val = validate_diagnosis(diag, snap)

    decision = decide(diag, snap, val, position=position)
    markdown = render_markdown(
        diag, decision, snap, val,
        meta={"source": _source_label(diag, llm), "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
    )
    result = {
        "diagnosis": diag,
        "validation": val,
        "decision": decision,
        "markdown": markdown,
        "attempts": attempts,
        "grounding": grounding_result,
        "elapsed": round(time.time() - started, 2),
    }
    if audit:
        result["audit_path"] = audit_write({
            "symbol": symbol,
            "snapshot": snap,
            "raw_response": raw,
            "attempts": attempts,
            "diagnosis": diag,
            "validation": val,
            "decision": decision,
            "grounding": grounding_result,
            "elapsed": result["elapsed"],
            "at": datetime.now().isoformat(timespec="seconds"),
        }, audit_root)
    return result


def experience_to_text(cases: List[Dict[str, Any]]) -> str:
    """把经验案例渲染成 prompt 片段（实现见 :func:`sts.experience.store.format_cases`）。"""
    from sts.experience.store import format_cases

    return format_cases(cases or [])
