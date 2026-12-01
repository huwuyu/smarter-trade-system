"""统一行情数据接入层：数据源抽象 + 指数退避重试 + 熔断冷却 + 自动切源。

设计目标（对应 docs/研究.md 1.1）：

1. **统一接口**：所有数据源实现 :class:`BaseDataFeed`，对外只暴露
   ``history(symbol, start, end, adjust)`` 与 ``quote(symbol)``，返回值统一包成
   :class:`FeedResult`，调用方不再关心是腾讯、东财还是新浪。
2. **重试**：每个数据源内部做指数退避（默认 2 次尝试），网络抖动不直接失败。
3. **熔断**：同一数据源连续失败 ``fail_threshold`` 次后进入 ``cooldown`` 秒冷却，
   冷却期内直接跳过该源（并优先落到本地缓存），避免被接口封 IP。
4. **切源**：在线源依次尝试（腾讯 -> 东财 -> 新浪），全部失败后读本地 CSV 缓存；
   缓存命中会标记 ``degraded=True``，页面能提示"当前是离线数据"。

刻意保持轻量：不引入 tenacity / 任何中间件，重试与熔断都是几十行标准库实现。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import pandas as pd
import requests

from sts.core.breaker import (
    DEFAULT_ATTEMPTS,
    DEFAULT_BACKOFF,
    DEFAULT_COOLDOWN,
    DEFAULT_FAIL_THRESHOLD,
    CircuitBreaker,
    call_with_backoff,
)
from sts.core.common import _call_with_timeout, _human_error, _safe_float
from sts.paths import CACHE_DIR


# ---------------------------------------------------------------------------
# 返回值与标准数据结构
# ---------------------------------------------------------------------------
@dataclass
class FeedResult:
    """统一的数据获取结果。

    ``data``: 日线为 ``pd.DataFrame``（中文列，``_normalize_history`` 可直接消费），
    实时快照为 ``dict``。``degraded`` 表示结果来自本地缓存而非在线接口。
    """

    ok: bool
    data: Any
    source: str = ""
    error: str = ""
    degraded: bool = False

    @property
    def frame(self) -> pd.DataFrame:
        return self.data if isinstance(self.data, pd.DataFrame) else pd.DataFrame()


@dataclass
class QuoteSnapshot:
    """实时快照的标准字段；腾讯/东财的原始字段在 ``raw`` 里保留。"""

    symbol: str
    name: str = ""
    price: Optional[float] = None
    prev_close: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    pct: Optional[float] = None
    volume: Optional[float] = None
    amount: Optional[float] = None
    turnover: Optional[float] = None
    volume_ratio: Optional[float] = None
    market_cap: Optional[float] = None
    float_cap: Optional[float] = None
    source: str = ""
    raw: Optional[Dict[str, Any]] = None

    @classmethod
    def from_mapping(cls, symbol: str, mapping: Dict[str, Any], source: str = "") -> "QuoteSnapshot":
        """从腾讯字段（中文 key）构造；东财 item/value 映射同样适用。"""
        def num(*keys: str) -> Optional[float]:
            for key in keys:
                if key in mapping:
                    value = _safe_float(mapping.get(key))
                    if value is not None:
                        return value
            return None

        return cls(
            symbol=symbol,
            name=str(mapping.get("名称") or "").strip(),
            price=num("最新", "现价"),
            prev_close=num("昨收", "昨收价"),
            open=num("今开", "开盘"),
            high=num("最高"),
            low=num("最低"),
            pct=num("涨幅", "涨跌幅"),
            volume=num("总手", "成交量"),
            amount=num("金额", "成交额"),
            turnover=num("换手", "换手率"),
            volume_ratio=num("量比"),
            market_cap=num("总市值"),
            float_cap=num("流通市值"),
            source=source,
            raw=dict(mapping),
        )


class EmptyData(ValueError):
    """接口返回空数据（视为一次失败，触发重试与切源）。"""


# ---------------------------------------------------------------------------
# 重试与熔断
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 通用小工具（market 模块继续从这里 re-export，保持旧导入路径可用）
# ---------------------------------------------------------------------------
def _exchange_prefix(symbol: str) -> str:
    """把 6 位代码转成腾讯/新浪接口需要的 sh/sz/bj 前缀。"""
    if symbol.startswith("920"):  # 北交所新代码段
        return "bj" + symbol
    if symbol.startswith(("5", "6", "9")):  # 沪市股票 / ETF / B 股
        return "sh" + symbol
    if symbol.startswith(("4", "8")):  # 北交所
        return "bj" + symbol
    return "sz" + symbol


def _canonicalize_fallback(raw: pd.DataFrame, source: str) -> pd.DataFrame:
    """把腾讯/新浪的英文列整理成东方财富的中文列，并统一单位。"""
    df = raw.copy()
    rename = {
        "date": "日期", "open": "开盘", "close": "收盘", "high": "最高",
        "low": "最低", "volume": "成交量", "amount": "成交额", "turnover": "换手率",
    }
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})
    needed = ["日期", "开盘", "收盘", "最高", "最低", "成交量"]
    if any(col not in df.columns for col in needed):
        raise ValueError(f"{source}返回字段不完整：{list(df.columns)}")
    # 腾讯/新浪成交量单位是“股”，统一成“手”（1 手 = 100 股）
    df["成交量"] = pd.to_numeric(df["成交量"], errors="coerce") / 100.0
    if "成交额" in df.columns:
        df["成交额"] = pd.to_numeric(df["成交额"], errors="coerce")
    if "换手率" in df.columns:
        # 腾讯/新浪的换手率是小数（0.0032），统一成百分数（0.32）
        df["换手率"] = pd.to_numeric(df["换手率"], errors="coerce") * 100.0
    return df


def _cache_path(symbol: str, adjust: str) -> Path:
    return CACHE_DIR / f"history_{symbol}_{adjust or 'none'}.csv"


def _read_cached_history(symbol: str, adjust: str) -> Optional[pd.DataFrame]:
    path = _cache_path(symbol, adjust)
    if not path.exists():
        return None
    try:
        df = pd.read_csv(path)
        return df if not df.empty else None
    except Exception:  # noqa: BLE001
        return None


def _write_cached_history(symbol: str, adjust: str, df: pd.DataFrame) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        df.to_csv(_cache_path(symbol, adjust), index=False)
    except Exception:  # noqa: BLE001
        pass


def _fetch_tencent_quote(symbol: str) -> Dict[str, Any]:
    """腾讯实时行情（东方财富 push2 被限流时使用）。"""
    url = f"https://qt.gtimg.cn/q={_exchange_prefix(symbol)}"
    resp = requests.get(
        url,
        timeout=8,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
    )
    resp.raise_for_status()
    resp.encoding = "gbk"
    text = resp.text.strip()
    if "=" not in text:
        raise ValueError("腾讯行情返回格式异常")
    payload = text.split("=", 1)[1].strip().strip(";").strip('"')
    fields = payload.split("~")
    if len(fields) < 50 or not fields[1].strip():
        raise ValueError("腾讯行情未返回有效数据")

    def num(index: int) -> Optional[float]:
        return _safe_float(fields[index])

    amount_wan = num(37)
    total_cap_yi = num(45)
    float_cap_yi = num(44)
    return {
        "名称": fields[1].strip(),
        "最新": num(3),
        "昨收": num(4),
        "今开": num(5),
        "总手": num(6),
        "涨跌": num(31),
        "涨幅": num(32),
        "最高": num(33),
        "最低": num(34),
        "金额": amount_wan * 10000 if amount_wan is not None else None,
        "换手": num(38),
        "市盈率": num(39),
        "量比": num(49),
        "总市值": total_cap_yi * 1e8 if total_cap_yi is not None else None,
        "流通市值": float_cap_yi * 1e8 if float_cap_yi is not None else None,
    }


def _akshare():
    import akshare as ak  # 延迟导入：没装 akshare 时也能读本地缓存

    return ak


# ---------------------------------------------------------------------------
# 数据源
# ---------------------------------------------------------------------------
class BaseDataFeed:
    """数据源协议。子类只需实现 ``history`` / ``quote``。"""

    name = "base"
    is_cache = False

    def history(self, symbol: str, start: str, end: str, adjust: str = "") -> pd.DataFrame:
        raise NotImplementedError

    def quote(self, symbol: str) -> Dict[str, Any]:
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover - 仅调试
        return f"<{self.__class__.__name__} name={self.name!r}>"


class TencentDataFeed(BaseDataFeed):
    name = "腾讯"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def history(self, symbol: str, start: str, end: str, adjust: str = "") -> pd.DataFrame:
        ak = _akshare()
        df = _call_with_timeout(
            ak.stock_zh_a_hist_tx,
            self.timeout,
            symbol=_exchange_prefix(symbol),
            start_date=start,
            end_date=end,
            adjust=adjust,
        )
        if df is None or df.empty:
            raise EmptyData("未返回数据")
        return _canonicalize_fallback(df, self.name)

    def quote(self, symbol: str) -> Dict[str, Any]:
        return _fetch_tencent_quote(symbol)


class EastmoneyDataFeed(BaseDataFeed):
    name = "东方财富"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def history(self, symbol: str, start: str, end: str, adjust: str = "") -> pd.DataFrame:
        ak = _akshare()
        df = _call_with_timeout(
            ak.stock_zh_a_hist,
            self.timeout,
            symbol=symbol,
            period="daily",
            start_date=start,
            end_date=end,
            adjust=adjust,
        )
        if df is None or df.empty:
            raise EmptyData("未返回数据")
        return df

    def quote(self, symbol: str) -> Dict[str, Any]:
        ak = _akshare()
        df = _call_with_timeout(
            ak.stock_bid_ask_em, 12.0, symbol=symbol
        )
        if df is None or df.empty:
            raise EmptyData("未返回数据")
        return dict(zip(df["item"].astype(str), df["value"]))


class SinaDataFeed(BaseDataFeed):
    name = "新浪"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def history(self, symbol: str, start: str, end: str, adjust: str = "") -> pd.DataFrame:
        ak = _akshare()
        df = _call_with_timeout(
            ak.stock_zh_a_daily,
            self.timeout,
            symbol=_exchange_prefix(symbol),
            start_date=start,
            end_date=end,
            adjust=adjust,
        )
        if df is None or df.empty:
            raise EmptyData("未返回数据")
        return _canonicalize_fallback(df, self.name)

    def quote(self, symbol: str) -> Dict[str, Any]:
        raise NotImplementedError("新浪不提供实时快照")


class LocalCacheDataFeed(BaseDataFeed):
    name = "本地缓存"
    is_cache = True

    def history(self, symbol: str, start: str, end: str, adjust: str = "") -> pd.DataFrame:
        df = _read_cached_history(symbol, adjust)
        if df is None or df.empty:
            raise EmptyData("未返回数据")
        return df

    def quote(self, symbol: str) -> Dict[str, Any]:
        raise EmptyData("缓存不提供实时快照")


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
class DataFeedRouter:
    """依次尝试各数据源，失败自动切下一个，最后落到本地缓存。"""

    def __init__(
        self,
        feeds: Optional[Sequence[BaseDataFeed]] = None,
        breaker: Optional[CircuitBreaker] = None,
        attempts: int = DEFAULT_ATTEMPTS,
        base_delay: float = DEFAULT_BACKOFF,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.feeds: List[BaseDataFeed] = list(
            feeds if feeds is not None
            else [TencentDataFeed(), EastmoneyDataFeed(), SinaDataFeed(), LocalCacheDataFeed()]
        )
        self.breaker = breaker or CircuitBreaker()
        self.attempts = max(1, int(attempts))
        self.base_delay = max(0.0, float(base_delay))
        self._sleep = sleep

    # -- 内部 ---------------------------------------------------------------
    def _run(
        self,
        kind: str,
        symbol: str,
        invoke: Callable[[BaseDataFeed], Any],
        *,
        cache_write: Optional[Callable[[pd.DataFrame], None]] = None,
    ) -> FeedResult:
        errors: List[str] = []
        for feed in self.feeds:
            key = f"{feed.name}|{kind}"
            if not feed.is_cache and not self.breaker.allow(key):
                left = self.breaker.cooldown_left(key)
                errors.append(f"{feed.name}：熔断冷却中（剩余 {int(left)}s）")
                continue
            try:
                data = call_with_backoff(
                    lambda f=feed: invoke(f),
                    attempts=self.attempts,
                    base_delay=self.base_delay,
                    sleep=self._sleep,
                )
                if data is None or (isinstance(data, pd.DataFrame) and data.empty):
                    raise EmptyData("未返回数据")
            except NotImplementedError:
                continue
            except Exception as exc:  # noqa: BLE001
                if not feed.is_cache:
                    self.breaker.record(key, False, str(exc))
                errors.append(_human_error(exc, feed.name))
                continue

            if not feed.is_cache:
                self.breaker.record(key, True)
                if cache_write is not None and isinstance(data, pd.DataFrame):
                    cache_write(data)
            return FeedResult(
                ok=True,
                data=data,
                source=feed.name,
                error="；".join(errors),
                degraded=feed.is_cache,
            )
        return FeedResult(
            ok=False,
            data={} if kind == "quote" else pd.DataFrame(),
            source="",
            error="；".join(errors),
            degraded=False,
        )

    # -- 对外 ---------------------------------------------------------------
    def history(self, symbol: str, start: str, end: str, adjust: str = "") -> FeedResult:
        return self._run(
            "history",
            symbol,
            lambda feed: feed.history(symbol, start, end, adjust),
            cache_write=lambda df: _write_cached_history(symbol, adjust, df),
        )

    def quote(self, symbol: str) -> FeedResult:
        return self._run("quote", symbol, lambda feed: feed.quote(symbol))

    def status(self) -> Dict[str, Any]:
        """给页面/排障用的数据源健康状态。"""
        return {
            "feeds": [f.name for f in self.feeds],
            "breaker": self.breaker.snapshot(),
        }


_ROUTER_LOCK = threading.Lock()
_ROUTER: Optional[DataFeedRouter] = None


def get_router() -> DataFeedRouter:
    global _ROUTER
    with _ROUTER_LOCK:
        if _ROUTER is None:
            _ROUTER = DataFeedRouter()
        return _ROUTER


def reset_router(router: Optional[DataFeedRouter] = None) -> None:
    """测试用：替换或清空全局路由。"""
    global _ROUTER
    with _ROUTER_LOCK:
        _ROUTER = router
