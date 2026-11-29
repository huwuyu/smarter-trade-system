"""多策略组合 + 回撤降杠杆：在反转市里用「趋势 + 均值回归」两条腿。

用法：cd sts && .venv/bin/python backtest_ensemble.py [12|50]

四个组合：
  趋势      —— v2 趋势策略
  均值回归  —— RSI 超卖 + 布林下轨，持有 3 天
  50/50     —— 两条腿等权
  50/50+降杠杆 —— 组合回撤 10% 起仓位减半、20% 起降到 1/4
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
import strategies  # noqa: E402
import walkforward as wf  # noqa: E402


def stats_from_equity(name: str, eq: pd.Series, trades: int) -> Dict[str, object]:
    ret = eq.iloc[-1] / eq.iloc[0] - 1
    daily = eq.pct_change().dropna()
    peak = eq.cummax()
    dd = (eq / peak - 1).min()
    sharpe = daily.mean() / daily.std() * (252 ** 0.5) if daily.std() else 0.0
    return {"策略": name, "总收益": ret, "最大回撤": dd, "Sharpe": sharpe, "交易": trades}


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

    trend_sigs = {c: bp.build_signals(dfs[c], "v2") for c in dfs}
    mr_sigs = {c: strategies.build_mr_signals(dfs[c]) for c in dfs}

    def run(sigs, cfg):
        return be.simulate(dfs, sigs, cfg, "x", start=dates[0], end=dates[-1])

    base_cfg = be.ExitConfig("atr", 0, False, 1.0, None)
    gov_cfg = be.ExitConfig("atr", 0, False, 1.0, None, dd_governor=True)

    trend = run(trend_sigs, base_cfg)
    mr = run(mr_sigs, base_cfg)
    trend_gov = run(trend_sigs, gov_cfg)
    mr_gov = run(mr_sigs, gov_cfg)

    combo = (trend.equity + mr.equity) / 2
    combo_gov = (trend_gov.equity + mr_gov.equity) / 2

    rows = [
        stats_from_equity("趋势", trend.equity, len(trend.trades)),
        stats_from_equity("均值回归", mr.equity, len(mr.trades)),
        stats_from_equity("50/50 组合", combo, len(trend.trades) + len(mr.trades)),
        stats_from_equity("50/50 + 回撤降杠杆", combo_gov, len(trend_gov.trades) + len(mr_gov.trades)),
    ]

    # 分半
    def seg(eq, start, end):
        s = eq[(eq.index >= start) & (eq.index <= end)]
        return s.iloc[-1] / s.iloc[0] - 1 if len(s) > 1 else 0.0

    for row, eq in zip(rows, [trend.equity, mr.equity, combo, combo_gov]):
        row["前半段"] = seg(eq, dates[0], dates[half])
        row["后半段"] = seg(eq, dates[half + 1], dates[-1])

    d = pd.DataFrame(rows)
    view = d.copy()
    for c in ("总收益", "最大回撤", "前半段", "后半段"):
        view[c] = view[c].map(lambda v: f"{v:+.2%}")
    view["Sharpe"] = view["Sharpe"].map(lambda v: f"{v:.2f}")
    print(view.to_string(index=False))

    bh = []
    for code, df in dfs.items():
        sub = df[(df["日期"] >= dates[0]) & (df["日期"] <= dates[-1])]
        bh.append(float(sub["收盘"].iloc[-1]) / float(sub["收盘"].iloc[0]) - 1)
    print(f"\n等权买入持有：{np.mean(bh):+.2%}")

    # 相关性：两条腿的日收益相关
    r1, r2 = trend.equity.pct_change().dropna(), mr.equity.pct_change().dropna()
    j = pd.concat([r1, r2], axis=1).dropna()
    print(f"两条腿日收益相关性：{j.iloc[:,0].corr(j.iloc[:,1]):+.2f}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 12)
