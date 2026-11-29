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
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pandas as pd
import requests

_HERE = Path(__file__).resolve().parent
CACHE_DIR = _HERE / "data" / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

INDEX_SYMBOL = "sh000001"
INDEX_TTL = 1800          # 指数日线缓存 30 分钟
BREADTH_TTL = 1800        # 市场广度缓存 30 分钟
EVENT_TTL = 6 * 3600      # 公告缓存 6 小时
FAIL_COOLDOWN = 600       # 接口失败后 10 分钟内不再重试

_UA = {"User-Agent": "Mozilla/5.0"}
_LOCK = threading.Lock()
_MEM: Dict[str, Dict[str, Any]] = {}
_EVENT_FAIL_AT = 0.0
_BREADTH_FAIL_AT = 0.0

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
def _read_cache(name: str, ttl: float) -> Any:
    now = time.time()
    with _LOCK:
        mem = _MEM.get(name)
    if mem and now - mem["ts"] < ttl:
        return mem["data"]
    path = CACHE_DIR / f"{name}.json"
    try:
        if path.exists() and now - path.stat().st_mtime < ttl:
            data = json.loads(path.read_text("utf-8"))
            with _LOCK:
                _MEM[name] = {"ts": now, "data": data}
            return data
    except Exception:  # noqa: BLE001
        pass
    return None


def _write_cache(name: str, data: Any) -> None:
    with _LOCK:
        _MEM[name] = {"ts": time.time(), "data": data}
    try:
        (CACHE_DIR / f"{name}.json").write_text(
            json.dumps(data, ensure_ascii=False), "utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def clear_caches() -> None:
    """测试用：清空内存缓存。"""
    with _LOCK:
        _MEM.clear()


# ---------------------------------------------------------------------------
# 校准表：分数 -> 历史次日胜率 / 平均收益（由 build_calibration.py 生成）
# ---------------------------------------------------------------------------
CALIB_PATH = _HERE / "data" / "calibration.json"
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


def calibration_for(score: int) -> Optional[Dict[str, Any]]:
    """返回该分数档的历史表现；没有校准文件时返回 None。"""
    calib = load_calibration()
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
    }


# ---------------------------------------------------------------------------
# 指数：日线 + 市场状态
# ---------------------------------------------------------------------------
def fetch_index_daily(days: int = 200) -> Optional[pd.DataFrame]:
    cached = _read_cache("index_daily", INDEX_TTL)
    if cached is None:
        try:
            resp = requests.get(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                params={"param": f"{INDEX_SYMBOL},day,,,{days},qfq"},
                timeout=8,
                headers=_UA,
            )
            node = resp.json()["data"][INDEX_SYMBOL]
            rows = node.get("qfqday") or node.get("day") or []
            cached = [
                {"date": r[0], "open": float(r[1]), "close": float(r[2]),
                 "high": float(r[3]), "low": float(r[4]), "volume": float(r[5])}
                for r in rows
            ]
            if cached:
                _write_cache("index_daily", cached)
        except Exception:  # noqa: BLE001
            return None
    if not cached:
        return None
    df = pd.DataFrame(cached)
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def _realized_vol(df: pd.DataFrame, i: int, n: int = 20) -> Optional[float]:
    """年化实现波动率（最近 n 日）。"""
    if i < n or "收盘" not in df.columns:
        return None
    seg = df["收盘"].astype(float).iloc[i - n:i + 1]
    rets = seg.pct_change().dropna()
    if len(rets) < 5:
        return None
    vol = float(rets.std() * (252 ** 0.5))
    return vol if vol > 0 else None


def _atr_pct_columns(high: pd.Series, low: pd.Series, close: pd.Series, i: int) -> Optional[float]:
    if i < 1 or len(close) < 15:
        return None
    prev = close.shift(1)
    tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = float(tr.iloc[max(0, i - 13): i + 1].mean())
    price = float(close.iloc[i])
    return atr / price * 100 if price else None


