"""起爆 / 低吸入场规则（纯函数，不联网，方便单测与回测复用）。

四项规格集中在这里，所有阈值都在 :class:`EntryRules` 里：

1. **五日定位置**（盘前过滤）
   - MA5 偏离度 ∈ [-1.0%, +2.0%]
   - 5 日相对位置 ∈ [20%, 45%]
   - 前 2~3 个交易日至少 2 天「缩量回调」
   - 非均线空头排列（MA5 < MA10 < MA20 直接剔除）
2. **当日抓拐点**（盘中触发）
   - 黄金窗口 09:30–10:30
   - 量比 ≥ 1.5
   - 现价/分时均价 ∈ [+0.5%, +1.5%]
   - 刚有效突破前收或分时均价
3. **动态波动率**
   - 触发线 = max(一级下限, 1.2 × 近 5 日平均振幅)
   - 低波动票（振幅 2%）约 +2.4% 触发；高波动票（振幅 8%）门槛抬到 +9.6%，
     超过一级上限后只按「过热禁追」处理，不再给买点
4. **资金 / 大盘一票否决**
   - 主力（大单+超大单）净流入必须 > 0，优选占成交额 ≥ 2%
   - 指数 risk_off（MA60 下方且 MA60 向下）→ 所有新开仓降级为「仅观察」

数据接口不变：``app`` 继续用腾讯行情 + 日线历史，``fund_flow.fetch`` 取资金，
``signal_engine.index_regime`` 取大盘状态；本模块只接收它们的结果。
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# 参数：改这里就能微调，不用翻逻辑
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EntryRules:
    # ---- 1. 五日定位置 ----
    ma5_dev_min: float = -1.0          # MA5 偏离下限（%）
    ma5_dev_max: float = 2.0           # MA5 偏离上限（%）
    pos5_min: float = 20.0             # 5 日相对位置下限（%）
    pos5_max: float = 45.0             # 5 日相对位置上限（%）
    pullback_days: int = 3             # 检查前几个交易日
    pullback_min: int = 2              # 其中至少几天缩量回调
    pullback_vol_ratio: float = 1.0    # 当日量 < 5日均量 × 该系数
    pool_min_score: float = 50.0       # 入池最低分（硬条件之外再控数量）

    # ---- 2. 两级预警 ----
    l1_min: float = 2.5                # 一级预警涨幅下限（%）
    l1_max: float = 3.8                # 一级预警涨幅上限（%）
    l2_chg: float = 6.0                # 二级预警涨幅阈值（%）
    l2_retrace: float = 0.45           # 上影回吐比例阈值（0–1）
    overheat_min_pct: float = 0.5      # 回吐判过热时，当日至少涨这么多

    # ---- 3. 动态波动率 ----
    atr_mult: float = 1.2              # 触发线 = atr_mult × 近5日平均振幅
    amp_window: int = 5                # 振幅窗口
    vol_basis: str = "amp"             # "amp"=平均振幅，"atr"=ATR百分比

    # ---- 4. 日内触发 ----
    vr_min: float = 1.5                # 量比门槛
    vwap_dev_min: float = 0.5          # 现价/均价 下限（%）
    vwap_dev_max: float = 1.5          # 现价/均价 上限（%）
    window_start: int = 9 * 60 + 30    # 09:30
    window_end: int = 10 * 60 + 30     # 10:30
    window_only: bool = True           # 一级信号只在黄金窗口内触发
    breakout_touch: float = 0.004      # 突破回踩容差（0.4%）

    # ---- 5. 资金 / 大盘风控 ----
    fund_min_net: float = 0.0          # 主力净流入必须 > 该值（元）
    fund_prefer_pct: float = 2.0       # 优选净流入/成交额 ≥ 该值（%）
    fund_missing_action: str = "observe"  # 资金缺失：observe / reject
    block_when_risk_off: bool = True   # risk_off 时禁止新开仓

    # ---- 6. 其它 ----
    min_price: float = 2.0
    min_amount: float = 2.0e7
    cooldown_min: int = 30
    stop_max_pct: float = 4.5          # 建议止损最大幅度


DEFAULT_RULES = EntryRules()


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _num(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def rules_from_config(config: Optional[Dict[str, Any]]) -> EntryRules:
    """把监控配置里的可调项映射成 EntryRules（没配就用默认）。"""
    c = config or {}
    pairs = {
        "ma5_dev_min": "entry_ma5_dev_min",
        "ma5_dev_max": "entry_ma5_dev_max",
        "pos5_min": "entry_pos5_min",
        "pos5_max": "entry_pos5_max",
        "l1_min": "entry_l1_min",
        "l1_max": "entry_l1_max",
        "l2_chg": "entry_l2_chg",
        "l2_retrace": "entry_l2_retrace",
        "atr_mult": "entry_atr_mult",
        "vr_min": "entry_vr",
        "vwap_dev_min": "entry_vwap_dev_min",
        "vwap_dev_max": "entry_vwap_dev_max",
        "fund_prefer_pct": "entry_fund_prefer_pct",
        "cooldown_min": "entry_cooldown_min",
        "pool_min_score": "entry_pool_min_score",
    }
    kwargs: Dict[str, Any] = {}
    for field, key in pairs.items():
        if c.get(key) is not None:
            try:
                kwargs[field] = float(c[key])
            except (TypeError, ValueError):
                pass
    if c.get("entry_window_only") is not None:
        kwargs["window_only"] = bool(c["entry_window_only"])
    if c.get("entry_vol_basis") in ("amp", "atr"):
        kwargs["vol_basis"] = str(c["entry_vol_basis"])
    from dataclasses import replace

    rules = replace(DEFAULT_RULES, **kwargs)
    # 一级上限必须高于一级下限、二级过热必须高于一级上限，否则启动区为空，
    # 「起爆」永远不会触发（旧版本 UI 允许把上限拖到 2.0%，低于 2.5% 的下限）。
    if rules.l1_max <= rules.l1_min:
        rules = replace(rules, l1_max=round(rules.l1_min + 0.5, 2))
    if rules.l2_chg <= rules.l1_max:
        rules = replace(rules, l2_chg=round(rules.l1_max + 1.0, 2))
    return rules


def prepare_frame(df: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """统一列名、清洗、按日期排序；不足 25 根返回 None。"""
    if df is None or len(df) == 0:
        return None
    d = df.copy()
    d = d.rename(columns={
        k: v for k, v in {
            "date": "日期", "open": "开盘", "close": "收盘", "high": "最高",
            "low": "最低", "volume": "成交量", "amount": "成交额",
        }.items() if k in d.columns
    })
    if any(col not in d.columns for col in ("日期", "收盘", "最高", "最低")):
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
    if len(d) < 25:
        return None
    return d.reset_index(drop=True)


# ---------------------------------------------------------------------------
# 1. 五日定位置
# ---------------------------------------------------------------------------
def five_day_metrics(
    df: Optional[pd.DataFrame],
    rules: EntryRules = DEFAULT_RULES,
    as_of: Optional[date] = None,
) -> Optional[Dict[str, Any]]:
    """五日周期特征。``as_of`` 给定时只用到该日**之前**的收盘（盘中剔除当日未完成K线）。"""
    d = prepare_frame(df)
    if d is None:
        return None
    if as_of is not None:
        d = d[d["日期"].dt.date < as_of].reset_index(drop=True)
        if len(d) < 25:
            return None

    close = d["收盘"].astype(float)
    high = d["最高"].astype(float)
    low = d["最低"].astype(float)
    vol = d["成交量"].astype(float)
    amount = d["成交额"].astype(float)
    n = len(d)
    last = float(close.iloc[-1])

    ma5 = float(close.tail(5).mean())
    ma10 = float(close.tail(10).mean())
    ma20 = float(close.tail(20).mean())
    ma5_dev = (last / ma5 - 1) * 100 if ma5 else None

    hi5 = float(high.tail(5).max())
    lo5 = float(low.tail(5).min())
    pos5 = (last - lo5) / (hi5 - lo5) * 100 if hi5 > lo5 else 50.0

    # 前 2~3 个交易日：下跌 + 缩量（量 < 当日为止的 5 日均量）
    shrink_count = 0
    down_days = 0
    pullback_flags: List[bool] = []
    for k in range(1, rules.pullback_days + 1):
        i = n - k
        if i < 1:
            pullback_flags.append(False)
            continue
        base = float(vol.iloc[max(0, i - 4): i + 1].mean())
        dry = bool(base > 0 and float(vol.iloc[i]) < base * rules.pullback_vol_ratio)
        down = bool(float(close.iloc[i]) < float(close.iloc[i - 1]))
        pullback_flags.append(dry)
        shrink_count += int(dry)
        down_days += int(down)
    net3 = (last / float(close.iloc[-4]) - 1) * 100 if n >= 4 else None

    bearish_ma = bool(ma5 < ma10 < ma20)

    prev = close.shift(1)
    amp = (high - low) / prev.replace(0, np.nan) * 100
    amp5 = float(amp.tail(rules.amp_window).mean()) if amp.notna().any() else None
    if amp5 is not None and not math.isfinite(amp5):
        amp5 = None

    # 5 日 ATR 百分比（备选口径）
    tr = pd.concat(
        [(high - low), (high - prev).abs(), (low - prev).abs()], axis=1
    ).max(axis=1)
    atr5 = float(tr.tail(rules.amp_window).mean() / last * 100) if last else None
    if atr5 is not None and not math.isfinite(atr5):
        atr5 = None

    vol5 = float(vol.tail(5).mean()) if vol.notna().any() else None
    vol20 = float(vol.tail(20).mean()) if vol.notna().any() else None
    shrink5 = (vol5 / vol20) if (vol5 and vol20) else None
    amount5 = float(amount.tail(5).mean()) if amount.notna().any() else None
    if amount5 is not None and not math.isfinite(amount5):
        amount5 = None

    ret5 = (last / float(close.iloc[-6]) - 1) * 100 if n >= 6 else None
    pct = close.pct_change() * 100
    pct5 = pct.tail(5).dropna()

    return {
        "as_of": d["日期"].iloc[-1].strftime("%Y-%m-%d"),
        "bars": n,
        "close": round(last, 3),
        "ma5": round(ma5, 3),
        "ma10": round(ma10, 3),
        "ma20": round(ma20, 3),
        "ma5_dev": round(ma5_dev, 2) if ma5_dev is not None else None,
        "pos5": round(pos5, 1),
        "hi5": round(hi5, 3),
        "lo5": round(lo5, 3),
        "pullback_count": shrink_count,
        "down_days": down_days,
        "net3": round(net3, 2) if net3 is not None else None,
        "pullback_flags": pullback_flags,
        "bearish_ma": bearish_ma,
        "amp5": round(amp5, 2) if amp5 is not None else None,
        "atr5": round(atr5, 2) if atr5 is not None else None,
        "vol5": vol5,
        "vol20": vol20,
        "shrink5": round(shrink5, 3) if shrink5 is not None else None,
        "amount5": amount5,
        "ret5": round(ret5, 2) if ret5 is not None else None,
        "max_drop5": round(float(pct5.min()), 2) if len(pct5) else None,
        "max_up5": round(float(pct5.max()), 2) if len(pct5) else None,
    }


def five_day_check(
    m: Optional[Dict[str, Any]], rules: EntryRules = DEFAULT_RULES
) -> Dict[str, Any]:
    """五日位置是否合格 + 0–100 分 + 失败原因。"""
    empty = {"passed": False, "score": 0.0, "fails": ["数据不足"],
             "reasons": [], "levels": {}, "metrics": m or {}}
    if not m:
        return empty

    dev = m.get("ma5_dev")
    pos = m.get("pos5")
    count = int(m.get("pullback_count") or 0)
    net3 = m.get("net3")
    bear = bool(m.get("bearish_ma"))
    amp5 = m.get("amp5")

    fails: List[str] = []
    if dev is None:
        fails.append("MA5 数据缺失")
    elif dev < rules.ma5_dev_min:
        fails.append(f"MA5偏离 {dev:+.1f}%，低于 {rules.ma5_dev_min:+.1f}%")
    elif dev > rules.ma5_dev_max:
        fails.append(f"MA5偏离 {dev:+.1f}%，高于 {rules.ma5_dev_max:+.1f}%")
    if pos is None:
        fails.append("5日位置数据缺失")
    elif pos < rules.pos5_min:
        fails.append(f"5日位置 {pos:.0f}%，低于 {rules.pos5_min:.0f}%")
    elif pos > rules.pos5_max:
        fails.append(f"5日位置 {pos:.0f}%，高于 {rules.pos5_max:.0f}%")
    if count < rules.pullback_min:
        fails.append(f"缩量仅 {count}/{rules.pullback_days} 天，不足 {rules.pullback_min} 天")
    if net3 is not None and net3 > 0.5:
        fails.append(f"近3日累计 {net3:+.1f}%，不是回调")
    if bear:
        fails.append("均线空头排列（MA5<MA10<MA20）")

    score = 0.0
    if dev is not None:
        score += 25 * _clip01(1 - abs(dev - 0.5) / 1.5)
    if pos is not None:
        score += 30 * _clip01(1 - abs(pos - 32.5) / 12.5)
    score += 25 * (count / max(1, rules.pullback_days))
    score += 10 if not bear else 0.0
    if amp5:
        score += 10 * _clip01(1 - (amp5 - 1.0) / 6.0)
    score = round(min(100.0, max(0.0, score)), 1)

    passed = (not fails) and score >= rules.pool_min_score
    reasons: List[str] = []
    if dev is not None:
        reasons.append(f"MA5偏离 {dev:+.1f}%")
    if pos is not None:
        reasons.append(f"5日位置 {pos:.0f}%")
    reasons.append(f"缩量 {count}/{rules.pullback_days} 日")
    if amp5 is not None:
        reasons.append(f"5日振幅 {amp5:.1f}%")

    return {
        "passed": passed,
        "score": score,
        "fails": fails + ([] if passed else ([f"评分 {score:.0f} 低于 {rules.pool_min_score:.0f}"]
                                             if not fails else [])),
        "reasons": reasons,
        "levels": {
            "hi5": m.get("hi5"), "lo5": m.get("lo5"),
            "ma5": m.get("ma5"), "ma10": m.get("ma10"), "ma20": m.get("ma20"),
        },
        "metrics": m,
    }


# ---------------------------------------------------------------------------
# 2/3. 当日触发 + 动态波动率
# ---------------------------------------------------------------------------
def quote_values(quote: Dict[str, Any]) -> Dict[str, Any]:
    """兼容腾讯中文键与 scanner 批量英文键。"""
    q = quote or {}
    price = _num(q.get("最新")) if q.get("最新") is not None else _num(q.get("price"))
    prev = _num(q.get("昨收")) if q.get("昨收") is not None else _num(q.get("prev_close"))
    open_ = _num(q.get("今开")) if q.get("今开") is not None else _num(q.get("open"))
    high = _num(q.get("最高")) if q.get("最高") is not None else _num(q.get("high"))
    low = _num(q.get("最低")) if q.get("最低") is not None else _num(q.get("low"))
    amount = _num(q.get("金额")) if q.get("金额") is not None else _num(q.get("amount"))
    volume = _num(q.get("总手")) if q.get("总手") is not None else _num(q.get("volume"))
    vr = _num(q.get("量比")) if q.get("量比") is not None else _num(q.get("vr"))
    pct = _num(q.get("涨幅")) if q.get("涨幅") is not None else _num(q.get("pct"))
    return {
        "name": str(q.get("名称") or q.get("name") or ""),
        "price": price, "prev_close": prev, "open": open_, "high": high, "low": low,
        "amount": amount, "volume": volume, "vr": vr, "pct": pct,
    }


def dynamic_floor(
    setup: Optional[Dict[str, Any]], rules: EntryRules = DEFAULT_RULES
) -> tuple[Optional[float], Optional[float]]:
    """返回 (动态触发线, 近5日振幅/ATR)。低波动票允许低于一级下限。"""
    metrics = (setup or {}).get("metrics") or {}
    amp = _num(metrics.get("atr5") if rules.vol_basis == "atr" else metrics.get("amp5"))
    if amp is None or amp <= 0:
        return None, None
    raw = rules.atr_mult * amp
    if raw < rules.l1_min:
        floor = raw
    else:
        floor = max(rules.l1_min, raw)
    return round(floor, 2), round(amp, 2)


def intraday_trigger(
    quote: Dict[str, Any],
    setup: Optional[Dict[str, Any]] = None,
    rules: EntryRules = DEFAULT_RULES,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """当日监控：返回 level=0/1/2、触发原因、动态阈值。"""
    now = now or datetime.now()
    v = quote_values(quote)
    price, prev = v["price"], v["prev_close"]
    out: Dict[str, Any] = {
        "level": 0, "action": "none", "name": v["name"], "price": price,
        "pct": None, "vr": v["vr"], "vwap": None, "vwap_dev": None,
        "retrace": None, "dyn_floor": None, "amp5": None,
        "in_window": False, "breakout": False, "reasons": [], "fails": [],
        "at": now.strftime("%H:%M:%S"), "setup": setup,
    }
    if price is None or price <= 0 or prev is None or prev <= 0:
        out["fails"].append("行情缺失")
        return out

    pct = v["pct"] if v["pct"] is not None else (price / prev - 1) * 100
    out["pct"] = round(pct, 2)
    vr = v["vr"]
    amount = v["amount"] or 0.0
    high = v["high"] or price
    low = v["low"] or price
    vwap = (amount / (v["volume"] * 100)) if (v["volume"] and v["volume"] > 0) else None
    dev = (price / vwap - 1) * 100 if vwap else None
    retrace = (high - price) / (high - low) if high > low else None
    out["vwap"] = round(vwap, 3) if vwap else None
    out["vwap_dev"] = round(dev, 2) if dev is not None else None
    out["retrace"] = round(retrace, 3) if retrace is not None else None

    minutes = now.hour * 60 + now.minute
    in_window = rules.window_start <= minutes <= rules.window_end
    out["in_window"] = in_window
    floor, amp = dynamic_floor(setup, rules)
    out["dyn_floor"] = floor
    out["amp5"] = amp

    # ---- 二级：情绪过热 / 禁追（优先判定，全天有效）----
    over_chg = pct >= rules.l2_chg
    over_shadow = (
        retrace is not None and retrace >= rules.l2_retrace
        and pct >= rules.overheat_min_pct
    )
    if over_chg or over_shadow:
        out["level"] = 2
        out["action"] = "overheat"
        if over_chg:
            out["reasons"].append(f"涨幅 {pct:+.2f}% ≥ {rules.l2_chg:.1f}%")
        if over_shadow:
            out["reasons"].append(f"上影回吐 {retrace * 100:.0f}% ≥ {rules.l2_retrace * 100:.0f}%")
        return out

    # ---- 一级：启动 / 买点观察 ----
    fails: List[str] = []
    if rules.window_only and not in_window:
        fails.append("不在 09:30–10:30 黄金窗口")
    if price < rules.min_price:
        fails.append(f"股价低于 {rules.min_price:.1f} 元")
    if amount < rules.min_amount:
        fails.append(f"成交额仅 {amount / 1e8:.2f} 亿")
    if vr is None:
        fails.append("量比缺失")
    elif vr < rules.vr_min:
        fails.append(f"量比 {vr:.2f} < {rules.vr_min:.1f}")
    if vwap is None:
        fails.append("分时均价缺失")
    elif dev < rules.vwap_dev_min or dev > rules.vwap_dev_max:
        fails.append(
            f"现价/均价 {dev:+.2f}% 不在 "
            f"[{rules.vwap_dev_min:+.1f}%, {rules.vwap_dev_max:+.1f}%]"
        )
    if floor is None:
        fails.append("5日振幅缺失，无法计算动态阈值")
    elif pct < floor:
        fails.append(f"涨幅 {pct:+.2f}% 未达动态阈值 {floor:.2f}%")
    elif pct > rules.l1_max:
        fails.append(f"涨幅 {pct:+.2f}% 已过启动区（> {rules.l1_max:.1f}%）")

    breakout = False
    if vwap is not None and low <= vwap * (1 + rules.breakout_touch) and price >= vwap * 1.005:
        breakout = True
    if low <= prev * (1 + rules.breakout_touch) and price >= prev * 1.005:
        breakout = True
    # 小幅高开后一直没回补、也没跌破均价，也算「刚突破前收」
    open_ = v["open"] or price
    if (
        open_ >= prev * 1.005
        and price >= open_ * 0.997
        and (vwap is None or low >= vwap * 0.995)
    ):
        breakout = True
    out["breakout"] = breakout
    if not breakout:
        fails.append("未出现刚突破前收/分时均价的动作")

    out["fails"] = fails
    if fails:
        return out

    out["level"] = 1
    out["reasons"] = [
        f"量比 {vr:.2f} ≥ {rules.vr_min:.1f}",
        f"现价/均价 {dev:+.2f}%",
        f"涨幅 {pct:+.2f}%（动态阈值 {floor:.2f}%）",
        "突破前收/分时均价" if breakout else "",
    ]
    out["reasons"] = [x for x in out["reasons"] if x]
    out["action"] = "trigger"
    return out


# ---------------------------------------------------------------------------
# 4. 资金 / 大盘否决
# ---------------------------------------------------------------------------
def risk_gate(
    fund: Optional[Dict[str, Any]],
    regime: Optional[Dict[str, Any]],
    quote: Optional[Dict[str, Any]] = None,
    rules: EntryRules = DEFAULT_RULES,
) -> Dict[str, Any]:
    """买入前一票否决。返回 action=buy / observe / reject。"""
    q = quote_values(quote or {})
    main_net = _num((fund or {}).get("main_net"))
    amount = _num((fund or {}).get("amount")) or _num(q.get("amount"))
    main_pct = _num((fund or {}).get("main_pct"))
    if main_pct is None and main_net is not None and amount:
        main_pct = main_net / amount * 100

    reasons: List[str] = []
    missing = main_net is None
    fund_ok = (not missing) and main_net > rules.fund_min_net
    fund_strong = main_pct is not None and main_pct >= rules.fund_prefer_pct
    if missing:
        reasons.append("主力资金数据缺失")
    elif not fund_ok:
        reasons.append(f"主力净流出 {main_net / 1e8:+.2f} 亿（冲高派发，拦截）")
    elif not fund_strong:
        reasons.append(f"主力净流入 {main_net / 1e8:+.2f} 亿，但占比 {main_pct:.1f}% < {rules.fund_prefer_pct:.1f}%")

    state = str((regime or {}).get("state") or "unknown")
    trend = str((regime or {}).get("long_trend") or "")
    risk_off = bool(rules.block_when_risk_off and (state == "risk_off" or trend == "down"))
    if risk_off:
        reasons.append("大盘 risk_off（指数在 MA60 下方且 MA60 下行）→ 禁止开新仓")

    if missing:
        action = "reject" if rules.fund_missing_action == "reject" else "observe"
    elif not fund_ok:
        action = "reject"
    elif risk_off:
        action = "observe"
    else:
        action = "buy"

    return {
        "action": action,
        "fund_ok": fund_ok,
        "fund_strong": fund_strong,
        "fund_missing": missing,
        "risk_off": risk_off,
        "main_net": main_net,
        "main_pct": round(main_pct, 2) if main_pct is not None else None,
        "reasons": reasons,
        "regime": state,
        "long_trend": trend,
    }


def decide(
    quote: Dict[str, Any],
    setup: Optional[Dict[str, Any]],
    fund: Optional[Dict[str, Any]],
    regime: Optional[Dict[str, Any]],
    rules: EntryRules = DEFAULT_RULES,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """把「五日位置 + 当日触发 + 资金/大盘」合成一个最终动作。"""
    trig = intraday_trigger(quote, setup, rules, now)
    decision = dict(trig)
    if trig["level"] == 2:
        decision["action"] = "overheat"
        return decision
    if trig["level"] != 1:
        decision["action"] = "none"
        return decision

    if not setup or not setup.get("passed"):
        gate = {
            "action": "observe",
            "reasons": ["未通过五日位置过滤"] + list((setup or {}).get("fails") or [])[:2],
            "fund_ok": None, "fund_strong": None, "risk_off": None,
            "main_net": None, "main_pct": None,
        }
    else:
        gate = risk_gate(fund, regime, quote, rules)
    decision["gate"] = gate
    decision["action"] = gate["action"]
    return decision


# ---------------------------------------------------------------------------
# 消息模板
# ---------------------------------------------------------------------------
def _fmt(value: Any, digits: int = 2) -> str:
    f = _num(value)
    return f"{f:.{digits}f}" if f is not None else "—"


def suggest_stop(
    decision: Dict[str, Any], setup: Optional[Dict[str, Any]] = None,
    rules: EntryRules = DEFAULT_RULES,
) -> tuple[Optional[float], Optional[float]]:
    price = _num(decision.get("price"))
    vwap = _num(decision.get("vwap"))
    levels = (setup or {}).get("levels") or {}
    if not price:
        return None, None
    cands: List[float] = []
    if vwap:
        cands.append(vwap * 0.993)
    for key in ("lo5", "ma10"):
        val = _num(levels.get(key))
        if val:
            cands.append(val * 0.995)
    cands = [x for x in cands if 0 < x < price]
    stop = min(cands) if cands else price * 0.97
    # 结构位可能离得很远，用最大止损幅度兜底
    stop = max(stop, price * (1 - rules.stop_max_pct / 100))
    if stop >= price:
        return None, None
    return round(stop, 3), round((stop / price - 1) * 100, 2)


def entry_message(
    decision: Dict[str, Any],
    code: str,
    name: Optional[str] = None,
    setup: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
    rules: EntryRules = DEFAULT_RULES,
) -> str:
    """生成推送文案；action=reject/none 时返回空串（调用方不推送）。"""
    action = str(decision.get("action") or "none")
    if action in ("none", "reject"):
        return ""
    now = now or datetime.now()
    setup = setup or decision.get("setup") or {}
    metrics = (setup or {}).get("metrics") or {}
    gate = decision.get("gate") or {}
    name = name or decision.get("name") or code
    price = _fmt(decision.get("price"))
    pct = _num(decision.get("pct")) or 0.0
    vr = _fmt(decision.get("vr"), 1)
    head_time = now.strftime("%Y-%m-%d %H:%M:%S")
    gate_reasons = list(gate.get("reasons") or [])

    if action == "overheat" or decision.get("level") == 2:
        lines = [
            f"【STS 过热禁追】{head_time}",
            f"{name}（{code}）{price}　{pct:+.2f}%　量比 {vr}",
            "触发：" + "；".join(decision.get("reasons") or ["情绪过热"]),
            "",
            "⚠️ 情绪过热，仅限持仓者观察止盈，严禁新开仓",
        ]
        if decision.get("vwap_dev") is not None:
            lines.insert(3, f"现价/均价 {decision['vwap_dev']:+.2f}%")
        return "\n".join(lines)

    title = "启动买点" if action == "buy" else "启动观察"
    lines = [
        f"【STS {title}】{head_time}",
        f"{name}（{code}）{price}　{pct:+.2f}%　量比 {vr}",
    ]
    day_bits: List[str] = []
    if metrics.get("ma5_dev") is not None:
        day_bits.append(f"MA5偏离 {metrics['ma5_dev']:+.1f}%")
    if metrics.get("pos5") is not None:
        day_bits.append(f"5日位置 {metrics['pos5']:.0f}%")
    if metrics.get("pullback_count") is not None:
        day_bits.append(f"缩量 {metrics['pullback_count']}/{rules.pullback_days} 日")
    if metrics.get("amp5") is not None:
        day_bits.append(f"5日振幅 {metrics['amp5']:.1f}%")
    if day_bits:
        lines.append("五日：" + "｜".join(day_bits))
    intraday_bits = []
    if decision.get("vwap_dev") is not None:
        intraday_bits.append(f"现价/均价 {decision['vwap_dev']:+.2f}%")
    if decision.get("dyn_floor") is not None:
        intraday_bits.append(
            f"动态阈值 {decision['dyn_floor']:.2f}%"
            f"（{rules.atr_mult:.1f}×{decision.get('amp5') or 0:.1f}%）"
        )
    if intraday_bits:
        lines.append("日内：" + "｜".join(intraday_bits))

    if action == "buy":
        fund_text = "资金：暂无数据"
        if gate.get("main_net") is not None:
            fund_text = f"资金：主力净流入 {gate['main_net'] / 1e8:+.2f} 亿"
            if gate.get("main_pct") is not None:
                fund_text += f"（占成交额 {gate['main_pct']:+.1f}%）"
        lines.append(fund_text + ("✔" if gate.get("fund_strong") else "（占比偏弱）"))
        lines.append(
            f"大盘：{gate.get('regime') or 'unknown'}"
            + ("｜指数在 MA60 上方" if gate.get("long_trend") == "up" else "")
        )
        stop, stop_pct = suggest_stop(decision, setup, rules)
        position = "试仓 1/3" if not gate.get("fund_strong") else "首笔 1/2"
        if stop:
            lines.append(f"建议：{position}；止损 {stop:.2f}（{stop_pct:+.2f}%）")
        else:
            lines.append(f"建议：{position}；跌破分时均价即走")
        lo5 = (setup or {}).get("levels", {}).get("lo5")
        if lo5:
            lines.append(f"失效：收盘跌破 5 日低点 {float(lo5):.2f}")
    else:
        reason_text = "；".join(gate_reasons[:3]) or "未通过前置过滤"
        lines.append(f"拦截：{reason_text}")
        lines.append("结论：仅观察，不新开仓（等五日位置或大盘/资金转好）")

    if metrics.get("as_of"):
        lines.append(f"五日数据截至：{metrics['as_of']}")
    return "\n".join(lines)


def rules_to_dict(rules: EntryRules) -> Dict[str, Any]:
    return asdict(rules)
