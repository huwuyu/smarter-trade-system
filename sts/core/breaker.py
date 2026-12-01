"""通用重试与熔断器（数据源 / LLM 供应商共用，避免重复实现）。"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

DEFAULT_FAIL_THRESHOLD = 3
DEFAULT_COOLDOWN = 600.0
DEFAULT_ATTEMPTS = 2
DEFAULT_BACKOFF = 0.4


def call_with_backoff(
    fn: Callable[[], Any],
    *,
    attempts: int = DEFAULT_ATTEMPTS,
    base_delay: float = DEFAULT_BACKOFF,
    max_delay: float = 4.0,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """指数退避重试；最后一次仍失败时抛出原始异常。"""
    last: Optional[Exception] = None
    for i in range(max(1, attempts)):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i < attempts - 1:
                sleep(min(max_delay, base_delay * (2 ** i)))
    assert last is not None
    raise last


@dataclass
class _BreakerState:
    failures: int = 0
    opened_at: float = 0.0
    open: bool = False
    last_error: str = ""


class CircuitBreaker:
    """按 key（``源名|数据类型``）统计连续失败，达到阈值后冷却一段时间。"""

    def __init__(
        self,
        fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
        cooldown: float = DEFAULT_COOLDOWN,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.fail_threshold = max(1, int(fail_threshold))
        self.cooldown = max(0.0, float(cooldown))
        self._clock = clock
        self._states: Dict[str, _BreakerState] = {}
        self._lock = threading.RLock()

    def allow(self, key: str) -> bool:
        """是否允许请求。冷却结束后的第一次请求放行（半开）。"""
        now = self._clock()
        with self._lock:
            state = self._states.get(key)
            if state is None or not state.open:
                return True
            if now - state.opened_at >= self.cooldown:
                # 半开：只放行一次试探，失败会立刻重新打开
                state.open = False
                state.failures = self.fail_threshold - 1
                return True
            return False

    def record(self, key: str, ok: bool, error: str = "") -> None:
        now = self._clock()
        with self._lock:
            state = self._states.setdefault(key, _BreakerState())
            if ok:
                state.failures = 0
                state.opened_at = 0.0
                state.open = False
                state.last_error = ""
                return
            state.failures += 1
            state.last_error = str(error or "")[:120]
            if state.failures >= self.fail_threshold and not state.open:
                state.opened_at = now
                state.open = True

    def cooldown_left(self, key: str) -> float:
        now = self._clock()
        with self._lock:
            state = self._states.get(key)
            if state is None or not state.open:
                return 0.0
            return max(0.0, self.cooldown - (now - state.opened_at))

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {
                key: {
                    "failures": state.failures,
                    "open": state.open,
                    "cooldown_left": self.cooldown_left(key),
                    "last_error": state.last_error,
                }
                for key, state in self._states.items()
            }

    def reset(self) -> None:
        with self._lock:
            self._states.clear()


