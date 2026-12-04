"""资金流数据：北向净流入（沪深港通汇总）与板块主力净流入（行业 / 概念）。

- 北向：``stock_hsgt_fund_flow_summary_em``，实测字段含 ``资金方向``「北向」与 ``资金净流入``；
  单位按东财口径为亿元（见设计方案 D-01，待 S-3 复核）。
- 板块资金流：``stock_fund_flow_sector_rank_em(indicator, sector_type)``，
  字段名**未实测**，这里按候选列名宽松匹配；匹配不到时整体返回空，前端整列隐藏。

纯解析函数与联网函数分离，解析部分有离线单测。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional

from sts.core.common import _call_with_timeout, _safe_float
from sts.data.sentiment import parse_northbound_summary

FLOW_TIMEOUT = 12.0

NAME_COLUMNS = ("名称", "板块名称", "行业", "概念")
FLOW_COLUMNS = ("主力净流入-净额", "今日主力净流入-净额", "主力净流入")


def _records(df: Any) -> list[dict[str, Any]]:
    if df is None:
        return []
    return df.to_dict("records") if hasattr(df, "to_dict") else list(df)


def _pick(row: Mapping[str, Any], candidates: Iterable[str]) -> Any:
    for key in candidates:
        if key in row and row.get(key) is not None:
            return row.get(key)
    return None


def parse_sector_main_flow(rows: Iterable[Mapping[str, Any]]) -> Dict[str, float]:
    """板块名 → 主力净流入（亿元）。无法识别字段时返回空字典。

    假设东财板块资金流金额单位为元，统一换算为亿元；单位未经实测，待 S-3 复核。
    """
    out: Dict[str, float] = {}
    for row in rows:
        name = str(_pick(row, NAME_COLUMNS) or "").strip()
        value = _safe_float(_pick(row, FLOW_COLUMNS))
        if not name or value is None:
            continue
        out[name] = round(value / 1e8, 4)
    return out


def fetch_northbound() -> Optional[float]:
    """北向当日净流入（亿元）；未披露返回 None。联网，失败抛异常。"""
    import akshare as ak

    df = _call_with_timeout(ak.stock_hsgt_fund_flow_summary_em, FLOW_TIMEOUT)
    return parse_northbound_summary(_records(df))


def fetch_sector_main_flow(sector_type: str) -> Dict[str, float]:
    """板块主力净流入（今日）。``sector_type``：行业资金流 / 概念资金流。联网，失败抛异常。"""
    import akshare as ak

    df = _call_with_timeout(
        ak.stock_fund_flow_sector_rank_em, FLOW_TIMEOUT,
        indicator="今日", sector_type=sector_type,
    )
    return parse_sector_main_flow(_records(df))
