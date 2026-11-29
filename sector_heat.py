"""板块热度（sector heat）：把个股那套指标搬到板块上，检验热度能否判断方向。

用法：cd sts && .venv/bin/python sector_heat.py

热度 = 趋势(MA5/MA20/斜率) + 20 日动量 + 成分股广度(站上 MA20 比例)
       + 量能 + RSI 区间，五个分量加权后做横截面百分位（0–100）。

检验三件事：
1. 热度与未来 20 日板块收益的关系（IC、分档胜率）
2. 热度 vs 简单 20 日动量，谁更准
3. 用热度做轮动，能否比动量轮动更稳（分半检验）
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import sector_screener as ss  # noqa: E402

HOLD = 20


def _pct_rank(df: pd.DataFrame) -> pd.DataFrame:
    return df.rank(axis=1, pct=True) * 100


def compute_heat(etf_close: pd.DataFrame, close: pd.DataFrame) -> pd.DataFrame:
    """返回 dates × sector 的热度（0–100）。"""
    heat_parts = {}
    trend = {}
    breadth = {}
    for sector, (etf, stocks) in ss.SECTORS.items():
        px = etf_close[sector]
        ma5, ma20 = px.rolling(5).mean(), px.rolling(20).mean()
        slope = ma20 / ma20.shift(5) - 1
        t = ((px > ma20).astype(float) + (ma5 > ma20).astype(float)
             + (slope > 0).astype(float)) / 3 * 100
        trend[sector] = t

        avail = [s for s in stocks if s in close.columns]
        if avail:
            above = pd.concat([(close[s] > close[s].rolling(20).mean()).astype(float)
                               for s in avail], axis=1).mean(axis=1) * 100
            breadth[sector] = above
    trend_df = pd.DataFrame(trend)
    breadth_df = pd.DataFrame(breadth)

    # 动量（20 日）与成交量
    mom = etf_close / etf_close.shift(20) - 1
    vol5 = etf_close.pct_change().rolling(5).std()
    vol20 = etf_close.pct_change().rolling(20).std()
    vol_ratio = (vol5 / vol20).replace([np.inf, -np.inf], np.nan)

    # RSI 区间：50–65 最健康，>80 过热，<30 过冷
    rsi = {}
    for sector, (etf, _) in ss.SECTORS.items():
        px = etf_close[sector]
        delta = px.diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        rs = gain / loss.replace(0, np.nan)
        r = 100 - 100 / (1 + rs)
        rsi[sector] = r
    rsi_df = pd.DataFrame(rsi)
    rsi_score = (100 - (rsi_df - 57.5).abs() * 5).clip(0, 100)

    score = (
        trend_df * 0.30
        + _pct_rank(mom) * 0.30
        + breadth_df.fillna(50) * 0.20
        + rsi_score.fillna(50) * 0.10
        + (vol_ratio.rank(axis=1, pct=True) * 100).fillna(50) * 0.10
    )
    return score.clip(0, 100)


def forward_returns(etf_close: pd.DataFrame, horizon: int = HOLD) -> pd.DataFrame:
    return etf_close.shift(-horizon) / etf_close - 1


def ic_stats(heat: pd.DataFrame, fwd: pd.DataFrame) -> Dict[str, float]:
    rows = []
    for d in heat.index:
        if d not in fwd.index:
            continue
        h, f = heat.loc[d], fwd.loc[d]
        valid = h.notna() & f.notna()
        if valid.sum() < 5:
            continue
        rows.append(h[valid].rank().corr(f[valid].rank()))
    s = pd.Series(rows).dropna()
    return {"mean_ic": float(s.mean()), "ic_positive": float((s > 0).mean()), "n": len(s)}


def bucket_table(heat: pd.DataFrame, fwd: pd.DataFrame) -> pd.DataFrame:
    records = []
    for d in heat.index:
        if d not in fwd.index:
            continue
        h, f = heat.loc[d], fwd.loc[d]
        for sector in h.index:
            if pd.notna(h[sector]) and pd.notna(f.get(sector)):
                records.append({"heat": float(h[sector]), "fwd": float(f[sector])})
    df = pd.DataFrame(records)
    bins = [-1, 30, 50, 70, 85, 101]
    df["bucket"] = pd.cut(df["heat"], bins, labels=["<30 冷", "30-50", "50-70", "70-85", ">85 过热"])
    g = df.groupby("bucket", observed=True).agg(
        样本=("fwd", "size"),
        未来20日均涨=("fwd", "mean"),
        上涨概率=("fwd", lambda x: (x > 0).mean()),
    )
    return g


def main() -> None:
    codes = [v[0] for v in ss.SECTORS.values()] + [s for v in ss.SECTORS.values() for s in v[1]]
    close = ss.load_close(list(dict.fromkeys(codes)))
    etf_close = close[[v[0] for v in ss.SECTORS.values()]].copy()
    etf_close.columns = list(ss.SECTORS)  # 用板块名做列名，方便与热度对齐
    heat = compute_heat(etf_close, close)
    fwd20 = forward_returns(etf_close, 20)

    print(f"区间 {close.index[0].date()} ~ {close.index[-1].date()}，{len(close)} 个交易日\n")

    mom = etf_close / etf_close.shift(20) - 1
    print("=== 预测力：热度 vs 20 日动量（对未来 20 日板块收益）===")
    for name, series in (("热度", heat), ("动量", _pct_rank(mom))):
        st = ic_stats(series, fwd20)
        print(f"  {name}: 平均 IC {st['mean_ic']:+.3f}，IC>0 占比 {st['ic_positive']*100:.0f}%，样本 {st['n']} 天")

    print("\n=== 热度分档（未来 20 日）===")
    bt = bucket_table(heat, fwd20)
    bt["未来20日均涨"] = bt["未来20日均涨"].map(lambda v: f"{v:+.2%}")
    bt["上涨概率"] = bt["上涨概率"].map(lambda v: f"{v:.0%}")
    print(bt.to_string())

    # 热度变化：5 日热度差
    dheat = heat - heat.shift(5)
    print("\n=== 热度变化（5 日）分档 ===")
    recs = []
    for d in heat.index:
        if d not in fwd20.index:
            continue
        for sector in heat.columns:
            if pd.notna(dheat.loc[d, sector]) and pd.notna(fwd20.loc[d, sector]):
                recs.append({"d": float(dheat.loc[d, sector]), "f": float(fwd20.loc[d, sector])})
    dd = pd.DataFrame(recs)
    dd["bucket"] = pd.cut(dd["d"], [-101, -10, 0, 10, 101], labels=["骤降", "下降", "上升", "骤升"])
    g = dd.groupby("bucket", observed=True).agg(样本=("f", "size"), 未来20日均涨=("f", "mean"),
                                                上涨概率=("f", lambda x: (x > 0).mean()))
    g["未来20日均涨"] = g["未来20日均涨"].map(lambda v: f"{v:+.2%}")
    g["上涨概率"] = g["上涨概率"].map(lambda v: f"{v:.0%}")
    print(g.to_string())

    if etf_close.shape[1] == len(ss.SECTORS):
        etf_by_code = close[[v[0] for v in ss.SECTORS.values()]]
        rotation_comparison(close, etf_by_code, heat, dheat,
                            ss.rebalance_dates(close.index))
    heat.to_csv("/tmp/sector_heat.csv", encoding="utf-8-sig")




def pick_by_heat(heat: pd.DataFrame, dheat: pd.DataFrame, close: pd.DataFrame,
                 dates: List[pd.Timestamp], mode: str) -> Dict[pd.Timestamp, List[str]]:
    picks: Dict[pd.Timestamp, List[str]] = {}
    for d in dates:
        j = close.index.get_loc(d)
        if j < 25:
            continue
        h = heat.loc[d].dropna()
        dh = dheat.loc[d]
        if mode == "top2":
            sel = list(h.sort_values(ascending=False).head(2).index)
        elif mode == "mid":
            sel = list(h[(h >= 50) & (h <= 85)].sort_values(ascending=False).head(2).index)
        elif mode == "rising":
            sel = list(h[(h > 50) & (dh > 0)].sort_values(ascending=False).head(2).index)
        else:
            sel = list(h.sort_values(ascending=False).head(3).index)
        chosen = []
        for sector in sel:
            avail = [s for s in ss.SECTORS[sector][1] if s in close.columns]
            mom = {}
            for s in avail:
                if j >= 20 and pd.notna(close[s].iloc[j]) and close[s].iloc[j - 20] > 0:
                    mom[s] = close[s].iloc[j] / close[s].iloc[j - 20] - 1
            chosen.extend([s for s, _ in sorted(mom.items(), key=lambda kv: kv[1], reverse=True)[:2]])
        if chosen:
            picks[d] = chosen
    return picks


def rotation_comparison(close, etf_close, heat, dheat, dates) -> None:
    variants = {
        "动量轮动（A1，3板块×最强1只）": None,
        "热度 Top2 板块×最强2只": "top2",
        "热度 50–85 区间×最强2只": "mid",
        "热度上升(>50 且 Δ>0)×最强2只": "rising",
    }
    rows = []
    rets_map = {}
    for name, mode in variants.items():
        if mode is None:
            picks = ss.strategy_picks(close, etf_close, 20, 3, 1, dates)
        else:
            picks = pick_by_heat(heat, dheat, close, dates, mode)
        r = ss.period_returns(close, picks)
        rets_map[name] = r
        st = ss.equity_stats(r)
        rows.append({"策略": name, "期数": st["期数"], "总收益": st["总收益"],
                     "单期平均": st["单期平均"], "胜率": st["胜率"], "最大回撤": st["最大回撤"]})
    d = pd.DataFrame(rows)
    view = d.copy()
    view["总收益"] = view["总收益"].map(lambda v: f"{v:+.2%}")
    view["单期平均"] = view["单期平均"].map(lambda v: f"{v:+.2%}")
    view["胜率"] = view["胜率"].map(lambda v: f"{v:.0%}")
    view["最大回撤"] = view["最大回撤"].map(lambda v: f"{v:.2%}")
    print("\n=== 热度轮动 vs 动量轮动（全样本）===")
    print(view.to_string(index=False))

    print("\n=== 分半检验 ===")
    half = len(dates) // 2
    for label, ds in (("前半段", dates[:half]), ("后半段", dates[half:])):
        line = []
        for name, mode in variants.items():
            picks = (ss.strategy_picks(close, etf_close, 20, 3, 1, ds) if mode is None
                     else pick_by_heat(heat, dheat, close, ds, mode))
            r = ss.period_returns(close, picks)
            tot = float(np.prod([1 + x for x in r]) - 1) if r else 0.0
            line.append(f"{name.split('（')[0][:8]} {tot:+.1%}")
        print(f"  {label}（{len(ds)}期）: " + " | ".join(line))


if __name__ == "__main__":
    main()
