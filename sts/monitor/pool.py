from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sts.paths import CACHE_DIR

import numpy as np
import pandas as pd

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False

try:
    from pypinyin import Style as PinyinStyle, lazy_pinyin
    PYPINYIN_AVAILABLE = True
except Exception:  # noqa: BLE001
    PinyinStyle = None  # type: ignore
    lazy_pinyin = None  # type: ignore
    PYPINYIN_AVAILABLE = False

try:
    from sts.strategy import scanner as mkt_scanner
    SCANNER_AVAILABLE = True
except Exception:  # noqa: BLE001
    mkt_scanner = None  # type: ignore
    SCANNER_AVAILABLE = False

try:
    from sts.strategy import strategies as stg
    STRATEGIES_AVAILABLE = True
except Exception:  # noqa: BLE001
    stg = None  # type: ignore
    STRATEGIES_AVAILABLE = False

try:
    from sts.strategy import signal_engine as sig2
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

try:
    from sts.strategy import entry_rules as entry
    ENTRY_RULES_AVAILABLE = True
except Exception:  # noqa: BLE001
    entry = None  # type: ignore
    ENTRY_RULES_AVAILABLE = False

try:
    from sts.strategy import ignition as coil_engine
    COIL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    coil_engine = None  # type: ignore
    COIL_ENGINE_AVAILABLE = False

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception as exc:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

from sts.core.common import _human_error, _positive_float, _safe_float
from sts.core.constants import PORTFOLIO_DIR
from sts.core.indicators import calculate_indicators
from sts.data.market import _fetch_history, _fetch_tencent_quote, _normalize_history
from sts.data.portfolio_store import _clean_stock_code, load_portfolio
from sts.core.calendar import _is_trade_day
from sts.strategy.daily import evaluate_trade_signal

def _vol_stats(code: str) -> Dict[str, Any]:
    """个股波动统计：日阈值 + 5 日累计收益及其阈值（每天算一次）。"""
    day = datetime.now().strftime("%Y-%m-%d")
    key = f"stats:{code}"
    hit = _ALERT_TH_CACHE.get(key)
    if hit and hit["day"] == day:
        return hit["data"]
    out = {"daily_th": 3.0, "ret5": None, "w5_th": 10.0}
    try:
        import numpy as np

        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=400)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        df = _normalize_history(payload["data"])
        close = df["收盘"].astype(float)
        pct = close.pct_change().dropna() * 100
        if len(pct) >= 60:
            daily = float(np.percentile(pct.abs().tail(120), 95))
            out["daily_th"] = round(max(2.0, min(6.0, daily)), 1)
        r5 = close.pct_change(5).dropna() * 100
        if len(r5) >= 60:
            out["ret5"] = round(float(r5.iloc[-1]), 2)
            w5 = float(np.percentile(r5.abs().tail(120), 95))
            out["w5_th"] = round(max(5.0, min(15.0, w5)), 1)
    except Exception:  # noqa: BLE001
        pass
    _ALERT_TH_CACHE[key] = {"day": day, "data": out}
    return out

_ALERT_TH_CACHE: Dict[str, Dict[str, Any]] = {}

def _vol_threshold(code: str, floor: float = 2.0, cap: float = 6.0) -> float:
    """按个股自身波动定阈值：近 120 日 |涨跌| 的 95 分位，夹在 [floor, cap]。

    cap=6% 很关键：不封顶的话，高波动股（如连续跌停过的票）p95 会顶到 10%，
    等于“只有涨跌停才提醒”。封顶后按 6% 触发，再用放量/缩量给不同文案。
    """
    return _vol_stats(code)["daily_th"]

def _chg_alert_reason(chg: float, vr: Optional[float],
                      threshold: Optional[float] = None) -> str:
    """涨跌提醒文案：区分放量/缩量，给出是风险还是观察。"""
    direction = "涨" if chg > 0 else "跌"
    text = f"{direction}幅 {chg:+.2f}%"
    if threshold:
        text += f"（阈值 {threshold:.1f}%）"
    if vr is None:
        return text
    vol_tag = "放量" if vr >= 1.5 else "缩量"
    text += f"（{vol_tag}，量比 {vr:.1f}）"
    if chg < 0:
        text += "｜放量下跌，别急着接" if vol_tag == "放量" else "｜缩量下跌，先观察"
    elif vol_tag == "缩量":
        text += "｜缩量上涨，谨慎追"
    return text

