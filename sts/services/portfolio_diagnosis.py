"""组合级两阶段诊断 —— 把 PA_Agent 的「特征先行 → 模型只诊断 → 规则做决策」搬到交易页。

单股页（:mod:`sts.services.ai_diagnosis`）回答的是「这一只现在能不能做」；
交易页（持仓与组合分析）要回答的是另一个问题：

    这些持仓的结构加起来，现在该防守、维持，还是可以按结构持有？

两者共用同一套事实源，避免出现两个互相矛盾的结论：

    K 线 → pa_structure.snapshot（逐只）
         → 组合结构（仓位 / 集中度 / 行业 / 结构转弱占比）
         → （大模型组合诊断 JSON | 本地规则诊断）
         → 校验 + 冲突标记 → 确定性组合闸门 → Markdown

约束与单股页一致：

1. **模型只做诊断**：输出 ``portfolio_stance``、风险、逐只 ``view`` 与观察点，
   **不输出仓位、价格、止损或买卖指令**；出现这些字段直接判为 ``safety`` 错误。
2. **闸门做决策**：组合定调与逐只动作由 :func:`decide_portfolio` 计算，模型
   结论只作为「第二意见」并列展示，冲突会被标出来。
3. **可降级**：没有 API Key 时 :func:`local_diagnosis` 由特征层直接生成诊断，
   页面永远有报告。

免责：这里的所有阈值都是**风险约束**（集中度、仓位缓冲、结构转弱占比），
不是收益预测；本报告不构成投资建议。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from sts.services import ai_diagnosis as ai_diag
from sts.strategy import pa_structure as pa

HOLDING_VIEWS = ("hold", "trim", "observe", "exit_watch")
HOLDING_VIEW_CN = {
    "hold": "持有",
    "trim": "减仓观察",
    "observe": "暂不动作",
    "exit_watch": "结构转弱，考虑离场",
}
STANCES = ("defensive", "neutral", "constructive")
STANCE_CN = {
    "defensive": "防守",
    "neutral": "中性",
    "constructive": "结构尚可",
}
CONCENTRATION_RISKS = ("low", "medium", "high")
RISK_CN = {"low": "低", "medium": "中", "high": "高"}

#: 行业字段的占位符：宽基 ETF / 未填板块 / 数据源限流时都会落到这里。
#: 这些值不能当成一个「行业」去算集中度。
UNKNOWN_SECTORS = frozenset({
    "", "—", "-", "--", "nan", "none", "null", "未分类", "未知", "其他", "其它",
})

#: 与模型输出对齐的「禁止字段」：组合诊断不该产出这些，出现了就是越权。
FORBIDDEN_KEYS = {
    "position", "position_pct", "weight", "weights", "target", "stop", "stop_loss",
    "entry", "price", "order", "orders", "quantity", "shares",
}

MIN_BARS = pa.MIN_BARS


# ---------------------------------------------------------------------------
# 格式化小工具（不依赖 Streamlit）
# ---------------------------------------------------------------------------
def _f(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # 过滤 NaN


def _pct(value: Any, signed: bool = True, digits: int = 2) -> str:
    v = _f(value)
    if v is None:
        return "—"
    return f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%"


def _num(value: Any, digits: int = 2) -> str:
    v = _f(value)
    if v is None:
        return "—"
    return f"{v:.{digits}f}"


# ---------------------------------------------------------------------------
# 特征层：逐只结构 + 组合结构
# ---------------------------------------------------------------------------
def structure_vote(snap: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把单只持仓的 PA 结构压成一个可执行动作（确定性，不含模型）。

    这里只回答「结构还站不站得住」，不判断「值不值得加仓」：

    - 周期 ``unknown`` / ``extreme_tr``：结构不可读，暂不动作；
    - Always-In 向下：结构转弱，考虑离场；
    - 价格跌破 EMA20 / 突破失败：减仓观察；
    - 其余：按结构持有。

    形态标签（最终旗形 / MTR / 三推）**不参与**动作，原因与单股页相同：
    两次预注册检验都没有统计优势，只作提示。
    """
    if not snap:
        return {
            "view": "observe",
            "reasons": ["结构数据不足（需要至少 40 根日线）"],
            "stop_pct": None,
        }

    atr = _f(snap.get("atr_pct"))
    stop_pct = round(2 * atr, 2) if atr is not None else None
    regime = str(snap.get("regime") or "unknown")
    regime_cn = str(snap.get("regime_cn") or regime)
    always_in = str(snap.get("always_in") or "neutral")
    breakout = snap.get("breakout") or {}
    dist = _f((snap.get("always_in_detail") or {}).get("dist_ema_pct"))

    if regime in ("unknown", "extreme_tr"):
        return {
            "view": "observe",
            "reasons": [f"周期为{regime_cn}，结构不可读或过度混乱"],
            "stop_pct": stop_pct,
        }
    if always_in == "short":
        return {
            "view": "exit_watch",
            "reasons": ["Always-In 向下：价格在 EMA20 下方，且高低点同步下移"],
            "stop_pct": stop_pct,
        }
    if always_in == "short_weak":
        return {
            "view": "trim",
            "reasons": ["价格已跌破 EMA20，摆动结构尚未确认，方向偏空"],
            "stop_pct": stop_pct,
        }
    if breakout.get("failed"):
        return {
            "view": "trim",
            "reasons": ["突破失败：前一根在区间外，这一根收回区间内"],
            "stop_pct": stop_pct,
        }
    if dist is not None and dist <= -3:
        return {
            "view": "trim",
            "reasons": [f"收盘低于 EMA20 {abs(dist):.1f}%，短线结构走弱"],
            "stop_pct": stop_pct,
        }
    if always_in == "neutral":
        return {
            "view": "observe",
            "reasons": ["价格与摆动结构方向冲突，没有可执行的默认方向"],
            "stop_pct": stop_pct,
        }
    return {
        "view": "hold",
        "reasons": [f"{snap.get('always_in_cn') or always_in}；周期 {regime_cn}"],
        "stop_pct": stop_pct,
    }


