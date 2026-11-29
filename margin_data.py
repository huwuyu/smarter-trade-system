"""两融数据（融资盘）：余额、买入额、占流通市值比、近 5 日变化。

用途：融资盘重的票「涨得急、跌得也急」，用来给选股加一层杠杆风险标记并压缩仓位。

数据源：交易所融资融券明细（`stock_margin_detail_sse` / `_szse`），按日缓存到
data/cache/margin/，只在收盘后更新，因此不会拖慢盘中扫描。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

HERE = Path(__file__).resolve().parent
CACHE = HERE / "data" / "cache" / "margin"
CACHE.mkdir(parents=True, exist_ok=True)

_LOCK = threading.Lock()
_SNAP: Dict[str, Any] = {"ts": 0.0, "date": "", "data": {}}
_WARMED = False
FAIL_AT = 0.0
FAIL_COOLDOWN = 600

# 杠杆热度阈值：流通口径 / 自由流通口径（分位数来自 validate_free_float 的 46 只样本）
HIGH_RATIO = 8.0
MID_RATIO = 5.0
FREE_HIGH = 12.0
FREE_MID = 8.0


def _load_exchange(exchange: str, ds: str) -> Optional[pd.DataFrame]:
    path = CACHE / f"{exchange}_{ds}.csv"
    if path.exists():
        try:
            return pd.read_csv(path, dtype=str)
        except Exception:  # noqa: BLE001
            return None
    import akshare as ak

    try:
        df = (ak.stock_margin_detail_sse(date=ds) if exchange == "sse"
              else ak.stock_margin_detail_szse(date=ds))
    except Exception:  # noqa: BLE001
        return None
    if df is None or df.empty:
        return None
    try:
        df.to_csv(path, index=False)
    except Exception:  # noqa: BLE001
        pass
    return df


def _rows_from(df: pd.DataFrame, exchange: str, ds: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    code_col = "标的证券代码" if exchange == "sse" else "证券代码"
    if code_col not in df.columns:
        return out
    for _, r in df.iterrows():
        code = str(r.get(code_col) or "").zfill(6)
        if not code.isdigit():
            continue
        try:
            out[code] = {
                "date": ds,
                "balance": float(r.get("融资余额") or 0),
                "buy": float(r.get("融资买入额") or 0),
                "repay": float(r.get("融资偿还额") or 0) if "融资偿还额" in df.columns else None,
                "short_balance": float(r.get("融券余额") or 0) if "融券余额" in df.columns else None,
            }
        except (TypeError, ValueError):
            continue
    return out


def _remember_balances(ds: str, rows: Dict[str, Dict[str, Any]]) -> None:
    path = CACHE / "balances.json"
    try:
        hist = json.loads(path.read_text("utf-8")) if path.exists() else {}
    except Exception:  # noqa: BLE001
        hist = {}
    hist[ds] = {c: v.get("balance") for c, v in rows.items() if v.get("balance")}
    if len(hist) > 60:
        hist = dict(sorted(hist.items())[-60:])
    try:
        path.write_text(json.dumps(hist, ensure_ascii=False), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def snapshot(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """取最近一个已发布的两融日快照（code -> 数据）。"""
    global FAIL_AT
    with _LOCK:
        if not force and _SNAP["data"] and time.time() - _SNAP["ts"] < 1800:
            return _SNAP["data"]
    if time.time() - FAIL_AT < FAIL_COOLDOWN and not force:
        return _SNAP["data"]

    best: Dict[str, Dict[str, Any]] = {}
    best_date = ""
    for offset in range(0, 10):
        ds = (date.today() - timedelta(days=offset)).strftime("%Y%m%d")
        rows: Dict[str, Dict[str, Any]] = {}
        counts = {}
        for ex in ("sse", "szse"):
            df = _load_exchange(ex, ds)
            if df is not None and not df.empty:
                part = _rows_from(df, ex, ds)
                counts[ex] = len(part)
                rows.update(part)
        if len(rows) > len(best):
            best, best_date = rows, ds
        # 两个交易所都齐了才算完整日
        if counts.get("sse", 0) > 300 and counts.get("szse", 0) > 300:
            _remember_balances(ds, rows)
            _warm_history()
            with _LOCK:
                _SNAP.update({"ts": time.time(), "date": ds, "data": rows})
            return rows
    if best:
        _remember_balances(best_date, best)
        _warm_history()
        with _LOCK:
            _SNAP.update({"ts": time.time(), "date": best_date, "data": best})
        return best
    FAIL_AT = time.time()
    return _SNAP["data"]


def _warm_history(days: int = 9) -> None:
    """把最近几天的两融落盘，供「近 5 日融资余额变化」使用（每个进程只做一次）。"""
    global _WARMED
    if _WARMED:
        return
    _WARMED = True
    for offset in range(1, days):
        ds = (date.today() - timedelta(days=offset)).strftime("%Y%m%d")
        rows: Dict[str, Dict[str, Any]] = {}
        for ex in ("sse", "szse"):
            df = _load_exchange(ex, ds)
            if df is not None and not df.empty:
                rows.update(_rows_from(df, ex, ds))
        if len(rows) >= 300:
            _remember_balances(ds, rows)


def get(code: str) -> Optional[Dict[str, Any]]:
    return snapshot().get(str(code).zfill(6))


def delta5(code: str) -> Optional[float]:
    """近 5 个可用交易日的融资余额变化（%）。数据不足时返回 None。"""
    path = CACHE / "balances.json"
    if not path.exists():
        return None
    try:
        hist = json.loads(path.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    code = str(code).zfill(6)
    dates = sorted(hist)[-6:]
    series = [(d, hist[d].get(code)) for d in dates if hist[d].get(code)]
    if len(series) < 3:
        return None
    first, last = series[0][1], series[-1][1]
    return (last / first - 1) * 100 if first else None


def classify(balance: Optional[float], cap_yi: Optional[float],
             basis: str = "float") -> Dict[str, Any]:
    """融资余额 ÷ 市值 → 杠杆热度。basis: float=流通市值，free=自由流通市值。"""
    if not balance or not cap_yi:
        return {"ratio": None, "level": "unknown", "label": "数据不足", "basis": basis}
    ratio = balance / (cap_yi * 1e8) * 100
    high, mid = (FREE_HIGH, FREE_MID) if basis == "free" else (HIGH_RATIO, MID_RATIO)
    name = "自由流通市值" if basis == "free" else "流通市值"
    if ratio >= high:
        level, label = "high", f"融资盘偏重（占{name} {ratio:.1f}%）"
    elif ratio >= mid:
        level, label = "mid", f"融资盘中等（占{name} {ratio:.1f}%）"
    else:
        level, label = "low", f"融资盘较轻（占{name} {ratio:.1f}%）"
    return {"ratio": round(ratio, 2), "level": level, "label": label, "basis": basis}


def position_multiplier(info: Dict[str, Any], d5: Optional[float]) -> float:
    """杠杆越重、近期加杠杆越快，仓位打得越低。"""
    mult = 1.0
    level = (info or {}).get("level")
    if level == "high":
        mult *= 0.6
    elif level == "mid":
        mult *= 0.8
    if d5 is not None and d5 >= 20:
        mult *= 0.8
    return round(mult, 2)


def describe(code: str, float_mv_yi: Optional[float], amount: Optional[float]) -> Dict[str, Any]:
    """给选股/推送用的一站式融资信息。"""
    row = get(code)
    if not row:
        return {"available": False}
    free_ratio = None
    try:
        import free_float

        free_ratio = free_float.get_ratio(code)
    except Exception:  # noqa: BLE001
        free_ratio = None
    basis = "float"
    cap_yi = float_mv_yi
    if free_ratio and float_mv_yi:
        cap_yi = float_mv_yi * free_ratio
        basis = "free"
    cls = classify(row.get("balance"), cap_yi, basis)
    d5 = delta5(code)
    buy_ratio = (row.get("buy") / amount * 100) if (row.get("buy") and amount) else None
    return {
        "available": True,
        "date": row.get("date"),
        "balance": row.get("balance"),
        "balance_yi": round((row.get("balance") or 0) / 1e8, 2),
        "buy_yi": round((row.get("buy") or 0) / 1e8, 2),
        "buy_ratio": round(buy_ratio, 1) if buy_ratio is not None else None,
        "ratio": cls["ratio"], "level": cls["level"], "label": cls["label"],
        "basis": cls["basis"], "free_ratio": free_ratio,
        "delta5": round(d5, 1) if d5 is not None else None,
        "multiplier": position_multiplier(cls, d5),
    }
