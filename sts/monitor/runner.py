"""独立监控进程：不依赖浏览器页面，开机即可运行。

用法：cd sts && .venv/bin/python monitor_runner.py

行为：
- 读取 data/monitor_config.json 里 active_bot 对应的配置
- 直接跑 _monitor_loop（行情、涨跌提醒、买卖点、全市场选股）
- 每轮写 data/cache/monitor_heartbeat.json，页面可看到「监控进程在线」

注意：跑这个进程时请把配置里的 auto_start 关掉，
否则页面打开时 Streamlit 进程会再启动一个监控线程，导致重复推送。
"""
from __future__ import annotations


from sts.monitor.state import _MonitorState, _load_monitor_config, monitor_bot_config
from sts.monitor.push import _is_valid_webhook

from sts.monitor.loop import _monitor_loop

from sts.monitor.pool import _watch_codes
def main() -> None:
    cfg = _load_monitor_config()
    bot = str(cfg.get("active_bot") or "")
    bots = cfg.get("bots") or {}
    if not bot or bot not in bots:
        raise SystemExit("没有激活的机器人，请先在页面里保存并启动一次")
    merged = monitor_bot_config(cfg, bot)
    if not merged.get("tested") or not _is_valid_webhook(merged.get("webhook")):
        raise SystemExit("激活机器人未填写 Webhook 或未测试通过，请先在页面保存并测试")
    state = _MonitorState()
    state.running = True
    state.active_bot = bot
    codes = _watch_codes(merged)
    print(f"[monitor] 启动 {bot}，watch_mode={merged.get('watch_mode')}", flush=True)
    print(f"[monitor] 本次监控 {len(codes)} 只：{','.join(codes)}", flush=True)
    _monitor_loop(merged, state)


if __name__ == "__main__":
    main()
