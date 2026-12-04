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


_KEY_LOCKS: dict[Hashable, threading.Lock] = {}


def _key_lock(key: Hashable) -> threading.Lock:
    with _LOCK:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[key] = lock
        return lock


def cached(
    key: Hashable,
    ttl: float,
    producer: Callable[[], Any],
    *,
    failed: Callable[[Any], bool] | None = None,
    fail_ttl: float = 10.0,
) -> Any:
    """命中直接返回；未命中调用 ``producer()`` 并缓存 ``ttl`` 秒。

    - single-flight：同一 key 并发未命中时，只有第一个调用方执行 ``producer``，
      其余调用方等待并复用结果（东方财富限流时，并发放大会让封禁时间更长）。
    - 负缓存：``failed(value)`` 为真时只缓存 ``fail_ttl`` 秒，限流期间不反复打上游。
    """
    hit = get(key)
    if hit is not None:
        return hit
    with _key_lock(key):
        hit = get(key)  # 等锁期间可能已被其他线程填充
        if hit is not None:
            return hit
        value = producer()
        use_ttl = fail_ttl if failed is not None and failed(value) else ttl
        return put(key, value, use_ttl)


def invalidate(prefix: str | None = None) -> None:
    """清缓存。``prefix`` 为 None 时全清（页头「刷新」按钮）。"""
    with _LOCK:
        if prefix is None:
            _STORE.clear()
            return
        for key in [k for k in _STORE if isinstance(k, str) and k.startswith(prefix)]:
            _STORE.pop(key, None)


__all__ = ["cached", "invalidate", "get", "put"]
