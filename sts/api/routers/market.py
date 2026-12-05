"""行情接口：全球指数、A 股大盘、板块、期货、单股详情与 K 线。

对应设计稿 S2（行情 · 大盘）、S3（行情 · 板块）、S5（个股 · 行情）。
所有上游请求都经 :mod:`sts.api.cache` 做 30 秒 TTL 缓存，避免前端多屏同时刷新时
把腾讯/新浪接口打爆（东方财富按 IP 限流，能少请求就少请求）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from sts.api.cache import cached
from sts.api.serializers import clean, num, records

router = APIRouter(tags=["market"])

QUOTE_TTL = 30
HISTORY_TTL = 300


def _global_indices_ttl() -> float:
    """全球指数快照 TTL：按各市场交易时段取最近的过期时间。

    有市场在交易 → 60 秒（每分钟刷新）；全部收盘 / 休市 → 到下一交易日开盘
    （收盘数据保存到下次开盘，不频繁拉取）。手动刷新按钮会强清缓存。
    """
    import time
    try:
        from sts.core.global_calendar import global_status
        nearest = min(float(v["expiry"]) for v in global_status().values())
        return max(1.0, nearest - time.time())
    except Exception:  # noqa: BLE001 - 日历异常时退回短 TTL
        return float(QUOTE_TTL)


# ---------------------------------------------------------------------------
# 全球 / A 股大盘
# ---------------------------------------------------------------------------
@router.get("/market/indices")
def indices(group: str | None = Query(None, description="A股 / 港股 / 美股 / 欧洲 / 亚太")) -> dict[str, Any]:
    """全球主要指数快照 + 涨跌家数统计（S2 指数卡与广度条）。

    缓存过期按各市场交易时段计算：交易时段 60 秒；全部收盘后保存到下一开盘。
    """
    from sts.data.global_market import board_breadth, load_indices

    rows = cached("indices", _global_indices_ttl(), load_indices) or []
    if group:
        rows = [r for r in rows if str(r.get("group")) == group]
    stat = board_breadth(rows)
    return clean({
        "rows": rows,
        "breadth": stat,
        "asof": rows[0].get("asof") if rows else "",
    })


@router.get("/market/boards")
def boards(
    limit: int = Query(60, ge=1, le=200),
    kind: str = Query("industry", description="industry 行业 / concept 概念（概念不可用时降级为行业）"),
    with_flow: bool = Query(False, description="是否合并板块主力净流入（失败则 flow_available=false）"),
) -> dict[str, Any]:
    """A 股板块涨跌（S3 热力图 + 涨跌榜）。默认行为与改造前一致。"""
    from sts.services.market_views import boards_failed, boards_view

    view = cached(
        f"market:boards:{kind}:{int(with_flow)}",
        QUOTE_TTL,
        lambda: boards_view(kind, with_flow),
        failed=boards_failed,
        fail_ttl=10,
    )
    ranked = list(view["all"])
    return clean({
        "rows": ranked[:limit],
        "all": ranked,
        "source": view["source"],
        "asof": view["asof"],
        "note": view["note"],
        "breadth": view["breadth"],
        "kind": view["kind"],
        "requested_kind": view["requested_kind"],
        "flow_available": view["flow_available"],
    })


@router.get("/market/temperature")
def temperature() -> dict[str, Any]:
    """市场温度条（RQ-01）：涨跌家数 / 涨跌停 / 两市成交额 / 北向 / 主力。逐项降级。"""
    from sts.services.market_views import temperature_all_unavailable, temperature_view

    view = cached(
        "market:temperature",
        QUOTE_TTL,
        temperature_view,
        failed=temperature_all_unavailable,
        fail_ttl=10,
    )
    return clean(view)


@router.get("/market/sentiment")
def sentiment() -> dict[str, Any]:
    """涨停 / 连板复盘（RQ-03）：整卡降级，失败时 status=unavailable。"""
    from sts.services.market_views import sentiment_unavailable, sentiment_view

    view = cached(
        "market:sentiment",
        QUOTE_TTL,
        sentiment_view,
        failed=sentiment_unavailable,
        fail_ttl=10,
    )
    return clean(view)


@router.get("/market/index-history")
def index_history(
    code: str = Query(..., pattern=r"^(sh|sz)\d{6}$", description="指数代码，如 sh000001"),
    days: int = Query(250, ge=30, le=1200),
) -> dict[str, Any]:
    """指数日K（RQ-02）：腾讯日线 + 指标（MA/MACD/RSI 等），与个股日K 同一结构。"""
    from sts.core.indicators import calculate_indicators
    from sts.data.index_bars import fetch_daily
    from sts.data.market import _normalize_history

    def _load() -> dict[str, Any]:
        bars = fetch_daily(code, days)
        if not bars:
            return {"source": "腾讯", "bars": []}
        frame = pd.DataFrame(bars)
        frame["成交额"] = float("nan")  # 腾讯日线不含成交额，留空而非写 0
        frame["涨跌幅"] = frame["收盘"].pct_change().mul(100).fillna(0.0)
        frame = calculate_indicators(_normalize_history(frame))
        frame = frame.tail(days)
        frame["日期"] = frame["日期"].astype(str)
        return {"source": "腾讯", "bars": records(frame)}

    return clean(cached(f"market:index-history:{code}:{days}", HISTORY_TTL, _load))


@router.get("/market/index-intraday")
def index_intraday(code: str = Query(..., pattern=r"^(sh|sz)\d{6}$")) -> dict[str, Any]:
    """指数分时（RQ-02）：当日分钟价 + 昨收，结构与个股分时一致。"""
    from datetime import date as _date

    from sts.data.index_bars import fetch_daily, fetch_minute, previous_close

    def _load() -> dict[str, Any]:
        rows = fetch_minute(code)
        bars = fetch_daily(code, 3)
        today = _date.today().strftime("%Y-%m-%d")
        return {
            "rows": rows,
            "prev_close": previous_close(bars, today),
            "source": "腾讯",
        }

    return clean(cached(f"market:index-intraday:{code}", QUOTE_TTL, _load))


@router.get("/market/commodities")
def commodities(group: str | None = None) -> dict[str, Any]:
    """期货与大宗商品（S2 期货页签）。"""
    from sts.data.global_market import board_breadth, load_commodities

    rows = cached("commodities", QUOTE_TTL, load_commodities) or []
    if group:
        rows = [r for r in rows if str(r.get("group")) == group]
    return clean({"rows": rows, "breadth": board_breadth(rows)})


@router.get("/market/overview")
def overview() -> dict[str, Any]:
    """一次取齐大盘页需要的三块数据，减少前端并发请求数。"""
    from sts.data.global_market import board_breadth, load_commodities, load_indices, load_industry_boards

    indices_rows = cached("indices", QUOTE_TTL, load_indices) or []
    board_result = cached("boards", QUOTE_TTL, load_industry_boards)
    board_rows = list(getattr(board_result, "rows", []) or [])
    commodity_rows = cached("commodities", QUOTE_TTL, load_commodities) or []

    a_rows = [r for r in indices_rows if r.get("group") == "A股"]
    return clean({
        "indices": indices_rows,
        "a_indices": a_rows,
        "indices_breadth": board_breadth(a_rows or indices_rows),
        "boards": sorted(board_rows, key=lambda r: num(r.get("pct")) or 0.0, reverse=True),
        "boards_source": getattr(board_result, "source", ""),
        "boards_breadth": board_breadth(board_rows),
        "commodities": commodity_rows,
        "commodities_breadth": board_breadth(commodity_rows),
    })


@router.get("/market/index-trend")
def index_trend(
    codes: str = Query(..., description="逗号分隔的指数代码，如 sh000001,sz399001"),
    days: int = Query(20, ge=5, le=60),
) -> dict[str, Any]:
    """指数卡迷你走势（S2 R1）：每个代码返回最近 ``days`` 个交易日收盘价。"""
    from sts.data.global_market import load_index_trend

    wanted = [code.strip() for code in codes.split(",") if code.strip()][:24]
    trends = {
        code: cached(
            f"index-trend:{code}:{days}",
            HISTORY_TTL,
            lambda target=code: load_index_trend(target, days),
            failed=lambda value: not value,  # 空结果短缓存，限流恢复后尽快重试
            fail_ttl=30,
        ) or []
        for code in wanted
    }
    return clean({"trends": trends, "days": days, "source": "腾讯 / 新浪（自动降级）"})


@router.get("/market/commodity-trend")
def commodity_trend(
    codes: str = Query(..., description="逗号分隔的商品代码，如 nf_AU0,hf_GC"),
    days: int = Query(20, ge=5, le=60),
) -> dict[str, Any]:
    """期货卡迷你走势（S2 R5）：每个代码返回最近 ``days`` 个交易日收盘价。"""
    from sts.data.global_market import load_commodity_trend

    wanted = [code.strip() for code in codes.split(",") if code.strip()][:24]
    trends = {
        code: cached(
            f"commodity-trend:{code}:{days}",
            HISTORY_TTL,
            lambda target=code: load_commodity_trend(target, days),
        ) or []
        for code in wanted
    }
    return clean({"trends": trends, "days": days, "source": "新浪"})


# ---------------------------------------------------------------------------
# 单股
# ---------------------------------------------------------------------------
@router.get("/stocks/{symbol}/quote")
def quote(symbol: str) -> dict[str, Any]:
    """实时报价条（S5 顶部）：最新价、涨跌、量比、换手、市值。"""
    from sts.data.market import _fetch_quote

    payload = cached(f"quote:{symbol}", QUOTE_TTL, lambda: _fetch_quote(symbol))
    data = dict((payload or {}).get("data") or {})
    return clean({
        "symbol": symbol,
        "ok": bool((payload or {}).get("ok")),
        "source": (payload or {}).get("source", ""),
        "error": (payload or {}).get("error", ""),
        "quote": data,
        "name": data.get("名称") or symbol,
        "price": data.get("最新"),
        "change": data.get("涨跌"),
        "pct": data.get("涨幅"),
        "open": data.get("今开"),
        "high": data.get("最高"),
        "low": data.get("最低"),
        "prev_close": data.get("昨收"),
        "volume": data.get("总手"),
        "amount": data.get("金额"),
        "turnover": data.get("换手"),
        "volume_ratio": data.get("量比"),
        "pe": data.get("市盈率"),
        "total_mv": data.get("总市值"),
        "float_mv": data.get("流通市值"),
    })


@router.get("/stocks/{symbol}/history")
def history(
    symbol: str,
    lookback: int = Query(250, ge=30, le=1200),
    adjust: str = Query("qfq", description="qfq / hfq / ''（不复权）"),
    kind: str = Query("daily"),
) -> dict[str, Any]:
    """日线 + 指标（MA/MACD/RSI/ATR/九转），供前端自绘 K 线。"""
    from sts.core.indicators import calculate_indicators
    from sts.data.market import _fetch_history, _normalize_history

    def _load() -> dict[str, Any]:
        today = date.today()
        start = (today - timedelta(days=int(lookback * 2.2) + 45)).strftime("%Y%m%d")
        payload = _fetch_history(symbol, start, today.strftime("%Y%m%d"), adjust, kind=kind)
        if not payload.get("ok") or payload.get("data") is None or payload["data"].empty:
            raise HTTPException(status_code=502, detail=payload.get("error") or "历史行情不可用")
        frame = calculate_indicators(_normalize_history(payload["data"]))
        frame = frame.tail(lookback)
        frame["日期"] = frame["日期"].astype(str)
        return {
            "source": payload.get("source", ""),
            "bars": records(frame),
        }

    return clean(cached(f"history:{symbol}:{lookback}:{adjust}:{kind}", HISTORY_TTL, _load))


@router.get("/stocks/{symbol}/intraday")
def intraday(symbol: str, days: int = Query(1, ge=1, le=5)) -> dict[str, Any]:
    """分时（S5 分时图 / 自选迷你图）。"""
    from sts.data.market import _fetch_intraday_cached

    def _load() -> dict[str, Any]:
        frame = _fetch_intraday_cached(symbol, days)
        if frame is None or len(frame) == 0:
            return {"rows": []}
        frame = frame.copy()
        frame["时间"] = frame["时间"].astype(str)
        return {"rows": records(frame)}

    return clean(cached(f"intraday:{symbol}:{days}", QUOTE_TTL, _load))


@router.get("/stocks/{symbol}/detail")
def detail(
    symbol: str,
    lookback: int = Query(250, ge=60, le=1200),
    adjust: str = Query("qfq"),
) -> dict[str, Any]:
    """S5 一次性数据：盘面 metrics + 历史 + 分时 + 资料。

    内部复用 ``load_market_data``，与 Streamlit 个股页完全同一套口径
    （实时快照缺失时回退最新日线、指标同样由 ``calculate_indicators`` 计算）。
    """
    from sts.data.market import _fetch_intraday_cached
    from sts.services.market import load_market_data

    def _load() -> dict[str, Any]:
        metrics, frame, warnings = load_market_data(symbol, lookback, adjust)
        hist = frame.copy()
        hist["日期"] = hist["日期"].astype(str)
        try:
            intra = _fetch_intraday_cached(symbol, 1)
        except Exception:  # noqa: BLE001 - 分时失败不影响主图
            intra = None
        if intra is not None and len(intra):
            intra = intra.copy()
            intra["时间"] = intra["时间"].astype(str)
            intra_rows = records(intra)
        else:
            intra_rows = []
        # 分时副图「大单净量」用：东财分钟级资金流，取不到就返回 None，前端显示不可用。
        try:
            from sts.data.market import _fetch_intraday_fund_flow

            flow = _fetch_intraday_fund_flow(symbol)
        except Exception:  # noqa: BLE001 - 资金流失败不影响主图
            flow = None
        flow_payload = None
        if flow and flow.get("series") is not None:
            series = flow["series"].copy()
            series["时间"] = series["时间"].astype(str)
            flow_payload = {
                "time": flow.get("time"),
                "main": flow.get("main"),
                "large": flow.get("large"),
                "super_large": flow.get("super_large"),
                "large_total": flow.get("large_total"),
                "rows": records(series[["时间", "大单", "超大单", "主力"]]),
            }
        return {
            "metrics": metrics,
            "warnings": warnings,
            "bars": records(hist),
            "intraday": intra_rows,
            "flow": flow_payload,
        }

    return clean(cached(f"detail:{symbol}:{lookback}:{adjust}", QUOTE_TTL, _load))


def _local_position(symbol: str) -> dict[str, Any] | None:
    """本地账本里这一只是否有持仓；有就返回数量 / 成本，供诊断给出持仓视角。"""
    try:
        from sts.data.portfolio_store import load_portfolio

        frame, _meta = load_portfolio()
        if frame is None or len(frame) == 0:
            return None
        code = str(symbol).strip().zfill(6)
        hit = frame[frame["代码"].astype(str).str.zfill(6) == code]
        if hit.empty:
            return None
        row = hit.iloc[0]
        qty = float(row.get("持仓数量") or 0)
        cost = float(row.get("成本价") or 0)
        if qty <= 0 or cost <= 0:
            return None
        return {"quantity": qty, "cost": cost, "name": str(row.get("名称") or "")}
    except Exception:  # noqa: BLE001 - 账本异常不能让诊断 500
        return None


def _ai_engine_label(source: str, llm: Any) -> str:
    if source == "local_fallback":
        return "本地规则（大模型降级）"
    if source == "local" or llm is None:
        return "本地规则引擎"
    return "大模型"


@router.post("/stocks/{symbol}/ai")
def ai_diagnose(symbol: str, use_llm: bool = True, force: bool = False) -> dict[str, Any]:
    """单股 AI 技术面诊断（结构化两阶段）。

    有 API Key 走大模型；没有则降级为本地规则引擎 —— 与 Streamlit 版同一套
    ``ai_diagnosis.run_two_stage``，保证新界面不会因为没配 Key 就没有报告。

    ``use_llm`` 必须进缓存键：页面进站会先用 ``use_llm=false`` 算本地规则，
    若两者共用一个键，用户点「AI 诊断」拿到的其实是刚才那份本地结果。
    ``force=true`` 让「重新生成」绕过缓存，真的再调一次模型。
    """
    from sts.services import ai_diagnosis as ai_diag
    from sts.services import llm_router
    from sts.services.app_settings import effective_ai_config
    from sts.services.market import load_market_data
    from sts.strategy import pa_structure as pa

    position = _local_position(symbol)
    fingerprint = f"{position['quantity']:.2f}:{position['cost']:.3f}" if position else "0"

    def _load() -> dict[str, Any]:
        _metrics, frame, warnings = load_market_data(symbol, 250, "qfq")
        if frame is None or len(frame) == 0:
            raise HTTPException(status_code=502, detail="日线不可用，无法诊断")
        snap = pa.snapshot(frame, symbol=symbol)
        llm = None
        model = ""
        if use_llm:
            try:
                cfg = effective_ai_config()
                model = str(cfg.get("model") or "")
                if cfg.get("api_key"):
                    llm = llm_router.build_router(cfg["base_url"], cfg["api_key"], cfg["model"])
            except Exception:  # noqa: BLE001 - 配置缺失就退回本地引擎
                llm = None
        res = ai_diag.run_two_stage(
            snap, llm=llm, symbol=symbol, df=frame, audit=False, position=position
        )
        diagnosis = res.get("diagnosis") or {}
        source = str(diagnosis.get("_source") or ("local" if llm is None else "llm"))
        return {
            "symbol": symbol,
            "engine": _ai_engine_label(source, llm),
            "source": source,
            "model": model if llm is not None else "",
            "fallback_reason": list(diagnosis.get("_fallback_reason") or [])[:4],
            "markdown": res.get("markdown", ""),
            "decision": res.get("decision") or {},
            "elapsed": res.get("elapsed"),
            "warnings": warnings,
            "position": position,
        }

    key = f"ai:{symbol}:{'llm' if use_llm else 'local'}:{fingerprint}"
    if force:
        from sts.api.cache import invalidate

        invalidate(key)
    return clean(cached(key, 120, _load))


@router.get("/stocks/{symbol}/signal")
def signal(symbol: str) -> dict[str, Any]:
    """v2 信号（买点/卖点/评分/仓位/止损），S5 信号卡与 S4 榜单共用。"""
    from sts.strategy.daily import evaluate_trade_signal
    from sts.strategy import signal_engine as se
    from sts.core.indicators import calculate_indicators
    from sts.data.market import _fetch_history, _normalize_history

    def _load() -> dict[str, Any]:
        today = date.today()
        payload = _fetch_history(
            symbol,
            (today - timedelta(days=420)).strftime("%Y%m%d"),
            today.strftime("%Y%m%d"),
            "qfq",
        )
        if not payload.get("ok") or payload.get("data") is None or payload["data"].empty:
            raise HTTPException(status_code=502, detail="日线不可用，无法计算信号")
        frame = calculate_indicators(_normalize_history(payload["data"]))
        try:
            regime = se.index_regime() or {}
        except Exception:  # noqa: BLE001
            regime = {}
        result = se.evaluate(
            frame, len(frame) - 1, code=symbol, base_fn=evaluate_trade_signal, regime=regime
        )
        return {"symbol": symbol, "signal": result}

    return clean(cached(f"signal:{symbol}", HISTORY_TTL, _load))


@router.post("/market/refresh")
def refresh() -> dict[str, Any]:
    """页头「刷新」：清掉接口层缓存，下一次请求重新拉上游。"""
    from sts.api.cache import invalidate

    invalidate()
    return {"ok": True, "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
