"""行情落库缓存：带绝对失效时间的本地 pickle 缓存。

与 ``json_cache`` 的区别：这里存 DataFrame / dict，使用绝对 ``expires_at``，
过期规则由交易日历计算（见 ``sts.core.calendar.market_cache_expires_at``）。
"""
from __future__ import annotations

import hashlib
import pickle
import time
from pathlib import Path
from typing import Any, Optional

from sts.paths import CACHE_DIR

_CACHE_DIR = CACHE_DIR / "market"
_VERSION = "v1"


def _path(key: str) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return _CACHE_DIR / f"{_VERSION}_{digest}.pkl"


def get(key: str, *, now: Optional[float] = None) -> Any:
    """未过期返回数据，否则返回 None；任何异常都当 miss。"""
    path = _path(key)
    try:
        if not path.exists():
            return None
        with path.open("rb") as fh:
            payload = pickle.load(fh)
        expires_at = float(payload.get("expires_at") or 0)
        if (now or time.time()) >= expires_at:
            return None
        return payload.get("data")
    except Exception:  # noqa: BLE001
        return None


def put(key: str, data: Any, *, expires_at: float) -> None:
    path = _path(key)
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("wb") as fh:
            pickle.dump({"expires_at": float(expires_at), "data": data}, fh, protocol=4)
        tmp.replace(path)
    except Exception:  # noqa: BLE001
        pass


def clear() -> None:
    try:
        for path in _CACHE_DIR.glob(f"{_VERSION}_*.pkl"):
            path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
