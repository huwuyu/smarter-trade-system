"""轻量事件总线：监控循环只负责"发现"，推送/落盘在后台线程完成。

对应 docs/研究.md 2.3：用标准库 ``queue.Queue`` 做线程安全的事件队列，
``emit()`` 永不阻塞（队列满时丢弃最旧的并计数），单个通知失败不会拖死监控。

刻意不引入 asyncio / Celery / Redis：STS 的并发量级是"每分钟几十条"，
一个消费者线程足够，也更容易排查问题。
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from sts.paths import DATA_DIR

log = logging.getLogger("sts.events")


@dataclass
class SignalEvent:
    """一次待推送/待归档的事件。"""

    kind: str                     # 起爆 / 涨跌提醒 / 选股 / 汇总 / 蓄势池 ...
    message: str
    code: str = "-"
    level: str = "info"           # info | alert | critical
    meta: Dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind, "code": self.code, "message": self.message,
            "level": self.level, "meta": dict(self.meta),
            "ts": self.ts,
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.ts)),
        }


class EventBus:
    """单消费者线程事件队列。``handler`` 抛异常只记录，不影响后续事件。"""

    def __init__(
        self,
        handler: Callable[[SignalEvent], Any],
        *,
        maxsize: int = 500,
        name: str = "sts-event-bus",
    ) -> None:
        self.handler = handler
        self.queue: "queue.Queue[SignalEvent]" = queue.Queue(maxsize=max(1, int(maxsize)))
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._name = name
        self._counts: Dict[str, int] = {"emitted": 0, "delivered": 0, "failed": 0, "dropped": 0}
        self._lock = threading.Lock()

    # -- 生命周期 -----------------------------------------------------------
    def start(self) -> "EventBus":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        # 放一个哨兵唤醒阻塞在 get() 的消费者
        try:
            self.queue.put_nowait(SignalEvent(kind="_stop", message=""))
        except queue.Full:
            pass
        if self._thread:
            self._thread.join(timeout=max(0.0, timeout))
        self._thread = None

    # -- 生产/消费 ----------------------------------------------------------
    def emit(self, event: SignalEvent) -> bool:
        """非阻塞投递；队列满时丢最旧的，返回 False 表示发生过丢弃。"""
        ok = True
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            ok = False
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(event)
            except queue.Full:
                pass
        with self._lock:
            self._counts["emitted"] += 1
            if not ok:
                self._counts["dropped"] += 1
        return ok

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                event = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if event.kind == "_stop":
                    return
                self.handler(event)
                with self._lock:
                    self._counts["delivered"] += 1
            except Exception as exc:  # noqa: BLE001 - 消费者必须活着
                with self._lock:
                    self._counts["failed"] += 1
                log.warning("事件处理失败 kind=%s: %s", event.kind, exc)
            finally:
                self.queue.task_done()

    def drain(self, timeout: float = 5.0) -> bool:
        """等待队列清空（测试/退出前用），超时返回 False。"""
        deadline = time.time() + max(0.0, timeout)
        while time.time() < deadline:
            if self.queue.empty():
                return True
            time.sleep(0.02)
        return self.queue.empty()

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            counts = dict(self._counts)
        counts.update({"queue_size": self.queue.qsize(), "running": bool(
            self._thread and self._thread.is_alive()
        )})
        return counts


_EVENT_LOG_LOCK = threading.Lock()


def append_event_log(event: SignalEvent, path: Optional[Path] = None) -> None:
    """把事件追加到 ``data/cache/signal_events.jsonl``，供盘后归档复盘。

    这里记录的是"系统发现了什么"，与通知渠道是否成功无关，所以即使没配 Webhook
    也能在 ``history_signals`` 里看到当天的信号。
    """
    target = Path(path) if path else (DATA_DIR / "cache" / "signal_events.jsonl")
    try:
        with _EVENT_LOG_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
    except OSError:
        pass
