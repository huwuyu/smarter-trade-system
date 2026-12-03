from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional


import streamlit as st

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

from sts.core.constants import PORTFOLIO_DIR

class _MonitorState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.running = False
        self.last_check = ""
        self.last_error = ""
        self.alerts: List[Dict[str, str]] = []
        self.last_prices: Dict[str, Optional[float]] = {}
        self.last_alert_at: Dict[tuple, float] = {}
        self.phase = ""
        self.active_bot = ""
        self.coil_pushed_for = ""
        self.event_bus = None

@st.cache_resource(show_spinner=False)
def _monitor_state() -> _MonitorState:
    """跨 Streamlit rerun 保留的监控状态。"""
    return _MonitorState()

_MONITOR_CONFIG_PATH = PORTFOLIO_DIR / "monitor_config.json"

DEFAULT_SCOPE: Dict[str, Any] = {
    "interval": 1,
    "watch_mode": "我的持仓",
    "codes": [],
    "custom_codes": "",
    "price_text": "",
    "price_alerts": {},
    "signal_enabled": False,
    "exclude_gem": True,
    "pa_veto_enabled": False,
    "ignition_enabled": True,
    "desktop_notify": False,
    "entry_vr": 1.5,
    "entry_atr_mult": 1.2,
    "entry_l1_max": 3.8,
    "entry_l2_chg": 6.0,
    "entry_ma5_dev_min": -1.0,
    "entry_ma5_dev_max": 2.0,
    "entry_pos5_min": 20.0,
    "entry_pos5_max": 45.0,
    "scan_shortlist": 30,
    "scan_top": 10,
    "scan_min_pct": 1.5,
    "scan_overheat_pct": 6.0,
    "scan_push_per_run": 3,
    "scan_push_daily": 12,
}
_SCOPE_KEYS = tuple(DEFAULT_SCOPE)


def _split_scope(entry: Dict[str, Any]) -> Dict[str, Any]:
    out = {key: entry[key] for key in _SCOPE_KEYS if key in entry}
    # 兼容旧保存：机器人条目里带整套监控参数时，迁移到 scope。
    return out


def _load_monitor_config() -> Dict[str, Any]:
    try:
        if _MONITOR_CONFIG_PATH.exists():
            raw = json.loads(_MONITOR_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw.get("bots"), dict):
                cfg = dict(raw)
                cfg.setdefault("scope", {})
                for key, value in cfg["bots"].items():
                    if not isinstance(value, dict):
                        continue
                    value.setdefault("bot_kind", key)
                    value.setdefault("name", key)
                if not cfg["scope"]:
                    active = str(cfg.get("active_bot") or "")
                    first = cfg["bots"].get(active) or next(iter(cfg["bots"].values()), {})
                    cfg["scope"] = {**DEFAULT_SCOPE, **_split_scope(first or {})}
                    _save_monitor_config(cfg)
                # scope 独立后，机器人条目只保留连接信息，避免旧字段覆盖全局策略。
                changed = False
                for entry in cfg["bots"].values():
                    if not isinstance(entry, dict):
                        continue
                    for key in _SCOPE_KEYS:
                        if key in entry:
                            entry.pop(key, None)
                            changed = True
                if changed:
                    _save_monitor_config(cfg)
                return cfg
            # 更老的单机器人格式
            bot = str(raw.get("bot_kind") or "飞书")
            entry = {
                key: value for key, value in raw.items()
                if key not in ("bot_kind", "tested", "active_bot", "auto_start")
            }
            entry["bot_kind"] = bot
            entry["name"] = bot
            entry["tested"] = False
            migrated = {
                "bots": {bot: entry},
                "scope": {**DEFAULT_SCOPE, **_split_scope(entry)},
                "active_bot": "",
                "auto_start": False,
            }
            _save_monitor_config(migrated)
            return migrated
    except Exception:  # noqa: BLE001
        pass
    return {"bots": {}, "scope": dict(DEFAULT_SCOPE), "active_bot": "", "auto_start": False}


def monitor_bot_config(config: Dict[str, Any], bot_id: str) -> Dict[str, Any]:
    """合并全局监控范围 + 单个机器人配置。"""
    bots = config.get("bots") or {}
    entry = dict(bots.get(bot_id) or {})
    scope = {**DEFAULT_SCOPE, **(config.get("scope") or {})}
    merged = {**scope, **entry}
    merged["bot_kind"] = str(entry.get("bot_kind") or bot_id or "")
    merged["bot_id"] = bot_id
    return merged

def _save_monitor_config(config: Dict[str, Any]) -> None:
    try:
        PORTFOLIO_DIR.mkdir(parents=True, exist_ok=True)
        _MONITOR_CONFIG_PATH.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001
        pass