def _watch_codes(config: Dict[str, Any]) -> List[str]:
    """持仓类监控模式每次现读持仓，避免新增持仓后监控列表不更新。"""
    mode = str(config.get("watch_mode") or "")
    if mode.startswith(("我的持仓", "全市场精选")):
        try:
            df, _ = load_portfolio()
            if "资产类型" in df.columns:
                df = df[df["资产类型"].astype(str) != "场外基金"]
            codes = [_clean_stock_code(c) for c in df["代码"].tolist() if _clean_stock_code(c)]
            if codes:
                return codes
        except Exception:  # noqa: BLE001
            pass
    codes = list(config.get("codes") or [])
    try:
        df, _ = load_portfolio()
        fund_codes = set(
            _clean_stock_code(c)
            for c in df.loc[df["资产类型"].astype(str) == "场外基金", "代码"].tolist()
            if _clean_stock_code(c)
        )
        codes = [c for c in codes if _clean_stock_code(c) not in fund_codes]
    except Exception:  # noqa: BLE001
        pass
    return codes

def _digest_row(code: str, quote: Dict[str, Any]) -> Dict[str, Any]:
    """汇总里的一行：现价、涨跌、信号、防守位。"""
    price = _positive_float(quote.get("最新"))
    chg = _safe_float(quote.get("涨幅"))
    name = str(quote.get("名称") or code)
    sig, score, pos, dstop, dpct = "—", 0, 0.0, None, None
    try:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        df = calculate_indicators(_normalize_history(payload["data"]))
        r = sig2.evaluate(df, len(df) - 1, code=code, base_fn=evaluate_trade_signal)
        sig, score = r["signal"], r["score"]
        pos, dstop, dpct = r.get("position") or 0.0, r.get("defensive_stop"), r.get("defensive_pct")
    except Exception:  # noqa: BLE001
        pass
    return {"code": code, "name": name, "price": price, "chg": chg,
            "signal": sig, "score": score, "position": pos,
            "dstop": dstop, "dpct": dpct}

def _format_digest(rows: Dict[str, Dict[str, Any]], hold: List[str], watch: List[str],
                   picks: List[Dict[str, Any]], now: str) -> str:
    def line(code: str) -> str:
        r = rows.get(code)
        if not r:
            return f"  {code} 数据缺失"
        chg_val = r["chg"] if r["chg"] is not None else 0.0
        icon = "🟢" if chg_val > 0 else ("🔴" if chg_val < 0 else "⚪")
        chg = f"{chg_val:+.2f}%" if r["chg"] is not None else "  —  "
        px = f"{r['price']:.3f}" if r["price"] is not None else " — "
        sig = {"买点信号": "买点", "卖点信号": "卖点", "偏多观察": "偏多",
               "偏空观察": "偏空", "观望": "观望"}.get(r["signal"], r["signal"])
        extra = ""
        if r["signal"] == "买点信号" and r["position"]:
            extra = f" | 仓位{r['position'] * 100:.0f}%"
        elif r["dstop"]:
            extra = f" | 防守{r['dstop']:.3f}"
        return f"{icon} {code} {r['name'][:10]:<10} {px} {chg:>7} {sig}{r['score']:+d}{extra}"

    out: List[str] = [f"📊 STS 速览 {now}", ""]
    out.append(f"【持仓 {len(hold)}】")
    out += [line(c) for c in hold] or ["（空）"]
    out.append("")
    out.append(f"【自选 {len(watch)}】")
    out += [line(c) for c in watch[:6]] or ["（空）"]
    if len(watch) > 6:
        out.append(f"… 另 {len(watch) - 6} 只")
    out.append("")
    out.append(f"【推荐 {len(picks)}】")
    if picks:
        for p in picks:
            ind = p.get("industry") or {}
            ind_txt = ""
            if ind.get("available"):
                tag = "共振" if ind.get("resonance") else "孤立"
                ind_txt = f" | {ind['industry']}{ind['industry_pct']:+.1f}%({tag})"
            pos_txt = f"仓位{p['position'] * 100:.0f}%" if p.get("position") else "观察"
            out.append(f"🟢 {p['code']} {p['name'][:10]} {p['price']:.2f} {p['pct']:+.2f}% {pos_txt}{ind_txt}")
            out.append(f"     {p['reason'][:50]}")
    else:
        out.append("（本轮无）")
    return "\n".join(out)

