"""用历史区间数据回测「全市场选股器」。

用法：cd sts && .venv/bin/python backtest_scanner.py [股票数] [交易日数]

复现 scanner 的选股逻辑（用日线数据近似盘中快照）：
  涨幅 1.5%~9.5% + 量比≥1.2 + 成交额≥1.5 亿 + 原始技术面买点 + 无个股级否决

执行假设：T 日收盘出信号 → T+1 开盘买入 → 持有 1/3/5 个交易日收盘卖出。
对照组：同样通过初筛、但没有「买点」信号的票（用来隔离信号本身的贡献）。

成本：单次往返 0.15%（佣金+印花税+滑点）。
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import app  # noqa: E402
import signal_engine as se  # noqa: E402

COST = 0.0015
MIN_AMOUNT = 1.5e8
MIN_PCT, MAX_PCT = 1.5, 9.5
MIN_VR = 1.2


def pick_universe(n: int) -> list[str]:
    df = pd.read_csv(HERE / "data" / "stock_universe.csv", dtype=str)
    df = df[df["类型"] == "股票"]
    codes = [
        str(c).zfill(6) for c, name in zip(df["代码"], df["名称"])
        if str(c).startswith(("60", "00", "30")) and not str(c).startswith(("688", "689"))
        and "ST" not in str(name).upper() and "退" not in str(name)
    ]
    rng = random.Random(42)
    return rng.sample(codes, min(n, len(codes)))


def load(code: str) -> pd.DataFrame | None:
    try:
        payload = app._fetch_history(code, "20250101", "20261120", "qfq")
        if not payload.get("ok") or payload["data"] is None or payload["data"].empty:
            return None
        return app.calculate_indicators(app._normalize_history(payload["data"]))
    except Exception:  # noqa: BLE001
        return None


def main(n_stocks: int = 120, days: int = 250) -> None:
    codes = pick_universe(n_stocks)
    print(f"抽样 {len(codes)} 只，加载日线…")
    data = {}
    for i, code in enumerate(codes):
        df = load(code)
        if df is not None and len(df) > 40:
            data[code] = df.tail(days + 10).reset_index(drop=True)
        if (i + 1) % 20 == 0:
            print(f"  {i+1}/{len(codes)}", flush=True)
    print(f"可用 {len(data)} 只\n")

    rows = []
    for code, df in data.items():
        close = df["收盘"].astype(float)
        amount = df["成交额"].astype(float)
        vol = df["成交量"].astype(float)
        pct = df["涨跌幅"].astype(float)
        vr = vol / vol.rolling(5).mean().shift(1)
        mask = (
            (pct >= MIN_PCT) & (pct <= MAX_PCT)
            & (vr >= MIN_VR) & (amount >= MIN_AMOUNT)
        )
        for i in np.where(mask.fillna(False).to_numpy())[0]:
            if i < 22 or i + 5 >= len(df):
                continue
            try:
                r = se.evaluate(df, int(i), code=code, base_fn=app.evaluate_trade_signal)
            except Exception:  # noqa: BLE001
                continue
            base_buy = r.get("base_signal") == "买点信号"
            stock_veto = [
                v for v in (r.get("vetoes") or [])
                if not any(k in str(v) for k in ("市场", "中长期", "跑输指数"))
            ]
            entry = float(df["开盘"].iloc[i + 1])
            if entry <= 0:
                continue
            fwd = {}
            for h in (1, 3, 5):
                exit_px = float(df["收盘"].iloc[i + h])
                fwd[f"fwd{h}"] = (exit_px / entry - 1) * 100 - COST * 100
            rows.append({
                "date": df["日期"].iloc[i].strftime("%Y-%m-%d"),
                "code": code, "pct": float(pct.iloc[i]),
                "vr": float(vr.iloc[i]), "score": r["score"],
                "signal": r["signal"], "base_buy": base_buy,
                "stock_veto": bool(stock_veto),
                "position": r.get("position") or 0,
                **fwd,
            })

    d = pd.DataFrame(rows)
    if d.empty:
        print("没有候选样本")
        return
    d["picked"] = d["base_buy"] & ~d["stock_veto"]
    print(f"初筛候选 {len(d)} 条 · 其中买点入选 {int(d['picked'].sum())} 条\n")

    def stats(sub: pd.DataFrame, label: str) -> None:
        if sub.empty:
            print(f"{label}: 无样本")
            return
        parts = []
        for h in (1, 3, 5):
            col = f"fwd{h}"
            parts.append(f"{h}日 {sub[col].mean():+.2f}%（胜率 {sub[col].gt(0).mean()*100:.0f}%）")
        print(f"{label}: n={len(sub)}  " + " · ".join(parts))

    print("=== 买点入选 vs 初筛候选（同期对比）===")
    stats(d[d["picked"]], "买点入选")
    stats(d[~d["picked"]], "初筛未入选")

    print("\n=== 按评分分组（入选票）===")
    p = d[d["picked"]].copy()
    if not p.empty:
        p["bucket"] = pd.cut(p["score"], [-1, 3, 4, 6], labels=["+3", "+4", "+5及以上"])
        for b, sub in p.groupby("bucket", observed=True):
            stats(sub, f"{b} 分")

    # 市场基准：同日期、全部抽样股票等权
    print("\n=== 市场基准（抽样股票等权，T+1 开盘）===")
    bench = []
    for code, df in data.items():
        for h in (1, 3, 5):
            f = (df["收盘"].shift(-h) / df["开盘"].shift(-1) - 1) * 100
            bench.append(pd.DataFrame({"date": df["日期"].dt.strftime("%Y-%m-%d"),
                                       "h": h, "ret": f}))
    bdf = pd.concat(bench).dropna()
    for h in (1, 3, 5):
        sub = bdf[bdf["h"] == h]
        print(f"  {h}日 {sub['ret'].mean():+.2f}%（上涨概率 {sub['ret'].gt(0).mean()*100:.0f}%）")

    d.to_csv("/tmp/backtest_scanner.csv", index=False, encoding="utf-8-sig")
    print("\n明细已写入 /tmp/backtest_scanner.csv")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 120,
         int(sys.argv[2]) if len(sys.argv) > 2 else 250)