def index_regime(ts: Any = None) -> Dict[str, Any]:
    """上证指数状态：risk_on / neutral / risk_off / unknown。

    ``ts`` 给定时只用该日期及之前的数据（回测用，避免未来函数）。
    """
    df = fetch_index_daily()
    if df is not None and ts is not None:
        try:
            df = df[df["date"] <= pd.Timestamp(ts)].reset_index(drop=True)
        except Exception:  # noqa: BLE001
            pass
    if df is None or len(df) < 65:
        return {"state": "unknown", "as_of": "", "note": "指数数据不可用，按中性处理",
                "close": None, "ma20": None, "ma60": None, "ma20_slope": None,
                "chg5": None, "atr_pct": None}
    return _regime_from_frame(df)


def _regime_from_frame(df: pd.DataFrame) -> Dict[str, Any]:
    """纯函数：从指数日线算状态（便于单测，不访问网络）。"""
    close = df["close"].astype(float)
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    last = float(close.iloc[-1])
    m20 = float(ma20.iloc[-1])
    m60 = float(ma60.iloc[-1])
    m60_prev = float(ma60.iloc[-21]) if len(ma60) > 21 else m60
    if last < m60 and m60 < m60_prev:
        long_trend = "down"
    elif last > m60 and m60 > m60_prev:
        long_trend = "up"
    else:
        long_trend = "flat"
    slope = (m20 / float(ma20.iloc[-6]) - 1) * 100
    chg5 = (last / float(close.iloc[-6]) - 1) * 100
    atr = _atr_pct_columns(df["high"], df["low"], close, len(df) - 1)

    if last < m20 and (slope < 0 or chg5 <= -2):
        state, note = "risk_off", "指数在 MA20 下方且走弱，优先防守"
    elif last > m20 and slope > 0:
        state, note = "risk_on", "指数在 MA20 上方且 MA20 上翘，可正常做多"
    else:
        state, note = "neutral", "指数震荡，买点需更强信号"

    return {
        "state": state, "note": note, "long_trend": long_trend,
        "close": last, "ma20": m20, "ma60": m60,
        "ma20_slope": slope, "chg5": chg5, "atr_pct": atr,
        "as_of": df["date"].iloc[-1].strftime("%Y-%m-%d"),
    }


# ---------------------------------------------------------------------------
# 市场广度（可选，失败即降级）
# ---------------------------------------------------------------------------
def _breadth_from_legu() -> Optional[Dict[str, Any]]:
    """乐咕乐股「赚钱效应」：一次小请求拿到涨跌/涨停/跌停家数。"""
    import akshare as ak

    df = ak.stock_market_activity_legu()
    kv = {str(r.get("item")): r.get("value") for r in df.to_dict("records")}
    up = int(float(kv.get("上涨") or 0))
    down = int(float(kv.get("下跌") or 0))
    flat = int(float(kv.get("平盘") or 0))
    limit_up = int(float(kv.get("真实涨停") or kv.get("涨停") or 0))
    limit_down = int(float(kv.get("真实跌停") or kv.get("跌停") or 0))
    if up + down == 0:
        return None
    return {
        "up": up, "down": down, "flat": flat,
        "limit_up": limit_up, "limit_down": limit_down,
        "total": up + down + flat,
        "as_of": str(kv.get("统计日期") or "")[:16],
        "source": "乐咕",
    }


def _breadth_from_spot() -> Optional[Dict[str, Any]]:
    """兜底：东财全市场快照（容易被限流）。"""
    import akshare as ak

    spot = ak.stock_zh_a_spot_em()
    pct = pd.to_numeric(spot["涨跌幅"], errors="coerce").dropna()
    if pct.empty:
        return None
    return {
        "up": int((pct > 0).sum()),
        "down": int((pct < 0).sum()),
        "limit_up": int((pct >= 9.8).sum()),
        "limit_down": int((pct <= -9.8).sum()),
        "total": int(len(pct)),
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": "东财快照",
    }