def _entry_rules(config: Dict[str, Any]) -> entry.EntryRules:
    """监控配置 → 起爆规则参数（所有阈值集中在 entry_rules.EntryRules）。"""
    return entry.rules_from_config(config)

_WATCH_SETUP_CACHE: Dict[str, Dict[str, Any]] = {}

def _watch_setup(code: str, rules: "entry.EntryRules") -> Optional[Dict[str, Any]]:
    """持仓/自选票的五日位置（每天算一次，供两级预警确定动态阈值）。"""
    if entry is None:
        return None
    day = date.today().isoformat()
    hit = _WATCH_SETUP_CACHE.get(code)
    if hit and hit.get("day") == day:
        return hit.get("data")
    data: Optional[Dict[str, Any]] = None
    try:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        if payload.get("ok") and payload.get("data") is not None and not payload["data"].empty:
            df = entry.prepare_frame(_normalize_history(payload["data"]))
            now = datetime.now()
            as_of = now.date() if now.hour * 60 + now.minute < 15 * 60 else None
            metrics = entry.five_day_metrics(df, rules, as_of=as_of)
            data = entry.five_day_check(metrics, rules)
    except Exception:  # noqa: BLE001
        data = None
    _WATCH_SETUP_CACHE[code] = {"day": day, "data": data}
    return data

def _next_trade_day(day: date) -> date:
    for offset in range(1, 15):
        candidate = day + timedelta(days=offset)
        try:
            if _is_trade_day(candidate):
                return candidate
        except Exception:  # noqa: BLE001
            break
    return day + timedelta(days=1)

def _coil_target_date(now: Optional[datetime] = None) -> date:
    """收盘前建当天的池；15:10 之后建下一个交易日的池（等日线收盘数据落定）。"""
    now = now or datetime.now()
    if now.hour * 60 + now.minute >= 15 * 60 + 10:
        return _next_trade_day(now.date())
    return now.date()

def _prev_trade_day(day: date) -> date:
    for offset in range(1, 15):
        candidate = day - timedelta(days=offset)
        try:
            if _is_trade_day(candidate):
                return candidate
        except Exception:  # noqa: BLE001
            break
    return day - timedelta(days=1)

def _coil_history(
    code: str, allow_fetch: bool = True, required: Optional[date] = None
) -> Optional[pd.DataFrame]:
    """优先用本地日线缓存；缓存没到 ``required`` 那一天才联网补一次。"""
    df = coil_engine.read_cached_history(code)
    if df is not None and len(df) and required is not None:
        try:
            if pd.Timestamp(df["日期"].iloc[-1]).date() >= required:
                return df
        except Exception:  # noqa: BLE001
            pass
    if not allow_fetch:
        return df
    try:
        end = date.today().strftime("%Y%m%d")
        start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
        payload = _fetch_history(code, start, end, "qfq")
        if not payload.get("ok") or payload.get("data") is None or payload["data"].empty:
            return df
        return entry.prepare_frame(_normalize_history(payload["data"])) or df
    except Exception:  # noqa: BLE001
        return df

def _market_liquid_codes(
    config: Dict[str, Any], limit: int = 120
) -> Tuple[List[str], Dict[str, str]]:
    """全市场模式下的蓄势候选：先按成交额取流动性靠前的一批。

    这一步只为了把「五日筛」的候选从几百只本地缓存扩到全市场；盘前跑一次，
    20 秒左右，不阻塞页面。
    """
    if mkt_scanner is None:
        return [], {}
    try:
        universe = mkt_scanner.load_universe(
            exclude_gem=bool(config.get("exclude_gem", True))
        )
    except Exception:  # noqa: BLE001
        return [], {}
    codes = [u["code"] for u in universe]
    if not codes:
        return [], {}
    try:
        quotes = mkt_scanner.fetch_quotes(codes)
    except Exception:  # noqa: BLE001
        return [], {}
    names = {c: str(q.get("name") or "") for c, q in quotes.items()}
    ranked = sorted(
        (
            (q.get("amount") or 0.0, c)
            for c, q in quotes.items()
            if (q.get("price") or 0) >= 2.0
            and (q.get("amount") or 0) >= 5.0e7
        ),
        reverse=True,
    )
    selected = [c for _, c in ranked[:limit]]
    return selected, {c: names.get(c, "") for c in selected}

