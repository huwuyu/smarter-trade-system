"""全球指数 / 大宗商品 / A 股行业板块的实时涨跌数据。

数据源与降级策略（都能被 :mod:`sts.ui.pages.market_overview` 直接消费）：

- **A 股 / 港股 / 美股指数**：腾讯 ``qt.gtimg.cn``，与个股行情同源；
- **欧洲 / 日本指数**：新浪 ``hq.sinajs.cn`` 的 ``int_*``；
- **外盘商品**：新浪 ``hf_*``（COMEX 金银铜、WTI/Brent、天然气、CBOT 农产品）；
- **国内商品**：新浪 ``nf_*`` 主力连续合约；
- **A 股行业板块**：东方财富（akshare）优先，限流/失败时用新浪行业板块降级。

统一返回「扁平记录 + 分组」::

    {"name": "上证指数", "group": "A股", "price": 3651.21,
     "change": -23.28, "pct": -0.63, "source": "腾讯", "asof": "12:03:11"}

所有联网函数都用 ``st.cache_data`` 缓存（TTL 见 ``QUOTE_TTL_SECONDS``）；
页面顶部的「刷新」按钮会清空 ``st.cache_data``，因此这里不重复维护 TTL。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests
import streamlit as st

from sts.core.common import _call_with_retries, _call_with_timeout, _safe_float
from sts.core.constants import QUOTE_TTL_SECONDS

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    ),
    "Referer": "https://gu.qq.com/",
}

#: 指数分组：(腾讯/新浪代码, 展示名称)，顺序即页面展示顺序。
INDEX_GROUPS: Dict[str, List[Tuple[str, str]]] = {
    "A股": [
        ("sh000001", "上证指数"),
        ("sz399001", "深证成指"),
        ("sh000300", "沪深300"),
        ("sz399006", "创业板指"),
        ("sh000688", "科创50"),
        ("sh000852", "中证1000"),
        ("sh000905", "中证500"),
    ],
    "港股": [
        ("hkHSI", "恒生指数"),
        ("hkHSCEI", "国企指数"),
        ("hkHSTECH", "恒生科技"),
    ],
    "美股": [
        ("usDJI", "道琼斯"),
        ("usIXIC", "纳斯达克"),
        ("usINX", "标普500"),
        ("usNDX", "纳斯达克100"),
    ],
    "欧洲": [
        ("int_ftse", "英国富时100"),
        ("int_dax30", "德国DAX"),
    ],
    "亚太": [
        ("int_nikkei", "日经225"),
    ],
}

#: 需要走新浪 ``int_*`` 的指数（腾讯不支持欧洲/日本）。
_SINA_INDEXES = {
    code for group, items in INDEX_GROUPS.items() if group in ("欧洲", "亚太")
    for code, _name in items
}

#: 大宗商品分组：新浪代码 → 展示名称。
COMMODITY_GROUPS: Dict[str, List[Tuple[str, str]]] = {
    "贵金属": [
        ("hf_GC", "COMEX黄金"),
        ("hf_SI", "COMEX白银"),
        ("hf_XAU", "伦敦金"),
        ("hf_XAG", "伦敦银"),
    ],
    "能源": [
        ("hf_CL", "WTI原油"),
        ("hf_OIL", "布伦特原油"),
        ("hf_NG", "NYMEX天然气"),
        ("nf_SC0", "上海原油"),
    ],
    "工业金属": [
        ("hf_HG", "COMEX铜"),
        ("nf_CU0", "沪铜"),
        ("nf_RB0", "螺纹钢"),
        ("nf_I0", "铁矿石"),
        ("nf_JM0", "焦煤"),
    ],
    "农产品": [
        ("hf_C", "CBOT玉米"),
        ("hf_S", "CBOT大豆"),
        ("hf_W", "CBOT小麦"),
        ("nf_M0", "豆粕"),
        ("nf_P0", "棕榈油"),
    ],
}


@dataclass(frozen=True)
class BoardResult:
    """行业板块查询结果：``rows`` 是统一下来的一行一个板块。"""

    rows: List[Dict[str, Any]] = field(default_factory=list)
    source: str = ""
    asof: str = ""
    note: str = ""


# ---------------------------------------------------------------------------
# HTTP 与纯解析（解析函数单独暴露，便于离线单测）
# ---------------------------------------------------------------------------
def _get_text(url: str, referer: str = "https://finance.sina.com.cn/") -> str:
    def _call() -> str:
        resp = requests.get(
            url, timeout=8, headers={**_HEADERS, "Referer": referer}
        )
        resp.raise_for_status()
        resp.encoding = "gbk"
        return resp.text

    return _call_with_retries(_call, attempts=2, delay=0.4)


def _now_label() -> str:
    return datetime.now().strftime("%m-%d %H:%M:%S")


def _pct(price: Optional[float], base: Optional[float]) -> Optional[float]:
    if price is None or base is None or base == 0:
        return None
    return (price - base) / base * 100.0


def parse_tencent_quotes(text: str) -> Dict[str, List[str]]:
    """解析腾讯 ``v_code="f0~f1~..."``，返回 ``{code: fields}``。

    指数与股票共用同一套字段：``fields[1]`` 名称、``[3]`` 最新价、
    ``[31]`` 涨跌额、``[32]`` 涨跌幅。港股/美股/指数只是字段数量不同。
    """
    out: Dict[str, List[str]] = {}
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        var, payload = chunk.split("=", 1)
        code = var.strip().split("_", 1)[-1]
        fields = payload.strip().strip('"').split("~")
        if len(fields) < 33 or not fields[1].strip():
            continue
        out[code] = fields
    return out


def parse_sina_quotes(text: str) -> Dict[str, List[str]]:
    """解析新浪 ``var hq_str_<code>="a,b,c";``，返回 ``{code: fields}``。

    ``int_*`` 为全球指数，``hf_*`` 为外盘期货，``nf_*`` 为国内期货，
    三者字段布局不同，由调用方按前缀解释。
    """
    out: Dict[str, List[str]] = {}
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        var, payload = chunk.split("=", 1)
        code = var.strip().split("hq_str_", 1)[-1]
        fields = payload.strip().strip('"').split(",")
        if len(fields) <= 1 or not any(item.strip() for item in fields):
            continue
        out[code] = fields
    return out


def _num(fields: Sequence[str], index: int) -> Optional[float]:
    return _safe_float(fields[index]) if len(fields) > index else None


def _row(name: str, group: str, price: Optional[float], change: Optional[float],
         pct: Optional[float], source: str, asof: str,
         high: Optional[float] = None, low: Optional[float] = None,
         prev: Optional[float] = None, code: str = "",
         amount: Optional[float] = None) -> Dict[str, Any]:
    return {
        "name": name, "group": group, "price": price, "change": change,
        "pct": pct, "high": high, "low": low, "prev": prev,
        "code": code, "amount": amount,
        "source": source, "asof": asof,
    }


# ---------------------------------------------------------------------------
# 指数
# ---------------------------------------------------------------------------
@st.cache_data(ttl=QUOTE_TTL_SECONDS, show_spinner=False)
def load_indices() -> List[Dict[str, Any]]:
    """全球主要指数（A股 / 港股 / 美股 / 欧洲 / 亚太）的最新价与涨跌幅。"""
    asof = _now_label()
    tencent_codes = [
        code for group, items in INDEX_GROUPS.items() if group not in ("欧洲", "亚太")
        for code, _ in items
    ]
    text = _get_text(
        "https://qt.gtimg.cn/q=" + ",".join(tencent_codes),
        referer="https://gu.qq.com/",
    )
    quotes = parse_tencent_quotes(text)

    sina_codes = sorted(_SINA_INDEXES)
    sina_text = _get_text("https://hq.sinajs.cn/list=" + ",".join(sina_codes))
    sina_quotes = parse_sina_quotes(sina_text)

    rows: List[Dict[str, Any]] = []
    for group, items in INDEX_GROUPS.items():
        for code, name in items:
            if code in _SINA_INDEXES:
                fields = sina_quotes.get(code)
                if not fields or len(fields) < 4:
                    rows.append(_row(name, group, None, None, None, "新浪", asof))
                    continue
                rows.append(_row(
                    name, group,
                    _num(fields, 1), _num(fields, 2), _num(fields, 3),
                    "新浪", asof, code=code,
                ))
                continue
            fields = quotes.get(code)
            if not fields:
                rows.append(_row(name, group, None, None, None, "腾讯", asof))
                continue
            # 字段 37 = 成交额（万元），换算成元；港美股该字段常为空，保持 None。
            amount_wan = _num(fields, 37)
            rows.append(_row(
                name, group,
                _num(fields, 3), _num(fields, 31), _num(fields, 32),
                "腾讯", asof, code=code,
                amount=None if not amount_wan else amount_wan * 10_000,
            ))
    return rows


# ---------------------------------------------------------------------------
# 指数迷你走势（大盘页指数卡 sparkline）
# ---------------------------------------------------------------------------
#: 指数卡 sparkline 取最近 N 个交易日收盘价；走势只是装饰，TTL 给长一点。
INDEX_TREND_DAYS = 20
INDEX_TREND_TTL_SECONDS = 300

#: 美股指数：实时代码 → (腾讯带点日线代码, 新浪美股日线代码)。
_US_TREND_CODES = {
    "usDJI": ("us.DJI", ".DJI"), "usIXIC": ("us.IXIC", ".IXIC"),
    "usINX": ("us.INX", ".INX"), "usNDX": ("us.NDX", ".NDX"),
}
#: 新浪实时 int_* 代码 → 新浪全球指数日线 symbol（gi.finance.sina.com.cn/hq/daily）。
_SINA_TREND_CODES = {
    "int_ftse": "UKX", "int_dax30": "DAX", "int_nikkei": "NKY",
}
#: 腾讯港股代码 → 新浪港股指数日线 symbol（akshare 封装）。
_HK_TREND_CODES = {
    "hkHSI": "HSI", "hkHSCEI": "HSCEI", "hkHSTECH": "HSTECH",
}
_SINA_GLOBAL_DAILY = "https://gi.finance.sina.com.cn/hq/daily"
_SINA_US_DAILY = (
    "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/"
    "var%20_a=/US_MinKService.getDailyK"
)


def _clean_closes(values: List[float], days: int) -> List[float]:
    """截取最近 ``days`` 个交易日，并剔除相邻偏差超过 50% 的脏数据。"""
    out: List[float] = []
    for value in values[-days:]:
        if out and (value > out[-1] * 1.5 or value < out[-1] * 0.5):
            continue
        out.append(value)
    return out


def _tencent_daily(code: str, days: int) -> List[float]:
    """腾讯日线收盘价：``code`` 需为带点形式（如 ``us.DJI``）。"""
    def _call() -> List[float]:
        resp = requests.get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": f"{code},day,,,{days},qfq"},
            timeout=8,
            headers=_HEADERS,
        )
        node = (resp.json().get("data") or {}).get(code) or {}
        rows = node.get("qfqday") or node.get("day") or []
        return [float(r[2]) for r in rows if len(r) > 2 and r[2]]

    return _clean_closes(_call_with_retries(_call, attempts=2) or [], days)


def _sina_global_daily(symbol: str, days: int) -> List[float]:
    """新浪全球指数日线：欧洲 / 日本走这里（腾讯不支持 int_* 日线）。"""
    def _call() -> List[float]:
        resp = requests.get(
            _SINA_GLOBAL_DAILY,
            params={"symbol": symbol, "num": days},
            timeout=8,
            headers=_HEADERS,
        )
        payload = resp.json().get("result") or {}
        rows = payload.get("data") or []
        return [float(row["c"]) for row in rows if row.get("c")]

    return _clean_closes(_call_with_retries(_call, attempts=2) or [], days)


def _sina_us_daily(symbol: str, days: int) -> List[float]:
    """新浪美股指数日线：腾讯异常时的备用源。"""
    def _call() -> List[float]:
        resp = requests.get(_SINA_US_DAILY, params={"symbol": symbol},
                            timeout=8, headers=_HEADERS)
        text = resp.text
        start, end = text.find("("), text.rfind(")")
        if start < 0 or end <= start:
            return []
        rows = json.loads(text[start + 1:end])
        return [float(row["c"]) for row in rows if row.get("c")]

    return _clean_closes(_call_with_retries(_call, attempts=2) or [], days)


def _sina_zh_daily(code: str, days: int) -> List[float]:
    """新浪 A 股指数日线（akshare 封装）：腾讯异常时的备用源。"""
    def _call() -> List[float]:
        import akshare as ak  # 延迟导入：项目已依赖，但网络异常时不影响其他分支
        df = _call_with_timeout(ak.index_zh_daily_sina, 12.0, symbol=code)
        if df is None or len(df) == 0:
            return []
        return [float(value) for value in df["close"].tolist() if value]

    return _clean_closes(_call() or [], days)


def _sina_hk_daily(symbol: str, days: int) -> List[float]:
    """新浪港股指数日线（akshare 封装）：腾讯异常时的备用源。"""
    def _call() -> List[float]:
        import akshare as ak
        df = _call_with_timeout(ak.index_hk_daily_sina, 12.0, symbol=symbol)
        if df is None or len(df) == 0:
            return []
        return [float(value) for value in df["close"].tolist() if value]

    return _clean_closes(_call() or [], days)


@st.cache_data(ttl=INDEX_TREND_TTL_SECONDS, show_spinner=False)
def load_index_trend(code: str, days: int = INDEX_TREND_DAYS) -> List[float]:
    """指数最近 ``days`` 个交易日的收盘价序列。

    按代码路由到可用数据源（主源失败自动降级）：
    - A股：腾讯日线 → 新浪 A 股日线；
    - 港股：腾讯日线 → 新浪港股指数日线；
    - 美股：腾讯带点代码（``usDJI`` → ``us.DJI``）→ 新浪 ``.DJI``；
    - 欧洲 / 日本：新浪全球指数日线（``int_ftse`` → ``UKX``）。

    失败返回空列表：指数卡缺 sparkline 不影响点位、涨跌与成交额展示。
    """
    def _try(fn, *args) -> List[float]:
        try:
            return fn(*args)
        except Exception:  # noqa: BLE001 - 单源失败继续降级
            return []

    if code in _SINA_TREND_CODES:
        return _try(_sina_global_daily, _SINA_TREND_CODES[code], days)
    if code in _US_TREND_CODES:
        tencent_code, sina_code = _US_TREND_CODES[code]
        values = _try(_tencent_daily, tencent_code, days)
        return values if len(values) >= 2 else _try(_sina_us_daily, sina_code, days)
    values = _try(_tencent_daily, code, days)
    if len(values) >= 2:
        return values
    # 腾讯偶发 WAF 限流：A 股 / 港股走新浪备用。
    if code.startswith(("sh", "sz")):
        return _try(_sina_zh_daily, code, days)
    if code in _HK_TREND_CODES:
        return _try(_sina_hk_daily, _HK_TREND_CODES[code], days)
    return values


# ---------------------------------------------------------------------------
# 大宗商品
# ---------------------------------------------------------------------------
@st.cache_data(ttl=QUOTE_TTL_SECONDS, show_spinner=False)
def load_commodities() -> List[Dict[str, Any]]:
    """外盘 + 国内主力连续合约的涨跌幅（按 ``COMMODITY_GROUPS`` 顺序）。"""
    asof = _now_label()
    codes = [code for items in COMMODITY_GROUPS.values() for code, _ in items]
    text = _get_text("https://hq.sinajs.cn/list=" + ",".join(codes))
    quotes = parse_sina_quotes(text)

    rows: List[Dict[str, Any]] = []
    for group, items in COMMODITY_GROUPS.items():
        for code, name in items:
            fields = quotes.get(code)
            if not fields:
                rows.append(_row(name, group, None, None, None, "新浪", asof))
                continue
            if code.startswith("nf_"):
                # nf_: 0 名称 / 1 时间 / 2 开 / 3 高 / 4 低 / 8 最新 / 10 昨结
                price = _num(fields, 8)
                prev = _num(fields, 10)
                high, low = _num(fields, 3), _num(fields, 4)
            else:
                # hf_: 0 最新 / 4 高 / 5 低 / 6 时间 / 7 昨结 / 13 中文名
                price = _num(fields, 0)
                prev = _num(fields, 7)
                high, low = _num(fields, 4), _num(fields, 5)
            change = None if price is None or prev is None else price - prev
            rows.append(_row(
                name, group, price, change, _pct(price, prev), "新浪", asof,
                high=high, low=low, prev=prev, code=code,
            ))
    return rows


#: 商品期货日线走势：新浪只提供整段历史，取回后裁到最近 N 根；缓存 1 小时。
COMMODITY_TREND_DAYS = 20
COMMODITY_TREND_TTL_SECONDS = 3600
_SINA_DOMESTIC_KLINE = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_A=/"
    "InnerFuturesNewService.getDailyKLine?symbol={symbol}"
)
_SINA_GLOBAL_KLINE = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_A=/"
    "GlobalFuturesService.getGlobalFuturesDailyKLine?symbol={symbol}"
)


@st.cache_data(ttl=COMMODITY_TREND_TTL_SECONDS, show_spinner=False)
def load_commodity_trend(code: str, days: int = COMMODITY_TREND_DAYS) -> List[float]:
    """商品期货最近 ``days`` 个交易日收盘价（新浪日线）。

    ``nf_*``（国内主力连续）走 InnerFutures，``hf_*``（外盘）走 GlobalFutures；
    失败返回空列表 —— 缺走势不影响表格其余列。
    """
    if "_" not in code:
        return []
    kind, symbol = code.split("_", 1)
    url = (_SINA_DOMESTIC_KLINE if kind == "nf" else _SINA_GLOBAL_KLINE).format(symbol=symbol)

    def _call() -> List[float]:
        text = _get_text(url, referer="https://finance.sina.com.cn/")
        start, end = text.find("("), text.rfind(")")
        if start < 0 or end <= start:
            return []
        payload = json.loads(text[start + 1:end])
        closes: List[float] = []
        for row in payload[-days:]:
            raw = row.get("c") or row.get("close")
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value:
                closes.append(value)
        return closes

    try:
        return _call_with_retries(_call, attempts=2) or []
    except Exception:  # noqa: BLE001 - 网络失败降级为空走势
        return []


# ---------------------------------------------------------------------------
# A 股行业板块
# ---------------------------------------------------------------------------
def _fetch_industry_em(asof: str) -> List[Dict[str, Any]]:
    import akshare as ak  # 延迟导入：不装 akshare 时仍能走新浪降级

    df = _call_with_timeout(ak.stock_board_industry_name_em, 12.0)
    if df is None or len(df) == 0:
        raise ValueError("东方财富行业板块返回空数据")

    rows: List[Dict[str, Any]] = []
    for _, item in df.iterrows():
        name = str(item.get("板块名称") or "").strip()
        if not name:
            continue
        pct = _safe_float(item.get("涨跌幅"))
        market_cap = _safe_float(item.get("总市值"))
        rows.append({
            "name": name,
            "pct": pct,
            "up": _safe_float(item.get("上涨家数")),
            "down": _safe_float(item.get("下跌家数")),
            "leader": str(item.get("领涨股票") or "").strip(),
            "leader_pct": _safe_float(item.get("领涨股票-涨跌幅")),
            "weight": market_cap,
            "turnover": _safe_float(item.get("换手率")),
            "source": "东方财富",
            "asof": asof,
        })
    if not rows:
        raise ValueError("东方财富行业板块无有效记录")
    return rows


def parse_sina_industries(text: str, asof: str = "") -> List[Dict[str, Any]]:
    """解析新浪行业板块 ``newSinaHy.php`` 的 JSON 串。

    每个板块是逗号分隔的一串：``代码,名称,家数,均价,均涨跌,涨跌幅,
    成交量,成交额,领涨代码,领涨涨跌幅,领涨价,领涨涨跌额,领涨名称``。
    """
    import json

    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("新浪行业板块返回格式异常")
    payload = json.loads(text[start:end + 1])

    rows: List[Dict[str, Any]] = []
    for value in payload.values():
        fields = str(value).split(",")
        if len(fields) < 6 or not fields[1].strip():
            continue
        rows.append({
            "name": fields[1].strip(),
            "pct": _safe_float(fields[5]),
            "up": None,
            "down": None,
            "leader": fields[12].strip() if len(fields) > 12 else "",
            "leader_pct": _safe_float(fields[9]) if len(fields) > 9 else None,
            "weight": _safe_float(fields[7]) if len(fields) > 7 else None,
            "turnover": None,
            "source": "新浪",
            "asof": asof,
        })
    if not rows:
        raise ValueError("新浪行业板块无有效记录")
    return rows


def _fetch_industry_sina(asof: str) -> List[Dict[str, Any]]:
    text = _get_text(
        "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php"
    )
    return parse_sina_industries(text, asof)


@st.cache_data(ttl=QUOTE_TTL_SECONDS, show_spinner=False)
def load_industry_boards() -> BoardResult:
    """A 股行业板块涨跌幅：东方财富优先，失败自动降级到新浪。"""
    asof = _now_label()
    try:
        rows = _fetch_industry_em(asof)
        return BoardResult(rows=sorted(rows, key=lambda r: r["pct"] or 0, reverse=True),
                           source="东方财富", asof=asof)
    except Exception as exc:  # noqa: BLE001 - 任何失败都走降级
        note = f"{exc.__class__.__name__}: {str(exc)[:80]}"
    try:
        rows = _fetch_industry_sina(asof)
        return BoardResult(
            rows=sorted(rows, key=lambda r: r["pct"] or 0, reverse=True),
            source="新浪（降级）", asof=asof, note=note,
        )
    except Exception as exc:  # noqa: BLE001
        return BoardResult(
            rows=[], source="—", asof=asof,
            note=f"{note} / 新浪：{str(exc)[:80]}",
        )


# ---------------------------------------------------------------------------
# 汇总小工具（页面与单测共用）
# ---------------------------------------------------------------------------
def board_breadth(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """统计一组行情的涨跌家数与平均/中位涨跌幅。"""
    pcts = [float(r["pct"]) for r in rows if _safe_float(r.get("pct")) is not None]
    ups = sum(1 for p in pcts if p > 0)
    downs = sum(1 for p in pcts if p < 0)
    flats = len(pcts) - ups - downs
    if not pcts:
        return {"count": 0, "up": 0, "down": 0, "flat": 0,
                "avg": None, "median": None}
    ordered = sorted(pcts)
    mid = len(ordered) // 2
    median = (ordered[mid] if len(ordered) % 2
              else (ordered[mid - 1] + ordered[mid]) / 2)
    return {
        "count": len(pcts), "up": ups, "down": downs, "flat": flats,
        "avg": sum(pcts) / len(pcts), "median": median,
    }