def _save_breadth_history(data: Dict[str, Any]) -> None:
    """把每日广度落盘，供以后的 walk-forward 回测做 point-in-time 数据。"""
    try:
        key = str(data.get("as_of") or "")[:10] or datetime.now().strftime("%Y-%m-%d")
        path = CACHE_DIR / "breadth_history.json"
        hist: Dict[str, Any] = {}
        if path.exists():
            hist = json.loads(path.read_text("utf-8"))
        hist[key] = data
        if len(hist) > 750:
            hist = dict(sorted(hist.items())[-750:])
        path.write_text(json.dumps(hist, ensure_ascii=False), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def fetch_breadth() -> Optional[Dict[str, Any]]:
    global _BREADTH_FAIL_AT
    cached = _read_cache("breadth", BREADTH_TTL)
    if cached is not None:
        return cached
    if time.time() - _BREADTH_FAIL_AT < FAIL_COOLDOWN:
        return None
    data = None
    for fetcher in (_breadth_from_legu, _breadth_from_spot):
        try:
            data = fetcher()
        except Exception:  # noqa: BLE001
            data = None
        if data:
            break
    if not data:
        _BREADTH_FAIL_AT = time.time()
        return None
    _write_cache("breadth", data)
    _save_breadth_history(data)
    return data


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
def _ret(df: pd.DataFrame, i: int, n: int) -> Optional[float]:
    j = i - n
    if j < 0:
        return None
    a, b = float(df["收盘"].iloc[j]), float(df["收盘"].iloc[i])
    return (b / a - 1) * 100 if a else None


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
# v1 基准（与 app.evaluate_trade_signal 完全一致，作为独立回退）
# ---------------------------------------------------------------------------
def base_signal(
    price: Optional[float], ma5: Optional[float], ma20: Optional[float],
    dif: Optional[float], dea: Optional[float], macd: Optional[float],
    rsi: Optional[float], change_pct: Optional[float] = None,
    volume_ratio: Optional[float] = None,
    high20: Optional[float] = None, low20: Optional[float] = None,
) -> Dict[str, Any]:
    score = 0
    reasons: List[str] = []

    def add(points: int, text: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"{text}（{points:+d}）")

    if price is not None and ma5 is not None and ma20 is not None:
        if price > ma5 > ma20:
            add(2, "均线多头排列")
        elif price < ma5 < ma20:
            add(-2, "均线空头排列")
        elif price > ma20:
            add(1, "站上MA20")
        elif price < ma20:
            add(-1, "跌破MA20")

    if dif is not None and dea is not None:
        if dif > dea:
            add(2 if (macd is not None and macd > 0) else 1, "MACD多头动能")
        else:
            add(-2 if (macd is not None and macd < 0) else -1, "MACD空头动能")
    elif macd is not None:
        add(1 if macd > 0 else -1, "MACD红柱" if macd > 0 else "MACD绿柱")

    if rsi is not None:
        if rsi <= 30:
            add(2, "RSI超卖")
        elif rsi >= 70:
            add(-2, "RSI超买")
        elif rsi < 45:
            add(1, "RSI低位")
        elif rsi > 55:
            add(-1, "RSI高位")

    if change_pct is not None and volume_ratio is not None:
        if volume_ratio >= 1.5 and change_pct > 0:
            add(1, "放量上涨")
        elif volume_ratio >= 1.5 and change_pct < 0:
            add(-1, "放量下跌")

    if price is not None and high20 and low20 and high20 > low20:
        pos = (price - low20) / (high20 - low20) * 100
        if pos <= 15:
            add(1, "接近20日支撑")
        elif pos >= 85:
            add(-1, "接近20日压力")

    if score >= 3:
        signal = "买点信号"
    elif score <= -3:
        signal = "卖点信号"
    elif score >= 1:
        signal = "偏多观察"
    elif score <= -1:
        signal = "偏空观察"
    else:
        signal = "观望"
    return {"signal": signal, "score": score, "reasons": reasons}


def _metrics(df: pd.DataFrame, i: int) -> Dict[str, Any]:
    row = df.iloc[i]
    prev = df.iloc[i - 1]
    price = float(row["收盘"])
    base_vol = float(df["成交量"].iloc[max(0, i - 5):i].mean()) if "成交量" in df.columns else None
    vol = float(row["成交量"]) if "成交量" in df.columns else None
    return {
        "price": price,
        "ma5": float(row["MA5"]) if "MA5" in df.columns and pd.notna(row["MA5"]) else None,
        "ma20": float(row["MA20"]) if "MA20" in df.columns and pd.notna(row["MA20"]) else None,
        "dif": float(row["DIF"]) if "DIF" in df.columns and pd.notna(row["DIF"]) else None,
        "dea": float(row["DEA"]) if "DEA" in df.columns and pd.notna(row["DEA"]) else None,
        "macd": float(row["MACD"]) if "MACD" in df.columns and pd.notna(row["MACD"]) else None,
        "rsi": float(row["RSI14"]) if "RSI14" in df.columns and pd.notna(row["RSI14"]) else None,
        "change_pct": (price / float(prev["收盘"]) - 1) * 100 if float(prev["收盘"]) else None,
        "volume_ratio": (vol / base_vol) if (base_vol and vol) else None,
        "high20": float(df["最高"].iloc[max(0, i - 19): i + 1].max()),
        "low20": float(df["最低"].iloc[max(0, i - 19): i + 1].min()),
    }


# ---------------------------------------------------------------------------
# v2 主入口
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
) -> Dict[str, Any]:
    """返回 v2 判定：信号 + 仓位 + 止损 + 置信度 + 否决理由。"""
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
    if state == "risk_off":
        warnings.append("市场处于弱势（指数在 MA20 下方且走弱），买点需更强信号且仓位压到 20% 以内")
    if TREND_FILTER_ENABLED and regime.get("long_trend") == "down":
        vetoes.append("指数处于中长期下降趋势（MA60 下方且 MA60 下行），禁止开新仓")
    if breadth:
        ld, lu = int(breadth.get("limit_down") or 0), int(breadth.get("limit_up") or 0)
        if ld >= 15 and lu <= ld:
            vetoes.append(f"当日跌停 {ld} 家、涨停 {lu} 家，市场情绪极差")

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
        try:
            atr_pct = _atr_pct_columns(df["最高"], df["最低"], df["收盘"].astype(float), i)
            low5 = float(df["最低"].iloc[max(0, i - 4): i + 1].min())
            price = m["price"]
            if atr_pct:
                stop = min(low5 * 0.995, price * (1 - 2.5 * atr_pct / 100))
                stop = max(stop, price * 0.88)  # 单笔止损不超过 12%
                if stop < price:
                    stop_loss = round(stop, 3)
                    stop_pct = (price - stop) / price
        except Exception:  # noqa: BLE001
            stop_loss = None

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

    # 信号分：0-100 的强度刻度，不是概率
    # 防守止损：无论买点与否，持仓都需要一个「破位就走」的参考位
    defensive_stop = None
    defensive_pct = None
    try:
        _atr = _atr_pct_columns(df["最高"], df["最低"], df["收盘"].astype(float), i)
        _low10 = float(df["最低"].iloc[max(0, i - 9): i + 1].min())
        _px = m["price"]
        _cands = [_low10]
        if _atr:
            _cands.append(_px * (1 - 2.5 * _atr / 100))
        _stop = max(min(_cands), _px * 0.88)
        if _stop < _px:
            defensive_stop = round(_stop, 3)
            defensive_pct = round((_px - _stop) / _px * 100, 1)
    except Exception:  # noqa: BLE001
        defensive_stop = None

    strength = int(round(min(100.0, abs(score) / 6.0 * 100)))
    history = calibration_for(score)

    invalidate = None
    if signal == "买点信号" and stop_loss:
        ref = min(m["ma5"] or stop_loss, stop_loss)
        invalidate = f"收盘跌破 {ref:.3f}（MA5/止损）即失效"
    elif signal == "卖点信号" and m.get("ma20"):
        invalidate = f"收盘重新站上 {m['ma20']:.3f}（MA20）即失效"

    return {
        "signal": signal, "score": score,
        "base_signal": base["signal"], "base_score": score,
        "position": position, "stop_loss": stop_loss,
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