def _coil_candidate_codes(
    config: Dict[str, Any]
) -> Tuple[List[str], Dict[str, str]]:
    """候选顺序：持仓/自选 → 全市场流动性前列 → 最近选股 → 本地缓存。"""
    names: Dict[str, str] = {}
    ordered: List[str] = []
    seen: set = set()

    def add(codes: Any) -> None:
        for code in codes or []:
            code = str(code).zfill(6)
            if code and code not in seen:
                seen.add(code)
                ordered.append(code)
                names.setdefault(code, "")

    add(_watch_codes(config))
    market_mode = str(config.get("watch_mode") or "").startswith("全市场精选")
    if not market_mode:
        # 持仓/自选模式只盯自己的票，不把全市场池子塞进来
        return ordered, names

    if bool(config.get("coil_include_market", True)):
        liquid, liquid_names = _market_liquid_codes(
            config, limit=int(config.get("coil_market_codes", 120) or 120)
        )
        names.update({k: v for k, v in liquid_names.items() if v})
        add(liquid)

    scan_log = PORTFOLIO_DIR / "cache" / "scan_log.jsonl"
    if scan_log.exists():
        try:
            lines = scan_log.read_text("utf-8").strip().splitlines()[-60:]
            for line in reversed(lines):
                try:
                    add(json.loads(line).get("codes") or [])
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass

    try:
        files = sorted(
            CACHE_DIR.glob("history_*_qfq.csv"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in files[:600]:
            parts = path.stem.split("_")
            if len(parts) >= 2:
                add([parts[1]])
    except Exception:  # noqa: BLE001
        pass

    cap = max(20, int(config.get("coil_max_codes", 320) or 320))
    return ordered[:cap], names

_COIL_BUILD_LOCK = threading.Lock()

_COIL_BUILD: Dict[str, Any] = {
    "for_date": "", "status": "idle", "started": 0.0, "last_attempt": 0.0,
    "scanned": 0, "total": 0, "error": "", "items": 0,
}

def _coil_build_job(config: Dict[str, Any], for_date: date) -> None:
    try:
        rules = _entry_rules(config)
        params = entry.rules_to_dict(rules)
        codes, names = _coil_candidate_codes(config)
        with _COIL_BUILD_LOCK:
            _COIL_BUILD.update({"status": "running", "total": len(codes),
                                "scanned": 0, "error": "", "items": 0})
        now = datetime.now()
        after_close = now.hour * 60 + now.minute >= 15 * 60
        as_of = None if after_close else now.date()
        # 盘前要求缓存至少到上一个交易日；收盘后要求包含今天
        required = now.date() if after_close else _prev_trade_day(now.date())
        deadline = time.monotonic() + float(config.get("coil_build_budget", 240) or 240)
        budget_fetches = int(config.get("coil_fetch_budget", 120) or 120)
        fetches = 0

        # 盘前尽量用最新收盘：缓存不到 required 就联网补，失败再退回缓存
        tolerance = required

        def hist(code: str) -> Optional[pd.DataFrame]:
            nonlocal fetches
            cached = coil_engine.read_cached_history(code)
            if cached is not None and len(cached):
                try:
                    last = pd.Timestamp(cached["日期"].iloc[-1]).date()
                    if last >= tolerance:
                        return cached
                except Exception:  # noqa: BLE001
                    pass
            if fetches >= budget_fetches or time.monotonic() > deadline - 5:
                # 没预算联网时，过期太久的缓存宁可不用
                if cached is not None and len(cached):
                    try:
                        if pd.Timestamp(cached["日期"].iloc[-1]).date() < required - timedelta(days=4):
                            return None
                    except Exception:  # noqa: BLE001
                        return None
                return cached
            fetches += 1
            df = _coil_history(code, allow_fetch=True, required=required)
            if df is not None and len(df):
                try:
                    # 过期太久的数据不参与筛选，宁可少一只，也别用上上周的箱体
                    if pd.Timestamp(df["日期"].iloc[-1]).date() < required - timedelta(days=4):
                        return None
                except Exception:  # noqa: BLE001
                    pass
            return df

        def progress(done: int, total: int) -> None:
            with _COIL_BUILD_LOCK:
                _COIL_BUILD["scanned"] = done
                _COIL_BUILD["total"] = total

        partial: List[Dict[str, Any]] = []

        def on_item(item: Dict[str, Any]) -> None:
            """找到一个就先落盘一个，开盘头几分钟就能开始判起爆。"""
            partial.append(item)
            coil_engine.save_pool({
                "for_date": for_date.isoformat(),
                "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "params": params,
                "scanned": len(partial),
                "candidates": len(codes),
                "partial": True,
                "items": sorted(partial, key=lambda x: x.get("score") or 0, reverse=True),
            })

        result = coil_engine.build_rows(
            codes, hist, rules=rules, names=names, as_of=as_of,
            deadline=deadline, progress=progress, on_item=on_item,
        )
        # 缓存里只有代码的票，补一次批量行情拿名称（一次请求，很便宜）
        if result["items"] and mkt_scanner is not None:
            try:
                item_quotes = mkt_scanner.fetch_quotes(
                    [it["code"] for it in result["items"]]
                )
                for it in result["items"]:
                    if not it.get("name"):
                        it["name"] = str(
                            (item_quotes.get(it["code"]) or {}).get("name") or ""
                        )
            except Exception:  # noqa: BLE001
                pass
        pool = {
            "for_date": for_date.isoformat(),
            "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "params": params,
            "scanned": result["scanned"],
            "missing": result["missing"],
            "candidates": len(codes),
            "items": result["items"],
        }
        coil_engine.save_pool(pool)
        with _COIL_BUILD_LOCK:
            _COIL_BUILD.update({"status": "done", "items": len(result["items"])})
    except Exception as exc:  # noqa: BLE001
        with _COIL_BUILD_LOCK:
            _COIL_BUILD.update({"status": "error", "error": _human_error(exc)})

def _ensure_coil_pool(config: Dict[str, Any], force: bool = False) -> Optional[Dict[str, Any]]:
    """每天建一次池；盘前/盘中/收盘后都可以触发，后台线程跑。"""
    if coil_engine is None or not bool(config.get("ignition_enabled", True)):
        return None
    now = datetime.now()
    target = _coil_target_date(now)
    pool = coil_engine.load_pool()
    if not force and str(pool.get("for_date") or "") == target.isoformat():
        return pool
    with _COIL_BUILD_LOCK:
        if _COIL_BUILD.get("status") == "running":
            return pool
        if (
            not force
            and _COIL_BUILD.get("status") == "error"
            and time.time() - float(_COIL_BUILD.get("last_attempt") or 0) < 600
        ):
            return pool
        _COIL_BUILD.update({
            "status": "running", "for_date": target.isoformat(),
            "started": time.time(), "last_attempt": time.time(),
            "scanned": 0, "total": 0, "error": "", "items": 0,
        })
    threading.Thread(
        target=_coil_build_job, args=(dict(config), target), daemon=True
    ).start()
    return pool

def _quote_from_market(q: Dict[str, Any]) -> Dict[str, Any]:
    """scanner 批量行情 → app 的中文行情字段。"""
    float_mv = q.get("float_mv")
    return {
        "名称": q.get("name"), "最新": q.get("price"), "昨收": q.get("prev_close"),
        "今开": q.get("open"), "最高": q.get("high"), "最低": q.get("low"),
        "涨幅": q.get("pct"), "金额": q.get("amount"), "总手": q.get("volume"),
        "量比": q.get("vr"),
        "流通市值": float_mv * 1e8 if float_mv is not None else None,
    }

def _fetch_watch_quotes(codes: List[str]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """池子可能有上百只，用批量行情（80 只/批），别一只一只打。"""
    quotes: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    if not codes:
        return quotes, errors
    batch: Dict[str, Dict[str, Any]] = {}
    if len(codes) > 8 and mkt_scanner is not None:
        try:
            batch = mkt_scanner.fetch_quotes(codes)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"批量行情失败：{_human_error(exc)}")
    if batch:
        for code, q in batch.items():
            quotes[code] = _quote_from_market(q)
        missing = [c for c in codes if c not in quotes][:20]
    else:
        missing = list(codes)
    for code in missing:
        try:
            quotes[code] = _fetch_tencent_quote(code)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {_human_error(exc)}")
    return quotes, errors
