"""反转市防御实验：空仓 / 小仓位 / 时间止损，哪个真的有用？

用法：cd sts && .venv/bin/python regime_switch.py [12|50]

做法：入场信号与止损不变（v2 + atr 止损），只改三件事：
  1. 市场 risk_off 时是否空仓
  2. risk_off 时仓位缩到 30%
  3. 持有超过 5 个交易日强制退出（快进快出）
并做分半检验，看是不是又只有某一段有效。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import backtest_portfolio as bp  # noqa: E402
import backtest_exits as be  # noqa: E402
import walkforward as wf  # noqa: E402


def compound(rets: List[float]) -> float:
    return float(np.prod([1 + r for r in rets]) - 1) if rets else 0.0


def main(n_codes: int = 12) -> None:
    codes = bp.CODES if n_codes <= 12 else wf.UNIVERSE_50
    dfs: Dict[str, pd.DataFrame] = {}
    for code in codes:
        payload = bp.app._fetch_history(code, "20240101", "20261119", "qfq")
        df = bp.app.calculate_indicators(bp.app._normalize_history(payload["data"]))
        df.attrs["code"] = code
        dfs[code] = df
    sigs = {c: bp.build_signals(dfs[c], "v2") for c in dfs}
    dates = sorted(set().union(*[set(df["日期"].dt.strftime("%Y-%m-%d")) for df in dfs.values()]))
    print(f"标的 {len(dfs)} 只 · {dates[0]} ~ {dates[-1]} · {len(dates)} 个交易日\n")

    variants = {
        "全程交易（基准）": be.ExitConfig("atr", 0, False, 1.0, None),
        "risk_off 空仓": be.ExitConfig("atr", 0, False, 1.0, None, skip_regime="risk_off"),
        "risk_off 仓位 30%": be.ExitConfig("atr", 0, False, 1.0, None, risk_off_scale=0.3),
        "震荡市仓位 30%": be.ExitConfig("atr", 0, False, 1.0, None, neutral_scale=0.3),
        "全程 + 5 日时间止损": be.ExitConfig("atr", 0, False, 1.0, None, time_stop=5),
        "震荡市 + 5 日止损": be.ExitConfig("atr", 0, False, 1.0, None, time_stop=5, time_stop_regime="neutral"),
        "震荡 30% + 5 日止损": be.ExitConfig("atr", 0, False, 1.0, None, neutral_scale=0.3, time_stop=5, time_stop_regime="neutral"),
    }

    rows = []
    for label, cfg in variants.items():
        r = be.simulate(dfs, sigs, cfg, label, start=dates[0], end=dates[-1])
        st = r.stats()
        half = len(dates) // 2
        h1 = be.simulate(dfs, sigs, cfg, label, start=dates[0], end=dates[half]).stats()
        h2 = be.simulate(dfs, sigs, cfg, label, start=dates[half + 1], end=dates[-1]).stats()
        rows.append({
            "策略": label, "总收益": st["总收益"], "最大回撤": st["最大回撤"],
            "Sharpe": st["Sharpe"], "交易": st["交易数"], "胜率": st["胜率"],
            "前半段": h1["总收益"], "后半段": h2["总收益"],
        })

    d = pd.DataFrame(rows)
    view = d.copy()
    for c in ("总收益", "最大回撤", "前半段", "后半段"):
        view[c] = view[c].map(lambda v: f"{v:+.2%}")
    view["Sharpe"] = view["Sharpe"].map(lambda v: f"{v:.2f}")
    view["胜率"] = view["胜率"].map(lambda v: f"{v:.0%}")
    print(view.to_string(index=False))

    # 对比：买入持有
    bh = []
    for code, df in dfs.items():
        sub = df[(df["日期"] >= dates[0]) & (df["日期"] <= dates[-1])]
        bh.append(float(sub["收盘"].iloc[-1]) / float(sub["收盘"].iloc[0]) - 1)
    print(f"\n等权买入持有：{np.mean(bh):+.2%}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 12)
