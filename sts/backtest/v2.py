"""v1 vs v2 回测：同一批标的、同一段行情，比较信号质量。

用法：cd sts && .venv/bin/python backtest_v2.py [交易日数]

- v1 = evaluate_trade_signal（±3 分制）
- v2 = signal_engine.evaluate（市场状态 / 跌停熔断 / 公告 / 相对强度门控）
- 不含未来函数：指数与公告都按 K 线日期取；实时市场广度不参与。
"""
from __future__ import annotations

import sys

import pandas as pd

from sts.core.indicators import calculate_indicators

from sts.data.market import _fetch_history, _normalize_history

from sts.strategy.daily import evaluate_trade_signal
from sts.strategy import signal_engine as se

CODES = ["002384", "601138", "002475", "589120", "515060", "159611",
         "510360", "588160", "560980", "516920", "159202", "603366"]


def load_hist(code: str) -> pd.DataFrame:
    payload = _fetch_history(code, "20260101", "20261119", "qfq")
    if not payload.get("ok") or payload["data"] is None or payload["data"].empty:
        raise RuntimeError(f"{code}: {payload.get('error')}")
    return calculate_indicators(_normalize_history(payload["data"]))


def main(days: int = 60) -> None:
    index_df = se.fetch_index_daily()
    regime = se.index_regime()
    print(f"指数状态：{regime['state']}（{regime['as_of']}，收 {regime['close']:.2f} vs MA20 {regime['ma20']:.2f}）")
    print(f"回测窗口：最近 {days} 个交易日，{len(CODES)} 只标的\n")

    rows = []
    regime_cache = {}
    for code in CODES:
        df = load_hist(code)
        start = max(21, len(df) - days - 1)
        for i in range(start, len(df) - 1):
            v1 = evaluate_trade_signal(
                float(df["收盘"].iloc[i]),
                float(df["MA5"].iloc[i]), float(df["MA20"].iloc[i]),
                float(df["DIF"].iloc[i]), float(df["DEA"].iloc[i]), float(df["MACD"].iloc[i]),
                float(df["RSI14"].iloc[i]),
                (df["收盘"].iloc[i] / df["收盘"].iloc[i - 1] - 1) * 100,
                float(df["成交量"].iloc[i] / df["成交量"].iloc[i - 5:i].mean()),
                float(df["最高"].iloc[i - 19:i + 1].max()),
                float(df["最低"].iloc[i - 19:i + 1].min()),
            )
            day = df["日期"].iloc[i]
            if day not in regime_cache:
                regime_cache[day] = se.index_regime(day)
            v2 = se.evaluate(df, i, code=code, base_fn=evaluate_trade_signal,
                             regime=regime_cache[day], index_df=index_df, use_events=True)
            fwd = (float(df["收盘"].iloc[i + 1]) / float(df["收盘"].iloc[i]) - 1) * 100
            rows.append({
                "code": code, "date": df["日期"].iloc[i].strftime("%Y-%m-%d"),
                "v1": v1["signal"], "v1_score": v1["score"],
                "v2": v2["signal"], "v2_score": v2["score"],
                "vetoed": bool(v2["vetoes"]), "fwd": fwd,
            })
    d = pd.DataFrame(rows)

    def stats(sub: pd.DataFrame, label: str) -> None:
        if sub.empty:
            print(f"{label}: 无样本")
            return
        hit = (sub["fwd"] > 0).mean() * 100
        print(f"{label}: {len(sub):>4} 次  次日均涨 {sub['fwd'].mean():+.2f}%  "
              f"上涨概率 {hit:.0f}%  中位数 {sub['fwd'].median():+.2f}%")

    print("=== v1（旧规则）===")
    stats(d[d["v1"] == "买点信号"], "买点信号")
    stats(d[d["v1"] == "卖点信号"], "卖点信号")

    print("\n=== v2（新引擎）===")
    stats(d[d["v2"] == "买点信号"], "买点信号")
    stats(d[d["v2"] == "卖点信号"], "卖点信号")
    stats(d[d["v2"].isin(["观望", "偏空观察"])], "回避/看空")

    print("\n=== 被 v2 否决的买点（这些是 v1 会买入的）===")
    vetoed = d[(d["v1"] == "买点信号") & (d["v2"] != "买点信号")]
    stats(vetoed, "否决样本")
    print(f"其中真实下跌（否决正确）{(vetoed['fwd'] < 0).sum()}/{len(vetoed)}")
    print(f"v1 买点整体 {len(d[d['v1'] == '买点信号'])} 次 → v2 只保留 {len(d[d['v2'] == '买点信号'])} 次")

    print("\n=== 若按信号次日等权持有：累计收益 ===")
    for name, sig in (("v1 买点", "v1"), ("v2 买点", "v2")):
        buys = d[d[sig] == "买点信号"]
        if len(buys):
            print(f"{name}: 交易 {len(buys)} 次，累计 {(buys['fwd'] / 100).add(1).prod() - 1:+.2%}，"
                  f"单次平均 {buys['fwd'].mean():+.2f}%")

    d.to_csv("/tmp/backtest_v2.csv", index=False, encoding="utf-8-sig")
    print("\n明细已写入 /tmp/backtest_v2.csv")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
