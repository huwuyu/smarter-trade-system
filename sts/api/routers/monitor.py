"""监控接口（S11）：机器人配置、启停、运行日志、股票池、推送配置。

注意：监控循环是**进程内线程**，API 进程与 ``monitor_runner.py`` 是两种运行方式，
两者靠 ``data/cache/monitor.lock`` 的单实例文件锁互斥（沿用原实现）。
因此这里既报告「本进程内的线程状态」，也报告「心跳文件」，避免把
「监控在另一个进程跑」误显示成「未启动」。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from sts.api.serializers import clean
from sts.paths import DATA_DIR

router = APIRouter(tags=["monitor"])

HEARTBEAT_FILE = DATA_DIR / "cache" / "monitor_heartbeat.json"
HEARTBEAT_FRESH_SECONDS = 180


# ---------------------------------------------------------------------------
# 进程内监控状态（不依赖 Streamlit 的 cache_resource）
# ---------------------------------------------------------------------------
class _ApiMonitorState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.running = False
        self.last_check = ""
        self.last_error = ""
        self.alerts: list[dict[str, str]] = []
        self.last_prices: dict[str, float | None] = {}
        self.last_alert_at: dict[tuple, float] = {}
        self.phase = ""
        self.active_bot = ""
        self.coil_pushed_for = ""
        self.event_bus = None


_STATE = _ApiMonitorState()


def _heartbeat() -> dict[str, Any]:
    try:
        raw = json.loads(HEARTBEAT_FILE.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    ts = float(raw.get("ts") or 0)
    raw["age_seconds"] = round(time.time() - ts, 1) if ts else None
    raw["fresh"] = bool(ts and (time.time() - ts) < HEARTBEAT_FRESH_SECONDS)
    return raw


@router.get("/monitor/state")
def monitor_state() -> dict[str, Any]:
    """机器人状态：本进程线程 + 外部进程心跳，二者取并集。"""
    from sts.monitor.state import _load_monitor_config

    config = _load_monitor_config()
    hb = _heartbeat()
    with _STATE.lock:
        local = {
            "running": _STATE.running,
            "active_bot": _STATE.active_bot,
            "phase": _STATE.phase,
            "last_check": _STATE.last_check,
            "last_error": _STATE.last_error,
            "alerts": list(_STATE.alerts[-20:]),
        }

    bots = []
    for bot_id, entry in (config.get("bots") or {}).items():
        bots.append(clean({
            "id": bot_id,
            "name": (entry or {}).get("name") or bot_id,
            "kind": (entry or {}).get("bot_kind") or bot_id,
            "tested": bool((entry or {}).get("tested")),
            "has_webhook": bool(str((entry or {}).get("webhook") or "").strip()),
        }))

    external_running = bool(hb.get("fresh"))
    return clean({
        "bots": bots,
        "active_bot": config.get("active_bot") or "",
        "auto_start": bool(config.get("auto_start")),
        "scope": config.get("scope") or {},
        "running": local["running"] or external_running,
        "runner": {
            "in_process": local["running"],
            "external_process": external_running,
            "phase": local["phase"] or hb.get("phase") or "",
            "last_check": local["last_check"] or hb.get("time") or "",
            "last_error": local["last_error"],
            "heartbeat": hb,
        },
        "alerts": local["alerts"] if local["alerts"] else [],
    })


@router.get("/monitor/logs")
def monitor_logs(limit: int = 50) -> dict[str, Any]:
    """运行日志：优先读推送日志文件，缺失时回退到本进程内存提醒。"""
    candidates = [DATA_DIR / "cache" / "push_log.csv", DATA_DIR / "push_log.csv"]
    rows: list[dict[str, Any]] = []
    source = ""
    for path in candidates:
        if not path.exists():
            continue
        try:
            import pandas as pd

            frame = pd.read_csv(path)
        except Exception:  # noqa: BLE001
            continue
        frame = frame.tail(limit)
        rows = frame.to_dict(orient="records")
        source = path.name
        break
    if not rows:
        with _STATE.lock:
            rows = [
                {"time": a.get("time", ""), "message": a.get("message", ""), "kind": "提醒"}
                for a in _STATE.alerts[-limit:]
            ]
        source = "内存"
    return clean({"rows": list(reversed(rows)), "source": source, "count": len(rows)})


class StartPayload(BaseModel):
    bot_id: str | None = None


@router.post("/monitor/start")
def start(payload: StartPayload | None = None) -> dict[str, Any]:
    """在本 API 进程内启动监控线程。"""
    from sts.monitor.loop import _start_monitor
    from sts.monitor.push import _is_valid_webhook
    from sts.monitor.state import _load_monitor_config, monitor_bot_config

    config = _load_monitor_config()
    bot_id = (payload.bot_id if payload else None) or str(config.get("active_bot") or "")
    bots = config.get("bots") or {}
    if not bot_id or bot_id not in bots:
        raise HTTPException(status_code=400, detail="没有可启动的机器人，请先在设置里保存配置")
    merged = monitor_bot_config(config, bot_id)
    if not _is_valid_webhook(merged.get("webhook")):
        raise HTTPException(status_code=400, detail="该机器人没有有效 Webhook，无法启动")
    if _STATE.running:
        return clean({"ok": True, "already": True, "bot": bot_id})

    _STATE.stop.clear()
    with _STATE.lock:
        _STATE.running = True
        _STATE.last_error = ""
        _STATE.last_check = ""
        _STATE.alerts = []
        _STATE.phase = ""
        _STATE.active_bot = bot_id
    _STATE.thread = threading.Thread(
        target=_start_monitor, args=(merged,), daemon=True, name="sts-api-monitor"
    )
    _STATE.thread.start()
    return clean({"ok": True, "bot": bot_id, "started_at": datetime.now().isoformat()})


@router.post("/monitor/stop")
def stop() -> dict[str, Any]:
    from sts.monitor.loop import _stop_monitor

    _stop_monitor()
    with _STATE.lock:
        _STATE.running = False
        _STATE.active_bot = ""
    return clean({"ok": True, "stopped_at": datetime.now().isoformat()})


class BotPayload(BaseModel):
    webhook: str = ""
    secret: str = ""
    name: str = ""
    tested: bool = False


@router.put("/monitor/bots/{bot_id}")
def save_bot(bot_id: str, payload: BotPayload) -> dict[str, Any]:
    """保存机器人连接信息；留空的 Webhook/密钥表示「不修改原值」。"""
    from sts.monitor.state import _load_monitor_config, _save_monitor_config

    config = _load_monitor_config()
    bots = dict(config.get("bots") or {})
    entry = dict(bots.get(bot_id) or {"bot_kind": bot_id})
    if payload.webhook.strip():
        entry["webhook"] = payload.webhook.strip()
    if payload.secret.strip():
        entry["bot_secret"] = payload.secret.strip()
    if payload.name.strip():
        entry["name"] = payload.name.strip()
    entry["tested"] = bool(payload.tested)
    bots[bot_id] = entry
    config["bots"] = bots
    _save_monitor_config(config)
    return clean({"ok": True, "bot": bot_id, "has_webhook": bool(entry.get("webhook"))})


@router.delete("/monitor/bots/{bot_id}")
def delete_bot(bot_id: str) -> dict[str, Any]:
    from sts.monitor.state import _load_monitor_config, _save_monitor_config

    config = _load_monitor_config()
    bots = dict(config.get("bots") or {})
    if bot_id not in bots:
        raise HTTPException(status_code=404, detail=f"没有机器人 {bot_id}")
    if _STATE.running and _STATE.active_bot == bot_id:
        from sts.monitor.loop import _stop_monitor

        _stop_monitor()
        _STATE.running = False
        _STATE.active_bot = ""
    bots.pop(bot_id, None)
    config["bots"] = bots
    if config.get("active_bot") == bot_id:
        config["active_bot"] = ""
    _save_monitor_config(config)
    return clean({"ok": True, "removed": bot_id})


class ScopePayload(BaseModel):
    scope: dict[str, Any]


@router.put("/monitor/scope")
def save_scope(payload: ScopePayload) -> dict[str, Any]:
    """保存监控范围与策略参数（全市场精选阈值、起爆参数等）。"""
    from sts.monitor.state import DEFAULT_SCOPE, _load_monitor_config, _save_monitor_config

    config = _load_monitor_config()
    merged = {**DEFAULT_SCOPE, **(config.get("scope") or {}), **(payload.scope or {})}
    config["scope"] = merged
    _save_monitor_config(config)
    return clean({"ok": True, "scope": merged})


@router.get("/monitor/pool")
def pool() -> dict[str, Any]:
    """监控关注的股票池（持仓 + 自选 + 自定义）。"""
    from sts.monitor.pool import _watch_codes
    from sts.monitor.state import _load_monitor_config, monitor_bot_config

    config = _load_monitor_config()
    bot = str(config.get("active_bot") or "")
    if not bot or bot not in (config.get("bots") or {}):
        return clean({"codes": [], "count": 0})
    merged = monitor_bot_config(config, bot)
    codes = _watch_codes(merged)
    return clean({"codes": codes, "count": len(codes), "watch_mode": merged.get("watch_mode")})


@router.post("/monitor/test")
def test_push(payload: StartPayload | None = None) -> dict[str, Any]:
    """发一条测试消息，验证 Webhook 可用。"""
    from sts.monitor.push import _is_valid_webhook, _send_bot_message
    from sts.monitor.state import _load_monitor_config, monitor_bot_config

    config = _load_monitor_config()
    bot_id = (payload.bot_id if payload else None) or str(config.get("active_bot") or "")
    bots = config.get("bots") or {}
    if not bot_id or bot_id not in bots:
        raise HTTPException(status_code=400, detail="没有可测试的机器人")
    merged = monitor_bot_config(config, bot_id)
    webhook = merged.get("webhook")
    if not _is_valid_webhook(webhook):
        raise HTTPException(status_code=400, detail="Webhook 格式不正确")
    try:
        _send_bot_message(
            str(merged.get("bot_kind") or bot_id),
            webhook,
            f"【STS 测试】{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 推送通道正常。",
            secret=str(merged.get("bot_secret") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"发送失败：{exc}") from exc
    return clean({"ok": True, "bot": bot_id})
