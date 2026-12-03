"""全市场选股扫描（沪深，不含科创板）。

流程：
1. 从 data/stock_universe.csv 取沪深 A 股（60/00/30 开头，剔除 688/689）
2. 腾讯批量行情（每批 80 只）→ 按涨幅/量比/成交额初筛
3. 对前 N 只拉日线，跑 signal_engine v2 → 只保留买点/偏多
4. 生成带「选股原因 + 建议仓位 + 止损」的推送文案
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd
import requests

from sts.paths import DATA_DIR
from sts.strategy.filter_chain import FilterChain, FilterContext

UNIVERSE_FILE = DATA_DIR / "stock_universe.csv"
LATEST_PICKS_FILE = DATA_DIR / "cache" / "latest_picks.json"

_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
_BATCH = 80
_CACHE: Dict[str, Any] = {"ts": 0.0, "quotes": {}}


def _allowed(code: str, exclude_gem: bool = True) -> bool:
    """沪深主板 + 中小板；默认排除科创板 688/689 与创业板 300/301。"""
    code = str(code).zfill(6)
    if code.startswith(("688", "689")):
        return False
    if exclude_gem and code.startswith(("300", "301")):
        return False
    return code[:2] in ("60", "00", "30")


def load_universe(limit: Optional[int] = None,
                  exclude_gem: bool = True) -> List[Dict[str, str]]:
    if not UNIVERSE_FILE.exists():
        return []
    df = pd.read_csv(UNIVERSE_FILE, dtype=str)
    df = df[df["类型"] == "股票"]
    rows = []
    for _, r in df.iterrows():
        code = str(r["代码"]).zfill(6)
        name = str(r["名称"])
        if not _allowed(code, exclude_gem=exclude_gem):
            continue
        if "ST" in name.upper() or "退" in name:
            continue
        rows.append({"code": code, "name": name})
        if limit and len(rows) >= limit:
            break
    return rows


def _tx_symbol(code: str) -> str:
    """腾讯行情前缀。

    不能只按「6 开头 = 沪市」判断：ETF/LOF 里 51/52/56/58 开头（如 510300、
    512560、560110、588000）也在上交所，用 sz 前缀会返回 ``v_pv_none_match``，
    表现为「持仓里的 ETF 拿不到当日涨跌」。
    """
    code = str(code).zfill(6)
    if code.startswith(("6", "5", "9")):
        return "sh" + code
    return "sz" + code


def fetch_quotes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(codes), _BATCH):
        chunk = codes[i: i + _BATCH]
        url = "https://qt.gtimg.cn/q=" + ",".join(_tx_symbol(c) for c in chunk)
        try:
            resp = requests.get(url, timeout=10, headers=_HEADERS)
            resp.encoding = "gbk"
            for line in resp.text.strip().split(";"):
                if "=" not in line:
                    continue
                body = line.split("=", 1)[1].strip().strip('"')
                f = body.split("~")
                if len(f) < 50:
                    continue
                code = str(f[2]).zfill(6)
                out[code] = {
                    "name": f[1], "price": _f(f[3]), "pct": _f(f[32]),
                    "amount": _f(f[37]) * 1e4 if _f(f[37]) else None,  # 万元 → 元
                    "float_mv": _f(f[44]),  # 流通市值（亿元）
                    "high": _f(f[33]), "low": _f(f[34]),
                    "open": _f(f[5]), "volume": _f(f[6]),  # 成交量（手）
                    "prev_close": _f(f[4]),  # 昨收，点火算法算 VWAP/开盘幅度要用
                    "vr": _f(f[49]), "turnover": _f(f[38]),
                }
        except Exception:  # noqa: BLE001
            continue
    return out


def _f(value: Any) -> Optional[float]:
    try:
        v = float(value)
        return v
    except (TypeError, ValueError):
        return None


def screen(
    quotes: Dict[str, Dict[str, Any]],
    min_amount: float = 1.5e8,
    min_pct: float = 1.5,
    max_pct: float = 7.0,   # 历史复测：>7% 的票 5 日平均 -0.87%，追高最伤
    min_vr: float = 1.2,
    min_price: float = 2.0,
    max_retrace: float = 0.40,
    vwap_tolerance: float = 0.998,
    top: int = 15,
    exclude: Optional[set] = None,
) -> List[Dict[str, Any]]:
    rows = []
    for code, q in quotes.items():
        if exclude and code in exclude:
            continue
        price, pct, amount, vr = q.get("price"), q.get("pct"), q.get("amount"), q.get("vr")
        if None in (price, pct, amount):
            continue
        if price < min_price or amount < min_amount:
            continue
        if pct < min_pct or pct > max_pct:
            continue
        if vr is None or vr < min_vr:
            continue
        high, low, vol = q.get("high"), q.get("low"), q.get("volume")
        # 上影线回吐：冲高后回吐超过 40% 日内振幅 → 假突破
        retrace = None
        if high and low and high > low:
            retrace = (high - price) / (high - low)
            if retrace > max_retrace:
                continue
        # 分时均价（成交额/成交量）校验：现价必须站在均价上方
        vwap = None
        if vol and vol > 0:
            vwap = amount / (vol * 100)
            if price < vwap * vwap_tolerance:
                continue
        score = pct * 2 + (vr - 1) * 3 + min(amount / 1e9, 5)
        rows.append({**q, "code": code, "score": score,
                     "retrace": round(retrace, 3) if retrace is not None else None,
                     "vwap": round(vwap, 3) if vwap else None})
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[:top]


def _index_pct() -> Optional[float]:
    try:
        from sts.strategy import signal_engine as se
        df = se.fetch_index_daily()
        if df is None or len(df) < 2:
            return None
        return (float(df["close"].iloc[-1]) / float(df["close"].iloc[-2]) - 1) * 100
    except Exception:  # noqa: BLE001
        return None


def _log_pa_veto(code: str, snap: Dict[str, Any], veto: Dict[str, Any]) -> None:
    """被 PA 否决的候选单独留痕，便于复盘过滤器的实际效果。"""
    try:
        path = DATA_DIR / "cache" / "pa_veto_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "code": code,
                "close": snap.get("close"),
                "regime": snap.get("regime"),
                "atr_pct": snap.get("atr_pct"),
                "reasons": veto.get("reasons") or [],
            }, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def analyze(code: str, quote: Dict[str, Any], quotes: Optional[Dict[str, Any]] = None,
            index_pct: Optional[float] = None,
            fund: Optional[Dict[str, Any]] = None,
            pa_veto: bool = False,
            chain: Optional[FilterChain] = None) -> Optional[Dict[str, Any]]:
    """拉日线跑 v2，返回带原因的买点。

    ``pa_veto`` 打开时，额外用 PA 结构做一次否决（极端区间 / 止损装不下）；
    无论是否否决，命中买点时都会把结构摘要挂到 ``pick["pa"]`` 供推送文案使用。
    """
    from sts.core.indicators import calculate_indicators
    from sts.data.market import _fetch_history, _normalize_history
    from sts.strategy.daily import evaluate_trade_signal
    from sts.strategy import signal_engine as se

    end = date.today().strftime("%Y%m%d")
    start = (date.today() - timedelta(days=420)).strftime("%Y%m%d")
    try:
        payload = _fetch_history(code, start, end, "qfq")
        if not payload.get("ok") or payload["data"] is None or payload["data"].empty:
            return None
        df = calculate_indicators(_normalize_history(payload["data"]))
        try:
            regime_detail = se.index_regime() or {}
        except Exception:  # noqa: BLE001
            regime_detail = {}
        r = se.evaluate(
            df, len(df) - 1, code=code, base_fn=evaluate_trade_signal,
            regime=regime_detail,
        )
    except Exception:  # noqa: BLE001
        return None
    data_date = df["日期"].iloc[-1].strftime("%Y-%m-%d") if "日期" in df.columns else ""
    chain_result = None
    if chain is not None:
        chain_result = chain.run(FilterContext(
            code=code, name=str(quote.get("name") or ""), quote=quote, df=df
        ))
        if not chain_result.passed:
            return None
    if r.get("base_signal") != "买点信号":
        return None
    # 乖离率风控：离 MA20 太远的票不追
    try:
        ma20 = float(df["MA20"].iloc[-1])
        bias = float(df["收盘"].iloc[-1]) / ma20 - 1
        if bias > 0.08:
            return None
    except Exception:  # noqa: BLE001
        bias = None
    # 只剔除「个股自身」的否决（跌停/公告/相对强度），市场层面的降级保留为观察
    market_veto = [v for v in (r.get("vetoes") or [])
                   if any(k in str(v) for k in ("市场", "中长期"))]
    stock_veto = [v for v in (r.get("vetoes") or [])
                  if v not in market_veto]  # 含跑输指数/跌停/公告：直接放弃
    if stock_veto:
        return None
    # 量比大 + 主力净流出 → 典型派发，直接放弃
    if fund and (fund.get("main_net") or 0) < 0 and (quote.get("vr") or 0) >= 4:
        return None

    # PA 结构：只做描述与否决，不改变买卖点本身
    pa_info: Optional[Dict[str, Any]] = None
    try:
        from sts.strategy import pa_structure as pa

        snap = pa.snapshot(df)
        if snap:
            veto = pa.entry_veto(snap)
            pa_info = {
                "regime": snap.get("regime"),
                "regime_cn": snap.get("regime_cn"),
                "always_in": snap.get("always_in"),
                "always_in_cn": snap.get("always_in_cn"),
                "h_label": snap.get("h_label") or (f"L{snap.get('l')}" if snap.get("l") else ""),
                "patterns": [p.get("cn") for p in (snap.get("patterns") or [])],
                "atr_pct": snap.get("atr_pct"),
                "veto": bool(veto.get("veto")),
                "veto_reasons": veto.get("reasons") or [],
            }
            if pa_veto and veto.get("veto"):
                _log_pa_veto(code, snap, veto)
                return None
    except Exception:  # noqa: BLE001
        pa_info = None

    reasons = [str(x).split("（")[0] for x in (r.get("reasons") or [])][:3]
    bits = []
    if r.get("rs20") is not None:
        bits.append(f"20日相对上证 {r['rs20']:+.1f}pp")
    if quote.get("vr"):
        bits.append(f"量比 {quote['vr']:.1f}")
    if quote.get("pct") is not None:
        bits.append(f"今日 {quote['pct']:+.2f}%")
    reason = "；".join(reasons + bits)

    from sts.data import margin_data as md
    margin = md.describe(code, quote.get("float_mv"), quote.get("amount"))
    position = r.get("position") or 0.0
    if margin.get("available"):
        position = round(position * margin.get("multiplier", 1.0), 3)
    if market_veto:
        position = 0.0  # 市场层否决：只观察，不再给仓位
    industry = {"available": False}
    if quotes:
        try:
            from sts.data import industry_map as im
            industry = im.strength(code, quotes, index_pct)
        except Exception:  # noqa: BLE001
            industry = {"available": False}

    return {
        "code": code, "name": quote.get("name") or code,
        "filter_chain": chain_result.to_dict() if chain_result else None,
        "industry": industry,
        "price": quote.get("price"), "pct": quote.get("pct"),
        "signal": r["signal"], "base_signal": r.get("base_signal"), "score": r["score"],
        "position": position, "stop": r["stop_loss"],
        "margin": margin, "float_mv": quote.get("float_mv"),
        "data_date": data_date,
        "chase_risk": bool(quote.get("pct") and quote["pct"] >= 6.0),
        "bias20": round(bias * 100, 1) if bias is not None else None,
        "retrace": quote.get("retrace"), "vwap": quote.get("vwap"),
        "fund": fund,
        "strength": r.get("strength"), "reason": reason,
        "regime": r.get("regime"),
        "regime_detail": regime_detail,
        "market_veto": market_veto,
        "vetoes": r.get("vetoes") or [],
        "pa": pa_info,
    }


def message_for(pick: Dict[str, Any]) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"【STS 选股】{now}",
        f"{pick['name']}（{pick['code']}）{pick['price']:.2f}　{pick['pct']:+.2f}%",
        f"数据截至：{pick.get('data_date') or '—'}",
        f"信号：{pick['signal']}（评分 {pick['score']:+d}，强度 {pick['strength']}）",
        f"选股原因：{pick['reason']}",
        (f"建议仓位：{pick['position'] * 100:.1f}%（止损 {pick['stop']}）"
         if pick.get("position")
         else ("建议：仅观察（市场层风险未解除，禁止开新仓）"
               if pick.get("market_veto")
               else "建议：观察（市场状态偏弱，暂不开仓）")),
    ]
    mg = pick.get("margin") or {}
    if mg.get("available"):
        name = "自由流通市值" if mg.get("basis") == "free" else "流通市值"
        extra = f"，自由流通比例 {mg['free_ratio'] * 100:.0f}%" if mg.get("free_ratio") else ""
        txt = (f"融资：余额 {mg['balance_yi']:.1f} 亿（占{name} {mg['ratio']}%{extra}）"
               f" · 今日融资买入 {mg['buy_yi']:.1f} 亿")
        if mg.get("delta5") is not None:
            txt += f" · 近5日 {mg['delta5']:+.1f}%"
        lines.append(txt)
        if mg.get("level") in ("high", "mid"):
            lines.append(f"⚠️ {mg['label']}，杠杆资金会放大涨跌，仓位已按 ×{mg['multiplier']} 压缩")
    else:
        lines.append("融资：非两融标的或数据未更新")
    try:
        from sts.data import fund_flow as _ff
        lines.append(_ff.describe(pick.get("fund")))
        if pick.get("fund") and (pick["fund"].get("main_net") or 0) < 0:
            lines.append("⚠️ 主力资金净流出，注意派发风险")
    except Exception:  # noqa: BLE001
        pass
    ind = pick.get("industry") or {}
    if ind.get("available"):
        tag = "共振" if ind.get("resonance") else "孤立脉冲"
        txt = f"行业：{ind['industry']} 今日 {ind['industry_pct']:+.2f}%"
        if ind.get("ret5") is not None:
            tag5 = "共振" if (ind.get("excess5") or 0) >= 0 else "孤立"
            txt += f"｜5日 {ind['ret5']:+.2f}%"
            if ind.get("excess5") is not None:
                txt += f"（超额 {ind['excess5']:+.2f}pp，{tag5}）"
        else:
            txt += f"（上证 {ind['index_pct']:+.2f}%，超额 {ind['excess']:+.2f}pp，{tag}）"
        lines.append(txt)
    shape = []
    if pick.get("retrace") is not None:
        shape.append(f"上影回吐 {pick['retrace'] * 100:.0f}%")
    if pick.get("vwap") and pick.get("price"):
        shape.append(f"现价/均价 {(pick['price'] / pick['vwap'] - 1) * 100:+.1f}%")
    if pick.get("bias20") is not None:
        shape.append(f"偏离MA20 {pick['bias20']:+.1f}%")
    if shape:
        lines.append("形态：" + " | ".join(shape))
    if pick.get("chase_risk"):
        lines.append(f"⚠️ 当日已涨 {pick['pct']:.1f}%，次日追高风险偏高")
    if pick.get("vetoes"):
        lines.append("风险提示：" + "；".join(pick["vetoes"][:2]))
    rd = pick.get("regime_detail") or {}
    _trend_veto = any("中长期" in str(v) for v in (pick.get("market_veto") or []))
    if _trend_veto and rd.get("close") and rd.get("ma60"):
        slope = rd.get("ma20_slope")
        lines.append(
            f"大盘：指数 {rd['close']:.0f} / MA60 {rd['ma60']:.0f}"
            + (f"，MA60 20日斜率 {slope:+.1f}%" if slope is not None else "")
            + f"（截至 {rd.get('as_of') or '—'}）"
        )
    pa = pick.get("pa") or {}
    if pa:
        bits = [f"结构：{pa.get('regime_cn') or pa.get('regime')}",
                f"方向：{pa.get('always_in_cn') or pa.get('always_in')}"]
        if pa.get("h_label"):
            bits.append(f"计数 {pa['h_label']}")
        if pa.get("patterns"):
            bits.append("形态提示：" + "、".join(pa["patterns"]))
        if pa.get("atr_pct") is not None:
            bits.append(f"ATR {pa['atr_pct']:.1f}%")
        lines.append("｜".join(bits))
    lines.append(f"市场状态：{pick.get('regime')}")
    return "\n".join(lines)


def scan_picks(top: int = 8, shortlist: int = 30, limit_universe: Optional[int] = None,
               budget_seconds: float = 60.0,
               exclude_gem: bool = True,
               pa_veto: bool = False,
               chain: Optional[FilterChain] = None,
               report: Optional[Dict[str, Any]] = None,
               exclude_codes: Optional[Iterable[str]] = None,
               overheat_pct: float = 6.0) -> List[Dict[str, Any]]:
    """扫描并返回入选标的。

    ``chain`` 不传时按 ``data/filter_chain.json`` 构建（默认启用基本面/技术面关卡）；
    传入 ``report`` 字典时，会把漏斗统计与各关卡拦截情况写回该字典，便于监控日志落盘。
    ``exclude_codes`` 里的代码（持仓/自选）不参与精选，避免占用推送名额；
    ``overheat_pct`` 以上的标的排在最后，作为「已拉升，等回踩」而不是可买精选。
    """
    chain = chain if chain is not None else FilterChain.from_config()
    exclude = {str(c).zfill(6) for c in (exclude_codes or []) if str(c).strip()}
    universe = load_universe(limit=limit_universe, exclude_gem=exclude_gem)
    codes = [u["code"] for u in universe]
    quotes = fetch_quotes(codes)
    candidates = screen(quotes, top=shortlist, exclude=exclude)
    # 先分析未过热的（可买的），过热票只在还有预算时看，避免 30 个名额被高涨幅票吃光。
    candidates.sort(key=lambda c: bool((c.get("pct") or 0.0) >= overheat_pct))
    picks = []
    analyzed = 0
    deadline = time.time() + budget_seconds
    idx_pct = _index_pct()
    from sts.data import fund_flow as _ff
    for c in candidates:
        if time.time() > deadline:
            break
        try:
            fund = _ff.fetch(c["code"])
        except Exception:  # noqa: BLE001
            fund = None
        analyzed += 1
        p = analyze(c["code"], c, quotes=quotes, index_pct=idx_pct, fund=fund,
                    pa_veto=pa_veto, chain=chain)
        if p:
            picks.append(p)

    # 可买的（未过热）排前面，同档再按信号强度；过热票排在最后，只做提示。
    picks.sort(
        key=lambda p: (
            (p.get("pct") or 0.0) < overheat_pct,
            p["signal"] == "买点信号",
            p["score"],
            p["strength"] or 0,
        ),
        reverse=True,
    )
    result = picks[:top]
    if report is not None:
        report.clear()
        report.update({
            "universe": len(universe), "quoted": len(quotes),
            "shortlist": len(candidates), "analyzed": analyzed,
            "qualified": len(picks), "selected": len(result),
            "exclude_codes": len(exclude), "overheat_pct": overheat_pct,
        })
        report.update(chain.stats())
    try:
        LATEST_PICKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        LATEST_PICKS_FILE.write_text(json.dumps({
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "keywords": "全市场精选（沪深，不含科创）",
            "stats": report or {},
            "picks": result,
        }, ensure_ascii=False, default=str), "utf-8")
    except Exception:  # noqa: BLE001 - 落盘失败不影响扫描
        pass
    return result


if __name__ == "__main__":
    import sys

    t0 = time.time()
    stats: Dict[str, Any] = {}
    picks = scan_picks(top=5, report=stats)
    print(f"扫描耗时 {time.time() - t0:.1f}s，入选 {len(picks)} 只")
    for key, stat in (stats.get("counts") or {}).items():
        print(f"  [{key}] 检查 {stat['checked']} / 通过 {stat['passed']} / "
              f"拦截 {stat['blocked']} / 数据不足 {stat['skipped']}")
    print()
    for p in picks:
        print(message_for(p))
        print("-" * 40)
