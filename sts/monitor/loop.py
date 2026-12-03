from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from sts.paths import DATA_DIR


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

from sts.core.common import _human_error, _positive_float, _safe_float
from sts.core.constants import PORTFOLIO_DIR
from sts.data.portfolio_store import load_portfolio
from sts.monitor.pool import _COIL_BUILD, _chg_alert_reason, _digest_row, _ensure_coil_pool, _entry_rules, _fetch_watch_quotes, _format_digest, _vol_stats, _vol_threshold, _watch_codes, _watch_setup
from sts.monitor.events import EventBus, SignalEvent, append_event_log
from sts.monitor.notifier import build_notifier, notify_level_for
from sts.monitor.push import _acquire_instance_lock, _alert_allowed, _log_push, _send_bot_message
from sts.monitor.signals import _get_signal_snapshot, _intraday_signal_snapshot, evaluate_combined_signal
from sts.core.calendar import _market_open_now, _monitor_phase, _next_session_start
from sts.monitor.state import _MonitorState, _monitor_state

_ACTIVE_BUS: Optional[EventBus] = None


def _pick_gate(
    pick: Dict[str, Any], min_pct: float, overheat_pct: float, max_retrace: float
) -> tuple[bool, str]:
    """精选推送前的最后一道闸：返回 (是否推送, 拦截原因)。

    被拦截不占用冷却时间——早盘涨幅不够、午后才启动的票仍能在后面推出去。
    """
    pct = _safe_float(pick.get("pct")) or 0.0
    if pct < min_pct:
        return False, f"涨幅 {pct:.1f}% 低于 {min_pct:.1f}%"
    if pct >= overheat_pct:
        return False, f"涨幅 {pct:.1f}% 已拉升，等回踩"
    retrace = _safe_float(pick.get("retrace"))
    if retrace is not None and retrace >= max_retrace:
        return False, f"上影回吐 {retrace * 100:.0f}%"
    fund_net = _safe_float((pick.get("fund") or {}).get("main_net"))
    if fund_net is not None and fund_net <= 0:
        return False, "主力净流出"
    return True, ""


def _deliver(config: Dict[str, Any], state: _MonitorState, message: str,
             kind: str, code: str = "-") -> None:
    """把一条消息交给事件队列（非阻塞）；没有总线时同步发送兜底。"""
    global _ACTIVE_BUS
    event = SignalEvent(
        kind=str(kind), message=str(message), code=str(code or "-"),
        level=notify_level_for(str(kind)),
        meta={"bot": str(config.get("bot_kind") or "")},
    )
    append_event_log(event)
    bus = _ACTIVE_BUS
    if bus is not None:
        if not bus.emit(event):
            with state.lock:
                state.last_error = "推送队列已满，事件被丢弃"
        return
    try:
        _send_bot_message(
            config.get("bot_kind", "自定义 Webhook"),
            config.get("webhook", ""),
            message,
            config.get("bot_secret", ""),
        )
        _log_push(str(kind), str(code), True)
    except Exception as exc:  # noqa: BLE001
        _log_push(str(kind), str(code), False, _human_error(exc))
        with state.lock:
            state.last_error = f"{kind}推送失败：" + _human_error(exc)


def _monitor_loop(config: Dict[str, Any], state: _MonitorState) -> None:
    """对外入口：建总线 -> 跑循环 -> 无论怎么退出都收尾。"""
    global _ACTIVE_BUS
    notifier = build_notifier(config)
    bus = EventBus(
        notifier.send_event,
        maxsize=int(config.get("event_queue_size", 500) or 500),
    ).start()
    _ACTIVE_BUS = bus
    with state.lock:
        state.event_bus = bus
    try:
        _monitor_loop_body(config, state)
    finally:
        try:
            bus.stop()
        finally:
            _ACTIVE_BUS = None
            with state.lock:
                state.event_bus = None


