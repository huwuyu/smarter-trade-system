"""轻量 TTL 缓存：给接口层挡住重复的上游请求。

为什么不直接用 ``st.cache_data``：那套缓存绑定 Streamlit 运行时，脱离脚本上下文时
退化成「每次重新计算」并刷屏 ``missing ScriptRunContext`` 警告。这里用最朴素的
「字典 + 过期时间」，进程内共享，够用且没有副作用。

注意：缓存的是**原始返回值**，调用方不要就地修改返回对象。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Hashable

_LOCK = threading.Lock()
_STORE: dict[Hashable, tuple[float, Any]] = {}


def get(key: Hashable) -> Any | None:
    with _LOCK:
        hit = _STORE.get(key)
        if not hit:
            return None
        expires_at, value = hit
        if expires_at < time.time():
            _STORE.pop(key, None)
            return None
        return value


def put(key: Hashable, value: Any, ttl: float) -> Any:
    with _LOCK:
        _STORE[key] = (time.time() + ttl, value)
    return value


def cached(key: Hashable, ttl: float, producer: Callable[[], Any]) -> Any:
    """命中直接返回；未命中调用 ``producer()`` 并缓存 ``ttl`` 秒。"""
    hit = get(key)
    if hit is not None:
        return hit
    return put(key, producer(), ttl)


def invalidate(prefix: str | None = None) -> None:
    """清缓存。``prefix`` 为 None 时全清（页头「刷新」按钮）。"""
    with _LOCK:
        if prefix is None:
            _STORE.clear()
            return
        for key in [k for k in _STORE if isinstance(k, str) and k.startswith(prefix)]:
            _STORE.pop(key, None)


__all__ = ["cached", "invalidate", "get", "put"]
