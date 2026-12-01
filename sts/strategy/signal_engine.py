"""STS 信号引擎 v2 —— 市场状态门控 / 跌停熔断 / 事件否决 / 仓位与止损建议。

设计原则：
1. 不重写 v1（``evaluate_trade_signal`` 的 ±3 分制），v2 在它的结果上做「门控 + 否决」，
   保证「买点被拦下」时仍能看到原始评分和原因。
2. 所有外部数据（指数、公告、市场广度）都带缓存 + 失败熔断，接口不可用时降级为
   ``unknown``，绝不阻塞页面渲染。
3. 所有否决理由都写进 ``reasons``，便于事后复盘。
4. 回测时不要传 ``breadth``（那是实时快照，会造成未来函数）；指数与公告按 K 线日期取，
   不会泄露未来信息。
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Dict, List, Optional

import pandas as pd
import requests

from sts.core.json_cache import read_cache as _read_cache, write_cache as _write_cache
from sts.paths import DATA_CACHE_DIR as CACHE_DIR
from sts.paths import DATA_DIR
from sts.strategy import conditions as _cond
from sts.strategy.conditions import (
    _regime_from_frame,
    fetch_breadth,
    fetch_index_daily,
    index_regime,
)
from sts.strategy.exits import buy_exit
from sts.strategy.exits import defensive_stop as _defensive_stop
from sts.strategy.signals import (
    _metrics,
    _realized_vol,
    _ret,
    base_signal,
)

CACHE_DIR.mkdir(parents=True, exist_ok=True)

EVENT_TTL = 6 * 3600      # 公告缓存 6 小时
FAIL_COOLDOWN = 600       # 接口失败后 10 分钟内不再重试

_UA = {"User-Agent": "Mozilla/5.0"}
_EVENT_FAIL_AT = 0.0

# 开关与参数（回测可临时切换）
TREND_FILTER_ENABLED = True     # 指数中长期趋势向下时禁止开仓
VOL_TARGET_ENABLED = True       # 按实现波动率缩放仓位
TARGET_VOL = 0.25               # 年化目标波动率
VOL_SCALE_MIN, VOL_SCALE_MAX = 0.3, 1.25

# 风险预算法：单笔风险预算（占总资金）+ 单票权重上限（按市场状态）
RISK_PER_TRADE = 0.01
MAX_SINGLE_WEIGHT = {"risk_on": 0.20, "neutral": 0.12, "unknown": 0.10, "risk_off": 0.05}
MIN_BUY_SCORE = {"risk_on": 3, "neutral": 4, "unknown": 4, "risk_off": 5}

# 公告关键词：硬风险直接否决买点；软提示同样否决，但会标注为「提示」
_HARD_WORDS = ("立案", "退市", "终止上市", "停牌", "违规", "处罚", "冻结",
               "诉讼", "预亏", "商誉减值", "减持")
_SOFT_WORDS = ("异常波动", "风险提示", "问询", "监管", "关注函", "工作函", "澄清")


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 校准表：分数 -> 历史次日胜率 / 平均收益（由 build_calibration.py 生成）
# ---------------------------------------------------------------------------
CALIB_PATH = DATA_DIR / "calibration.json"
_CALIB: Dict[str, Any] = {"ts": 0.0, "data": {}}


def load_calibration() -> Dict[str, Any]:
    try:
        mtime = CALIB_PATH.stat().st_mtime
    except OSError:
        return {}
    if _CALIB.get("ts") == mtime:
        return _CALIB.get("data") or {}
    try:
        data = json.loads(CALIB_PATH.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    _CALIB.update({"ts": mtime, "data": data})
    return data


def calibration_for(score: int, regime: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """返回该分数档的历史表现；优先用「市场状态 × 分数」二维统计。

    没有该 regime 的样本时退回一维分数统计，并在 ``scope`` 里标明口径，
    避免把全体样本的胜率冒充成"当前市场状态下"的胜率。
    """
    calib = load_calibration()
    rec = None
    scope = "all"
    if regime:
        block = (calib.get("regimes") or {}).get(str(regime)) or {}
        rec = (block.get("scores") or {}).get(str(int(score)))
        if rec:
            scope = f"regime:{regime}"
    if not rec:
        rec = (calib.get("scores") or {}).get(str(int(score)))
    if not rec:
        return None
    return {
        "n": rec.get("n"),
        "hit_rate": rec.get("hit_rate"),
        "avg_fwd": rec.get("avg_fwd"),
        "median_fwd": rec.get("median_fwd"),
        "window": calib.get("window"),
        "sample": calib.get("sample"),
        "scope": scope,
        "regime": regime if scope.startswith("regime:") else None,
    }


# ---------------------------------------------------------------------------
# 指数：日线 + 市场状态
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 公告事件
# ---------------------------------------------------------------------------
def fetch_announcements(code: str) -> List[Dict[str, str]]:
    global _EVENT_FAIL_AT
    code = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    cached = _read_cache(f"ann_{code}", EVENT_TTL)
    if cached is not None:
        return cached
    if time.time() - _EVENT_FAIL_AT < FAIL_COOLDOWN:
        return []
    try:
        resp = requests.get(
            "https://np-anotice-stock.eastmoney.com/api/security/ann",
            params={"sr": -1, "page_size": 50, "page_index": 1, "ann_type": "A",
                    "client_source": "web", "stock_list": code},
            timeout=6,
            headers={**_UA, "Referer": "https://data.eastmoney.com/"},
        )
        items = ((resp.json().get("data") or {}).get("list") or [])
        out = [
            {"date": str(it.get("notice_date") or "")[:10],
             "title": str(it.get("title") or "").strip()}
            for it in items
        ]
        _write_cache(f"ann_{code}", out)
        return out
    except Exception:  # noqa: BLE001
        _EVENT_FAIL_AT = time.time()
        return []


def event_guard(code: str, bar_date: Any, lookback_days: int = 7) -> List[str]:
    """返回 K 线日期前 ``lookback_days`` 天内的风险公告（只看过去，避免未来函数）。"""
    if not code:
        return []
    anns = fetch_announcements(code)
    if not anns:
        return []
    try:
        d0 = pd.Timestamp(bar_date)
    except Exception:  # noqa: BLE001
        return []
    lo = d0 - pd.Timedelta(days=lookback_days)
    hits: List[str] = []
    for a in anns:
        try:
            d = pd.Timestamp(a.get("date"))
        except Exception:  # noqa: BLE001
            continue
        if d < lo or d > d0:
            continue
        title = a.get("title") or ""
        tag = next((w for w in _HARD_WORDS if w in title), None)
        if tag:
            hits.append(f"公告风险[{tag}]：{a['date']} {title[:36]}")
            continue
        tag = next((w for w in _SOFT_WORDS if w in title), None)
        if tag:
            hits.append(f"公告提示[{tag}]：{a['date']} {title[:36]}")
    return hits[:2]


# ---------------------------------------------------------------------------
# 技术面 guard
# ---------------------------------------------------------------------------
def limit_guard(df: pd.DataFrame, i: int) -> List[str]:
    """跌停 / 连续大跌 / 破位放量 —— 出现任意一条即否决买点。"""
    reasons: List[str] = []
    try:
        close = float(df["收盘"].iloc[i])
        r1, r2, r5, r20 = _ret(df, i, 1), _ret(df, i, 2), _ret(df, i, 5), _ret(df, i, 20)
        prev1 = _ret(df, i - 1, 1) if i - 1 >= 1 else None
        ma20 = df["MA20"].iloc[i] if "MA20" in df.columns else None
        vol = float(df["成交量"].iloc[i])
        base = float(df["成交量"].iloc[max(0, i - 5):i].mean())
        vr = vol / base if base else None

        if r1 is not None and r1 <= -9.5:
            reasons.append(
                f"当日跌停({r1:.1f}%)" + ("，且前一日同样跌停" if prev1 is not None and prev1 <= -9.5 else "")
            )
        if r2 is not None and r2 <= -15:
            reasons.append(f"两日累计跌幅 {r2:.1f}%")
        if r5 is not None and r5 <= -20:
            reasons.append(f"五日累计跌幅 {r5:.1f}%，下跌未止")
        if r20 is not None and r20 <= -30:
            reasons.append(f"20日回撤 {r20:.1f}%")
        if (
            r1 is not None and r1 <= -5 and vr is not None and vr >= 1.5
            and ma20 is not None and pd.notna(ma20) and close < float(ma20)
        ):
            reasons.append(f"破位放量下跌（{r1:.1f}%，量比 {vr:.1f}）")
    except Exception:  # noqa: BLE001
        pass
    return reasons


def relative_strength(df: pd.DataFrame, i: int, index_df: Optional[pd.DataFrame]) -> Optional[float]:
    """个股 20 日收益 - 指数 20 日收益（百分点）。"""
    if index_df is None or len(index_df) < 21 or i < 20:
        return None
    try:
        stock = _ret(df, i, 20)
        ic = index_df["close"].astype(float)
        idx = (float(ic.iloc[-1]) / float(ic.iloc[-21]) - 1) * 100
        if stock is None:
            return None
        return stock - idx
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# v2 主入口（评分见 sts.strategy.signals，止损见 sts.strategy.exits）
# ---------------------------------------------------------------------------
def evaluate(
    df: pd.DataFrame,
    i: int = -1,
    *,
    code: Optional[str] = None,
    base_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    regime: Optional[Dict[str, Any]] = None,
    breadth: Optional[Dict[str, Any]] = None,
    index_df: Optional[pd.DataFrame] = None,
    use_events: bool = True,
    risk_guard: Optional[Any] = None,
    industry: Optional[str] = None,
) -> Dict[str, Any]:
    """返回 v2 判定：信号 + 仓位 + 止损 + 置信度 + 否决理由。

    ``risk_guard`` 传入 :class:`sts.strategy.risk_guard.PortfolioRiskGuard` 时，
    单股建议仓位会再经组合维度（行业集中度 / 总敞口 / 回撤）修正。
    """
    if df is None or len(df) == 0:
        raise ValueError("empty dataframe")
    if i < 0:
        i = len(df) + i
    if i < 20:
        return {"signal": "数据不足", "score": 0, "base_signal": "数据不足",
                "base_score": 0, "position": 0.0, "stop_loss": None, "stop_pct": None,
                "strength": 0, "history": None, "invalidate": None,
                "vol20": None, "vol_scale": 1.0,
                "regime": "unknown", "vetoes": [], "warnings": [], "reasons": ["有效交易日不足 21 个"]}

    m = _metrics(df, i)
    base = (base_fn or base_signal)(
        m["price"], m["ma5"], m["ma20"], m["dif"], m["dea"], m["macd"],
        m["rsi"], m["change_pct"], m["volume_ratio"], m["high20"], m["low20"],
    )
    score = int(base["score"])
    reasons = list(base["reasons"])
    bar_date = df["日期"].iloc[i] if "日期" in df.columns else None

    regime = regime if regime is not None else index_regime()
    state = str(regime.get("state") or "unknown")
    if index_df is None:
        index_df = fetch_index_daily()

    vetoes: List[str] = []
    limits = limit_guard(df, i)
    vetoes.extend(limits)

    if use_events and code and bar_date is not None:
        vetoes.extend(event_guard(code, bar_date))

    idx_slice = index_df
    if index_df is not None and bar_date is not None:
        try:
            idx_slice = index_df[index_df["date"] <= pd.Timestamp(bar_date)]
        except Exception:  # noqa: BLE001
            idx_slice = index_df
    rs20 = relative_strength(df, i, idx_slice)
    if rs20 is not None and rs20 <= -8:
        vetoes.append(f"20日跑输指数 {rs20:.1f} 个百分点")

    warnings: List[str] = []
    env = _cond.environment(regime, breadth, trend_filter_enabled=TREND_FILTER_ENABLED)
    vetoes.extend(env["vetoes"])
    warnings.extend(env["warnings"])

    min_score = MIN_BUY_SCORE.get(state, 4)

    if score >= 3:
        if vetoes:
            signal = "偏多观察"
            reasons.append("买点被否决：" + "；".join(vetoes))
        elif score < min_score:
            signal = "偏多观察"
            reasons.append(f"当前市场状态（{state}）下买点需评分 ≥{min_score}")
        else:
            signal = "买点信号"
            reasons.extend(warnings)
    elif score <= -3:
        signal = "卖点信号"
    elif score >= 1:
        signal = "偏多观察"
    elif score <= -1:
        signal = "偏空观察"
    else:
        signal = "观望"

    # 先算止损：仓位要按"到止损的距离"反推
    stop_loss = None
    stop_pct = None
    if signal in ("买点信号", "偏多观察"):
        stop_loss, stop_pct = buy_exit(df, i, m["price"])

    # 仓位 = 单笔风险预算 / 止损距离，再受单票上限与市场状态约束
    if not stop_pct or stop_pct <= 0:
        stop_pct = 0.05
    risk_weight = RISK_PER_TRADE / stop_pct
    max_weight = MAX_SINGLE_WEIGHT.get(state, 0.10)
    vol20 = _realized_vol(df, i)
    vol_scale = 1.0
    if VOL_TARGET_ENABLED and vol20:
        vol_scale = max(VOL_SCALE_MIN, min(VOL_SCALE_MAX, TARGET_VOL / vol20))

    position = 0.0
    if signal == "买点信号":
        conviction = min(1.0, 0.45 + 0.11 * max(0, score - 3))
        position = min(max_weight, risk_weight) * conviction * vol_scale
    elif signal == "偏多观察" and state != "risk_off":
        position = min(max_weight, risk_weight) * 0.25 * vol_scale
    position = round(max(0.0, min(max_weight, position)), 3)

    # 组合级风控：只修正仓位，不改技术信号本身
    position_raw = position
    guard_info: Optional[Dict[str, Any]] = None
    if risk_guard is not None and position > 0:
        try:
            guarded = risk_guard.adjust(
                str(code or ""), position, industry=industry, regime=state
            )
            position = round(max(0.0, min(position, float(guarded.position))), 3)
            guard_info = guarded.to_dict()
            if guarded.reasons:
                warnings = list(warnings) + ["组合风控：" + r for r in guarded.reasons]
                reasons = list(reasons) + ["组合风控：" + r for r in guarded.reasons]
            if guarded.blocked:
                warnings.append("组合风控否决：建议仓位归零（仅观察）")
        except Exception:  # noqa: BLE001 - 组合数据异常不能影响单股信号
            guard_info = None

    # 信号分：0-100 的强度刻度，不是概率
    # 防守止损：无论买点与否，持仓都需要一个「破位就走」的参考位
    defensive_stop, defensive_pct = _defensive_stop(df, i, m["price"])

    strength = int(round(min(100.0, abs(score) / 6.0 * 100)))
    history = calibration_for(score, state)

    invalidate = None
    if signal == "买点信号" and stop_loss:
        ref = min(m["ma5"] or stop_loss, stop_loss)
        invalidate = f"收盘跌破 {ref:.3f}（MA5/止损）即失效"
    elif signal == "卖点信号" and m.get("ma20"):
        invalidate = f"收盘重新站上 {m['ma20']:.3f}（MA20）即失效"

    return {
        "signal": signal, "score": score,
        "base_signal": base["signal"], "base_score": score,
        "position": position, "position_raw": position_raw,
        "risk_guard": guard_info, "stop_loss": stop_loss,
        "stop_pct": round(stop_pct * 100, 1) if stop_loss else None,
        "defensive_stop": defensive_stop, "defensive_pct": defensive_pct,
        "strength": strength, "history": history, "invalidate": invalidate,
        "vol20": round(vol20 * 100, 1) if vol20 else None,
        "vol_scale": round(vol_scale, 2),
        "regime": state,
        "vetoes": vetoes, "warnings": warnings, "reasons": reasons,
        "rs20": round(rs20, 1) if rs20 is not None else None,
        "as_of": df["日期"].iloc[i].strftime("%Y-%m-%d") if "日期" in df.columns else "",
    }


def explain(result: Dict[str, Any], regime: Optional[Dict[str, Any]] = None) -> str:
    """把 v2 结果拼成一段可读说明。"""
    parts = [f"{result.get('signal')}（评分 {result.get('score', 0):+d}）"]
    if result.get("position"):
        parts.append(f"建议仓位 {result['position'] * 100:.0f}%")
    if result.get("stop_loss"):
        parts.append(f"止损 {result['stop_loss']:.3f}")
    parts.append(f"信号分 {result.get('strength', 0)}")
    if regime:
        parts.append(f"市场 {regime.get('state')}")
    if result.get("vetoes"):
        parts.append("否决：" + "；".join(result["vetoes"]))
    return " · ".join(parts)