def _monitor_loop_body(config: Dict[str, Any], state: _MonitorState) -> None:
    _lock = _acquire_instance_lock()
    if _lock is None:
        with state.lock:
            state.running = False
            state.last_error = "已有另一个监控实例在运行，本实例退出"
        print("[monitor] 已有实例在运行，退出", flush=True)
        return
    interval = max(1, int(config.get("interval", 1)))
    codes = _watch_codes(config)
    price_alerts = config.get("price_alerts", {})
    scan_enabled = str(config.get("watch_mode") or "") .startswith("全市场精选")
    push_mode = str(config.get("push_mode") or "event")
    digest_mode = push_mode == "digest"  # digest=定时汇总；event=事件触发
    alert_cooldown = max(5, int(config.get("alert_cooldown_min", 60))) * 60
    signal_cooldown = max(5, int(config.get("signal_cooldown_min", 60))) * 60
    digest_every = max(5, int(config.get("digest_interval", 30))) * 60
    last_digest = 0.0
    latest_picks: List[Dict[str, Any]] = []
    scan_every = max(5, int(config.get("scan_interval", 15))) * 60
    last_scan = 0.0
    # 全市场精选：一次扫更多候选、只推未过热的，且按「每轮/每日」双重限流。
    scan_shortlist = max(10, int(config.get("scan_shortlist", 30) or 30))
    scan_top = max(3, int(config.get("scan_top", 10) or 10))
    scan_min_pct = max(1.0, float(config.get("scan_min_pct", 1.5) or 1.5))
    scan_overheat = max(4.0, float(config.get("scan_overheat_pct", 6.0) or 6.0))
    scan_push_per_run = max(1, int(config.get("scan_push_per_run", 3) or 3))
    scan_push_daily = max(1, int(config.get("scan_push_daily", 12) or 12))
    pick_day = ""
    pick_sent_today = 0
    last_archive_day = ""

    while not state.stop.is_set():
        phase = _monitor_phase(datetime.now())
        with state.lock:
            state.phase = phase
        try:
            _hb = PORTFOLIO_DIR / "cache" / "monitor_heartbeat.json"
            _hb.parent.mkdir(parents=True, exist_ok=True)
            _hb.write_text(json.dumps({
                "ts": time.time(),
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "phase": phase,
                "bot": str(config.get("bot_kind") or ""),
            }, ensure_ascii=False), "utf-8")
        except Exception:  # noqa: BLE001
            pass
        # 盘前/盘中/收盘后都可以建池：后台线程，不阻塞监控
        if phase in ("盘前", "交易中", "已收盘"):
            try:
                _ensure_coil_pool(config)
            except Exception:  # noqa: BLE001
                pass
        # 盘前把观察池推一次，让人知道今天在等哪几只
        _minute_now = datetime.now().hour * 60 + datetime.now().minute
        if (phase in ("盘前", "交易中") and _minute_now < 10 * 60
                and not digest_mode and coil_engine is not None
                and bool(config.get("ignition_enabled", True))):
            try:
                _pool = coil_engine.load_pool()
                _today = date.today().isoformat()
                _items = _pool.get("items") or []
                with state.lock:
                    _need_push = state.coil_pushed_for != _today
                if (_need_push and _items
                        and str(_pool.get("for_date") or "") == _today
                        and _COIL_BUILD.get("status") != "running"):
                    _pool_msg = coil_engine.pool_message(
                        _pool, rules=_entry_rules(config)
                    )
                    try:
                        _deliver(config, state, _pool_msg, "蓄势池")
                    except Exception as exc:  # noqa: BLE001
                        _log_push("蓄势池", "-", False, _human_error(exc))
                        with state.lock:
                            state.last_error = "蓄势池推送失败：" + _human_error(exc)
                    _pushed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with state.lock:
                        state.coil_pushed_for = _today
                        state.alerts.append({"time": _pushed_at, "message": _pool_msg})
                        state.alerts = state.alerts[-50:]
            except Exception:  # noqa: BLE001
                pass
        if phase != "交易中":
            # 15:30 之后自动归档当天信号（每天只写一次，失败下一轮重试）
            _now_dt = datetime.now()
            if (phase == "已收盘"
                    and (_now_dt.hour * 60 + _now_dt.minute) >= 15 * 60 + 30
                    and last_archive_day != _now_dt.date().isoformat()):
                try:
                    from sts.monitor.archive import build_archive

                    res = build_archive(_now_dt.date().isoformat())
                    if res.get("path"):
                        last_archive_day = _now_dt.date().isoformat()
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "盘后归档失败：" + _human_error(exc)
            target = _next_session_start(datetime.now())
            wait = max(1.0, (target - datetime.now()).total_seconds())
            if phase == "盘前":
                wait = min(wait, 60.0)   # 盘前每分钟醒一次：建池失败可重试、心跳不中断
            elif phase == "已收盘" and datetime.now().hour < 17:
                wait = min(wait, 300.0)  # 收盘后再给几次建池重试机会
            state.stop.wait(wait)
            continue

        watch_codes = _watch_codes(config)
        codes = list(watch_codes)
        watch_set = set(watch_codes)
        rules = _entry_rules(config) if entry is not None else None
        regime: Optional[Dict[str, Any]] = None
        if sig2 is not None:
            try:
                regime = sig2.index_regime()
            except Exception:  # noqa: BLE001
                regime = None
        coil_pool: Dict[str, Any] = {}
        coil_index: Dict[str, Dict[str, Any]] = {}
        if coil_engine is not None and bool(config.get("ignition_enabled", True)):
            try:
                coil_pool = coil_engine.load_pool()
                if str(coil_pool.get("for_date") or "") == date.today().isoformat():
                    coil_index = coil_engine.pool_map(coil_pool)
                    codes = list(dict.fromkeys(codes + list(coil_index.keys())))
                else:
                    coil_pool, coil_index = {}, {}
            except Exception:  # noqa: BLE001
                coil_pool, coil_index = {}, {}
        errors: List[str] = []
        quotes, fetch_errors = _fetch_watch_quotes(codes)
        errors.extend(fetch_errors)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with state.lock:
            state.last_check = now
            state.last_error = "；".join(errors[:3])
            state.last_prices = {
                code: _safe_float(q.get("最新")) for code, q in quotes.items()
            }

        for code, quote in (quotes.items() if not digest_mode else []):
            name = str(quote.get("名称") or code)
            price = _positive_float(quote.get("最新"))
            chg = _safe_float(quote.get("涨幅"))
            chg_text = f"{chg:+.2f}%" if chg is not None else "—"
            _entry_recent = False
            with state.lock:
                _last_entry = max(
                    (
                        float(state.last_alert_at.get((code, "entry", act), 0.0))
                        for act in ("buy", "observe", "overheat")
                    ),
                    default=0.0,
                )
                _entry_recent = (time.time() - _last_entry) < 30 * 60

            # ---- 起爆 / 低吸：五日定位置 + 当日拐点 + 资金/大盘否决 ----
            _entry_sent = False
            if entry is not None and price is not None:
                setup = coil_index.get(code)
                if setup is None and code in watch_set:
                    setup = _watch_setup(code, rules)
                try:
                    trig = entry.intraday_trigger(quote, setup, rules, datetime.now())
                    fund = None
                    # 只有「五日通过 + 一级触发」才查资金，避免给几百只池内票打接口
                    if trig.get("level") == 1 and setup and setup.get("passed"):
                        try:
                            from sts.data import fund_flow as _ff
                            fund = _ff.fetch(code)
                        except Exception:  # noqa: BLE001
                            fund = None
                    decision = entry.decide(
                        quote, setup, fund, regime, rules, datetime.now()
                    )
                    action = str(decision.get("action") or "none")
                    if action in ("buy", "observe", "overheat"):
                        cooldown = max(5, int(rules.cooldown_min)) * 60
                        if _alert_allowed(
                            (code, "entry", action), state, cooldown_seconds=cooldown
                        ):
                            message = entry.entry_message(
                                decision, code, name, setup, datetime.now(), rules
                            )
                            if message:
                                try:
                                    _deliver(
                                        config, state, message,
                                        "过热" if action == "overheat" else "起爆",
                                        code,
                                    )
                                    with state.lock:
                                        state.alerts.append(
                                            {"time": now, "message": message}
                                        )
                                        state.alerts = state.alerts[-50:]
                                    _entry_sent = True
                                except Exception as exc:  # noqa: BLE001
                                    _log_push(
                                        "起爆", code, False, _human_error(exc)
                                    )
                                    with state.lock:
                                        state.last_error = (
                                            "起爆推送失败：" + _human_error(exc)
                                        )
                    elif action == "reject":
                        gate = decision.get("gate") or {}
                        if _alert_allowed(
                            (code, "entry_reject"), state, cooldown_seconds=3600
                        ):
                            reasons = "；".join((gate.get("reasons") or [])[:2])
                            _log_push("起爆拦截", code, True, reasons)
                            with state.lock:
                                state.alerts.append({
                                    "time": now,
                                    "message": f"【STS 拦截】{name}（{code}）{reasons or '未通过风控'}",
                                })
                                state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "起爆判断失败：" + _human_error(exc)
            if _entry_sent:
                _entry_recent = True

            # ---- 下跌风险：保留原「按个股波动」自适应阈值 ----
            key: Optional[tuple] = None
            reason = ""
            if (price is not None and chg is not None and chg < 0
                    and code in watch_set):
                th: Optional[float] = None
                try:
                    th = _vol_threshold(code)
                except Exception:  # noqa: BLE001
                    th = 3.0
                vr = _safe_float(quote.get("量比"))
                if th is not None and abs(chg) >= th:
                    if not (config.get("drop_alert_only_volume")
                            and vr is not None and vr < 1.5):
                        key = (code, "chg", "跌")
                        reason = _chg_alert_reason(chg, vr, th)
            pa = price_alerts.get(code) or {}
            if price is not None:
                if pa.get("upper") and price >= float(pa["upper"]):
                    key = (code, "upper", f"{float(pa['upper']):.2f}")
                    reason = f"价格 {price:.2f} 突破上限 {float(pa['upper']):.2f}"
                elif pa.get("lower") and price <= float(pa["lower"]):
                    key = (code, "lower", f"{float(pa['lower']):.2f}")
                    reason = f"价格 {price:.2f} 跌破下限 {float(pa['lower']):.2f}"

            if key is not None and _alert_allowed(key, state, cooldown_seconds=alert_cooldown):
                message = (
                    f"【STS 监控】{now}\n"
                    f"{name}（{code}）最新 {price:.2f}，涨跌幅 {chg_text}\n"
                    f"触发：{reason}"
                )
                try:
                    _deliver(config, state, message, "涨跌提醒", code)
                    with state.lock:
                        state.alerts.append({"time": now, "message": message})
                        state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    _log_push("涨跌提醒", code, False, _human_error(exc))
                    with state.lock:
                        state.last_error = "发送失败：" + _human_error(exc)

            # ---- 5 日累计异动（慢跌/慢涨也能发现）----
            if price is not None and not digest_mode and code in watch_set:
                try:
                    _st = _vol_stats(code)
                    _r5 = _st.get("ret5")
                    if _r5 is not None and abs(_r5) >= _st["w5_th"]:
                        _k5 = (code, "w5", "涨" if _r5 > 0 else "跌")
                        if _alert_allowed(_k5, state, cooldown_seconds=4 * 3600):
                            _m5 = (
                                f"【STS 5日异动】{now}\n"
                                f"{name}（{code}）{price:.2f}，今日 {chg_text}\n"
                                f"5日累计 {_r5:+.2f}%（该股5日阈值 {_st['w5_th']:.1f}%）"
                            )
                            _deliver(config, state, _m5, "5日异动", code)
                            with state.lock:
                                state.alerts.append({"time": now, "message": _m5})
                                state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "5日异动判断失败：" + _human_error(exc)

            if ((not digest_mode) and config.get("signal_enabled")
                    and price is not None and code in watch_set
                    and not _entry_recent):
                try:
                    snap = _get_signal_snapshot(code)
                    intra_snap = _intraday_signal_snapshot(code, quote)
                    sig = evaluate_combined_signal(price, snap, intra_snap, chg)
                    if sig["signal"] in ("买点信号", "卖点信号"):
                        sig_key = (code, "signal", sig["signal"])
                        if _alert_allowed(sig_key, state, cooldown_seconds=signal_cooldown):
                            detail_parts = []
                            if intra_snap:
                                vol_ratio = _safe_float(intra_snap.get("vol_ratio"))
                                flow = _safe_float(intra_snap.get("flow_large_total"))
                                rsi = _safe_float(intra_snap.get("rsi"))
                                if vol_ratio is not None:
                                    detail_parts.append(f"量比 {vol_ratio:.2f}")
                                if flow is not None:
                                    detail_parts.append(f"大单净额 {flow / 1e8:+.2f}亿")
                                if rsi is not None:
                                    detail_parts.append(f"分时RSI {rsi:.1f}")
                                volume_compare = _safe_float(
                                    intra_snap.get("volume_compare")
                                )
                                if volume_compare is not None:
                                    detail_parts.append(f"成交对比 {volume_compare:.2f}倍")
                                five_position = _safe_float(
                                    intra_snap.get("five_position")
                                )
                                if five_position is not None:
                                    detail_parts.append(f"5日位置 {five_position:.0f}%")
                                cycle_position = _safe_float(sig.get("cycle_position"))
                                if cycle_position is not None:
                                    detail_parts.append(f"60日位置 {cycle_position:.0f}%")
                                regime = str(sig.get("regime") or "")
                                if regime:
                                    detail_parts.append(regime)
                            detail_text = "；".join(detail_parts)
                            sig_message = (
                                f"【STS 买卖点】{now}\n"
                                f"{name}（{code}）最新 {price:.2f}，涨跌幅 {chg_text}\n"
                                f"综合判断：{sig['signal']}（评分 {sig['score']:+d}）\n"
                                + "\n".join(sig["reasons"][:8])
                            )
                            if detail_text:
                                sig_message += f"\n分时：{detail_text}"
                            _deliver(config, state, sig_message, "买卖点", code)
                            with state.lock:
                                state.alerts.append(
                                    {"time": now, "message": sig_message}
                                )
                                state.alerts = state.alerts[-50:]
                except Exception as exc:  # noqa: BLE001
                    with state.lock:
                        state.last_error = "买卖点判断失败：" + _human_error(exc)

        # ---- 三合一汇总推送（持仓 / 自选 / 优质股）----
        if digest_mode and time.time() - last_digest >= digest_every:
            last_digest = time.time()
            try:
                pf, _meta = load_portfolio()
                if "资产类型" in pf.columns:
                    pf = pf[pf["资产类型"].astype(str) != "场外基金"]
                hold = [str(r["代码"]).zfill(6) for _, r in pf.iterrows()
                        if (_safe_float(r.get("持仓数量")) or 0) > 0]
                watch = [str(r["代码"]).zfill(6) for _, r in pf.iterrows()
                         if (_safe_float(r.get("持仓数量")) or 0) <= 0 and str(r["代码"]).strip()]
                rows = {c: _digest_row(c, quotes.get(c) or {}) for c in list(dict.fromkeys(hold + watch))}
                message = _format_digest(rows, hold, watch, latest_picks, now)
                _deliver(config, state, message, "汇总")
                with state.lock:
                    state.alerts.append({"time": now, "message": message})
                    state.alerts = state.alerts[-50:]
            except Exception as exc:  # noqa: BLE001
                _log_push("汇总", "-", False, _human_error(exc))
                with state.lock:
                    state.last_error = "汇总推送失败：" + _human_error(exc)

        # ---- 全市场选股扫描（每 N 分钟一次，仅盘中 9:30–14:55）----
        # 选股只推「非持仓/非自选」且未过热的票，避免被自己的票占满名额；
        # 被拦截的候选不占用 6 小时冷却，等它回到可买区间还能再推。
        _now_min = datetime.now().hour * 60 + datetime.now().minute
        _in_scan_window = _market_open_now() and _now_min < 14 * 60 + 55
        if (scan_enabled and mkt_scanner is not None and _in_scan_window
                and time.time() - last_scan >= scan_every):
            last_scan = time.time()
            _scan_t0 = time.time()
            _scan_report: Dict[str, Any] = {}
            try:
                picks = mkt_scanner.scan_picks(
                    top=scan_top,
                    shortlist=scan_shortlist,
                    exclude_gem=bool(config.get("exclude_gem", True)),
                    pa_veto=bool(config.get("pa_veto_enabled", False)),
                    exclude_codes=sorted(watch_set),
                    overheat_pct=scan_overheat,
                    report=_scan_report,
                )
                _elapsed = time.time() - _scan_t0
                # 扫描过慢或已收盘，结果作废（避免收盘后才推送）
                if _elapsed > 120 or not _market_open_now():
                    with state.lock:
                        state.last_error = f"扫描耗时 {_elapsed:.0f}s 且已非盘中，结果已丢弃"
                    picks = []
                try:
                    import json as _json
                    _log = DATA_DIR / "cache" / "scan_log.jsonl"
                    with _log.open("a", encoding="utf-8") as fh:
                        fh.write(_json.dumps({
                            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "elapsed": round(time.time() - _scan_t0, 1),
                            "phase": state.phase, "picks": len(picks),
                            "codes": [p["code"] for p in picks],
                            "funnel": _scan_report,
                        }, ensure_ascii=False) + "\n")
                except Exception:  # noqa: BLE001
                    pass
                if digest_mode:
                    latest_picks = picks
                else:
                    _today_key = datetime.now().date().isoformat()
                    if pick_day != _today_key:
                        pick_day, pick_sent_today = _today_key, 0
                    _sent_this_scan = 0
                    for pick in picks:
                        if (_sent_this_scan >= scan_push_per_run
                                or pick_sent_today >= scan_push_daily):
                            break
                        code = str(pick.get("code") or "")
                        _ok, _why = _pick_gate(
                            pick, scan_min_pct, scan_overheat, rules.l2_retrace
                        )
                        if not _ok:
                            _log_push("选股拦截", code, True, _why)
                            continue
                        if not _alert_allowed(
                            (code, "pick", _today_key), state, cooldown_seconds=6 * 3600
                        ):
                            continue
                        message = mkt_scanner.message_for(pick).replace(
                            "【STS 选股】", "【STS 全市场精选】", 1
                        )
                        if regime and (
                            regime.get("state") == "risk_off"
                            or regime.get("long_trend") == "down"
                        ) and "中长期下降趋势" not in message:
                            message += "\n⚠️ 大盘 risk_off：仅观察，禁止开新仓"
                        _deliver(config, state, message, "选股", code)
                        with state.lock:
                            state.alerts.append({"time": now, "message": message})
                            state.alerts = state.alerts[-50:]
                        _sent_this_scan += 1
                        pick_sent_today += 1
            except Exception as exc:  # noqa: BLE001
                with state.lock:
                    state.last_error = "选股扫描失败：" + _human_error(exc)

        state.stop.wait(interval * 60)

def _start_monitor(config: Dict[str, Any]) -> None:
    state = _monitor_state()
    state.stop.clear()
    with state.lock:
        state.running = True
        state.last_error = ""
        state.last_check = ""
        state.alerts = []
        state.last_alert_at = {}
        state.phase = ""
        state.active_bot = str(config.get("bot_id") or config.get("name") or config.get("bot_kind") or "")
    state.thread = threading.Thread(
        target=_monitor_loop, args=(dict(config), state), daemon=True
    )
    state.thread.start()

def _stop_monitor() -> None:
    state = _monitor_state()
    state.stop.set()
    with state.lock:
        state.running = False
        state.active_bot = ""
