"""蓄势观察池 + 盘中点火：把「五日形态」放到「当日涨幅」前面。

原来的顺序是：当日涨幅先达到阈值（低波动票往往是 2%–3%）→ 再回头核对五日位置。
对日均振幅只有 1.5%–2% 的票，等涨到 2.5% 时，早盘最舒服的那一段已经走完了。

现在反过来：

1. **盘前**用日线（五日）数据筛出「缩量、窄幅、均线粘合、贴着 MA20、位置不高」的
   蓄势票，放进观察池（``coil_metrics`` / ``coil_verdict``）；
2. **盘中**只对池内票做「点火」判定：涨幅 +0.4%～+3.0%（重点 +0.8%～+1.5%）、
   量比 ≥1.8、站上分时均价，且满足「小幅高开站稳 / 回踩均价不破 / 放量破 5 日箱体」
   之一，立即推送（``ignition_signal`` / ``ignition_message``）；
3. 原来的 2%–6% 日阈值提醒不删，留给池外票和后续确认。

这个模块只放纯逻辑与文件读写，取数和推送在 ``app.py``，便于单测。
"""
from __future__ import annotations

import json
import math
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
POOL_FILE = HERE / "data" / "cache" / "coil_pool.json"
HISTORY_CACHE = HERE / ".cache"

# 默认参数；app 里可以用监控配置覆盖（见 app._coil_params）
DEFAULTS: Dict[str, float] = {
    # 蓄势（盘前）
    "coil_min_score": 55.0,
    "coil_min_amp20": 0.8,      # 20 日均振幅下限，太低是僵尸股
    "coil_max_amp20": 4.0,      # 20 日均振幅上限，再高就不是低波动蓄势
    "coil_max_range5": 7.0,     # 5 日箱体绝对上限
    # 点火（盘中）
    "ignition_vr": 1.8,         # 量比突然放大
    "ignition_min_pct": 0.4,
    "ignition_max_pct": 3.0,    # 超过 3% 就不是「早报」，交给日阈值
    "ignition_min_amount": 2.0e7,
    "ignition_cooldown_min": 30.0,
}

