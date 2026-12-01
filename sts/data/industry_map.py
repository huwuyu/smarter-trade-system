"""申万一级行业映射 + 盘中行业强度（零额外请求）。

数据：
- 行业列表 / 成分股：`index_first_info_sw` + `index_component_sw`（申万官网，不走东财 push2）
- 行业今日涨跌：用 scanner 已经批量拉到的全市场行情，按成分股等权平均，无需再请求
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd

from sts.paths import DATA_DIR

MAP_FILE = DATA_DIR / "industry_map.csv"
FIVE_D_FILE = DATA_DIR / "cache" / "industry_5d.json"
TTL_DAYS = 30

_CACHE: Dict[str, Any] = {"ts": 0.0, "data": {}}
_BUILDING = False
_BUILD_LOCK = threading.Lock()


def build_map(force: bool = False) -> pd.DataFrame:
    """抓取申万一级行业 -> 成分股，落盘缓存（默认 30 天有效）。"""
    if MAP_FILE.exists() and not force:
        age = (time.time() - MAP_FILE.stat().st_mtime) / 86400
        if age < TTL_DAYS:
            return pd.read_csv(MAP_FILE, dtype=str)
    import akshare as ak

    info = ak.index_first_info_sw()
    rows: List[Dict[str, Any]] = []
    for _, r in info.iterrows():
        code = str(r["行业代码"]).split(".")[0]
        name = str(r["行业名称"])
        try:
            cons = ak.index_component_sw(symbol=code)
        except Exception:  # noqa: BLE001
            continue
        for _, c in cons.iterrows():
            scode = str(c.get("证券代码") or "").zfill(6)
            if not scode.isdigit():
                continue
            rows.append({"code": scode, "name": str(c.get("证券名称") or ""),
                         "industry_code": code, "industry_name": name,
                         "weight": c.get("最新权重")})
    df = pd.DataFrame(rows)
    if not df.empty:
        df.to_csv(MAP_FILE, index=False, encoding="utf-8-sig")
    return df


def load_map() -> Dict[str, Dict[str, str]]:
    """code -> {industry_code, industry_name}。"""
    global _CACHE
    if _CACHE["data"] and time.time() - _CACHE["ts"] < 3600:
        return _CACHE["data"]
    try:
        df = build_map()
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for _, r in df.iterrows():
        out[str(r["code"]).zfill(6)] = {"industry_code": str(r["industry_code"]),
                                        "industry_name": str(r["industry_name"])}
    _CACHE.update({"ts": time.time(), "data": out})
    return out


def industry_daily(quotes: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """用全市场行情快照算各行业今日平均涨跌幅。"""
    mapping = load_map()
    acc: Dict[str, List[float]] = {}
    for code, q in quotes.items():
        pct = q.get("pct")
        info = mapping.get(str(code).zfill(6))
        if pct is None or not info:
            continue
        acc.setdefault(info["industry_name"], []).append(float(pct))
    return {k: {"pct": sum(v) / len(v), "n": len(v)} for k, v in acc.items() if v}


def strength(code: str, quotes: Dict[str, Dict[str, Any]],
             index_pct: Optional[float]) -> Dict[str, Any]:
    """个股所属行业的今日强度，以及与上证的超额。"""
    mapping = load_map()
    info = mapping.get(str(code).zfill(6))
    if not info:
        return {"available": False}
    stats = industry_daily(quotes).get(info["industry_name"])
    if not stats:
        return {"available": False, "industry": info["industry_name"]}
    excess = stats["pct"] - (index_pct or 0.0)
    ret5 = industry_5d().get(info["industry_name"])
    idx5 = _index_5d()
    excess5 = round(ret5 - idx5, 2) if (ret5 is not None and idx5 is not None) else None
    return {
        "available": True,
        "industry": info["industry_name"],
        "industry_pct": round(stats["pct"], 2),
        "index_pct": round(index_pct, 2) if index_pct is not None else None,
        "excess": round(excess, 2),
        "resonance": excess >= 0,
        "sample": stats["n"],
        "ret5": round(ret5, 2) if ret5 is not None else None,
        "excess5": excess5,
    }


def _index_5d() -> Optional[float]:
    try:
        from sts.strategy import signal_engine as se

        idx = se.fetch_index_daily()
        if idx is None or len(idx) < 7:
            return None
        return (float(idx["close"].iloc[-1]) / float(idx["close"].iloc[-6]) - 1) * 100
    except Exception:  # noqa: BLE001
        return None


def _read_5d() -> Dict[str, Any]:
    try:
        return json.loads(FIVE_D_FILE.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _build_5d(top_n: int = 3) -> None:
    """后台构建：每行业取权重最大的 3 只成分股，算 5 日等权收益。"""
    global _BUILDING
    try:
        from sts.data.market import _fetch_history, _normalize_history
        df = pd.read_csv(MAP_FILE, dtype=str)
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=60)).strftime("%Y%m%d")
        out: Dict[str, float] = {}
        for name, g in df.groupby("industry_name"):
            g = g.copy()
            g["w"] = pd.to_numeric(g.get("weight"), errors="coerce")
            top = g.dropna(subset=["w"]).nlargest(top_n, "w")
            rets = []
            for code in top["code"].astype(str).str.zfill(6):
                try:
                    payload = _fetch_history(code, start, end, "qfq")
                    d = _normalize_history(payload["data"])
                    if len(d) > 6:
                        rets.append(float(d["收盘"].iloc[-1] / d["收盘"].iloc[-6] - 1) * 100)
                except Exception:  # noqa: BLE001
                    continue
            if rets:
                out[str(name)] = round(sum(rets) / len(rets), 2)
        FIVE_D_FILE.parent.mkdir(parents=True, exist_ok=True)
        FIVE_D_FILE.write_text(
            json.dumps({"date": date.today().strftime("%Y-%m-%d"), "data": out},
                       ensure_ascii=False), "utf-8")
    finally:
        with _BUILD_LOCK:
            _BUILDING = False


def industry_5d() -> Dict[str, float]:
    """行业 5 日收益（%）。当天没算过就后台起一个任务，先用旧值/空值。"""
    global _BUILDING
    cached = _read_5d()
    if cached.get("date") == date.today().strftime("%Y-%m-%d"):
        return cached.get("data") or {}
    with _BUILD_LOCK:
        if not _BUILDING:
            _BUILDING = True
            threading.Thread(target=_build_5d, daemon=True).start()
    return cached.get("data") or {}
