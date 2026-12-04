"""A 股概念板块涨跌（东方财富）。

数据源：``stock_board_concept_name_em()`` 返回全部概念板块的涨跌幅列表。
注意：设计稿曾写 ``stock_board_concept_spot_em``，但该接口入参为「单个概念名」，
只能查单板块实时行情，不能用于列表，此处已更正。

东财限流（Push2RateLimitError）时不做重试：返回空行 + 说明，由上层降级为行业口径。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List

from sts.core.common import _call_with_timeout, _safe_float
from sts.data.global_market import BoardResult

CONCEPT_TIMEOUT = 12.0


def parse_concept_rows(df: Any, asof: str) -> List[Dict[str, Any]]:
    """把东财概念板块列表转换为与行业板块一致的行结构（纯函数）。"""
    if df is None or len(df) == 0:
        return []
    rows: List[Dict[str, Any]] = []
    for item in df.to_dict("records"):
        name = str(item.get("板块名称") or item.get("名称") or "").strip()
        if not name:
            continue
        rows.append({
            "name": name,
            "pct": _safe_float(item.get("涨跌幅")),
            "up": _safe_float(item.get("上涨家数")),
            "down": _safe_float(item.get("下跌家数")),
            "leader": str(item.get("领涨股票") or "").strip(),
            "leader_pct": _safe_float(item.get("领涨股票-涨跌幅")),
            "weight": _safe_float(item.get("总市值")),
            "turnover": _safe_float(item.get("换手率")),
            "source": "东方财富",
            "asof": asof,
        })
    return rows


def load_concept_boards() -> BoardResult:
    """概念板块列表。失败返回空 rows 与 note，不抛异常。"""
    import akshare as ak

    asof = datetime.now().strftime("%H:%M:%S")
    try:
        df = _call_with_timeout(ak.stock_board_concept_name_em, CONCEPT_TIMEOUT)
        rows = parse_concept_rows(df, asof)
        if not rows:
            return BoardResult(rows=[], source="东方财富", asof=asof, note="概念板块返回空数据")
        return BoardResult(
            rows=sorted(rows, key=lambda r: r["pct"] or 0, reverse=True),
            source="东方财富", asof=asof,
        )
    except Exception as exc:  # noqa: BLE001 - 上游失败统一降级
        return BoardResult(
            rows=[], source="—", asof=asof,
            note=f"{exc.__class__.__name__}: {str(exc)[:80]}",
        )
