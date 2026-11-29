"""自由流通市值估算。

问题：交易所两融只给「融资余额」，公开行情只给「流通市值」，
而杠杆风险更该用「自由流通市值」（剔除控股股东、战略投资者等长期锁仓）来衡量。

做法：用「前十大股东合计持股比例」反推自由流通比例：

    自由流通比例 ≈ 1 - 前十大股东合计持股比例（占总股本）

对 A 股是常用近似：前十大里通常是控股股东、国资、产业资本，基本不交易。
数据来自东财 F10 十大股东接口，按季度缓存（一份报告用三个月，不会频繁请求）。

局限：
- 前十大里的公募/北向其实属于自由流通，会低估自由流通比例（偏保守）
- A+H 公司的 H 股计入总股本，会低估 A 股自由流通市值
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
CACHE = HERE / "data" / "cache" / "free_float.json"
CACHE.parent.mkdir(parents=True, exist_ok=True)

_LOCK = threading.Lock()
_FAILS = 0
_FAIL_AT = 0.0
FAIL_COOLDOWN = 300
MIN_RATIO, MAX_RATIO = 0.10, 0.95


def _prefix(code: str) -> str:
    return ("sh" if str(code).startswith("6") else "sz") + str(code).zfill(6)


def _quarter_ends(n: int = 6) -> List[str]:
    today = date.today()
    y, m = today.year, today.month
    quarter = (m - 1) // 3 + 1
    ends = []
    yy, qq = y, quarter
    for _ in range(n):
        month = qq * 3
        day = 31 if month in (12, 3) else 30
        ends.append(f"{yy}{month:02d}{day:02d}")
        qq -= 1
        if qq == 0:
            qq, yy = 4, yy - 1
    return ends


def _load() -> Dict[str, Any]:
    try:
        return json.loads(CACHE.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save(data: Dict[str, Any]) -> None:
    try:
        CACHE.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def get_ratio(code: str, max_age_days: int = 30) -> Optional[float]:
    """返回自由流通比例（0.1–0.95）；拿不到返回 None。"""
    global _FAIL_AT, _FAILS
    code = str(code).zfill(6)
    if code.startswith(("5", "1", "9")):  # ETF / 基金没有十大股东
        return None
    with _LOCK:
        data = _load()
    rec = data.get(code)
    if rec and time.time() - rec.get("ts", 0) < max_age_days * 86400:
        return rec.get("ratio")
    if time.time() - _FAIL_AT < FAIL_COOLDOWN:
        return rec.get("ratio") if rec else None

    import akshare as ak

    for ds in _quarter_ends():
        try:
            df = ak.stock_gdfx_top_10_em(symbol=_prefix(code), date=ds)
        except Exception:  # noqa: BLE001
            continue
        if df is None or df.empty or "占总股本持股比例" not in df.columns:
            continue
        try:
            total = float(df["占总股本持股比例"].astype(float).sum())
        except Exception:  # noqa: BLE001
            continue
        ratio = max(MIN_RATIO, min(MAX_RATIO, 1 - total / 100))
        with _LOCK:
            data = _load()
            data[code] = {"ratio": round(ratio, 4), "date": ds, "ts": time.time()}
            _save(data)
        _FAILS = 0
        return round(ratio, 4)

    _FAILS += 1
    if _FAILS >= 3:
        _FAIL_AT = time.time()
        _FAILS = 0
    return rec.get("ratio") if rec else None


def free_float_cap(code: str, float_cap: Optional[float]) -> Optional[float]:
    """流通市值 × 自由流通比例。"""
    if not float_cap:
        return None
    ratio = get_ratio(code)
    return float_cap * ratio if ratio else None
