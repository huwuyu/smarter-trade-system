"""选股与风控榜单接口（S4 行情 · 个股：红榜 / 黑榜 / 蓄势池）。

排序与判定规则与 Streamlit 版**完全一致**（同一套 v2 信号 + 同一套黑榜分档），
避免两套界面给出不同结论：
- 红榜：读 ``data/cache/latest_picks.json``（监控每轮写入），也可手动触发扫描；
- 黑榜：对当前持仓逐只跑 v2，按「卖点/个股否决/跌破防守位 → 偏空/接近防守位 → 继续持有」分档；
- 大盘层面的 risk_off 单独返回，不当成每只票的卖点。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from sts.api.serializers import clean, num, records
from sts.paths import DATA_DIR

router = APIRouter(tags=["screener"])

LATEST_PICKS_FILE = DATA_DIR / "cache" / "latest_picks.json"

_RANK_LABEL = {0: "需处理", 1: "需观察", 2: "继续持有", 3: "数据缺失"}


# ---------------------------------------------------------------------------
# 红榜
# ---------------------------------------------------------------------------
@router.get("/screener/picks")
def picks() -> dict[str, Any]:
    """最新一次全市场扫描结果（监控进程或手动扫描写入）。"""
    if not LATEST_PICKS_FILE.exists():
        return clean({"picks": [], "generated_at": "", "stats": {}, "keywords": ""})
    try:
        payload = json.loads(LATEST_PICKS_FILE.read_text("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return clean({"picks": [], "generated_at": "", "error": str(exc)})

    rows = []
    for rank, pick in enumerate(payload.get("picks") or [], start=1):
        industry = pick.get("industry") or {}
        position = num(pick.get("position")) or 0.0
        market_veto = bool(pick.get("market_veto"))
        action = "仅观察" if market_veto else ("可小仓" if position > 0 else "等回踩")
        rows.append(clean({
            "rank": rank,
            "code": str(pick.get("code") or "").zfill(6),
            "name": pick.get("name") or pick.get("code"),
            "price": num(pick.get("price")),
            "pct": num(pick.get("pct")),
            "score": int(pick.get("score") or 0),
            "signal": pick.get("signal") or "—",
            "position": round(position * 100, 1),
            "stop": num(pick.get("stop")),
            "action": action,
            "reason": pick.get("reason") or "",
            "strength": num(pick.get("strength")),
            "regime": pick.get("regime"),
            "market_veto": market_veto,
            "vetoes": pick.get("vetoes") or [],
            "industry": industry if industry.get("available") else None,
            "chase_risk": bool(pick.get("chase_risk")),
            "bias20": num(pick.get("bias20")),
            "data_date": pick.get("data_date"),
            "pa": pick.get("pa"),
        }))
    return clean({
        "picks": rows,
        "generated_at": payload.get("generated_at") or "",
        "stats": payload.get("stats") or {},
        "keywords": payload.get("keywords") or "",
    })


class ScanPayload(BaseModel):
    top: int = Field(8, ge=1, le=50)
    shortlist: int = Field(18, ge=1, le=100)
    budget_seconds: float = Field(90.0, gt=0, le=600)


@router.post("/screener/picks/scan")
def scan(payload: ScanPayload | None = None) -> dict[str, Any]:
    """手动扫一次全市场（30–90 秒），结果同时落盘给监控进程复用。"""
    from sts.strategy import scanner as mkt_scanner

    body = payload or ScanPayload()
    report: dict[str, Any] = {}
    rows = mkt_scanner.scan_picks(
        top=body.top,
        shortlist=body.shortlist,
        budget_seconds=body.budget_seconds,
        report=report,
    )
    return clean({
        "ok": True,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "stats": report,
        "picks": rows,
    })


# ---------------------------------------------------------------------------
# 黑榜
# ---------------------------------------------------------------------------
def _is_market_reason(text: str) -> bool:
    if "跑输" in text:  # 相对强度属个股问题
        return False
    return any(k in text for k in ("市场", "中长期下降", "情绪极差", "家，涨停", "家、涨停"))


def _split_vetoes(scan: dict[str, Any]) -> tuple[str, str]:
    stock: list[str] = []
    market: list[str] = []
    for part in str(scan.get("否决") or "").split("；"):
        part = part.strip()
        if not part:
            continue
        (market if _is_market_reason(part) else stock).append(part)
    return "；".join(stock), "；".join(market)


def _sell_rank(scan: dict[str, Any], stock_veto: str = "") -> int:
    if scan.get("错误"):
        return 3
    sig = str(scan.get("本地信号") or "")
    dist = num(scan.get("距止损%"))
    if sig == "卖点信号" or stock_veto:
        return 0
    if dist is not None and dist <= 0:
        return 0
    if (dist is not None and dist <= 3.0) or sig == "偏空观察":
        return 1
    return 2


def _sell_advice(rank: int, scan: dict[str, Any]) -> str:
    if rank == 3:
        return "数据缺失，先补行情再判断"
    if rank == 0:
        dist = num(scan.get("距止损%"))
        if dist is not None and dist <= 0:
            return "已跌破防守位，减仓/清仓"
        if scan.get("否决"):
            return "触发个股风控否决，减仓/清仓"
        return "卖点信号，减仓/清仓"
    if rank == 1:
        dist = num(scan.get("距止损%"))
        return f"接近防守位（{dist:.1f}%），设好止损" if dist is not None else "偏空，注意防守"
    return "持有，跌破防守位再处理"


@router.get("/screener/risks")
def risks(only_action: bool = Query(False, description="只看需要处理的")) -> dict[str, Any]:
    """黑榜：对当前持仓跑 v2 风控并分档。"""
    from sts.data.portfolio_store import load_portfolio
    from sts.services.market import load_market_data
    from sts.strategy.daily import build_signals

    frame, _meta = load_portfolio()
    if frame is None or frame.empty:
        return clean({"rows": [], "counts": {}, "market_notes": [], "scanned": 0})

    import pandas as pd

    qty_series = pd.to_numeric(frame["持仓数量"], errors="coerce")
    watched = frame["自选"].fillna(False).astype(bool)
    holdings = frame[(~watched) & (qty_series > 0)].copy()
    if holdings.empty:
        return clean({"rows": [], "counts": {}, "market_notes": [], "scanned": 0})

    rows: list[dict[str, Any]] = []
    market_notes: set[str] = set()
    for _, row in holdings.iterrows():
        code = str(row.get("代码") or "").zfill(6)
        scan: dict[str, Any] = {}
        try:
            metrics, _bars, _warnings = load_market_data(code, 60, "qfq")
            signals = build_signals(metrics)
            v2 = metrics.get("v2") or {}
            price = num(metrics.get("price"))
            defensive = num(v2.get("defensive_stop"))
            scan = {
                "名称": metrics.get("name"),
                "最新价": price,
                "今日涨跌": num(metrics.get("change_pct")),
                "本地信号": v2.get("signal") or "—",
                "防守止损": defensive,
                "距止损%": round((price - defensive) / price * 100, 1)
                if defensive and price else None,
                "否决": "；".join(v2.get("vetoes") or []),
                "技术信号": " · ".join(s[0] for s in signals[:3]),
                "错误": "",
            }
        except Exception as exc:  # noqa: BLE001
            scan = {"名称": code, "本地信号": "—", "错误": f"{exc.__class__.__name__}: {str(exc)[:60]}"}

        stock_veto, market_veto = _split_vetoes(scan)
        if market_veto:
            market_notes.add(market_veto)
        rank = _sell_rank(scan, stock_veto)
        rows.append(clean({
            "rank": rank,
            "label": _RANK_LABEL.get(rank, "未知"),
            "code": code,
            "name": scan.get("名称") or row.get("名称") or code,
            "price": num(scan.get("最新价")) or num(row.get("现价")),
            "pct": num(scan.get("今日涨跌")),
            "cost": num(row.get("成本价")),
            "pnl_pct": num(row.get("盈亏比例")),
            "quantity": num(row.get("持仓数量")),
            "signal": scan.get("本地信号") or "—",
            "defensive_stop": num(scan.get("防守止损")),
            "distance_pct": num(scan.get("距止损%")),
            "advice": _sell_advice(rank, scan),
            "reason": stock_veto or market_veto or scan.get("技术信号") or "",
            "error": scan.get("错误") or "",
        }))

    rows.sort(key=lambda r: (
        r["rank"],
        r["distance_pct"] if r["distance_pct"] is not None else 99,
        r["pnl_pct"] if r["pnl_pct"] is not None else 0,
    ))
    counts = {str(rank): sum(1 for r in rows if r["rank"] == rank) for rank in (0, 1, 2, 3)}
    display = [r for r in rows if r["rank"] <= 1] if only_action else rows
    return clean({
        "rows": display,
        "all_rows": rows,
        "counts": counts,
        "market_notes": sorted(market_notes),
        "scanned": len(holdings),
    })


# ---------------------------------------------------------------------------
# 蓄势池
# ---------------------------------------------------------------------------
@router.get("/screener/coil")
def coil() -> dict[str, Any]:
    """盘前蓄势观察池（起爆规则的观察名单）。"""
    from sts.strategy import ignition as coil_engine

    try:
        pool = coil_engine.load_pool()
    except Exception as exc:  # noqa: BLE001
        return clean({"rows": [], "error": str(exc)})
    rows = (pool or {}).get("items") or []
    return clean({
        "rows": rows,
        "generated_at": (pool or {}).get("generated_at") or (pool or {}).get("as_of") or "",
        "count": len(rows),
        "scanned": (pool or {}).get("scanned"),
        "missing": (pool or {}).get("missing"),
        "total": (pool or {}).get("total"),
    })
