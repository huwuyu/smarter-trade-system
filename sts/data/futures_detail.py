"""期货详情页数据：报价、日 K、分时、本地指标与本地规则结论。

数据源（新浪）与字段口径已用真实响应核对（见 docs/期货详情页-需求说明与UI稿）：

- 国内 ``nf_*`` 报价：2 今开 / 3 最高 / 4 最低 / 8 最新 / 10 昨结 / 13 持仓量 / 14 成交量；
- 外盘 ``hf_*`` 报价：0 最新 / 4 最高 / 5 最低 / 7 昨收 / 8 今开；外盘无成交量与持仓量；
- 国内日 K：``d,o,h,l,c,v,p,s``（v=成交量，p=持仓量，s=结算价）；
- 外盘日 K：``date,open,high,low,close,volume,position,settlement``；
- 分时：国内为 ``[时间,价,均价,量,...]`` 数组；外盘为 ``{"minLine_1d": [...]}`` 嵌套结构。

本模块只做确定性计算与解析，不调用大模型。AI 分析由路由层调用，输入来自这里的指标。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from sts.core.indicators import calculate_indicators
from sts.core.common import _safe_float
from sts.data.global_market import (
    COMMODITY_GROUPS,
    _get_text,
    _num,
    _pct,
    _row,
    parse_sina_quotes,
)

_DAILY_URL = {
    "nf": "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_A=/InnerFuturesNewService.getDailyKLine?symbol={symbol}",
    "hf": "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_A=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol={symbol}",
}
_MINUTE_URL = {
    "nf": "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_A=/InnerFuturesNewService.getMinLine?symbol={symbol}",
    "hf": "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_A=/GlobalFuturesService.getGlobalFuturesMinLine?symbol={symbol}",
}
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
#: 本地指标与规则所需的最少日 K 根数（MA20 / 区间位置需要 20 根）。
MIN_BARS = 20
#: 分时只保留最近这么多个分钟点（约一个完整交易时段）。
MINUTE_KEEP = 300


# ---------------------------------------------------------------------------
# 合约表
# ---------------------------------------------------------------------------
def contract_meta(code: str) -> Optional[Dict[str, str]]:
    """按新浪代码查合约名与分组；不在期货列表里的代码返回 None（防止任意代码请求）。"""
    for group, items in COMMODITY_GROUPS.items():
        for item_code, name in items:
            if item_code == code:
                return {"code": code, "name": name, "group": group, "kind": code.split("_", 1)[0]}
    return None


# ---------------------------------------------------------------------------
# 纯解析（可离线单测）
# ---------------------------------------------------------------------------
def _strip_jsonp(text: str) -> Any:
    start, end = text.find("("), text.rfind(")")
    if start < 0 or end <= start:
        raise ValueError("新浪期货接口返回格式异常")
    return json.loads(text[start + 1:end])


def parse_daily(text: str, kind: str) -> List[Dict[str, Any]]:
    """解析日 K 为统一结构：date/open/high/low/close/volume/position。"""
    payload = _strip_jsonp(text)
    out: List[Dict[str, Any]] = []
    for row in payload or []:
        if kind == "nf":
            date, o, h, l, c = row.get("d"), row.get("o"), row.get("h"), row.get("l"), row.get("c")
            vol, pos = row.get("v"), row.get("p")
        else:
            date, o, h, l, c = row.get("date"), row.get("open"), row.get("high"), row.get("low"), row.get("close")
            vol, pos = row.get("volume"), row.get("position")
        close = _safe_float(c)
        if not date or close is None:
            continue
        out.append({
            "date": str(date),
            "open": _safe_float(o),
            "high": _safe_float(h),
            "low": _safe_float(l),
            "close": close,
            # 外盘 volume/position 恒为 0，视为无数据，前端显示「—」
            "volume": _positive(vol) if kind == "nf" else None,
            "position": _positive(pos) if kind == "nf" else None,
        })
    return out


def _positive(value: Any) -> Optional[float]:
    number = _safe_float(value)
    return number if number else None


def parse_minute(text: str, kind: str) -> List[Dict[str, Any]]:
    """解析分时为统一结构：time/price/avg。"""
    payload = _strip_jsonp(text)
    rows: List[Any]
    if kind == "hf":
        rows = (payload or {}).get("minLine_1d") or []
    else:
        rows = payload or []

    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        # 国内：[时间, 价, 均价, 量, ...]；外盘首行前缀含日期与交易所，统一按 HH:MM 定位
        idx = next((i for i, item in enumerate(row) if isinstance(item, str) and _TIME_RE.match(item)), None)
        if idx is None:
            continue
        price = _safe_float(row[idx + 1]) if len(row) > idx + 1 else None
        if kind == "hf":
            avg = _safe_float(row[idx + 4]) if len(row) > idx + 4 else None
        else:
            avg = _safe_float(row[idx + 2]) if len(row) > idx + 2 else None
        if price is None:
            continue
        # 国内分钟：idx+3 为该分钟成交量，idx+4 为累计量；外盘无成交量，统一为 None
        volume = cum = None
        if kind == "nf":
            volume = _safe_float(row[idx + 3]) if len(row) > idx + 3 else None
            cum = _safe_float(row[idx + 4]) if len(row) > idx + 4 else None
        out.append({"time": row[idx], "price": price, "avg": avg, "volume": volume, "cum_volume": cum})
    return out[-MINUTE_KEEP:]


def _fmt_hhmmss_asof(date: str, hhmmss: str) -> str:
    """国内报价时间 ``212433`` → ``2026-12-03 21:24:33``；格式不符则原样拼接。"""
    raw = str(hhmmss or "").strip()
    if len(raw) == 6 and raw.isdigit():
        raw = f"{raw[:2]}:{raw[2:4]}:{raw[4:]}"
    return f"{date} {raw}".strip()


def parse_quote(code: str, text: str) -> Dict[str, Any]:
    """解析报价，口径见模块文档。字段缺失返回 None，不伪造。"""
    quotes = parse_sina_quotes(text)
    fields = quotes.get(code)
    kind = code.split("_", 1)[0]
    if not fields:
        return {"ok": False, "price": None}
    if kind == "nf":
        return {
            "ok": True,
            "price": _num(fields, 8),
            "prev": _num(fields, 10),
            "open": _num(fields, 2),
            "high": _num(fields, 3),
            "low": _num(fields, 4),
            "volume": _positive(_num(fields, 14)),
            "position": _positive(_num(fields, 13)),
            "asof": _fmt_hhmmss_asof(fields[17], fields[1]) if len(fields) > 17 else "",
        }
    return {
        "ok": True,
        "price": _num(fields, 0),
        "prev": _num(fields, 7),
        "open": _num(fields, 8),
        "high": _num(fields, 4),
        "low": _num(fields, 5),
        "volume": None,
        "position": None,
        "asof": fields[12] + " " + fields[6] if len(fields) > 12 else "",
    }


# ---------------------------------------------------------------------------
# 本地指标与规则（确定性，零成本）
# ---------------------------------------------------------------------------
def compute_local(bars: List[Dict[str, Any]], quote: Dict[str, Any]) -> Dict[str, Any]:
    """基于日 K 收盘价计算指标；数据不足时对应字段为 None。

    口径：
    - MA5 / MA20：收盘价简单移动平均；
    - MACD(12,26,9)：柱 = 2*(DIF-DEA)，与 ``calculate_indicators`` 一致；
    - RSI14：Wilder 平滑；ATR%：ATR14 / 收盘价 * 100；
    - 20 日区间位置：(收盘 - 20 日最低) / (20 日最高 - 20 日最低) * 100；
    - 日内振幅：(当日最高 - 当日最低) / 昨收 * 100，取最新一根日 K；
    - 持仓量变化：国内相对前一根日 K 的持仓量变化百分比，外盘为 None。
    """
    if len(bars) < 2:
        return {"enough": False, "bars": len(bars)}

    frame = pd.DataFrame({
        "日期": [b["date"] for b in bars],
        "开盘": [b["open"] for b in bars],
        "最高": [b["high"] for b in bars],
        "最低": [b["low"] for b in bars],
        "收盘": [b["close"] for b in bars],
        "成交量": [b["volume"] or 0 for b in bars],
    })
    frame = calculate_indicators(frame)
    last = frame.iloc[-1]

    window = frame.tail(20)
    hi20, lo20 = float(window["最高"].max()), float(window["最低"].min())
    pos20 = None
    if len(frame) >= MIN_BARS and hi20 > lo20:
        pos20 = (float(last["收盘"]) - lo20) / (hi20 - lo20) * 100

    prev_close = bars[-2]["close"]
    last_bar = bars[-1]
    range_pct = None
    if last_bar["high"] is not None and last_bar["low"] is not None and prev_close:
        range_pct = (last_bar["high"] - last_bar["low"]) / prev_close * 100

    oi_change = None
    if bars[-1]["position"] and bars[-2]["position"]:
        oi_change = (bars[-1]["position"] - bars[-2]["position"]) / bars[-2]["position"] * 100

    def _f(value: Any, digits: int = 4) -> Optional[float]:
        number = _safe_float(value)
        if number is None or pd.isna(number):
            return None
        return round(float(number), digits)

    rsi = _f(last["RSI14"], 2)
    if rsi is None:
        # 连续 14 根无下跌 → RSI=100；无上涨 → 0（平均亏损为 0 时 RS 无定义，按 Wilder 惯例取边界值）
        deltas = frame["收盘"].diff().tail(14).dropna()
        if len(deltas) == 14 and (deltas >= 0).all():
            rsi = 100.0
        elif len(deltas) == 14 and (deltas <= 0).all():
            rsi = 0.0

    return {
        "enough": True,
        "bars": len(bars),
        "ma5": _f(last["MA5"]) if len(frame) >= 5 else None,
        "ma20": _f(last["MA20"]) if len(frame) >= MIN_BARS else None,
        "macd": _f(last["MACD"]),
        "dif": _f(last["DIF"]),
        "dea": _f(last["DEA"]),
        "rsi14": rsi,
        "atr_pct": _f(last["ATR_PCT"], 2),
        "pos20": _f(pos20, 2),
        "range_pct": _f(range_pct, 2),
        "oi_change_pct": _f(oi_change, 2),
        "close": _f(last["收盘"]),
        "prev_close": _f(prev_close),
        "date": last_bar["date"],
    }


def rule_conclusions(local: Dict[str, Any]) -> List[Dict[str, str]]:
    """本地规则结论：每条给出判定依据，阈值写死便于审计。"""
    if not local.get("enough"):
        return [{"item": "数据", "view": "不足", "basis": f"日 K 仅 {local.get('bars', 0)} 根，指标无法计算"}]

    out: List[Dict[str, str]] = []
    close, ma20 = local.get("close"), local.get("ma20")
    if ma20 is None:
        out.append({"item": "趋势", "view": "数据不足", "basis": "MA20 需要至少 20 根日 K"})
    else:
        view = "收盘在 MA20 之上（偏强）" if close is not None and close >= ma20 else "收盘在 MA20 之下（偏弱）"
        out.append({"item": "趋势", "view": view, "basis": f"最近日K收盘 {close} 对比 MA20 {ma20}"})

    macd = local.get("macd")
    if macd is not None:
        view = "MACD 柱为正（多头动能）" if macd > 0 else "MACD 柱为负（空头动能）"
        out.append({"item": "动能", "view": view, "basis": f"MACD 柱 {macd}"})

    rsi = local.get("rsi14")
    if rsi is not None:
        if rsi >= 70:
            view = "RSI 超买区（>=70）"
        elif rsi <= 30:
            view = "RSI 超卖区（<=30）"
        else:
            view = "RSI 中性区间"
        out.append({"item": "强弱", "view": view, "basis": f"RSI14 {rsi}"})

    pos20 = local.get("pos20")
    if pos20 is not None:
        if pos20 >= 80:
            view = "处于近 20 日高位（>=80%）"
        elif pos20 <= 20:
            view = "处于近 20 日低位（<=20%）"
        else:
            view = "处于近 20 日中间区域"
        out.append({"item": "区间", "view": view, "basis": f"20 日区间位置 {pos20}%"})
    return out


def to_chart_bars(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """转为前端 ``Bar`` 结构（中文键），MA/MACD 由 ``calculate_indicators`` 统一计算。

    外盘无成交量：成交量与成交额为 None，前端不画量柱。涨跌幅 = 收盘相对前一根收盘。
    """
    if not bars:
        return []
    frame = pd.DataFrame({
        "日期": [b["date"] for b in bars],
        "开盘": [b["open"] for b in bars],
        "最高": [b["high"] for b in bars],
        "最低": [b["low"] for b in bars],
        "收盘": [b["close"] for b in bars],
        "成交量": [b["volume"] or 0 for b in bars],
    })
    frame = calculate_indicators(frame)
    out: List[Dict[str, Any]] = []
    prev_close = None
    for index, bar in enumerate(bars):
        close = bar["close"]
        pct = (close - prev_close) / prev_close * 100 if prev_close else None
        prev_close = close
        row = frame.iloc[index]

        def _n(value: Any) -> Optional[float]:
            number = _safe_float(value)
            return None if number is None or pd.isna(number) else round(float(number), 4)

        out.append({
            "日期": bar["date"],
            "开盘": bar["open"],
            "收盘": close,
            "最高": bar["high"],
            "最低": bar["low"],
            "成交量": bar["volume"],
            "成交额": None,
            "涨跌幅": _n(pct),
            "MA5": _n(row["MA5"]),
            "MA20": _n(row["MA20"]),
            "DIF": _n(row["DIF"]),
            "DEA": _n(row["DEA"]),
            "MACD": _n(row["MACD"]),
        })
    return out


def build_detail(
    code: str,
    meta: Dict[str, str],
    bars: List[Dict[str, Any]],
    quote: Dict[str, Any],
    lookback: int = 250,
) -> Dict[str, Any]:
    """构造详情数据。lookback 只截取返回给前端的 K 线窗口，本地指标始终用全量 bars 计算。"""
    local = compute_local(bars, quote)
    warnings: List[str] = []
    if not local.get("enough"):
        warnings.append("日 K 数据不足，本地指标不可用")
    if meta["kind"] == "hf":
        warnings.append("外盘合约无成交量与持仓量数据，相关字段显示为「—」")
    return {
        "meta": meta,
        "quote": quote,
        "local": local,
        "rules": rule_conclusions(local),
        "warnings": warnings,
        "bars": to_chart_bars(bars)[-lookback:],
    }


def ai_prompt_payload(detail: Dict[str, Any]) -> Tuple[str, str]:
    """构造给大模型的 system / user 提示词。输入仅限行情与本地指标，不含消息面。"""
    meta = detail["meta"]
    local = detail["local"]
    quote = detail["quote"]
    system = (
        "你是期货技术面信息整理助手。只根据用户给出的行情与本地指标作客观描述，"
        "不得给出买卖建议，不得做确定性预测，不得承诺准确率。"
        "输出 Markdown：分「现状」「技术面要点」「风险提示」三段，每段不超过 3 条。"
        "结尾必须写：以上仅为技术面信息整理，不构成投资建议。"
    )
    user = (
        f"合约：{meta['name']}（{meta['code']}，分组：{meta['group']}）\n"
        f"报价时间：{quote.get('asof') or '未知'}；最新价 {quote.get('price')}；昨结/昨收 {quote.get('prev')}\n"
        f"本地指标（截至 {local.get('date')}）：MA5={local.get('ma5')} MA20={local.get('ma20')} "
        f"MACD={local.get('macd')} RSI14={local.get('rsi14')} ATR%={local.get('atr_pct')} "
        f"20日区间位置={local.get('pos20')}% 日内振幅={local.get('range_pct')}% "
        f"持仓量变化={local.get('oi_change_pct')}%\n"
        f"本地规则结论：" + "；".join(f"{r['item']}：{r['view']}" for r in detail["rules"])
    )
    return system, user
