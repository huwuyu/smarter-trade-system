from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from typing import Any, Dict, Optional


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

from sts.core.common import _human_error, _safe_float
from sts.core.constants import PORTFOLIO_DIR
from sts.data.portfolio_store import _clean_stock_code, load_portfolio
from sts.monitor.loop import _start_monitor, _stop_monitor
from sts.monitor.state import monitor_bot_config
from sts.monitor.push import _is_valid_webhook, _normalize_webhook, _parse_price_alerts, _send_bot_message
from sts.monitor.state import DEFAULT_SCOPE, _load_monitor_config, _monitor_state, _save_monitor_config

_BOT_KINDS = ["飞书", "钉钉", "企业微信", "Telegram", "自定义 Webhook"]


def _monitor_runner_pid() -> Optional[int]:
    pid_path = PORTFOLIO_DIR / "cache" / "monitor.pid"
    try:
        pid = int(pid_path.read_text("utf-8").strip())
        cmd = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, timeout=3,
        ).stdout
        return pid if "monitor_runner" in cmd else None
    except Exception:  # noqa: BLE001
        return None


def _stop_external_monitor() -> bool:
    """停止独立 monitor_runner；进程已不在时清理过期心跳并视为已停止。"""
    pid = _monitor_runner_pid()
    if not pid:
        (PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json").unlink(missing_ok=True)
        (PORTFOLIO_DIR / "cache" / "monitor.pid").unlink(missing_ok=True)
        return True
    try:
        os.kill(pid, signal.SIGTERM)
        time.sleep(0.4)
        (PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json").unlink(missing_ok=True)
        (PORTFOLIO_DIR / "cache" / "monitor.pid").unlink(missing_ok=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def _heartbeat_info() -> Dict[str, Any]:
    try:
        if not _monitor_runner_pid():
            return {}
        path = PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - float(data.get("ts") or 0)
        if age < 7200 or str(data.get("phase") or "") not in ("交易中", ""):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _bot_status(entry: Dict[str, Any], *, online: bool = False) -> str:
    if online or entry.get("tested"):
        return "已连接"
    hook = _normalize_webhook(entry.get("webhook"))
    if not hook:
        return "未配置"
    return "待测试"


def _delete_bot_config(cfg: Dict[str, Any], bots: Dict[str, Any], bot_id: str) -> bool:
    """删除机器人配置；如果它正在运行，先停止对应监控。"""
    state = _monitor_state()
    with state.lock:
        running = bool(state.running)
        active = str(state.active_bot or "")
    if running and active == bot_id:
        _stop_monitor()
    elif _heartbeat_info().get("bot") == bot_id and not _stop_external_monitor():
        st.error("无法停止独立监控进程，请先手动停止 monitor_runner 再删除。")
        return False
    bots.pop(bot_id, None)
    cfg["bots"] = bots
    if str(cfg.get("active_bot") or "") == bot_id:
        cfg["active_bot"] = ""
        cfg["auto_start"] = False
    _save_monitor_config(cfg)
    st.session_state["monitor_notice"] = "机器人配置及其监控已删除。"
    return True


def _bot_label(bot_id: str, entry: Dict[str, Any], *, online: bool = False) -> str:
    name = str(entry.get("name") or bot_id)
    kind = str(entry.get("bot_kind") or bot_id)
    head = name if name == kind else f"{name} · {kind}"
    return f"{head} · {_bot_status(entry, online=online)}"


def _render_monitor_settings() -> None:
    cfg = _load_monitor_config()
    bots = cfg.get("bots") if isinstance(cfg.get("bots"), dict) else {}
    scope = {**DEFAULT_SCOPE, **(cfg.get("scope") or {})}

    st.markdown("**机器人配置**")
    st.caption("默认折叠为一条；点开编辑，保存后自动收起。新增会追加一条新配置。")
    if st.button("➕ 新增机器人配置", key="monitor_add_bot_open"):
        st.session_state["monitor_add_open"] = True
        st.rerun()

    if st.session_state.get("monitor_add_open"):
        with st.container(border=True):
            st.markdown("**新增机器人**")
            c1, c2 = st.columns([1.2, 2.0])
            kind = c1.selectbox("机器人类型", _BOT_KINDS, key="monitor_new_kind")
            name = c2.text_input("配置名称", placeholder="例如：飞书-主账号", key="monitor_new_name")
            hook = st.text_input("Webhook URL", type="password", key="monitor_new_hook")
            secret = st.text_input("签名密钥（可选）", type="password", key="monitor_new_secret")
            a, b = st.columns(2)
            if a.button("保存机器人", type="primary", key="monitor_add_save"):
                base = f"{kind}-{int(time.time())}"
                bot_id = base
                n = 2
                while bot_id in bots:
                    bot_id = f"{base}-{n}"
                    n += 1
                bots[bot_id] = {
                    "name": str(name or kind).strip() or kind,
                    "bot_kind": kind,
                    "webhook": _normalize_webhook(hook),
                    "bot_secret": str(secret or "").strip(),
                    "tested": False,
                }
                cfg["bots"] = bots
                _save_monitor_config(cfg)
                st.session_state["monitor_add_open"] = False
                st.success("已新增机器人配置，请点开该条测试发送。")
                st.rerun()
            if b.button("取消", key="monitor_add_cancel"):
                st.session_state["monitor_add_open"] = False
                st.rerun()

    if not bots:
        st.info("还没有机器人配置；点击上方「➕ 新增机器人配置」开始。")
        return

    online_bot = str(_heartbeat_info().get("bot") or "")
    for bot_id, entry in bots.items():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or bot_id)
        kind = str(entry.get("bot_kind") or bot_id)
        row = st.columns([4.0, 0.8, 0.8])
        row[0].markdown(f"**{_bot_label(bot_id, entry, online=online_bot == bot_id)}**")
        if row[1].button("编辑", key=f"monitor_edit_btn_{bot_id}"):
            st.session_state["monitor_edit_bot"] = bot_id
            st.rerun()
        if row[2].button("删除", key=f"monitor_row_del_{bot_id}"):
            if _delete_bot_config(cfg, bots, bot_id):
                st.rerun()
        with st.expander(
            "编辑配置",
            expanded=str(st.session_state.get("monitor_edit_bot") or "") == bot_id,
        ):
            c1, c2 = st.columns([1.2, 2.0])
            new_kind = c1.selectbox(
                "机器人类型", _BOT_KINDS,
                index=_BOT_KINDS.index(kind) if kind in _BOT_KINDS else 0,
                key=f"monitor_kind_{bot_id}",
            )
            new_name = c2.text_input(
                "配置名称", value=name, key=f"monitor_name_{bot_id}"
            )
            existing_hook = str(entry.get("webhook") or "").strip()
            new_hook = st.text_input(
                "Webhook URL", type="password", value=existing_hook,
                key=f"monitor_hook_{bot_id}",
            )
            if existing_hook:
                st.caption("Webhook 已存在；留空保存表示不修改。")
            else:
                st.caption("Webhook 尚未配置；保存前必须填写。")
            new_secret = st.text_input(
                "签名密钥（可选）", type="password",
                value=str(entry.get("bot_secret") or ""), key=f"monitor_secret_{bot_id}",
            )
            b1, b2, b3 = st.columns(3)
            if b1.button("保存机器人", key=f"monitor_save_{bot_id}"):
                new_hook_text = _normalize_webhook(new_hook)
                if not new_hook_text and not existing_hook:
                    st.error("Webhook 尚未配置，不能保存空值；请先填写 Webhook URL。")
                else:
                    hook_value = new_hook_text or existing_hook
                    secret_value = str(new_secret or "").strip() or str(entry.get("bot_secret") or "").strip()
                    bots[bot_id] = {
                        **entry, "name": new_name, "bot_kind": new_kind,
                        "webhook": hook_value, "bot_secret": secret_value, "tested": False,
                    }
                    cfg["bots"] = bots
                    _save_monitor_config(cfg)
                    st.session_state["monitor_edit_bot"] = ""
                    st.session_state["monitor_notice"] = "机器人配置已保存。"
                    st.rerun()
            if b2.button("测试发送", key=f"monitor_test_{bot_id}"):
                hook = _normalize_webhook(new_hook) or existing_hook
                if not hook:
                    st.error("Webhook 尚未配置，请先填写。")
                else:
                    try:
                        _send_bot_message(new_kind, hook, "【STS】测试消息：机器人连接正常", new_secret)
                        bots[bot_id] = {
                            **entry, "name": new_name, "bot_kind": new_kind,
                            "webhook": hook, "bot_secret": str(new_secret or "").strip(),
                            "tested": True,
                        }
                        cfg["bots"] = bots
                        _save_monitor_config(cfg)
                        st.session_state["monitor_notice"] = "测试发送成功，机器人已连接。"
                        st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        st.error("测试失败：" + _human_error(exc))

    st.divider()
    st.markdown("**监控范围与策略**")
    _render_scope_settings(scope, cfg)


def _render_scope_settings(scope: Dict[str, Any], cfg: Dict[str, Any]) -> None:
    interval = st.selectbox("检查间隔（分钟）", [1, 5, 15], index=[1, 5, 15].index(int(scope.get("interval") or 1)), key="monitor_scope_interval")
    modes = ["我的持仓", "自定义代码", "全市场精选（沪深，不含科创）"]
    watch_mode = st.radio(
        "监控范围", modes,
        index=modes.index(scope.get("watch_mode")) if scope.get("watch_mode") in modes else 0,
        key="monitor_scope_watch_mode",
    )
    custom = ""
    if watch_mode.startswith("全市场精选"):
        holdings, _ = load_portfolio()
        stocks = holdings[holdings["资产类型"].astype(str) != "场外基金"]
        held, watching = [], []
        for _, row in stocks.iterrows():
            code = _clean_stock_code(row.get("代码"))
            if not code:
                continue
            (held if (_safe_float(row.get("持仓数量")) or 0) > 0 else watching).append(code)
        st.caption(
            f"持仓 {len(held)} 只 + 自选 {len(watching)} 只继续提醒；"
            "另扫描全市场（沪深，不含科创）推送精选，选股自动排除这些代码"
        )
    elif watch_mode == "我的持仓":
        holdings, _ = load_portfolio()
        codes = [_clean_stock_code(c) for c in holdings[holdings["资产类型"].astype(str) != "场外基金"]["代码"].tolist() if _clean_stock_code(c)]
        st.caption(f"共 {len(codes)} 只股票/ETF 持仓；场外基金不进入股票监控")
    else:
        custom = st.text_input("代码（逗号分隔）", value=str(scope.get("custom_codes") or ""), key="monitor_scope_custom")
    st.caption("全市场精选默认排除创业板 300/301 与科创板 688/689；如需创业板请关闭下方排除项。")
    price_text = st.text_area("价格提醒（可选，每行：代码,上限,下限）", value=str(scope.get("price_text") or ""), key="monitor_scope_price")
    exclude_gem = st.checkbox("选股排除创业板（300/301）", value=bool(scope.get("exclude_gem", True)), key="monitor_scope_gem")
    pa_veto = st.checkbox("PA 结构否决（可选）", value=bool(scope.get("pa_veto_enabled", False)), key="monitor_scope_pa")
    signal = st.checkbox("同时监控本地买卖点", value=bool(scope.get("signal_enabled", False)), key="monitor_scope_signal")
    ignition = st.checkbox("盘前蓄势池 + 盘中起爆（推荐）", value=bool(scope.get("ignition_enabled", True)), key="monitor_scope_ignition")
    desktop = st.checkbox("同时弹系统桌面通知", value=bool(scope.get("desktop_notify", False)), key="monitor_scope_desktop")
    with st.expander("起爆参数（高级，默认即可）", expanded=False):
        entry_vr = st.number_input("量比门槛", min_value=1.0, max_value=3.0, step=0.1, value=float(scope.get("entry_vr", 1.5)), key="monitor_scope_vr")
        entry_atr = st.number_input("动态阈值倍数（×近5日振幅）", min_value=0.8, max_value=3.0, step=0.1, value=float(scope.get("entry_atr_mult", 1.2)), key="monitor_scope_atr")
        c1, c2 = st.columns(2)
        l1 = c1.number_input("一级预警上限 %", min_value=3.0, max_value=6.0, step=0.1, value=max(3.0, float(scope.get("entry_l1_max", 3.8))), key="monitor_scope_l1")
        l2 = c2.number_input("二级过热阈值 %", min_value=4.0, max_value=10.0, step=0.1, value=float(scope.get("entry_l2_chg", 6.0)), key="monitor_scope_l2")
        c3, c4 = st.columns(2)
        ma5_min = c3.number_input("MA5偏离下限 %", min_value=-5.0, max_value=0.0, step=0.1, value=float(scope.get("entry_ma5_dev_min", -1.0)), key="monitor_scope_ma5_min")
        ma5_max = c4.number_input("MA5偏离上限 %", min_value=0.0, max_value=5.0, step=0.1, value=float(scope.get("entry_ma5_dev_max", 2.0)), key="monitor_scope_ma5_max")
        c5, c6 = st.columns(2)
        p5_min = c5.number_input("5日位置下限 %", min_value=0.0, max_value=50.0, step=1.0, value=float(scope.get("entry_pos5_min", 20.0)), key="monitor_scope_p5_min")
        p5_max = c6.number_input("5日位置上限 %", min_value=30.0, max_value=90.0, step=1.0, value=float(scope.get("entry_pos5_max", 45.0)), key="monitor_scope_p5_max")
    scan_overheat = float(scope.get("scan_overheat_pct", 6.0) or 6.0)
    scan_per_run = int(scope.get("scan_push_per_run", 3) or 3)
    scan_daily = int(scope.get("scan_push_daily", 12) or 12)
    if watch_mode.startswith("全市场精选"):
        with st.expander("全市场精选参数（高级，默认即可）", expanded=False):
            s1, s2, s3 = st.columns(3)
            scan_overheat = s1.number_input(
                "过热阈值 %（涨超即不追）", min_value=4.0, max_value=10.0, step=0.5,
                value=max(4.0, scan_overheat), key="monitor_scope_scan_overheat",
            )
            scan_per_run = s2.number_input(
                "每轮最多推几只", min_value=1, max_value=5, step=1,
                value=max(1, min(5, scan_per_run)), key="monitor_scope_scan_per_run",
            )
            scan_daily = s3.number_input(
                "每日最多推几只", min_value=1, max_value=30, step=1,
                value=max(1, min(30, scan_daily)), key="monitor_scope_scan_daily",
            )
            st.caption("只在盘中扫描；持仓/自选代码不占用精选名额，被拦截的候选也不消耗冷却时间。")
    if st.button("保存监控范围", key="monitor_save_scope"):
        cfg["scope"] = {
            **DEFAULT_SCOPE,
            "interval": int(interval), "watch_mode": watch_mode,
            "custom_codes": custom, "codes": [c for c in (_clean_stock_code(x) for x in re.split(r"[,，\s]+", custom)) if c] if watch_mode == "自定义代码" else [],
            "price_text": price_text, "price_alerts": _parse_price_alerts(price_text),
            "exclude_gem": bool(exclude_gem), "pa_veto_enabled": bool(pa_veto),
            "signal_enabled": bool(signal), "ignition_enabled": bool(ignition),
            "desktop_notify": bool(desktop), "event_queue_size": 500,
            "entry_vr": float(entry_vr), "entry_atr_mult": float(entry_atr),
            "entry_l1_max": float(l1), "entry_l2_chg": float(l2),
            "entry_ma5_dev_min": float(ma5_min), "entry_ma5_dev_max": float(ma5_max),
            "entry_pos5_min": float(p5_min), "entry_pos5_max": float(p5_max),
            "scan_overheat_pct": float(scan_overheat),
            "scan_push_per_run": int(scan_per_run), "scan_push_daily": int(scan_daily),
        }
        _save_monitor_config(cfg)
        st.success("监控范围已保存。")
def _render_monitor_start() -> None:
    cfg = _load_monitor_config()
    bots = cfg.get("bots") if isinstance(cfg.get("bots"), dict) else {}
    state = _monitor_state()
    with state.lock:
        running = bool(state.running)
        active_bot = str(state.active_bot or "")
        phase = str(state.phase or "")
    hb = _heartbeat_info()
    hb_bot = str(hb.get("bot") or "")

    if not bots:
        st.info("还没有机器人配置，先新增一条。")
    else:
        st.caption(f"共 {len(bots)} 个机器人；同一时间只运行一个。")

    for bot, entry in bots.items():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or bot)
        kind = str(entry.get("bot_kind") or bot)
        is_page_active = running and active_bot == bot
        external_active = (not running) and hb_bot == bot
        active = is_page_active or external_active
        light = "🟢" if active else "⚪"
        cols = st.columns([4.2, 0.65, 0.65, 0.65, 0.85])
        cols[0].markdown(f"### {light} {name} · {kind}")
        if cols[1].button("编辑", key=f"monitor_edit_btn_{bot}", width="stretch"):
            st.session_state["monitor_edit_bot"] = bot
            st.rerun()
        if active:
            if cols[2].button("停止", key=f"monitor_stop_{bot}", width="stretch"):
                stopped = True
                if is_page_active:
                    _stop_monitor()
                else:
                    stopped = _stop_external_monitor()
                if not stopped:
                    st.error("停止独立进程失败，请检查 monitor_runner。")
                else:
                    cfg["active_bot"] = ""
                    cfg["auto_start"] = False
                    _save_monitor_config(cfg)
                    st.session_state["monitor_notice"] = "监控已停止，机器人配置仍保留。"
                    st.rerun()
        else:
            if cols[2].button("启动", key=f"monitor_start_{bot}", width="stretch"):
                merged = monitor_bot_config(cfg, bot)
                if not _is_valid_webhook(merged.get("webhook")):
                    st.error("Webhook 尚未配置，不能启动监控。")
                else:
                    if running:
                        _stop_monitor()
                    _start_monitor(merged)
                    cfg["active_bot"] = bot
                    cfg["auto_start"] = True
                    _save_monitor_config(cfg)
                    st.session_state["monitor_notice"] = "监控已启动。"
                    st.rerun()
        if cols[3].button("删除", key=f"monitor_delete_{bot}", width="stretch"):
            if _delete_bot_config(cfg, bots, bot):
                st.rerun()
        if cols[4].button("最近提醒", key=f"monitor_alerts_{bot}", width="stretch"):
            st.session_state["monitor_show_alerts"] = not bool(st.session_state.get("monitor_show_alerts"))
            st.rerun()

        if str(st.session_state.get("monitor_edit_bot") or "") == bot:
            with st.container(border=True):
                c1, c2 = st.columns([1.2, 2.0])
                new_kind = c1.selectbox(
                    "机器人类型", _BOT_KINDS,
                    index=_BOT_KINDS.index(kind) if kind in _BOT_KINDS else 0,
                    key=f"monitor_kind_{bot}",
                )
                new_name = c2.text_input("配置名称", value=name, key=f"monitor_name_{bot}")
                existing_hook = str(entry.get("webhook") or "").strip()
                new_hook = st.text_input(
                    "Webhook URL", type="password", value=existing_hook,
                    key=f"monitor_hook_{bot}",
                )
                if existing_hook:
                    st.caption("Webhook 已存在；留空保存表示不修改。")
                else:
                    st.caption("Webhook 尚未配置；保存前必须填写。")
                new_secret = st.text_input(
                    "签名密钥（可选）", type="password",
                    value=str(entry.get("bot_secret") or ""), key=f"monitor_secret_{bot}",
                )
                if st.button("保存", type="primary", key=f"monitor_save_{bot}"):
                    hook = _normalize_webhook(new_hook) or existing_hook
                    if not hook:
                        st.error("Webhook 尚未配置，不能保存空值。")
                    else:
                        try:
                            _send_bot_message(new_kind, hook, "【STS】配置保存前测试：连接正常", new_secret)
                        except Exception as exc:  # noqa: BLE001
                            st.error("测试失败，未保存：" + _human_error(exc))
                        else:
                            bots[bot] = {
                                **entry, "name": new_name, "bot_kind": new_kind,
                                "webhook": hook,
                                "bot_secret": str(new_secret or "").strip() or str(entry.get("bot_secret") or "").strip(),
                                "tested": True,
                            }
                            cfg["bots"] = bots
                            _save_monitor_config(cfg)
                            st.session_state["monitor_edit_bot"] = ""
                            st.session_state["monitor_notice"] = "配置已保存，测试通过。"
                            st.rerun()
                if st.button("取消", key=f"monitor_edit_cancel_{bot}"):
                    st.session_state["monitor_edit_bot"] = ""
                    st.rerun()

    with st.container(border=True):
        if st.button("➕ 新增机器人", key="monitor_add_bot_open", width="stretch"):
            st.session_state["monitor_add_open"] = not bool(st.session_state.get("monitor_add_open"))
            st.rerun()
    if st.session_state.get("monitor_add_open"):
        with st.container(border=True):
            c1, c2 = st.columns([1.2, 2.0])
            kind = c1.selectbox("机器人类型", _BOT_KINDS, key="monitor_new_kind")
            name = c2.text_input("配置名称", placeholder="例如：飞书-主账号", key="monitor_new_name")
            hook = st.text_input("Webhook URL", type="password", key="monitor_new_hook")
            secret = st.text_input("签名密钥（可选）", type="password", key="monitor_new_secret")
            if st.button("保存", type="primary", key="monitor_add_save"):
                hook_text = _normalize_webhook(hook)
                if not hook_text:
                    st.error("Webhook 尚未配置，不能保存。")
                else:
                    try:
                        _send_bot_message(kind, hook_text, "【STS】配置保存前测试：连接正常", secret)
                    except Exception as exc:  # noqa: BLE001
                        st.error("测试失败，未保存：" + _human_error(exc))
                    else:
                        base = f"{kind}-{int(time.time())}"
                        bot_id = base
                        n = 2
                        while bot_id in bots:
                            bot_id = f"{base}-{n}"
                            n += 1
                        bots[bot_id] = {
                            "name": str(name or kind).strip() or kind,
                            "bot_kind": kind, "webhook": hook_text,
                            "bot_secret": str(secret or "").strip(), "tested": True,
                        }
                        cfg["bots"] = bots
                        _save_monitor_config(cfg)
                        st.session_state["monitor_add_open"] = False
                        st.session_state["monitor_notice"] = "机器人已新增，测试通过。"
                        st.rerun()
            if st.button("取消", key="monitor_add_cancel"):
                st.session_state["monitor_add_open"] = False
                st.rerun()

    if st.session_state.get("monitor_show_alerts"):
        with st.container(border=True):
            st.markdown("**最近提醒**")
            alerts = list(state.alerts)
            if not alerts:
                st.caption("暂无")
            for item in reversed(alerts[-10:]):
                st.text(f"{item['time']} {item['message'].replace(chr(10), ' | ')}")

    with st.expander("监控范围与策略", expanded=False):
        _render_scope_settings({**DEFAULT_SCOPE, **(cfg.get("scope") or {})}, cfg)


def render_monitor_page(cfg: Dict[str, Any]) -> None:
    """监控页：从「设置 → 监控推送」拆出来的运行态页面。"""
    st.subheader("🛰️ 监控")
    notice = st.session_state.pop("monitor_notice", "")
    if notice:
        st.success(notice)
    st.caption(
        "启动/暂停机器人、配置推送通道与监控范围。"
        "休市时启动会进入「已排程」，开市后自动运行。"
    )
    _render_monitor_start()
