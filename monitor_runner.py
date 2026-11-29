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

import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import app  # noqa: E402


def main() -> None:
    cfg = app._load_monitor_config()
    bot = str(cfg.get("active_bot") or "")
    bots = cfg.get("bots") or {}
    if not bot or bot not in bots:
        raise SystemExit("没有激活的机器人，请先在页面里保存并启动一次")
    state = app._MonitorState()
    state.running = True
    state.active_bot = bot
    codes = app._watch_codes({**bots[bot], "bot_kind": bot})
    print(f"[monitor] 启动 {bot}，watch_mode={bots[bot].get('watch_mode')}", flush=True)
    print(f"[monitor] 本次监控 {len(codes)} 只：{','.join(codes)}", flush=True)
    app._monitor_loop({**bots[bot], "bot_kind": bot}, state)


if __name__ == "__main__":
    main()
