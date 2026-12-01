"""轻量 JSON 缓存：内存 + 本地文件双层，失败静默降级。

行情/指数/公告这些"可接受短暂过期"的数据统一走这里：
- 进程内命中直接返回（快）；
- 文件 mtime 在 TTL 内也算命中（跨进程/重启后仍有效）；
- 任何读写异常都只当作 miss，不阻塞主流程。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from sts.paths import CACHE_DIR

_LOCK = threading.Lock()
_MEM: Dict[str, Dict[str, Any]] = {}


def read_cache(name: str, ttl: float) -> Any:
    now = time.time()
    with _LOCK:
        mem = _MEM.get(name)
    if mem and now - mem["ts"] < ttl:
        return mem["data"]
    path = CACHE_DIR / f"{name}.json"
    try:
        if path.exists() and now - path.stat().st_mtime < ttl:
            data = json.loads(path.read_text("utf-8"))
            with _LOCK:
                _MEM[name] = {"ts": now, "data": data}
            return data
    except Exception:  # noqa: BLE001
        pass
    return None


def write_cache(name: str, data: Any) -> None:
    with _LOCK:
        _MEM[name] = {"ts": time.time(), "data": data}
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / f"{name}.json").write_text(
            json.dumps(data, ensure_ascii=False), "utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def clear_caches() -> None:
    """测试用：清空内存缓存（文件缓存由 TTL 控制）。"""
    with _LOCK:
        _MEM.clear()


def cache_path(name: str) -> Optional[Path]:
    return CACHE_DIR / f"{name}.json"
