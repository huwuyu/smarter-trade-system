"""多通道通知：Webhook（飞书/钉钉/企业微信）+ 桌面原生通知。

- :class:`WebhookNotifier` 复用 ``sts.monitor.push`` 的签名与错误处理，
  失败重试 2 次（共 3 次尝试）后写 ``push_log.jsonl``，不向上抛；
- :class:`DesktopNotifier` 优先 ``plyer``、其次 ``desktop-notifier``，
  两者都没装时安静降级（``available=False``），不影响监控；
- :class:`MultiNotifier` 把同一事件扇出到多个通道，单通道失败不拖累其他通道。

所有 ``send`` 都不应抛异常；事件总线负责兜底。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from sts.monitor.events import SignalEvent

_LEVEL_ORDER = {"info": 0, "alert": 1, "critical": 2}


class Notifier:
    name = "notifier"

    def send_event(self, event: SignalEvent) -> bool:  # pragma: no cover - 抽象
        raise NotImplementedError


class WebhookNotifier(Notifier):
    name = "webhook"

    def __init__(
        self,
        kind: str,
        url: str,
        secret: str = "",
        *,
        attempts: int = 3,
        retry_delay: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        sender: Optional[Callable[..., None]] = None,
        logger: Optional[Callable[..., None]] = None,
    ) -> None:
        self.kind = str(kind or "自定义 Webhook")
        self.url = str(url or "")
        self.secret = str(secret or "")
        self.attempts = max(1, int(attempts))
        self.retry_delay = max(0.0, float(retry_delay))
        self._sleep = sleep
        self._sender = sender
        self._logger = logger

    def _send(self, text: str) -> None:
        if self._sender is not None:
            self._sender(self.kind, self.url, text, self.secret)
            return
        from sts.monitor.push import _send_bot_message

        _send_bot_message(self.kind, self.url, text, self.secret)

    def _log(self, ok: bool, detail: str = "", event: Optional[SignalEvent] = None) -> None:
        try:
            if self._logger is not None:
                self._logger(ok, detail)
                return
            from sts.monitor.push import _log_push

            _log_push(
                event.kind if event else "通知",
                event.code if event else "-",
                ok, detail,
            )
        except Exception:  # noqa: BLE001
            pass

    def send_event(self, event: SignalEvent) -> bool:
        last = ""
        for attempt in range(self.attempts):
            try:
                self._send(event.message)
                self._log(True, event=event)
                return True
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[:160]
                if attempt < self.attempts - 1:
                    self._sleep(self.retry_delay * (attempt + 1))
        self._log(False, f"{event.kind} 推送失败：{last}", event=event)
        return False


class DesktopNotifier(Notifier):
    """系统级弹窗；无可用后端时静默降级。"""

    name = "desktop"

    def __init__(self, app_name: str = "STS 选股", min_level: str = "alert") -> None:
        self.app_name = app_name
        self.min_level = min_level if min_level in _LEVEL_ORDER else "alert"
        self._backend: Optional[Callable[[str, str], None]] = None
        self._resolved = False

    # -- 后端探测 -----------------------------------------------------------
    def _resolve(self) -> Optional[Callable[[str, str], None]]:
        if self._resolved:
            return self._backend
        self._resolved = True

        # 1) plyer（安装成本最低，macOS/Windows/Linux 都能用）
        try:
            from plyer import notification as _plyer  # type: ignore

            def _via_plyer(title: str, message: str) -> None:
                _plyer.notify(title=title, message=message[:240],
                              app_name=self.app_name, timeout=10)

            self._backend = _via_plyer
            return self._backend
        except Exception:  # noqa: BLE001
            pass

        # 2) desktop-notifier（异步 API，用后台线程跑）
        try:
            import asyncio

            from desktop_notifier import DesktopNotifier as _DN  # type: ignore

            notifier = _DN(app_name=self.app_name)

            def _via_dn(title: str, message: str) -> None:
                async def _run() -> None:
                    await notifier.send(title=title, message=message[:240])

                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(_run())
                else:  # 已在事件循环里：开线程避免阻塞
                    import threading

                    threading.Thread(target=lambda: asyncio.run(_run()), daemon=True).start()

            self._backend = _via_dn
            return self._backend
        except Exception:  # noqa: BLE001
            self._backend = None
            return None

    @property
    def available(self) -> bool:
        return self._resolve() is not None

    # -- 发送 ---------------------------------------------------------------
    def send_event(self, event: SignalEvent) -> bool:
        if _LEVEL_ORDER.get(event.level, 0) < _LEVEL_ORDER.get(self.min_level, 1):
            return True
        backend = self._resolve()
        if backend is None:
            return True  # 未安装依赖不是错误，静默跳过
        try:
            title = f"{self.app_name} · {event.kind}"
            body = event.message
            if event.code and event.code != "-":
                title += f" · {event.code}"
            backend(title, body)
            return True
        except Exception:  # noqa: BLE001
            return False


class MultiNotifier(Notifier):
    name = "multi"

    def __init__(self, notifiers: Iterable[Notifier]) -> None:
        self.notifiers: List[Notifier] = [n for n in notifiers if n is not None]

    def send_event(self, event: SignalEvent) -> bool:
        ok = True
        for notifier in self.notifiers:
            try:
                ok = notifier.send_event(event) and ok
            except Exception:  # noqa: BLE001 - 单通道异常不影响其他通道
                ok = False
        return ok

    def status(self) -> Dict[str, Any]:
        return {
            "channels": [n.name for n in self.notifiers],
            "desktop_available": next(
                (n.available for n in self.notifiers if isinstance(n, DesktopNotifier)), None
            ),
        }


class NullNotifier(Notifier):
    name = "null"

    def send_event(self, event: SignalEvent) -> bool:
        return True


def build_notifier(config: Optional[Dict[str, Any]] = None) -> MultiNotifier:
    """按监控配置组装通知通道（不联网、不探测时几乎零成本）。"""
    config = config or {}
    channels: List[Notifier] = []
    url = str(config.get("webhook") or "").strip()
    if url:
        channels.append(WebhookNotifier(
            str(config.get("bot_kind") or "自定义 Webhook"),
            url,
            str(config.get("bot_secret") or ""),
        ))
    if bool(config.get("desktop_notify", False)):
        channels.append(DesktopNotifier(
            app_name=str(config.get("desktop_app_name") or "STS 选股"),
            min_level=str(config.get("desktop_min_level") or "alert"),
        ))
    return MultiNotifier(channels)


def notify_level_for(kind: str) -> str:
    """把事件类型映射到提醒级别（决定是否弹桌面通知）。"""
    if kind in ("起爆", "过热", "买卖点", "涨跌提醒", "5日异动", "起爆拦截"):
        return "alert"
    if kind in ("熔断", "风控否决"):
        return "critical"
    return "info"
