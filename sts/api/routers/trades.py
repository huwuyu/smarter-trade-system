"""交易接口：记账、流水、汇总、批量、分析（S8 / S9 / S10）。

所有写操作都走 :class:`sts.services.trades.TradeBook`，与 Streamlit 版共用同一个账本；
批量记账用 ``record_many`` 的「先试算再替换」语义，任一行失败整批不落账。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from sts.api.serializers import clean, num, records

router = APIRouter(tags=["trades"])

PERIODS = {"all": "全部", "30d": "近30天", "90d": "近90天", "ytd": "今年"}


def _book():
    from sts.services.trades import TradeBook

    return TradeBook()


# ---------------------------------------------------------------------------
# 读：流水与统计
# ---------------------------------------------------------------------------
@router.get("/trades")
def list_trades(
    start: str | None = None,
    end: str | None = None,
    code: str = "",
    side: str = "",
    period: str = Query("all", description="all / 30d / 90d / ytd"),
    limit: int = Query(500, ge=1, le=5000),
) -> dict[str, Any]:
    """流水列表（S8 筛选 + 汇总条）。``period`` 与显式起止日期二选一。"""
    from sts.services.trade_analytics import period_filter, summarize

    book = _book()
    frame = book.history(start=start, end=end, code=code, side=side)
    if period and period != "all":
        if period not in PERIODS:
            raise HTTPException(status_code=422, detail=f"period 只能是 {list(PERIODS)}")
        frame = period_filter(frame, period)

    stats = summarize(frame)
    total = len(frame)
    rows = frame.head(limit).copy()
    if "日期" in rows.columns:
        rows["日期"] = rows["日期"].astype(str)
    return clean({
        "rows": records(rows),
        "stats": stats,
        "total": total,
        "truncated": total > len(rows),
    })


@router.get("/trades/summary")
def summary_by() -> dict[str, Any]:
    """按股票 / 按月汇总（S8 底部分组表）。"""
    from sts.services.trades import by_code, by_month

    book = _book()
    frame = book.history()
    return clean({
        "by_code": records(by_code(frame)),
        "by_month": records(by_month(frame)),
    })


@router.get("/trades/analysis")
def analysis(
    period: str = Query("all", description="all / 30d / 90d / ytd"),
    year: int | None = None,
    month: int | None = None,
) -> dict[str, Any]:
    """S10 交易分析：10 个 KPI + 权益曲线 + 月度收益 + 盈亏日历 + FIFO。"""
    from sts.data.portfolio_store import load_portfolio, portfolio_summary
    from sts.services import trade_analytics as ta
    from sts.services.trades import by_code as trades_by_code, by_month as trades_by_month

    book = _book()
    trades = book.history()
    if period and period != "all":
        if period not in PERIODS:
            raise HTTPException(status_code=422, detail=f"period 只能是 {list(PERIODS)}")
        trades = ta.period_filter(trades, period)

    frame, meta = load_portfolio()
    portfolio = portfolio_summary(frame, meta)

    metrics = ta.metrics(
        trades,
        total_assets=portfolio.get("total_assets"),
        floating_pnl=portfolio.get("floating_pnl"),
    )
    curve = metrics.pop("equity_curve", None)
    closed = ta.closed_trades(trades)
    # 日历按「卖出流水」聚合（含日期列），FIFO 明细是另一张表，列名不同（买入日/卖出日）。
    sell_rows = ta.sells(ta.enrich(trades))
    today = date.today()
    calendar_year = year or today.year
    calendar_month = month or today.month

    curve_rows = records(curve) if curve is not None and len(curve) else []
    monthly = records(trades_by_month(trades))

    return clean({
        "period": period,
        "metrics": metrics,
        "equity_curve": curve_rows,
        "monthly": monthly,
        "calendar": {
            "year": calendar_year,
            "month": calendar_month,
            "weeks": ta.calendar_matrix(sell_rows, calendar_year, calendar_month),
        },
        "closed_summary": ta.closed_summary(closed),
        "closed": records(closed),
        "by_code": records(trades_by_code(trades)),
        "recent": records(trades.head(10).assign(日期=lambda d: d["日期"].astype(str))),
    })


# ---------------------------------------------------------------------------
# 写：单笔记账
# ---------------------------------------------------------------------------
class TradePayload(BaseModel):
    code: str
    side: Literal["买入", "卖出"] | str
    price: float = Field(..., gt=0)
    quantity: float = Field(..., gt=0)
    name: str = ""
    date: str | None = None
    time: str | None = None
    fee: float = Field(0.0, ge=0)
    note: str = ""


@router.post("/trades")
def record_trade(payload: TradePayload) -> dict[str, Any]:
    """记一笔：更新持仓/成本/可用/现金，并追加流水。"""
    book = _book()
    result = book.record(
        payload.code,
        payload.side,
        payload.price,
        payload.quantity,
        name=payload.name,
        trade_date=payload.date,
        trade_time=payload.time,
        fee=payload.fee,
        note=payload.note,
    )
    return clean({"ok": True, "trade": result})


class TradeKeyPayload(BaseModel):
    """一条流水的稳定标识（与导入去重口径一致）。"""

    date: str
    code: str
    side: str
    price: float
    quantity: float


@router.delete("/trades")
def delete_trade_by_key(payload: TradeKeyPayload) -> dict[str, Any]:
    """按「日期+代码+方向+价格+数量」删除一条流水。

    为什么不用行号：``GET /trades`` 返回的是按日期**倒序**排过的列表，
    而行号是排序后的位置；把它当成文件原始索引会删错行（删掉最后一条而不是选中的那条）。
    这里用与导入去重同一套五元组 key，位置无关。
    """
    from sts.data.portfolio_store import load_trade_log
    from sts.services.importers import trade_key

    book = _book()
    frame = load_trade_log(book.trade_csv)
    if frame is None or frame.empty:
        raise HTTPException(status_code=404, detail="没有交易流水")

    target = {
        "日期": str(payload.date)[:10],
        "代码": str(payload.code).zfill(6),
        "方向": str(payload.side),
        "价格": float(payload.price),
        "数量": float(payload.quantity),
    }
    wanted = trade_key(target)
    for index, row in frame.iterrows():
        record = {
            "日期": row["日期"].strftime("%Y-%m-%d") if hasattr(row["日期"], "strftime") else str(row["日期"])[:10],
            "代码": str(row["代码"]).zfill(6),
            "方向": str(row["方向"]),
            "价格": float(row["价格"]),
            "数量": float(row["数量"]),
        }
        if trade_key(record) == wanted:
            return clean({"ok": True, "removed": book.delete_trade(int(index))})
    raise HTTPException(status_code=404, detail="没有找到匹配的交易记录（可能已被删除）")


@router.delete("/trades/{index}")
def delete_trade(index: int) -> dict[str, Any]:
    """按文件原始行号删除（保留给脚本用；界面走 ``DELETE /trades`` 的稳定 key）。"""
    return clean({"ok": True, "removed": _book().delete_trade(index)})


# ---------------------------------------------------------------------------
# 写：批量
# ---------------------------------------------------------------------------
class BatchPayload(BaseModel):
    rows: list[TradePayload]


@router.post("/trades/batch")
def record_batch(payload: BatchPayload) -> dict[str, Any]:
    """批量加减仓（S9）：全部成功才落账。"""
    if not payload.rows:
        raise HTTPException(status_code=422, detail="批量提交至少需要一行")
    book = _book()
    # record_many 的键名是 qty / trade_date / trade_time（与 TradeBook.record 的参数同名），
    # 不是接口层对外用的 quantity / date / time；这里显式映射，别直接传。
    rows = [
        {
            "code": r.code, "side": r.side, "price": r.price, "qty": r.quantity,
            "name": r.name, "trade_date": r.date, "trade_time": r.time,
            "fee": r.fee, "note": r.note,
        }
        for r in payload.rows
    ]
    results = book.record_many(rows)
    return clean({"ok": True, "count": len(results), "trades": results})


@router.get("/trades/export")
def export_csv(
    start: str | None = None,
    end: str | None = None,
    code: str = "",
    side: str = "",
) -> Any:
    """导出 CSV（S8 导出按钮）。"""
    from fastapi.responses import PlainTextResponse

    frame = _book().history(start=start, end=end, code=code, side=side)
    csv_text = frame.to_csv(index=False) if frame is not None else ""
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="trade_log.csv"'},
    )
