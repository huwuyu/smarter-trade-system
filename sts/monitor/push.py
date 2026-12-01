from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.parse
from datetime import datetime
from typing import Any, Dict


import requests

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

from sts.core.common import _safe_float
from sts.core.constants import PORTFOLIO_DIR
from sts.data.portfolio_store import _clean_stock_code
from sts.monitor.state import _MonitorState

def _normalize_webhook(url: Any) -> str:
    return re.sub(r"\s+", "", str(url or ""))

def _is_valid_webhook(url: Any) -> bool:
    return bool(re.match(r"^https?://[^\s]+$", _normalize_webhook(url)))

def _feishu_sign(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(
        string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")

def _send_bot_message(
    kind: str, url: str, text: str, secret: str = ""
) -> None:
    url = _normalize_webhook(url)
    if not url:
        raise ValueError("Webhook URL 为空")
    if not _is_valid_webhook(url):
        raise ValueError("Webhook URL 格式不正确：需以 http:// 或 https:// 开头。")
    secret = str(secret or "").strip()

    if kind == "飞书":
        payload: Dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
        if secret:
            timestamp = str(int(time.time()))
            payload["timestamp"] = timestamp
            payload["sign"] = _feishu_sign(secret, timestamp)
    elif kind == "钉钉":
        payload = {"msgtype": "text", "text": {"content": text}}
        if secret:
            timestamp = str(round(time.time() * 1000))
            string_to_sign = f"{timestamp}\n{secret}"
            sign = base64.b64encode(
                hmac.new(
                    secret.encode("utf-8"),
                    string_to_sign.encode("utf-8"),
                    digestmod=hashlib.sha256,
                ).digest()
            ).decode("utf-8")
            separator = "&" if "?" in url else "?"
            url = (
                f"{url}{separator}timestamp={timestamp}"
                f"&sign={urllib.parse.quote_plus(sign)}"
            )
    elif kind == "企业微信":
        payload = {"msgtype": "text", "text": {"content": text}}
    elif kind == "Telegram":
        # Telegram Bot API：URL 需带 chat_id（sendMessage?chat_id=...），正文用 text
        payload = {"text": text, "disable_web_page_preview": True}
    else:
        payload = {"text": text}

    resp = requests.post(url, json=payload, timeout=10)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}：{resp.text[:160]}")
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001
        data = {}
    if kind == "飞书":
        code = data.get("code", data.get("StatusCode"))
        if code not in (0, None):
            raise RuntimeError(
                f"飞书返回错误 {code}：{data.get('msg') or data.get('StatusMessage') or resp.text[:160]}"
            )
    elif kind in ("企业微信", "钉钉"):
        code = data.get("errcode")
        if code not in (0, None):
            raise RuntimeError(
                f"{kind}返回错误 {code}：{data.get('errmsg') or resp.text[:160]}"
            )

def _parse_price_alerts(text: str) -> Dict[str, Dict[str, float]]:
    alerts: Dict[str, Dict[str, float]] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[,，\s]+", line)
        if len(parts) < 3:
            continue
        code = _clean_stock_code(parts[0])
        upper = _safe_float(parts[1])
        lower = _safe_float(parts[2])
        if code and (upper is not None or lower is not None):
            alerts[code] = {"upper": upper or 0.0, "lower": lower or 0.0}
    return alerts

def _alert_allowed(key: tuple, state: _MonitorState, cooldown_seconds: int = 1800) -> bool:
    now = time.time()
    with state.lock:
        last = float(state.last_alert_at.get(key, 0.0))
        if now - last < cooldown_seconds:
            return False
        state.last_alert_at[key] = now
        return True

def _log_push(kind: str, code: str, ok: bool, detail: str = "") -> None:
    try:
        path = PORTFOLIO_DIR / "cache" / "push_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "kind": kind, "code": code, "ok": ok, "detail": detail[:120],
            }, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass

def _acquire_instance_lock():
    """跨进程单实例锁：返回文件句柄，拿不到返回 None。"""
    try:
        import fcntl

        path = PORTFOLIO_DIR / "cache" / "monitor.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return None
        return fh
    except Exception:  # noqa: BLE001
        return None
