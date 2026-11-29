"""板块选股器原型：板块强势 + 板块内选最强，是否真比随机好？

用法：cd sts && .venv/bin/python sector_screener.py

设计：
- 10 个板块，每个板块用 1 只 ETF 代理，配 4 只代表股（共 40 只）
- 每 20 个交易日调仓一次，持有 20 天
- A 系列：按板块动量选板块，再在板块内按个股动量选股
- B 系列：随机选股（500 次，给出分布）
- 对照组：A3（不做板块过滤，只在每个板块选最强）= 单独检验选股能力

隔离变量：
  A1 vs B2 → 检验「板块过滤」有没有用
  A3 vs B1 → 检验「板块内选最强」有没有用
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import app  # noqa: E402

SECTORS = {
    "半导体": ("512480", ["688981", "603501", "002371", "688012"]),
    "地产": ("512200", ["600048", "000002", "001979", "600383"]),
    "军工": ("512660", ["600760", "000768", "600893", "002179"]),
    "证券": ("512880", ["600030", "601211", "300059", "600837"]),
    "光伏": ("515790", ["601012", "002459", "600438", "300274"]),
    "医药": ("512170", ["600276", "300760", "603259", "000538"]),
    "消费": ("159928", ["600887", "600519", "000858", "603288"]),
    "银行": ("512800", ["600036", "601398", "000001", "601166"]),
    "有色": ("512400", ["601899", "603993", "600111", "000630"]),
    "新能源车": ("515030", ["300750", "002594", "601127", "002812"]),
}

ETF_TO_SECTOR = {v[0]: k for k, v in SECTORS.items()}

HOLD = 20
LOOKBACK = 20
COST = 0.0015  # 单次调仓双边成本（佣金+印花税+滑点）


def load_close(codes: List[str]) -> pd.DataFrame:
    cols = {}
    for code in codes:
        try:
            payload = app._fetch_history(code, "20250101", "20261119", "qfq")
            df = app._normalize_history(payload["data"])
            if df.empty:
                continue
            cols[code] = df.set_index("日期")["收盘"].astype(float)
        except Exception as exc:  # noqa: BLE001
            print(f"  跳过 {code}: {type(exc).__name__}")
    return pd.concat(cols, axis=1).sort_index()


def rebalance_dates(index: pd.Index, start: int = 60) -> List[pd.Timestamp]:
    return [index[i] for i in range(start, len(index) - HOLD, HOLD)]


def period_returns(close: pd.DataFrame, picks: Dict[pd.Timestamp, List[str]]) -> List[float]:
    out = []
    for i, (date, codes) in enumerate(picks.items()):
        j = close.index.get_loc(date)
        if j + HOLD >= len(close):
            break
        nxt = close.index[j + HOLD]
        rets = []
        for c in codes:
            a, b = close[c].iloc[j], close[c].iloc[j + HOLD]
            if pd.notna(a) and pd.notna(b) and a > 0:
                rets.append(b / a - 1)
        if rets:
            out.append(float(np.mean(rets)) - COST)
    return out


def strategy_picks(close, etf_close, sector_lookback: int, top_sectors: int,
                   per_sector: int, dates) -> Dict[pd.Timestamp, List[str]]:
    picks = {}
    for d in dates:
        j = etf_close.index.get_loc(d)
        if j < sector_lookback:
            continue
        mom = (etf_close.iloc[j] / etf_close.iloc[j - sector_lookback] - 1).dropna()
        strong = [ETF_TO_SECTOR[e] for e in mom.sort_values(ascending=False).head(top_sectors).index]
        chosen = []
        for sector in strong:
            stocks = SECTORS[sector][1]
            avail = [s for s in stocks if s in close.columns]
            if not avail:
                continue
            smom = {}
            for s in avail:
                if j >= LOOKBACK and pd.notna(close[s].iloc[j]) and close[s].iloc[j - LOOKBACK] > 0:
                    smom[s] = close[s].iloc[j] / close[s].iloc[j - LOOKBACK] - 1
            best = sorted(smom.items(), key=lambda kv: kv[1], reverse=True)[:per_sector]
            chosen.extend([s for s, _ in best])
        if chosen:
            picks[d] = chosen
    return picks


def random_picks(close, dates, n_sectors: int, per_sector: int, rng) -> Dict[pd.Timestamp, List[str]]:
    all_stocks = [s for sec in SECTORS.values() for s in sec[1] if s in close.columns]
    picks = {}
    for d in dates:
        sectors = rng.choice(list(SECTORS), n_sectors, replace=False)
        chosen = []
        for sector in sectors:
            avail = [s for s in SECTORS[sector][1] if s in close.columns]
            if avail:
                k = min(per_sector, len(avail))
                chosen.extend(rng.choice(avail, k, replace=False))
        if chosen:
            picks[d] = chosen
    return picks


def equity_stats(rets: List[float]) -> Dict[str, float]:
    eq = np.cumprod([1 + r for r in rets])
    peak = np.maximum.accumulate(eq)
    dd = float((eq / peak - 1).min()) if len(eq) else 0.0
    return {
        "期数": len(rets),
        "总收益": float(eq[-1] - 1) if len(eq) else 0.0,
        "单期平均": float(np.mean(rets)) if rets else 0.0,
        "胜率": float(np.mean([r > 0 for r in rets])) if rets else 0.0,
        "最大回撤": dd,
    }


def main() -> None:
    codes = [v[0] for v in SECTORS.values()] + [s for v in SECTORS.values() for s in v[1]]
    codes = list(dict.fromkeys(codes))
    print(f"加载 {len(codes)} 只标的行情…")
    close = load_close(codes)
    etf_codes = [v[0] for v in SECTORS.values()]
    etf_close = close[[c for c in etf_codes if c in close.columns]]
    print(f"对齐后 {len(close)} 个交易日：{close.index[0].date()} ~ {close.index[-1].date()}\n")

    dates = rebalance_dates(close.index)
    print(f"调仓 {len(dates)} 次，每次持有 {HOLD} 个交易日\n")

    rows = []
    strategies = {
        "A1 强3板块×每板块最强1只": (20, 3, 1),
        "A2 强3板块×每板块最强2只": (20, 3, 2),
        "A3 全板块×每板块最强1只": (20, 10, 1),
        "A4 强3板块(60日动量)×最强1只": (60, 3, 1),
    }
    results = {}
    for name, (lb, top, per) in strategies.items():
        picks = strategy_picks(close, etf_close, lb, top, per, dates)
        rets = period_returns(close, picks)
        results[name] = rets
        rows.append({"策略": name, **equity_stats(rets)})

    # 随机基准
    all_avail = [s for sec in SECTORS.values() for s in sec[1] if s in close.columns]
    rng = np.random.default_rng(42)
    b1 = []   # 随机 3 只股票
    b2 = []   # 随机 3 个板块 × 各 1 只
    b3 = []   # 随机 10 只（无板块过滤）
    b1_tot, b2_tot, b3_tot = [], [], []
    for _ in range(500):
        p1 = {d: list(rng.choice(all_avail, 3, replace=False)) for d in dates}
        p2 = random_picks(close, dates, 3, 1, rng)
        p3 = {d: list(rng.choice(all_avail, 10, replace=False)) for d in dates}
        for picks, means, tots in ((p1, b1, b1_tot), (p2, b2, b2_tot), (p3, b3, b3_tot)):
            r = period_returns(close, picks)
            means.append(np.mean(r))
            tots.append(float(np.prod([1 + x for x in r]) - 1))

    for label, vals, tots in (("B1 随机3只股票", b1, b1_tot),
                              ("B2 随机3板块各1只", b2, b2_tot),
                              ("B3 随机10只", b3, b3_tot)):
        rows.append({"策略": label, "期数": len(dates),
                     "总收益": float(np.mean(tots)),
                     "单期平均": float(np.mean(vals)),
                     "胜率": float((np.array(vals) > 0).mean()), "最大回撤": float("nan")})

    out = pd.DataFrame(rows)
    view = out.copy()
    view["总收益"] = view["总收益"].map(lambda v: f"{v:+.2%}")
    view["单期平均"] = view["单期平均"].map(lambda v: f"{v:+.3%}")
    view["胜率"] = view["胜率"].map(lambda v: f"{v:.0%}" if pd.notna(v) else "—")
    view["最大回撤"] = view["最大回撤"].map(lambda v: f"{v:.2%}" if pd.notna(v) else "—")
    print(view.to_string(index=False))

    print("\n=== 关键对比（500 次随机的分布）===")
    a1 = np.mean(results["A1 强3板块×每板块最强1只"])
    a3 = np.mean(results["A3 全板块×每板块最强1只"])
    a1_tot = float(np.prod([1 + r for r in results["A1 强3板块×每板块最强1只"]]) - 1)
    for label, base, tots, metric in (
        ("板块过滤：A1 vs 随机3板块", a1, a1_tot, b2_tot),
        ("板块内选强：A3 vs 随机3只", a3, float(np.prod([1 + r for r in results["A3 全板块×每板块最强1只"]]) - 1), b1_tot),
    ):
        arr = np.array(tots) if isinstance(tots, np.ndarray) else np.array([tots])
        pct = float((np.mean(arr) > np.array(metric)).mean() * 100)
        print(f"{label}: 策略总收益 {np.mean(arr):+.2%} / 随机均值 {np.mean(metric):+.2%} "
              f"[5% {np.percentile(metric,5):+.2%}, 95% {np.percentile(metric,95):+.2%}] "
              f"/ 策略跑赢 {pct:.0f}% 的随机抽样")

    out.to_csv("/tmp/sector_screener.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
