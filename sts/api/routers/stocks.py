"""个股列表 / 自选 / 迷你图数据。

- ``/stocks/batch``：一次取多只标的的报价（S7 自选列表、持仓表行情列）；
- ``/watchlist``：自选标的（股票 + 场内/场外基金），按类型过滤。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from sts.api.cache import cached
from sts.api.serializers import clean, num

router = APIRouter(tags=["stocks"])

QUOTE_TTL = 30
FUND_TYPE = "场外基金"


@router.get("/stocks/batch")
def batch_quotes(codes: str = Query(..., description="逗号分隔的代码")) -> dict[str, Any]:
    """批量报价：腾讯批量接口一次拿全，避免 N 次请求。"""
    from sts.strategy.scanner import fetch_quotes

    wanted = [c.strip() for c in codes.split(",") if c.strip()]
    if not wanted:
        return {"items": []}

    def _load() -> dict[str, Any]:
        return fetch_quotes(wanted)

    quotes = cached(f"batch:{','.join(sorted(wanted))}", QUOTE_TTL, _load) or {}
    items = []
    for code in wanted:
        q = quotes.get(code) or {}
        items.append(clean({
            "code": code,
            "name": q.get("name") or code,
            "price": num(q.get("price")),
            "pct": num(q.get("pct")),
            "change": num(q.get("change")),
            "open": num(q.get("open")),
            "high": num(q.get("high")),
            "low": num(q.get("low")),
            "prev_close": num(q.get("prev_close")),
            "volume": num(q.get("volume")),
            "amount": num(q.get("amount")),
            "turnover": num(q.get("turnover")),
            "volume_ratio": num(q.get("vr")),
            "float_mv": num(q.get("float_mv")),
            "ok": bool(q),
        }))
    return {"items": items}


@router.get("/stocks/search")
def search_stocks(q: str = Query("", min_length=0), limit: int = Query(12, ge=1, le=50)) -> dict[str, Any]:
    """代码 / 名称 / 拼音搜索（侧栏搜索框与自选添加）。"""
    from sts.data.universe import _stock_search_suggestions

    term = (q or "").strip()
    if not term:
        return {"items": []}
    raw = _stock_search_suggestions(term) or []
    items = []
    for pair in raw[:limit]:
        label, code = (pair[0], pair[1]) if isinstance(pair, (list, tuple)) else (pair, pair)
        items.append({"label": str(label), "code": str(code)})
    return {"items": items}
