"""资金流（大单/主力净流入）：只对初筛后的少量候选调用。

主源：新浪 MoneyFlow（不走东财 push2，实测稳定）
备源：东财分钟资金流（push2，易限流，作为兜底）

缓存 10 分钟 / 熔断 5 分钟，失败时返回 None，调用方按“无数据”处理，不阻断选股。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

import requests

_LOCK = threading.Lock()
_CACHE: Dict[str, Dict[str, Any]] = {}
_FAILS = 0
_FAIL_AT = 0.0
TTL = 600
FAIL_COOLDOWN = 300

_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _sina(code: str) -> Optional[Dict[str, Any]]:
    sym = ("sh" if str(code).startswith("6") else "sz") + str(code).zfill(6)
    resp = requests.get(
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssi_ssfx_flzjtj",
        params={"daima": sym}, timeout=6, headers=_UA,
    )
    d = resp.json()
    if not isinstance(d, dict) or "r0_in" not in d:
        return None
    super_net = _f(d["r0_in"]) - _f(d["r0_out"])
    large_net = _f(d["r1_in"]) - _f(d["r1_out"])
    total_net = _f(d.get("netamount"))
    amount = sum(_f(d.get(k)) for k in ("r0", "r1", "r2", "r3"))
    main_net = super_net + large_net
    return {
        "source": "sina",
        "name": str(d.get("name") or ""),
        "main_net": main_net,
        "super_net": super_net,
        "large_net": large_net,
        "total_net": total_net,
        "amount": amount,
        "main_pct": round(main_net / amount * 100, 2) if amount else None,
        "time": time.strftime("%H:%M"),
    }


def _eastmoney(code: str) -> Optional[Dict[str, Any]]:
    from sts.data.market import _fetch_intraday_fund_flow
    f = _fetch_intraday_fund_flow(str(code).zfill(6))
    if not f:
        return None
    main = f.get("large_total") or 0.0
    return {
        "source": "eastmoney",
        "name": "",
        "main_net": main,
        "super_net": f.get("super_large"),
        "large_net": f.get("large"),
        "total_net": f.get("main"),
        "amount": None,
        "main_pct": None,
        "time": f.get("time"),
    }


def fetch(code: str, force: bool = False) -> Optional[Dict[str, Any]]:
    """返回该股当日主力净流入；失败返回 None（带缓存与熔断）。"""
    global _FAILS, _FAIL_AT
    code = str(code).zfill(6)
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(code)
    if hit and not force and now - hit["ts"] < TTL:
        return hit["data"]
    if not force and _FAIL_AT and now - _FAIL_AT < FAIL_COOLDOWN:
        return hit["data"] if hit else None
    data = None
    for fn in (_sina, _eastmoney):
        try:
            data = fn(code)
        except Exception:  # noqa: BLE001
            data = None
        if data:
            break
    if not data:
        _FAILS += 1
        if _FAILS >= 3:
            _FAIL_AT = now
            _FAILS = 0
        return hit["data"] if hit else None
    _FAILS = 0
    with _LOCK:
        _CACHE[code] = {"ts": now, "data": data}
    return data


def describe(data: Optional[Dict[str, Any]], threshold_yi: float = 0.0) -> str:
    """推送用的一行文字。"""
    if not data:
        return "资金：暂无数据"
    yi = data["main_net"] / 1e8
    pct = data.get("main_pct")
    tag = "净流入" if yi > 0 else "净流出"
    txt = f"资金：主力{tag} {yi:+.2f} 亿"
    if pct is not None:
        txt += f"（占成交额 {pct:+.1f}%）"
    return txt