def build_holdings(
    df: Any,
    weights: Optional[Any] = None,
    bars_by_code: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """把持仓表转成「结构事实」列表。

    ``df`` 沿用仓位页的列名（代码 / 名称 / 盈亏比例 / 板块 / 资产类型）；
    ``weights`` 是 ``summary["weights"]``（按 df 索引对齐）；``bars_by_code``
    是预取的日线。取不到日线的持仓照样保留，结构动作记为「暂不动作」，
    不能因为一只票的接口失败就让整页没有报告。
    """
    bars_by_code = bars_by_code or {}
    holdings: List[Dict[str, Any]] = []
    for idx, row in df.iterrows():
        code = str(row.get("代码") or "").strip()
        if code.lower() in ("nan", "none"):
            code = ""
        name = str(row.get("名称") or code or "—")
        weight = 0.0
        try:
            if weights is not None and len(weights):
                weight = _f(weights.get(idx, 0)) or 0.0
        except (TypeError, ValueError):
            weight = 0.0

        snap = None
        bars = bars_by_code.get(code) if code else None
        if bars is not None:
            try:
                snap = pa.snapshot(bars, symbol=code)
            except Exception:  # noqa: BLE001 - 单只票失败不影响组合
                snap = None

        sector = str(row.get("板块") or "").strip()
        if not sector or sector.lower() in UNKNOWN_SECTORS:
            sector = "未分类"
        vote = structure_vote(snap)
        holdings.append({
            "code": code,
            "name": name,
            "weight": weight,
            "pnl_pct": _f(row.get("盈亏比例")),
            "sector": sector,
            "asset_type": str(row.get("资产类型") or "—"),
            "bars": int(len(bars)) if bars is not None else 0,
            "snap": snap,
            "vote": vote,
        })
    return holdings


def build_stats(summary: Mapping[str, Any]) -> Dict[str, Any]:
    """把 ``portfolio_summary()`` 里组合级要用的字段抽出来，去掉 pandas 依赖。"""
    sectors: List[Dict[str, Any]] = []
    coverage = 0.0
    try:
        series = summary.get("sector_pct")
        if series is not None and len(series):
            for k, v in series.items():
                name = str(k).strip()
                pct = _f(v) or 0.0
                if not name or name.lower() in UNKNOWN_SECTORS:
                    continue
                sectors.append({"name": name, "pct": round(pct, 2)})
                coverage += pct
    except Exception:  # noqa: BLE001
        sectors = []
        coverage = 0.0
    sectors.sort(key=lambda item: item["pct"], reverse=True)
    sectors = sectors[:6]
    return {
        "as_of": str(summary.get("as_of") or "—"),
        "position_ratio": _f(summary.get("position_ratio")),
        "top1": _f(summary.get("top1")) or 0.0,
        "top3": _f(summary.get("top3")) or 0.0,
        "hhi": _f(summary.get("hhi")) or 0.0,
        "floating_pnl_pct": _f(summary.get("floating_pnl_pct")),
        "day_pnl_pct": _f(summary.get("day_pnl_pct")),
        "sectors": sectors,
        "sector_coverage": round(min(coverage, 100.0), 2),
    }


# ---------------------------------------------------------------------------
# 组合结构：权重口径的汇总 + 风险阈值
# ---------------------------------------------------------------------------
@dataclass
class PortfolioRules:
    """组合风险阈值。只做「风险上限」，不预测收益。"""

    max_position_pct: float = 95.0    # 接近满仓，缓冲不足
    top1_high: float = 40.0          # 单票权重上限
    top3_high: float = 70.0          # 前三大集中度上限
    top3_mid: float = 45.0
    sector_high: float = 50.0        # 单一行业权重上限
    sector_mid: float = 35.0
    weak_high: float = 30.0          # 结构转弱的权重占比
    weak_mid: float = 15.0
    gap_high: float = 30.0           # 数据缺口 + 高波动权重
    high_vol_stop_pct: float = 7.0   # 2×ATR 止损上限
    min_sector_coverage: float = 60.0  # 行业识别覆盖率低于此值就不判断 P3


PORTFOLIO_RULES = PortfolioRules()


def portfolio_snapshot(
    holdings: Sequence[Dict[str, Any]],
    stats: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """组合结构快照：逐只结构 + 权重口径的汇总，供诊断/闸门/渲染共用。"""
    stats = dict(stats or {})
    available = [h for h in holdings if h.get("snap")]

    def wsum(pred: Callable[[Dict[str, Any]], bool]) -> float:
        return round(sum(float(h.get("weight") or 0) for h in holdings if pred(h)), 2)

    def view_of(h: Dict[str, Any]) -> str:
        return str((h.get("vote") or {}).get("view") or "observe")

    regime_counts: Dict[str, int] = {}
    for h in available:
        label = str((h["snap"].get("regime_cn") or h["snap"].get("regime") or "—"))
        regime_counts[label] = regime_counts.get(label, 0) + 1

    high_vol = wsum(
        lambda h: (_f((h.get("vote") or {}).get("stop_pct")) or 0) > PORTFOLIO_RULES.high_vol_stop_pct
    )
    as_of = stats.get("as_of") or "—"
    if as_of == "—" and available:
        as_of = max(str(h["snap"].get("as_of") or "") for h in available)

    snapshot = {
        "as_of": as_of,
        "stats": stats,
        "holdings": list(holdings),
        "available": len(available),
        "total": len(holdings),
        "hold_weight": wsum(lambda h: view_of(h) == "hold"),
        "trim_weight": wsum(lambda h: view_of(h) == "trim"),
        "observe_weight": wsum(lambda h: view_of(h) == "observe"),
        "exit_weight": wsum(lambda h: view_of(h) == "exit_watch"),
        "weak_weight": wsum(lambda h: view_of(h) in ("trim", "exit_watch")),
        "missing_weight": wsum(lambda h: not h.get("snap")),
        "high_vol_weight": high_vol,
        "regime_counts": regime_counts,
        "sector_top": (stats.get("sectors") or [{}])[0].get("pct") if stats.get("sectors") else None,
        "sector_top_name": (stats.get("sectors") or [{}])[0].get("name") if stats.get("sectors") else None,
        "sector_coverage": (
            _f(stats.get("sector_coverage"))
            if stats.get("sector_coverage") is not None
            else round(sum(float(s.get("pct") or 0) for s in stats.get("sectors") or []), 2)
        ),
    }
    snapshot["text"] = dossier_text(snapshot)
    return snapshot


def dossier_text(snapshot: Mapping[str, Any]) -> str:
    """把组合快照压成 prompt 友好的文本：先组合事实，再逐只结构。"""
    stats = snapshot.get("stats") or {}
    coverage = _f(stats.get("sector_coverage")) or 0.0
    sectors_text = "；".join(
        f"{s.get('name')} {_num(s.get('pct'), 1)}%" for s in stats.get("sectors") or []
    )
    if sectors_text:
        if coverage < 99.5:
            sectors_text += f"（行业识别覆盖 {_num(coverage, 1)}%）"
    else:
        sectors_text = "无可识别行业（宽基 ETF / 未填板块通常如此）"
    lines: List[str] = [
        "【组合事实】",
        f"- 数据截至 {snapshot.get('as_of')}；持仓 {snapshot.get('total')} 只，"
        f"其中 {snapshot.get('available')} 只有 ≥{MIN_BARS} 根日线可算结构。",
        f"- 总仓位 {_pct(stats.get('position_ratio'), signed=False)}；"
        f"浮动盈亏 {_pct(stats.get('floating_pnl_pct'))}；"
        f"当日盈亏 {_pct(stats.get('day_pnl_pct'))}。",
        f"- 第一大持仓 {_num(stats.get('top1'), 1)}%；前三大集中度 "
        f"{_num(stats.get('top3'), 1)}%；HHI {_num(stats.get('hhi'), 3)}。",
        f"- 行业分布（前 6）：{sectors_text}。",
        f"- 结构权重：持有 {_num(snapshot.get('hold_weight'), 1)}%、"
        f"减仓 {_num(snapshot.get('trim_weight'), 1)}%、"
        f"离场观察 {_num(snapshot.get('exit_weight'), 1)}%、"
        f"暂不动作 {_num(snapshot.get('observe_weight'), 1)}%。",
        f"- 周期分布：{'；'.join(f'{k} {v} 只' for k, v in (snapshot.get('regime_counts') or {}).items()) or '—'}。",
        "",
        "【逐只结构】",
    ]
    for h in snapshot.get("holdings") or []:
        head = (
            f"- {h.get('name')}（{h.get('code') or '代码待补'}）｜权重 "
            f"{_num(h.get('weight'), 2)}%｜盈亏 {_pct(h.get('pnl_pct'))}｜"
            f"板块 {h.get('sector')}｜{h.get('asset_type')}"
        )
        lines.append(head)
        snap = h.get("snap")
        if not snap:
            lines.append("  - 结构：数据不足，未纳入结构判断。")
            continue
        for row in str(snap.get("text") or "").splitlines():
            if row.strip():
                lines.append("  " + row)
    lines.append("")
    lines.append("说明：以上只有持仓权重、盈亏比例、板块与本地计算的 K 线结构，"
                 "不包含账号、姓名、持仓数量和绝对金额。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 组合闸门：确定性规则，模型不参与
# ---------------------------------------------------------------------------
def _findings(
    snapshot: Mapping[str, Any],
    rules: PortfolioRules = PORTFOLIO_RULES,
) -> List[Dict[str, Any]]:
    """逐项检查组合风险，返回 agent 审计用的固定节点（不短路，保留全部证据）。"""
    stats = snapshot.get("stats") or {}
    pos = _f(stats.get("position_ratio"))
    top1 = _f(stats.get("top1")) or 0.0
    top3 = _f(stats.get("top3")) or 0.0
    sector_pct = _f(snapshot.get("sector_top")) or 0.0
    sector_name = str(snapshot.get("sector_top_name") or "").strip()
    weak = _f(snapshot.get("weak_weight")) or 0.0
    exit_w = _f(snapshot.get("exit_weight")) or 0.0
    trim_w = _f(snapshot.get("trim_weight")) or 0.0
    gap = (_f(snapshot.get("missing_weight")) or 0.0) + (_f(snapshot.get("high_vol_weight")) or 0.0)

    findings: List[Dict[str, Any]] = []

    if pos is not None and pos >= rules.max_position_pct:
        findings.append({
            "node": "P1", "name": "仓位缓冲", "level": "high",
            "detail": f"总仓位 {_num(pos, 1)}% ≥ {_num(rules.max_position_pct, 0)}%，"
                      "接近满仓，回撤时没有加仓/换手空间",
        })
    else:
        findings.append({
            "node": "P1", "name": "仓位缓冲", "level": "none",
            "detail": (
                f"总仓位 {_pct(pos, signed=False)}，仍在缓冲区间"
                if pos is not None else "仓位数据缺失，本项不做判断"
            ),
        })

    level = "none"
    if top1 >= rules.top1_high or top3 >= rules.top3_high:
        level = "high"
    elif top3 >= rules.top3_mid:
        level = "medium"
    findings.append({
        "node": "P2", "name": "集中度", "level": level,
        "detail": f"第一大 {_num(top1, 1)}%，前三大 {_num(top3, 1)}%，HHI {_num(stats.get('hhi'), 3)}"
                  + ("" if level == "none" else "，单一持仓冲击会主导净值"),
    })

    coverage = _f(snapshot.get("sector_coverage")) or 0.0
    level = "none"
    if not sector_name or sector_name in UNKNOWN_SECTORS or sector_pct <= 0:
        detail = ("没有可识别的行业分类（宽基 ETF / 未填板块通常如此），"
                  "本项跳过，不代表行业风险低")
    elif coverage < rules.min_sector_coverage:
        detail = (
            f"行业分类只覆盖 {_num(coverage, 1)}% 股票市值，"
            f"样本不足（宽基 ETF / 未填板块占 {_num(100 - coverage, 1)}%），"
            "本项跳过，不代表行业风险低"
        )
    else:
        if sector_pct >= rules.sector_high:
            level = "high"
        elif sector_pct >= rules.sector_mid:
            level = "medium"
        detail = (
            f"第一大行业「{sector_name}」占股票市值 {_num(sector_pct, 1)}%"
            f"（行业识别覆盖 {_num(coverage, 1)}%）"
            + ("" if level == "none" else "，行业系统性走弱会同时打击多只持仓")
        )
    findings.append({
        "node": "P3", "name": "行业集中", "level": level, "detail": detail,
    })

    level = "none"
    if weak >= rules.weak_high:
        level = "high"
    elif weak >= rules.weak_mid:
        level = "medium"
    findings.append({
        "node": "P4", "name": "结构转弱", "level": level,
        "detail": f"减仓 {_num(trim_w, 1)}% + 离场观察 {_num(exit_w, 1)}% = {_num(weak, 1)}% 权重已转弱"
                  + ("" if level == "none" else "，持仓结构不是普遍健康"),
    })

    level = "none"
    if gap >= rules.gap_high:
        level = "high"
    findings.append({
        "node": "P5", "name": "数据与波动缺口", "level": level,
        "detail": f"无结构数据 {_num(snapshot.get('missing_weight'), 1)}% + "
                  f"2×ATR 止损 > {_num(rules.high_vol_stop_pct, 0)}% 的持仓 "
                  f"{_num(snapshot.get('high_vol_weight'), 1)}% = {_num(gap, 1)}%",
    })
    return findings


def _step(trace: List[Dict[str, Any]], node: str, name: str,
          passed: bool, detail: str) -> bool:
    trace.append({"node": node, "name": name, "passed": bool(passed), "detail": detail})
    return bool(passed)


def _actions(
    snapshot: Mapping[str, Any],
    diagnosis: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    model_views: Dict[str, str] = {}
    for item in (diagnosis or {}).get("holding_views") or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "").strip()
            view = str(item.get("view") or "").strip()
            if code and view in HOLDING_VIEWS:
                model_views[code] = view

    out: List[Dict[str, Any]] = []
    for h in snapshot.get("holdings") or []:
        vote = h.get("vote") or {"view": "observe", "reasons": [], "stop_pct": None}
        view = str(vote.get("view") or "observe")
        model_view = model_views.get(str(h.get("code") or ""))
        snap = h.get("snap") or {}
        out.append({
            "code": h.get("code") or "",
            "name": h.get("name") or "—",
            "weight": _f(h.get("weight")) or 0.0,
            "view": view,
            "view_cn": HOLDING_VIEW_CN.get(view, view),
            "reasons": list(vote.get("reasons") or []),
            "stop_pct": _f(vote.get("stop_pct")),
            "regime_cn": str(snap.get("regime_cn") or "—"),
            "always_in_cn": str(snap.get("always_in_cn") or "—"),
            "model_view": model_view,
            "conflict": bool(model_view and model_view != view),
        })
    return out


def decide_portfolio(
    snapshot: Mapping[str, Any],
    diagnosis: Optional[Mapping[str, Any]] = None,
    validation: Optional[Mapping[str, Any]] = None,
    rules: PortfolioRules = PORTFOLIO_RULES,
) -> Dict[str, Any]:
    """组合闸门：先完成全部风险检查，再由最高风险等级定调。

    与单股页的「一票否决」不同，组合问题通常不是某一步直接否掉，而是几个
    中风险叠加后应该降档。所以这里**不短路**：所有节点都被检查并记录，
    最终结论取最高等级。
    """
    trace: List[Dict[str, Any]] = []
    available = int(snapshot.get("available") or 0)
    total = int(snapshot.get("total") or 0)
    actions = _actions(snapshot, diagnosis)

    if available == 0:
        _step(trace, "P0", "结构数据可用", False,
              f"0/{total} 只持仓有 ≥{MIN_BARS} 根日线，无法判断结构")
        _step(trace, "P9", "组合结论", False,
              "结构数据不足，按防守处理：只保留观察，不新增仓位")
        return {
            "stance": "defensive",
            "label": "数据不足，按防守处理",
            "node": "P9",
            "reasons": ["没有可用的结构数据，无法判断持仓是否健康"],
            "trace": trace,
            "actions": actions,
            "risk_counts": {"high": 1, "medium": 0},
            "stance_conflict": False,
            "model_stance": (diagnosis or {}).get("portfolio_stance"),
        }

    _step(trace, "P0", "结构数据可用", True,
          f"{available}/{total} 只持仓有 ≥{MIN_BARS} 根日线")

    findings = _findings(snapshot, rules)
    for f in findings:
        _step(trace, f["node"], f["name"], f["level"] == "none", f["detail"])

    highs = [f for f in findings if f["level"] == "high"]
    mediums = [f for f in findings if f["level"] == "medium"]
    if highs:
        stance = "defensive"
        label = "降低风险敞口，先处理结构转弱的仓位"
    elif mediums:
        stance = "neutral"
        label = "维持仓位，只做结构性调整"
    else:
        stance = "constructive"
        label = "结构尚可，按计划持有，等新的入场触发"

    _step(trace, "P9", "组合结论", stance != "defensive",
          f"结论：{STANCE_CN[stance]}（{len(highs)} 项高风险 / {len(mediums)} 项中风险）")

    reasons = [f["detail"] for f in highs + mediums] or ["各项风险都在阈值内"]
    model_stance = str((diagnosis or {}).get("portfolio_stance") or "")
    return {
        "stance": stance,
        "label": label,
        "node": "P9",
        "reasons": reasons,
        "trace": trace,
        "actions": actions,
        "risk_counts": {"high": len(highs), "medium": len(mediums)},
        "stance_conflict": bool(model_stance and model_stance != stance),
        "model_stance": model_stance or None,
    }


# ---------------------------------------------------------------------------
# 阶段一：诊断（模型 JSON 或本地规则）
# ---------------------------------------------------------------------------
STAGE1_SYSTEM = (
    "你是一名严谨的 A 股组合结构诊断员，沿用 Al Brooks 价格行为（PA）的读法。"
    "你只做诊断，不做决策：不输出仓位、价格、止损、目标或买卖指令。\n"
    "你只能使用用户消息里给出的组合事实与逐只结构特征；严禁编造行情、基本面、"
    "资金流向或任何未提供的数据。\n"
    "只输出一个 JSON 对象，不要 Markdown 代码块，不要解释。"
)

STAGE1_USER_TMPL = """下面是本地特征层算出的组合与逐只结构：

{dossier}

【市场背景】{market_context}

【任务】按 PA 的读法诊断这个组合，输出以下 JSON：
{{
  "portfolio_stance": "defensive | neutral | constructive",
  "structure_read": "一两句话概括持仓结构的整体状态",
  "concentration_risk": "low | medium | high",
  "dominant_risk": "当前最需要处理的一个风险",
  "holding_views": [
    {{"code": "股票代码", "view": "hold | trim | observe | exit_watch", "reason": "基于结构的理由"}}
  ],
  "watch_points": ["接下来最值得观察的 2-4 点"]
}}

约束：
- holding_views 必须覆盖上面出现的每一个股票代码，不得新增代码；
- view 的含义：hold=结构仍支持持有，trim=减仓观察，observe=暂不动作，exit_watch=结构转弱考虑离场；
- 禁止输出仓位、权重、价格、止损、目标、数量等字段；
- 不要给确定性收益承诺；用「观察 / 若……则……」的表述。
"""


def _norm_text(value: Any, limit: int = 400) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return text[:limit]


def normalize_diagnosis(
    diag: Optional[Dict[str, Any]],
    snapshot: Mapping[str, Any],
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """宽松归一化：中英文枚举、缺字段补默认值；不替模型改结论。"""
    notes: List[str] = []
    if not isinstance(diag, dict):
        return None, ["schema: 输出不是 JSON 对象"]

    stance_map = {
        "防守": "defensive", "防御": "defensive", "defensive": "defensive",
        "中性": "neutral", "neutral": "neutral",
        "结构尚可": "constructive", "积极": "constructive", "constructive": "constructive",
    }
    view_map = {
        "持有": "hold", "hold": "hold",
        "减仓": "trim", "trim": "trim",
        "观察": "observe", "暂不动作": "observe", "observe": "observe",
        "离场": "exit_watch", "离场观察": "exit_watch", "exit_watch": "exit_watch",
    }
    risk_map = {"低": "low", "low": "low", "中": "medium", "medium": "medium",
                "高": "high", "high": "high"}

    out: Dict[str, Any] = {}
    stance = stance_map.get(str(diag.get("portfolio_stance") or "").strip())
    if stance:
        out["portfolio_stance"] = stance
    risk = risk_map.get(str(diag.get("concentration_risk") or "").strip())
    if risk:
        out["concentration_risk"] = risk
    out["structure_read"] = _norm_text(diag.get("structure_read"))
    out["dominant_risk"] = _norm_text(diag.get("dominant_risk"))

    raw_views = diag.get("holding_views")
    views: List[Dict[str, Any]] = []
    if isinstance(raw_views, list):
        for item in raw_views:
            if not isinstance(item, dict):
                notes.append("schema: holding_views 中有非对象元素，已忽略")
                continue
            code = str(item.get("code") or "").strip()
            view = view_map.get(str(item.get("view") or "").strip())
            if not code or not view:
                notes.append(f"schema: 忽略无法识别的持仓观点 {item!r}"[:160])
                continue
            views.append({
                "code": code,
                "view": view,
                "reason": _norm_text(item.get("reason"), 200),
            })
    out["holding_views"] = views

    watch = diag.get("watch_points")
    if isinstance(watch, list):
        out["watch_points"] = [_norm_text(w, 160) for w in watch if str(w).strip()][:6]
    elif isinstance(watch, str) and watch.strip():
        out["watch_points"] = [_norm_text(watch, 160)]

    # 保留原始多余字段：校验要能看到模型是否输出了越权字段
    for key, value in diag.items():
        if key not in out:
            out[key] = value
    out["_source"] = str(diag.get("_source") or "llm")
    return out, notes


def validate_diagnosis(
    diag: Optional[Dict[str, Any]],
    snapshot: Mapping[str, Any],
) -> Dict[str, Any]:
    """校验模型诊断：结构合法、代码真实、不越权；冲突只记 warning。"""
    errors: List[str] = []
    warnings: List[str] = []
    conflicts: List[str] = []

    if not isinstance(diag, dict):
        return {"ok": False, "errors": ["schema: 不是 JSON 对象"],
                "warnings": [], "conflicts": [], "covered": 0}

    if diag.get("portfolio_stance") not in STANCES:
        errors.append(f"schema: portfolio_stance 必须是 {'/'.join(STANCES)}")
    if diag.get("concentration_risk") not in CONCENTRATION_RISKS:
        errors.append(f"schema: concentration_risk 必须是 {'/'.join(CONCENTRATION_RISKS)}")
    for key in ("structure_read", "dominant_risk"):
        if not str(diag.get(key) or "").strip():
            warnings.append(f"schema: {key} 为空，报告会显示「—」")

    for key in diag:
        if str(key).lower() in FORBIDDEN_KEYS:
            errors.append(f"safety: 组合诊断不得输出字段 {key}（模型只做诊断，不做决策）")

    allowed = {str(h.get("code")) for h in snapshot.get("holdings") or [] if h.get("code")}
    available = {
        str(h.get("code")) for h in snapshot.get("holdings") or []
        if h.get("code") and h.get("snap")
    }
    views = diag.get("holding_views")
    covered: set = set()
    if not allowed:
        views = []
    elif not isinstance(views, list) or not views:
        errors.append("schema: holding_views 必须是非空数组")
    else:
        for item in views:
            if not isinstance(item, dict):
                errors.append("schema: holding_views 的元素必须是对象")
                continue
            code = str(item.get("code") or "").strip()
            view = str(item.get("view") or "").strip()
            if code not in allowed:
                errors.append(f"schema: holding_views 出现未知代码 {code or '(空)'}")
                continue
            if view not in HOLDING_VIEWS:
                errors.append(f"schema: {code} 的 view 必须是 {'/'.join(HOLDING_VIEWS)}")
                continue
            if not str(item.get("reason") or "").strip():
                warnings.append(f"schema: {code} 缺少理由")
            covered.add(code)
    missing = sorted(available - covered)
    if missing:
        warnings.append("未覆盖的持仓：" + "、".join(missing[:6]))

    stance = diag.get("portfolio_stance")
    views = diag.get("holding_views") if isinstance(diag.get("holding_views"), list) else []
    if stance == "constructive":
        weak = [v for v in views if isinstance(v, dict) and v.get("view") in ("trim", "exit_watch")]
        if len(weak) * 2 >= max(len(views), 1):
            conflicts.append("模型定调「结构尚可」，但一半以上的持仓观点是减仓/离场")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "conflicts": conflicts,
        "covered": len(covered),
    }


def local_diagnosis(
    snapshot: Mapping[str, Any],
    rules: PortfolioRules = PORTFOLIO_RULES,
) -> Dict[str, Any]:
    """没有模型时的诊断：直接由特征层与阈值生成，保证报告不白屏。"""
    findings = _findings(snapshot, rules)
    risky = [f for f in findings if f["level"] != "none"]
    high = [f for f in findings if f["level"] == "high"]
    medium = [f for f in findings if f["level"] == "medium"]
    stance = "defensive" if high else "neutral" if medium else "constructive"

    top3 = _f((snapshot.get("stats") or {}).get("top3")) or 0.0
    concentration = "high" if top3 >= rules.top3_high else "medium" if top3 >= rules.top3_mid else "low"

    views: List[Dict[str, Any]] = []
    for h in snapshot.get("holdings") or []:
        code = str(h.get("code") or "").strip()
        if not code:  # 没填代码的 ETF/基金无法与模型观点对齐，不进 JSON
            continue
        vote = h.get("vote") or {}
        views.append({
            "code": code,
            "view": str(vote.get("view") or "observe"),
            "reason": "；".join(vote.get("reasons") or []) or "结构未给出动作",
        })

    weak_names = [
        str(h.get("name")) for h in snapshot.get("holdings") or []
        if (h.get("vote") or {}).get("view") in ("trim", "exit_watch")
    ]
    watch = [
        f"优先处理结构转弱的 {len(weak_names)} 只：{'、'.join(weak_names[:4])}"
        if weak_names else "当前没有结构转弱的持仓，继续按结构持有",
        "若前三大重仓跌破 20 日低点，组合风险等级会自动上调",
        "若新仓位的 2×ATR 止损超过 7%，先等波动收敛再考虑",
    ]
    return {
        "portfolio_stance": stance,
        "structure_read": (
            f"{snapshot.get('available')}/{snapshot.get('total')} 只可读结构；"
            f"转弱权重 {_num(snapshot.get('weak_weight'), 1)}%，"
            f"其中离场观察 {_num(snapshot.get('exit_weight'), 1)}%。"
        ),
        "concentration_risk": concentration,
        "dominant_risk": (risky[0]["detail"] if risky else "未发现显著组合风险"),
        "holding_views": views,
        "watch_points": watch,
        "_source": "local",
    }


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def render_markdown(
    snapshot: Mapping[str, Any],
    diag: Mapping[str, Any],
    decision: Mapping[str, Any],
    validation: Optional[Mapping[str, Any]] = None,
    meta: Optional[Mapping[str, Any]] = None,
) -> str:
    meta = meta or {}
    val = validation or {}
    stats = snapshot.get("stats") or {}
    source = str(meta.get("source") or "本地规则")

    lines: List[str] = []
    lines.append("## 一、组合定位")
    lines.append(
        f"- 数据截至 {snapshot.get('as_of')}｜持仓 {snapshot.get('total')} 只，"
        f"{snapshot.get('available')} 只有结构数据"
    )
    lines.append(
        f"- 总仓位 {_pct(stats.get('position_ratio'), signed=False)}｜"
        f"浮动盈亏 {_pct(stats.get('floating_pnl_pct'))}｜"
        f"当日盈亏 {_pct(stats.get('day_pnl_pct'))}"
    )
    lines.append(
        f"- 第一大持仓 {_num(stats.get('top1'), 1)}%｜前三大 "
        f"{_num(stats.get('top3'), 1)}%｜HHI {_num(stats.get('hhi'), 3)}"
    )
    coverage = _f(stats.get("sector_coverage")) or 0.0
    sectors = "；".join(
        f"{s.get('name')} {_num(s.get('pct'), 1)}%" for s in stats.get("sectors") or []
    )
    if sectors:
        suffix = f"（行业识别覆盖 {_num(coverage, 1)}%）" if coverage < 99.5 else ""
        lines.append(f"- 行业分布：{sectors}{suffix}")
    else:
        lines.append("- 行业分布：无可识别行业（宽基 ETF / 未填板块通常如此）")
    lines.append(
        f"- 结构权重：持有 {_num(snapshot.get('hold_weight'), 1)}%｜"
        f"减仓 {_num(snapshot.get('trim_weight'), 1)}%｜"
        f"离场观察 {_num(snapshot.get('exit_weight'), 1)}%｜"
        f"暂不动作 {_num(snapshot.get('observe_weight'), 1)}%"
    )

    lines.append("\n## 二、持仓结构（PA 特征）")
    lines.append("| 标的 | 权重 | 周期 | Always-In | 回撤计数 | 突破 | 2×ATR | 结构动作 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for h in snapshot.get("holdings") or []:
        snap = h.get("snap")
        vote = h.get("vote") or {}
        view_cn = HOLDING_VIEW_CN.get(str(vote.get("view") or "observe"), "暂不动作")
        if not snap:
            lines.append(
                f"| {h.get('name')}（{h.get('code') or '代码待补'}） | "
                f"{_num(h.get('weight'), 2)}% | — | — | — | — | — | {view_cn} |"
            )
            continue
        br = snap.get("breakout") or {}
        lines.append(
            f"| {h.get('name')}（{h.get('code')}） | {_num(h.get('weight'), 2)}% | "
            f"{snap.get('regime_cn')} | {snap.get('always_in_cn')} | "
            f"{snap.get('h_label') or '—'} | {br.get('state') or '—'}"
            f"（跟进{'有' if br.get('follow_through') else '无'}） | "
            f"{_num(2 * (_f(snap.get('atr_pct')) or 0), 1)}% | {view_cn} |"
        )

    lines.append("\n## 三、决策（确定性闸门，模型不参与）")
    lines.append(
        f"- 组合结论：**{STANCE_CN.get(str(decision.get('stance')), decision.get('stance'))}**"
        f"（node {decision.get('node')}）"
    )
    lines.append(f"- 组合动作：{decision.get('label')}")
    for reason in (decision.get("reasons") or [])[:4]:
        lines.append(f"- 依据：{reason}")
    weak_actions = [a for a in decision.get("actions") or [] if a.get("view") in ("trim", "exit_watch")]
    if weak_actions:
        lines.append("- 需要先处理的持仓：")
        for a in weak_actions:
            lines.append(
                f"  - {a.get('name')}（{a.get('code')}）｜权重 {_num(a.get('weight'), 1)}%｜"
                f"{a.get('view_cn')}：{'；'.join(a.get('reasons') or [])}"
            )
    lines.append("")
    lines.append("| 节点 | 检查 | 结果 | 依据 |")
    lines.append("|---|---|---|---|")
    for t in decision.get("trace") or []:
        mark = "✅" if t.get("passed") else "⛔"
        lines.append(f"| {t.get('node')} | {t.get('name')} | {mark} | {t.get('detail')} |")

    lines.append("\n## 四、诊断与模型第二意见")
    lines.append("- 结构解读：" + (diag.get("structure_read") or "—"))
    lines.append(
        f"- 集中度判断：{RISK_CN.get(str(diag.get('concentration_risk')), '—')}"
        f"｜模型定调：{STANCE_CN.get(str(diag.get('portfolio_stance')), '—')}"
    )
    lines.append("- 首要风险：" + (diag.get("dominant_risk") or "—"))
    if source.startswith("本地"):
        lines.append("- 本次未调用大模型：诊断由本地特征与阈值生成。")
    else:
        lines.append(f"- 诊断来源：{source}。模型只做诊断，最终动作以上方闸门为准。")
    if decision.get("stance_conflict"):
        lines.append(
            f"- ⚠️ 与规则结论不一致：模型定调「{STANCE_CN.get(str(decision.get('model_stance')), '—')}」，"
            f"闸门结论「{STANCE_CN.get(str(decision.get('stance')))}」。报告保留两者并列出差异，"
            "不按模型结论改动作。"
        )
    conflicts = [a for a in decision.get("actions") or [] if a.get("conflict")]
    if conflicts:
        detail = "；".join(
            f"{a.get('name')}（规则：{a.get('view_cn')} / 模型："
            f"{HOLDING_VIEW_CN.get(str(a.get('model_view')), a.get('model_view'))}）"
            for a in conflicts[:5]
        )
        lines.append(f"- ⚠️ 逐只观点冲突：{detail}")
    if val.get("conflicts"):
        for c in val["conflicts"]:
            lines.append(f"- ⚠️ {c}")

    lines.append("\n## 五、风险与观察点")
    for w in diag.get("watch_points") or []:
        lines.append(f"- {w}")
    for f in _findings(snapshot):
        if f["level"] != "none":
            lines.append(f"- {f['name']}（{RISK_CN[f['level']]}）：{f['detail']}")
    if val.get("warnings"):
        for w in val["warnings"]:
            lines.append(f"- ⚠️ {w}")

    lines.append("\n## 六、数据与免责")
    lines.append(
        f"- 数据截至 {snapshot.get('as_of')}；结构特征由本地规则计算，"
        f"诊断来源：{source}；生成时间 "
        f"{meta.get('at', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))}"
    )
    lines.append("- 逐只动作是结构风险提示，不是卖出指令；程序不会自动下单。")
    lines.append("- 本报告是研究工具输出，不构成投资建议；技术分析存在滞后与失效风险。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 编排：调用 → 校验 → 重试 → 决策 → 落盘
# ---------------------------------------------------------------------------
def run_portfolio_two_stage(
    holdings: Sequence[Dict[str, Any]],
    stats: Optional[Mapping[str, Any]] = None,
    llm: Optional[Callable[[str, str], str]] = None,
    market_context: str = "",
    retries: int = 1,
    audit: bool = True,
    audit_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """完整组合两阶段流程；``llm`` 为空时走本地诊断，不联网。"""
    started = time.time()
    snapshot = portfolio_snapshot(holdings, stats)
    attempts: List[Dict[str, Any]] = []
    diag: Optional[Dict[str, Any]] = None
    raw = ""
    errors: List[str] = []
    val: Dict[str, Any] = {"ok": False, "errors": [], "warnings": [],
                           "conflicts": [], "covered": 0}

    if llm is None:
        diag = local_diagnosis(snapshot)
        val = validate_diagnosis(diag, snapshot)
    else:
        user = STAGE1_USER_TMPL.format(
            dossier=snapshot.get("text", ""),
            market_context=market_context or "未提供指数状态，按中性处理",
        )
        frozen = ""
        call_error = ""
        for attempt in range(retries + 1):
            prompt = user
            if errors:
                prompt += (
                    "\n\n【上一次输出未通过校验，请修正后重发】\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\n只输出修正后的完整 JSON；不得为了让校验通过而改动组合结论。"
                )
            try:
                raw = llm(STAGE1_SYSTEM, prompt)
            except Exception as exc:  # noqa: BLE001 - 网络/额度问题直接降级
                call_error = str(exc)[:160]
                attempts.append({"attempt": attempt + 1, "ok": False,
                                 "errors": [f"call: {call_error}"], "conflicts": []})
                break

            diag, notes = normalize_diagnosis(ai_diag.extract_json(raw), snapshot)
            val = validate_diagnosis(diag, snapshot)
            if notes:
                val = dict(val)
                val["warnings"] = list(val.get("warnings") or []) + notes

            # 反作弊：重试只能修格式，不能改组合结论
            if diag and attempt == 0:
                frozen = str(diag.get("portfolio_stance") or "")
            elif diag and frozen and str(diag.get("portfolio_stance") or "") != frozen:
                val = dict(val)
                val["errors"] = list(val.get("errors") or []) + [
                    "safety: 重试后篡改了 portfolio_stance"
                ]
                val["ok"] = False

            attempts.append({
                "attempt": attempt + 1,
                "ok": bool(val.get("ok")),
                "errors": list(val.get("errors") or []),
                "conflicts": list(val.get("conflicts") or []),
            })
            if val.get("ok"):
                break
            errors = list(val.get("errors") or [])
            # 语义/安全问题不重试：再问只会教模型绕过校验
            if any(not e.startswith(("schema:", "parse:")) for e in errors):
                break

        if diag is None or not val.get("ok"):
            reason = list(val.get("errors") or [])[:4] or (
                [f"call: {call_error}"] if call_error else []
            )
            diag = local_diagnosis(snapshot)
            diag["_source"] = "local_fallback"
            diag["_fallback_reason"] = reason
            val = validate_diagnosis(diag, snapshot)
        else:
            diag["_source"] = "llm"

    decision = decide_portfolio(snapshot, diag, val)
    source = "本地规则"
    if llm is not None:
        source = "大模型" if diag.get("_source") == "llm" else "大模型诊断失败，已降级为本地规则"
    markdown = render_markdown(
        snapshot, diag, decision, val,
        meta={"source": source, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
    )
    result = {
        "snapshot": snapshot,
        "diagnosis": diag,
        "validation": val,
        "decision": decision,
        "markdown": markdown,
        "attempts": attempts,
        "elapsed": round(time.time() - started, 2),
    }
    if audit:
        result["audit_path"] = ai_diag.audit_write({
            "symbol": "portfolio",
            "snapshot": snapshot,
            "raw_response": raw,
            "attempts": attempts,
            "diagnosis": diag,
            "validation": val,
            "decision": decision,
            "elapsed": result["elapsed"],
            "at": datetime.now().isoformat(timespec="seconds"),
        }, audit_root)
    return result