TRIGGER_TEXT = {
    "gap_hold": "小幅高开后站稳分时均价",
    "vwap_reclaim": "回踩分时均价不破后拉起",
    "box_break": "放量突破 5 日箱体上沿",
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _num(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def prepare_frame(df: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """把日线整理成统一列名并清洗；不足 30 根返回 None。"""
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    rename = {
        "date": "日期", "open": "开盘", "close": "收盘", "high": "最高",
        "low": "最低", "volume": "成交量", "amount": "成交额",
    }
    d = d.rename(columns={k: v for k, v in rename.items() if k in d.columns})
    needed = ("日期", "收盘", "最高", "最低")
    if any(col not in d.columns for col in needed):
        return None
    if "开盘" not in d.columns:
        d["开盘"] = d["收盘"]
    if "成交量" not in d.columns:
        d["成交量"] = np.nan
    if "成交额" not in d.columns:
        d["成交额"] = np.nan
    d["日期"] = pd.to_datetime(d["日期"], errors="coerce")
    for col in ("开盘", "收盘", "最高", "最低", "成交量", "成交额"):
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = (
        d.dropna(subset=["日期", "收盘", "最高", "最低"])
        .drop_duplicates(subset=["日期"])
        .sort_values("日期")
    )
    if len(d) < 30:
        return None
    return d.reset_index(drop=True)


def read_cached_history(
    code: str, adjust: str = "qfq", cache_dir: Optional[Path] = None
) -> Optional[pd.DataFrame]:
    """读取 app 落盘的日线缓存（``.cache/history_<code>_qfq.csv``）。"""
    code = str(code).zfill(6)
    path = Path(cache_dir or HISTORY_CACHE) / f"history_{code}_{adjust or 'none'}.csv"
    if not path.exists():
        return None
    try:
        return prepare_frame(pd.read_csv(path))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# 一、盘前：五日蓄势评分
# ---------------------------------------------------------------------------
def coil_metrics(df: Optional[pd.DataFrame], as_of: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """计算五日蓄势特征。

    ``as_of`` 给定时只用到该日期**之前**的收盘数据（盘中建池时剔除今天那根
    未走完的 K 线，保证「盘前五日形态」不被当日涨幅污染）。
    """
    d = prepare_frame(df)
    if d is None:
        return None
    if as_of is not None:
        d = d[d["日期"].dt.date < as_of].reset_index(drop=True)
        if len(d) < 30:
            return None

    close = d["收盘"].astype(float)
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    vol = d["成交量"].astype(float)
    amount = d["成交额"].astype(float)
    prev = close.shift(1)

    amp = (high - low) / prev.replace(0, np.nan) * 100
    amp20 = float(amp.tail(20).mean())
    amp5 = float(amp.tail(5).mean())
    if not np.isfinite(amp20) or amp20 <= 0:
        return None

    v20 = float(vol.tail(20).mean())
    v5 = float(vol.tail(5).mean())
    shrink = v5 / v20 if v20 and v20 > 0 else None

    last = float(close.iloc[-1])
    hi5 = float(high.tail(5).max())
    lo5 = float(low.tail(5).min())
    hi20 = float(high.tail(20).max())
    lo20 = float(low.tail(20).min())
    pos_window = min(60, len(d))
    hi60 = float(high.tail(pos_window).max())
    lo60 = float(low.tail(pos_window).min())
    range5 = (hi5 - lo5) / last * 100 if last else None
    ret5 = (last / float(close.iloc[-6]) - 1) * 100 if len(d) >= 6 else None

    ma5 = float(close.tail(5).mean())
    ma10 = float(close.tail(10).mean())
    ma20 = float(close.tail(20).mean())
    ma20_prev = float(close.iloc[-25:-5].mean()) if len(d) >= 25 else ma20
    spread = (max(ma5, ma10, ma20) - min(ma5, ma10, ma20)) / last * 100 if last else None
    above20 = (last / ma20 - 1) * 100 if ma20 else None
    ma20_slope = (ma20 / ma20_prev - 1) * 100 if ma20_prev else 0.0
    pos60 = (last - lo60) / (hi60 - lo60) * 100 if hi60 > lo60 else 50.0

    pct = close.pct_change() * 100
    pct5 = pct.tail(5).dropna()
    max_drop5 = float(pct5.min()) if len(pct5) else 0.0
    max_up5 = float(pct5.max()) if len(pct5) else 0.0
    amount5 = float(amount.tail(5).mean()) if amount.notna().any() else None
    if amount5 is not None and not math.isfinite(amount5):
        amount5 = None

    return {
        "as_of": d["日期"].iloc[-1].strftime("%Y-%m-%d"),
        "close": last,
        "amp20": round(amp20, 2),
        "amp5": round(amp5, 2),
        "shrink": round(shrink, 3) if shrink is not None else None,
        "range5": round(range5, 2) if range5 is not None else None,
        "ret5": round(ret5, 2) if ret5 is not None else None,
        "hi5": round(hi5, 3),
        "lo5": round(lo5, 3),
        "hi20": round(hi20, 3),
        "lo20": round(lo20, 3),
        "ma5": round(ma5, 3),
        "ma10": round(ma10, 3),
        "ma20": round(ma20, 3),
        "spread": round(spread, 2) if spread is not None else None,
        "above20": round(above20, 2) if above20 is not None else None,
        "ma20_slope": round(ma20_slope, 2),
        "pos60": round(pos60, 1),
        "pos_window": pos_window,
        "max_drop5": round(max_drop5, 2),
        "max_up5": round(max_up5, 2),
        "amount5": amount5,
    }


def coil_verdict(
    m: Optional[Dict[str, Any]], params: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """把五日特征判成「是否蓄势完毕」+ 0–100 分 + 人话理由。"""
    p = {**DEFAULTS, **(params or {})}
    empty = {"is_coil": False, "score": 0.0, "reasons": [], "fails": ["数据不足"],
             "levels": {}, "metrics": m or {}}
    if not m:
        return empty

    amp20 = m["amp20"]
    shrink = m.get("shrink")
    range5 = m.get("range5")
    ret5 = m.get("ret5")
    spread = m.get("spread")
    above20 = m.get("above20")
    slope = m.get("ma20_slope") or 0.0
    pos60 = m["pos60"] if m.get("pos60") is not None else 50.0
    max_drop5 = m.get("max_drop5") or 0.0
    max_up5 = m.get("max_up5") or 0.0
    amount5 = m.get("amount5")

    fails: List[str] = []
    if amp20 < p["coil_min_amp20"]:
        fails.append(f"20日均振幅 {amp20:.1f}%，成交太清淡")
    if amp20 > p["coil_max_amp20"]:
        fails.append(f"20日均振幅 {amp20:.1f}%，不算低波动")
    if shrink is None:
        fails.append("成交量数据缺失")
    elif shrink > 0.95:
        fails.append(f"5日未缩量（{shrink:.2f}）")
    if range5 is None:
        fails.append("5日箱体数据缺失")
    elif range5 > max(2.8, min(p["coil_max_range5"], 2.2 * amp20)):
        fails.append(f"5日箱体 {range5:.1f}%，还不够窄")
    if ret5 is None:
        fails.append("5日涨跌数据缺失")
    elif abs(ret5) > 4.0:
        fails.append(f"5日已累计 {ret5:+.1f}%，蓄势被提前消耗")
    if spread is None:
        fails.append("均线数据缺失")
    elif spread > 2.8:
        fails.append(f"均线发散 {spread:.1f}%，未粘合")
    if above20 is None:
        fails.append("MA20 数据缺失")
    elif above20 < -1.5:
        fails.append(f"收盘低于 MA20 {above20:.1f}%")
    if slope <= -2.0:
        fails.append(f"MA20 下行 {slope:.1f}%，还在跌势里")
    if pos60 < 5 or pos60 > 85:
        fails.append(f"区间位置 {pos60:.0f}%，位置不合适")
    if max_drop5 <= -4.0:
        fails.append(f"5日内出现 {max_drop5:.1f}% 大阴线")
    if max_up5 >= 6.0:
        fails.append(f"5日内出现 {max_up5:+.1f}% 大阳线，已非蓄势")
    if amount5 is not None and amount5 < 2.0e7:
        fails.append(f"5日均成交额仅 {amount5 / 1e8:.2f} 亿")

    score = 0.0
    score += 22 * _clip01((p["coil_max_amp20"] - amp20) / 2.0)
    if shrink is not None:
        score += 26 * _clip01((0.95 - shrink) / 0.25)
    if range5 is not None and amp20:
        ratio = range5 / amp20
        score += 18 * _clip01((2.2 - ratio) / 1.2)
    if spread is not None:
        score += 14 * _clip01((2.5 - spread) / 2.0)
    score += 10 if (above20 is not None and above20 >= -0.3 and slope > -0.5) else 3.5
    if 25 <= pos60 <= 70:
        score += 10
    elif 10 <= pos60 < 25 or 70 < pos60 <= 85:
        score += 6
    score = round(min(100.0, max(0.0, score)), 1)

    reasons: List[str] = []
    if shrink is not None:
        reasons.append(f"5日缩量至 {shrink:.2f}")
    if range5 is not None:
        reasons.append(f"5日箱体 {range5:.1f}%")
    if spread is not None:
        reasons.append(f"均线粘合 {spread:.1f}%")
    reasons.append(f"振幅 {amp20:.1f}%")
    pos_win = int(m.get("pos_window") or 60)
    label = "60日位置" if pos_win >= 55 else f"{pos_win}日位置"
    reasons.append(f"{label} {pos60:.0f}%")
    if above20 is not None:
        reasons.append(f"距MA20 {above20:+.1f}%")

    is_coil = (not fails) and score >= float(p["coil_min_score"])
    return {
        "is_coil": is_coil,
        "score": score,
        "reasons": reasons,
        "fails": fails,
        "levels": {
            "hi5": m.get("hi5"), "lo5": m.get("lo5"),
            "ma5": m.get("ma5"), "ma10": m.get("ma10"), "ma20": m.get("ma20"),
        },
        "metrics": m,
    }


def build_rows(
    codes: Sequence[str],
    history_fn: Callable[[str], Optional[pd.DataFrame]],
    *,
    params: Optional[Dict[str, Any]] = None,
    names: Optional[Dict[str, str]] = None,
    as_of: Optional[date] = None,
    deadline: Optional[float] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    on_item: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """逐只跑五日蓄势，返回入池清单（按分数降序）。

    ``deadline`` 是 ``time.monotonic()`` 口径，超过就停（盘前时间窗有限）。
    """
    items: List[Dict[str, Any]] = []
    scanned = 0
    missing = 0
    total = len(codes)
    for idx, code in enumerate(codes, start=1):
        if deadline is not None and time.monotonic() > deadline:
            break
        if progress:
            try:
                progress(idx, total)
            except Exception:  # noqa: BLE001
                pass
        df = None
        try:
            df = history_fn(str(code).zfill(6))
        except Exception:  # noqa: BLE001
            df = None
        if df is None or len(df) == 0:
            missing += 1
            continue
        scanned += 1
        metrics = coil_metrics(df, as_of=as_of)
        verdict = coil_verdict(metrics, params)
        if not verdict["is_coil"]:
            continue
        item = {
            "code": str(code).zfill(6),
            "name": (names or {}).get(str(code).zfill(6), ""),
            "score": verdict["score"],
            "reasons": verdict["reasons"],
            "levels": verdict["levels"],
            "metrics": verdict["metrics"],
        }
        items.append(item)
        if on_item:
            try:
                on_item(item)
            except Exception:  # noqa: BLE001
                pass
    items.sort(key=lambda x: x["score"], reverse=True)
    return {"items": items, "scanned": scanned, "missing": missing, "total": total}


# ---------------------------------------------------------------------------
# 二、盘中：点火判定
# ---------------------------------------------------------------------------
def _quote_values(quote: Dict[str, Any]) -> Dict[str, Any]:
    """兼容腾讯单只行情（中文键）与 scanner 批量行情（英文键）。"""
    q = quote or {}
    price = _num(q.get("最新"))
    if price is None:
        price = _num(q.get("price"))
    prev_close = _num(q.get("昨收"))
    if prev_close is None:
        prev_close = _num(q.get("prev_close"))
    open_ = _num(q.get("今开"))
    if open_ is None:
        open_ = _num(q.get("open"))
    high = _num(q.get("最高"))
    if high is None:
        high = _num(q.get("high"))
    low = _num(q.get("最低"))
    if low is None:
        low = _num(q.get("low"))
    amount = _num(q.get("金额"))
    if amount is None:
        amount = _num(q.get("amount"))
    volume = _num(q.get("总手"))
    if volume is None:
        volume = _num(q.get("volume"))
    vr = _num(q.get("量比"))
    if vr is None:
        vr = _num(q.get("vr"))
    pct = _num(q.get("涨幅"))
    if pct is None:
        pct = _num(q.get("pct"))
    name = str(q.get("名称") or q.get("name") or "")
    return {
        "name": name, "price": price, "prev_close": prev_close, "open": open_,
        "high": high, "low": low, "amount": amount, "volume": volume,
        "vr": vr, "pct": pct,
    }


def ignition_signal(
    quote: Dict[str, Any],
    coil_item: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """判断「现在是不是点火的那一下」。

    返回 ``fired`` 以及触发类型、得分、失效价。未触发时 ``fails`` 说明卡在哪一项，
    方便盘中排查「为什么池里的票没报」。
    """
    p = {**DEFAULTS, **(params or {})}
    now = now or datetime.now()
    v = _quote_values(quote)
    price, prev_close = v["price"], v["prev_close"]
    out: Dict[str, Any] = {
        "fired": False, "score": 0, "trigger": "", "triggers": [],
        "reasons": [], "fails": [], "name": v["name"], "price": price,
        "pct": v["pct"], "vr": v["vr"], "vwap": None, "vwap_dev": None,
        "open_pct": None, "early": False, "stop": None, "stop_pct": None,
        "entry_low": None, "entry_high": None, "at": now.strftime("%H:%M:%S"),
    }
    if price is None or price <= 0 or prev_close is None or prev_close <= 0:
        out["fails"].append("行情缺失")
        return out

    pct = v["pct"] if v["pct"] is not None else (price / prev_close - 1) * 100
    out["pct"] = round(pct, 2)
    vr = v["vr"]
    amount = v["amount"] or 0.0
    open_ = v["open"] or price
    high = v["high"] or price
    low = v["low"] or price
    vwap = (amount / (v["volume"] * 100)) if (v["volume"] and v["volume"] > 0) else None
    open_pct = (open_ / prev_close - 1) * 100
    out["vwap"] = round(vwap, 3) if vwap else None
    out["open_pct"] = round(open_pct, 2)
    if vwap:
        out["vwap_dev"] = round((price / vwap - 1) * 100, 2)

    minutes = now.hour * 60 + now.minute
    am = 9 * 60 + 30 <= minutes < 11 * 60 + 30
    pm = 13 * 60 <= minutes < 15 * 60
    if not (am or pm):
        out["fails"].append("非交易时段")
        return out
    early = am and 9 * 60 + 35 <= minutes <= 10 * 60
    out["early"] = early

    fails: List[str] = []
    code = str((coil_item or {}).get("code") or "")
    is_fund = code[:2] in ("51", "56", "58", "15", "16", "18")
    if price < (0.3 if is_fund else 2.0):
        fails.append("价格过低")
    if amount < float(p["ignition_min_amount"]):
        fails.append(f"成交额仅 {amount / 1e8:.2f} 亿")
    if vr is None:
        fails.append("量比缺失")
    elif vr < float(p["ignition_vr"]):
        fails.append(f"量比 {vr:.2f} 未达 {float(p['ignition_vr']):.1f}")
    if pct < float(p["ignition_min_pct"]):
        fails.append(f"涨幅 {pct:+.2f}% 还没点火")
    if pct > float(p["ignition_max_pct"]):
        fails.append(f"涨幅 {pct:+.2f}% 已过点火区，等回踩")
    if high > low and (high - price) / (high - low) > 0.55:
        fails.append("上影回吐过半，冲高回落")
    if vwap and price < vwap * 0.999:
        fails.append("现价在分时均价下方")
    # 开盘 5 分钟内量比噪声大，要求更高
    if am and minutes < 9 * 60 + 35 and vr is not None and vr < float(p["ignition_vr"]) + 0.4:
        fails.append("开盘 5 分钟内量比噪声大")

    triggers: List[str] = []
    if (
        open_ >= prev_close * 0.998
        and open_pct <= 2.5
        and price >= open_ * 0.997
        and (vwap is None or low >= vwap * 0.994)
    ):
        triggers.append("gap_hold")
    if (
        vwap is not None
        and low <= vwap * 1.006
        and price >= vwap
        and price >= low * 1.003
        and open_pct > -3.0
    ):
        triggers.append("vwap_reclaim")
    levels = (coil_item or {}).get("levels") or {}
    hi5 = _num(levels.get("hi5"))
    if (
        hi5
        and price >= hi5 * 0.999
        and vr is not None
        and vr >= max(float(p["ignition_vr"]), 2.0)
        and pct <= float(p["ignition_max_pct"]) + 0.8
    ):
        triggers.append("box_break")

    if not triggers:
        fails.append("未出现点火形态（高开站稳 / 回踩不破 / 破箱体）")
    out["fails"] = fails
    out["triggers"] = triggers
    if fails or not triggers:
        return out

    trigger = "box_break" if "box_break" in triggers else triggers[0]
    out["trigger"] = trigger

    score = 0
    score += 30 if vr >= 2.2 else 20
    score += 20 if 0.6 <= pct <= 1.8 else 12
    score += 10 if "gap_hold" in triggers else 8
    score += 12 if "box_break" in triggers else 0
    score += 10 if early else 4
    coil_score = float((coil_item or {}).get("score") or 0)
    score += 8 if coil_score >= 70 else 4
    score += 5 if vwap and price >= vwap * 1.002 else 0
    out["score"] = int(min(100, score))

    reasons: List[str] = []
    if vwap:
        reasons.append(f"现价/均价 {(price / vwap - 1) * 100:+.2f}%")
    reasons.append(f"开盘 {open_pct:+.2f}%")
    if high > low:
        reasons.append(f"上影回吐 {(high - price) / (high - low) * 100:.0f}%")
    if "gap_hold" in triggers:
        reasons.append("高开后未回补")
    if "vwap_reclaim" in triggers:
        reasons.append(f"最低 {low:.2f} 触均价 {vwap:.2f} 后拉起")
    if "box_break" in triggers and hi5:
        reasons.append(f"突破5日高点 {hi5:.2f}")
    out["reasons"] = reasons

    # 失效价：均价与 5 日低点取低，且不超过 -4.5%（低波动票不该给太宽的止损）
    cands = [price * 0.985]
    if vwap:
        cands.append(vwap * 0.993)
    lo5 = _num(levels.get("lo5"))
    if lo5:
        cands.append(lo5 * 0.995)
    ma10 = _num(levels.get("ma10"))
    if ma10:
        cands.append(ma10 * 0.995)
    stop = min(cands)
    stop = max(stop, price * 0.955)
    out["stop"] = round(stop, 3)
    out["stop_pct"] = round((stop / price - 1) * 100, 2)
    entry_low = max(vwap or price, price * 0.995)
    out["entry_low"] = round(entry_low, 3)
    out["entry_high"] = round(price * 1.004, 3)
    out["fired"] = True
    return out


def ignition_message(
    coil_item: Dict[str, Any], sig: Dict[str, Any], now: Optional[datetime] = None
) -> str:
    """点火的推送文案。"""
    now = now or datetime.now()
    code = str(coil_item.get("code") or "")
    name = coil_item.get("name") or sig.get("name") or code
    pct = sig.get("pct") or 0.0
    vr = sig.get("vr")
    metrics = coil_item.get("metrics") or {}
    trigger_text = TRIGGER_TEXT.get(str(sig.get("trigger")), "盘中异动")
    pos_win = int(metrics.get("pos_window") or 60)
    pos_label = "60日" if pos_win >= 55 else f"{pos_win}日"

    lines = [
        f"【STS 点火】{now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"{name}（{code}）{_fmt(sig.get('price'))}　{pct:+.2f}%"
        + (f"　量比 {vr:.1f}" if vr is not None else ""),
        f"触发：{trigger_text}",
        "五日蓄势：评分 "
        + f"{float(coil_item.get('score') or 0):.0f}"
        + f"｜振幅 {metrics.get('amp20', 0):.1f}%"
        + (f"｜缩量 {metrics['shrink']:.2f}" if metrics.get("shrink") is not None else "")
        + (f"｜均线粘合 {metrics['spread']:.1f}%" if metrics.get("spread") is not None else "")
        + f"｜{pos_label}位置 {metrics.get('pos60', 0):.0f}%",
    ]
    if sig.get("reasons"):
        lines.append("分时：" + "｜".join(sig["reasons"][:3]))
    if sig.get("entry_low") and sig.get("entry_high"):
        base = sig.get("price") or sig["entry_high"]
        lines.append(
            f"买点参考：{sig['entry_low']:.2f}–{sig['entry_high']:.2f}"
            f"（{(sig['entry_low'] / base - 1) * 100:+.1f}%"
            f"～{(sig['entry_high'] / base - 1) * 100:+.1f}%）"
        )
    if sig.get("stop"):
        lines.append(
            f"失效：跌破 {sig['stop']:.2f}（{sig['stop_pct']:+.2f}%，分时均价/5日低点）"
        )
    hi5 = (coil_item.get("levels") or {}).get("hi5")
    if hi5:
        lines.append(f"仓位：试仓 1/3，站上 {float(hi5):.2f}（5日高点）再加")
    lines.append("注：早盘点火先报，不等 2.5%–3% 的日阈值")
    return "\n".join(lines)


def pool_message(
    pool: Dict[str, Any], now: Optional[datetime] = None,
    vr: float = 1.8, limit: int = 8,
) -> str:
    """盘前把当日观察池推给机器人，让人知道今天在等哪几只。"""
    now = now or datetime.now()
    items = (pool or {}).get("items") or []
    lines = [
        f"【STS 蓄势池】{now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"今日入池 {len(items)} 只（五日缩量 / 窄幅 / 均线粘合）：",
    ]
    for it in items[:limit]:
        m = it.get("metrics") or {}
        bits = [f"{float(it.get('score') or 0):.0f}分"]
        if m.get("amp20") is not None:
            bits.append(f"振幅{m['amp20']:.1f}%")
        if m.get("shrink") is not None:
            bits.append(f"缩量{m['shrink']:.2f}")
        if m.get("spread") is not None:
            bits.append(f"粘合{m['spread']:.1f}%")
        lines.append(f"{it.get('code')} {it.get('name') or ''}｜" + "｜".join(bits))
    if len(items) > limit:
        lines.append(f"…另 {len(items) - limit} 只，详见页面「蓄势观察池」")
    lines += [
        "",
        f"盘中涨幅 +0.4%～+3.0%、量比≥{vr:.1f}、站上分时均价 → 点火即报",
    ]
    return "\n".join(lines)


def _fmt(value: Any) -> str:
    f = _num(value)
    return f"{f:.2f}" if f is not None else "—"


# ---------------------------------------------------------------------------
# 三、观察池文件
# ---------------------------------------------------------------------------
_POOL_MEM: Dict[str, Any] = {"mtime": None, "data": {}}


def load_pool(path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(path or POOL_FILE)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _POOL_MEM.get("mtime") == mtime:
        return _POOL_MEM.get("data") or {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    _POOL_MEM.update({"mtime": mtime, "data": data})
    return data


def save_pool(pool: Dict[str, Any], path: Optional[Path] = None) -> None:
    path = Path(path or POOL_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pool, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def pool_map(pool: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(it.get("code")): it for it in (pool or {}).get("items") or []}


def pool_codes(pool: Dict[str, Any]) -> List[str]:
    return [str(it.get("code")) for it in (pool or {}).get("items") or [] if it.get("code")]
