"""趋势过滤（MA60）与波动率目标 的效果对比。

用法：cd sts && .venv/bin/python backtest_filters.py [12|50]

四个组合：
  none    —— 现状（仅 MA20 市场状态 + 固定风险预算）
  trend   —— 加指数 MA60 中长期趋势过滤（向下禁止开仓）
  vol     —— 加波动率目标（仓位 ∝ 25% / 实现波动率）
  both    —— 两者同时
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import backtest_portfolio as bp  # noqa: E402
import backtest_exits as be  # noqa: E402
import signal_engine as se  # noqa: E402
import walkforward as wf  # noqa: E402


def build(dfs, trend: bool, vol: bool):
    se.TREND_FILTER_ENABLED = trend
    se.VOL_TARGET_ENABLED = vol
    return {c: bp.build_signals(dfs[c], "v2") for c in dfs}


def main(n_codes: int = 12) -> None:
    codes = bp.CODES if n_codes <= 12 else wf.UNIVERSE_50
    dfs: Dict[str, pd.DataFrame] = {}
    for code in codes:
        payload = bp.app._fetch_history(code, "20240101", "20261119", "qfq")
        df = bp.app.calculate_indicators(bp.app._normalize_history(payload["data"]))
        df.attrs["code"] = code
        dfs[code] = df
    dates = sorted(set().union(*[set(df["日期"].dt.strftime("%Y-%m-%d")) for df in dfs.values()]))
    half = len(dates) // 2
    print(f"标的 {len(dfs)} 只 · {dates[0]} ~ {dates[-1]}\n")

    rows = []
    for label, (trend, vol) in {"none": (False, False), "trend": (True, False),
                                "vol": (False, True), "both": (True, True)}.items():
        sigs = build(dfs, trend, vol)
        cfg = be.ExitConfig("atr", 0, False, 1.0, None)
        r = be.simulate(dfs, sigs, cfg, label, start=dates[0], end=dates[-1])
        st = r.stats()
        h1 = be.simulate(dfs, sigs, cfg, label, start=dates[0], end=dates[half]).stats()
        h2 = be.simulate(dfs, sigs, cfg, label, start=dates[half + 1], end=dates[-1]).stats()
        rows.append({"组合": label, "总收益": st["总收益"], "最大回撤": st["最大回撤"],
                     "Sharpe": st["Sharpe"], "交易": st["交易数"], "胜率": st["胜率"],
                     "前半段": h1["总收益"], "后半段": h2["总收益"]})

    d = pd.DataFrame(rows)
    view = d.copy()
    for c in ("总收益", "最大回撤", "前半段", "后半段"):
        view[c] = view[c].map(lambda v: f"{v:+.2%}")
    view["Sharpe"] = view["Sharpe"].map(lambda v: f"{v:.2f}")
    view["胜率"] = view["胜率"].map(lambda v: f"{v:.0%}")
    print(view.to_string(index=False))

    bh = []
    for code, df in dfs.items():
        sub = df[(df["日期"] >= dates[0]) & (df["日期"] <= dates[-1])]
        bh.append(float(sub["收盘"].iloc[-1]) / float(sub["收盘"].iloc[0]) - 1)
    print(f"\n等权买入持有：{np.mean(bh):+.2%}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 12)
