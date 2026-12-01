"""市场环境（Condition）层：只负责回答"现在能不能做多"。

从 ``signal_engine`` 拆出来的原因：环境判断（指数趋势、市场广度、情绪）
与个股买卖点评分、止损算法是三种不同的东西，前者变一次不该导致后两者重测。

对外提供：

- :func:`fetch_index_daily` / :func:`index_regime` / :func:`_regime_from_frame`
- :func:`fetch_breadth`（乐咕 -> 东财快照兜底）
- :func:`environment`：把 regime/广度翻译成 vetoes / warnings（文案与旧版一致）

所有网络请求都带缓存 + 失败冷却；接口不可用时返回 ``unknown``，绝不阻塞页面。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

from sts.core.json_cache import read_cache, write_cache
from sts.paths import CACHE_DIR

INDEX_SYMBOL = "sh000001"
INDEX_TTL = 1800          # 指数日线缓存 30 分钟
BREADTH_TTL = 1800        # 市场广度缓存 30 分钟
FAIL_COOLDOWN = 600       # 接口失败后 10 分钟内不再重试

_UA = {"User-Agent": "Mozilla/5.0"}
_BREADTH_FAIL_AT = 0.0


# ---------------------------------------------------------------------------
# 指数：日线 + 市场状态
# ---------------------------------------------------------------------------
def fetch_index_daily(days: int = 200) -> Optional[pd.DataFrame]:
    cached = read_cache("index_daily", INDEX_TTL)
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
                write_cache("index_daily", cached)
        except Exception:  # noqa: BLE001
            return None
    if not cached:
        return None
    df = pd.DataFrame(cached)
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def _atr_pct(high: pd.Series, low: pd.Series, close: pd.Series, i: int) -> Optional[float]:
    if i < 1 or len(close) < 15:
        return None
    prev = close.shift(1)
    tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = float(tr.iloc[max(0, i - 13): i + 1].mean())
    price = float(close.iloc[i])
    return atr / price * 100 if price else None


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
    atr = _atr_pct(df["high"], df["low"], close, len(df) - 1)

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
    import time as _time

    cached = read_cache("breadth", BREADTH_TTL)
    if cached is not None:
        return cached
    if _time.time() - _BREADTH_FAIL_AT < FAIL_COOLDOWN:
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
        _BREADTH_FAIL_AT = _time.time()
        return None
    write_cache("breadth", data)
    _save_breadth_history(data)
    return data


# ---------------------------------------------------------------------------
# 环境汇总：把状态翻译成否决/提示（文案与旧版 signal_engine 完全一致）
# ---------------------------------------------------------------------------
def environment(
    regime: Optional[Dict[str, Any]] = None,
    breadth: Optional[Dict[str, Any]] = None,
    *,
    trend_filter_enabled: bool = True,
) -> Dict[str, Any]:
    """返回 ``{"regime": dict, "vetoes": [...], "warnings": [...]}``。"""
    regime = regime or {}
    state = str(regime.get("state") or "unknown")
    vetoes: List[str] = []
    warnings: List[str] = []
    if state == "risk_off":
        warnings.append("市场处于弱势（指数在 MA20 下方且走弱），买点需更强信号且仓位压到 20% 以内")
    if trend_filter_enabled and regime.get("long_trend") == "down":
        vetoes.append("指数处于中长期下降趋势（MA60 下方且 MA60 下行），禁止开新仓")
    if breadth:
        ld, lu = int(breadth.get("limit_down") or 0), int(breadth.get("limit_up") or 0)
        if ld >= 15 and lu <= ld:
            vetoes.append(f"当日跌停 {ld} 家、涨停 {lu} 家，市场情绪极差")
    return {"regime": regime, "state": state, "vetoes": vetoes, "warnings": warnings}
