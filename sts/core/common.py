from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional


import numpy as np

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False

try:
    from pypinyin import Style as PinyinStyle, lazy_pinyin
    PYPINYIN_AVAILABLE = True
except Exception:  # noqa: BLE001
    PinyinStyle = None  # type: ignore
    lazy_pinyin = None  # type: ignore
    PYPINYIN_AVAILABLE = False

try:
    from sts.strategy import scanner as mkt_scanner
    SCANNER_AVAILABLE = True
except Exception:  # noqa: BLE001
    mkt_scanner = None  # type: ignore
    SCANNER_AVAILABLE = False

try:
    from sts.strategy import strategies as stg
    STRATEGIES_AVAILABLE = True
except Exception:  # noqa: BLE001
    stg = None  # type: ignore
    STRATEGIES_AVAILABLE = False

try:
    from sts.strategy import signal_engine as sig2
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

try:
    from sts.strategy import entry_rules as entry
    ENTRY_RULES_AVAILABLE = True
except Exception:  # noqa: BLE001
    entry = None  # type: ignore
    ENTRY_RULES_AVAILABLE = False

try:
    from sts.strategy import ignition as coil_engine
    COIL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    coil_engine = None  # type: ignore
    COIL_ENGINE_AVAILABLE = False

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception as exc:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

class DataUnavailable(Exception):
    """数据不可用（网络/接口/代码错误）的统一异常。"""

def _safe_float(value: Any) -> Optional[float]:
    """把 akshare/接口返回的各种奇怪值安全地转成 float。"""
    if value is None:
        return None
    if isinstance(value, (int, float, np.integer, np.floating)):
        f = float(value)
        return None if np.isnan(f) else f
    text = str(value).strip().replace(",", "")
    if text in ("", "-", "--", "None", "nan", "NaN"):
        return None
    try:
        f = float(text)
        return None if np.isnan(f) else f
    except (TypeError, ValueError):
        return None

def _positive_float(value: Any) -> Optional[float]:
    """价格/成交量等应大于 0；返回 None 表示无效。"""
    f = _safe_float(value)
    if f is None or f <= 0:
        return None
    return f

def _human_error(exc: Exception, context: str = "") -> str:
    """把底层异常翻译成给用户看的一句话。"""
    raw = str(exc) or exc.__class__.__name__
    if any(k in raw for k in ("timed out", "TimeoutError", "ReadTimeout", "ConnectTimeout",
                              "秒未响应")):
        msg = "请求超时"
    elif any(k in raw for k in ("限流", "请求过多", "RateLimit", "Push2RateLimit")):
        msg = "数据源请求过于频繁，已被临时限流，请稍后再试"
    elif any(k in raw for k in ("Connection", "Max retries", "NameResolution",
                                "getaddrinfo", "NewConnectionError", "urlopen")):
        msg = "网络连接失败"
    elif any(k in raw for k in ("JSON", "Expecting value", "decode")):
        msg = "数据源返回格式异常"
    else:
        msg = raw[:120] or "未知错误"
    return f"{context}：{msg}" if context else msg

def _call_with_retries(fn, *args, attempts: int = 2, delay: float = 0.6, **kwargs):
    """轻度重试（网络抖动时很常见）。"""
    last_exc: Optional[Exception] = None
    for i in range(max(1, attempts)):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if i < attempts - 1:
                time.sleep(delay * (i + 1))
    raise last_exc  # type: ignore[misc]

def _call_with_timeout(fn, timeout: float = 12.0, *args, **kwargs):
    """给没有 timeout 参数的 akshare 接口加一层线程超时保护。"""
    box: Dict[str, Any] = {"result": None, "error": None}

    def _target() -> None:
        try:
            box["result"] = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"请求超过 {timeout:.0f} 秒未响应")
    if box["error"] is not None:
        raise box["error"]
    return box["result"]

def _fmt_price(v: Any, digits: int = 2) -> str:
    f = _safe_float(v)
    return f"{f:,.{digits}f}" if f is not None else "—"

def _fmt_pct(v: Any, digits: int = 2, signed: bool = True) -> str:
    f = _safe_float(v)
    if f is None:
        return "—"
    return f"{f:+.{digits}f}%" if signed else f"{f:.{digits}f}%"

def _fmt_amount(v: Any) -> str:
    f = _safe_float(v)
    if f is None:
        return "—"
    if f >= 1e8:
        return f"{f / 1e8:,.2f} 亿"
    if f >= 1e4:
        return f"{f / 1e4:,.2f} 万"
    return f"{f:,.0f}"

def _fmt_volume(v: Any) -> str:
    f = _safe_float(v)
    if f is None:
        return "—"
    if f >= 1e4:
        return f"{f / 1e4:,.2f} 万手"
    return f"{f:,.0f} 手"

def _tone(v: Optional[float]) -> str:
    if v is None:
        return "flat"
    return "up" if v > 0 else ("down" if v < 0 else "flat")
