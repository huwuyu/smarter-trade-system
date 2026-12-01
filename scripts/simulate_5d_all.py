import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

from sts.paths import REPORTS_DIR
from sts.core.indicators import calculate_indicators
from sts.data.market import _fetch_history, _fetch_intraday, _prev_close_before
from sts.data.portfolio_store import _clean_stock_code, load_portfolio
portfolio, _ = load_portfolio()
codes = []
for _, row in portfolio.iterrows():
    code = _clean_stock_code(row.get("代码"))
    if code and code not in codes:
        codes.append(code)

def simulate(code: str, daily_filter: bool) -> dict:
    name = str(portfolio.loc[portfolio["代码"].astype(str).str.contains(code), "名称"].iloc[0]) if not portfolio.empty else code
    intra = _fetch_intraday(code, 5).copy()
    if intra.empty:
        return {"code": code, "name": name, "rows": 0, "signals": pd.DataFrame()}
    mins = intra["时间"].dt.hour * 60 + intra["时间"].dt.minute
    intra = intra[((mins >= 570) & (mins <= 690)) | ((mins >= 780) & (mins <= 900))]
    intra = intra.sort_values("时间").reset_index(drop=True)
    if intra.empty:
        return {"code": code, "name": name, "rows": 0, "signals": pd.DataFrame()}
    intra["day"] = intra["时间"].dt.normalize()
    base = _prev_close_before(code, intra["day"].iloc[0].date(), "qfq")
    if not base:
        base = float(intra["价格"].iloc[0])
    raw = _fetch_history(code, "20250101", "20261113", "qfq")
    if not raw.get("ok") or raw.get("data") is None or raw["data"].empty:
        return {"code": code, "name": name, "rows": len(intra), "signals": pd.DataFrame()}
    daily = calculate_indicators(raw["data"])
    daily["日期"] = pd.to_datetime(daily["日期"])
    all_times = intra["时间"].to_numpy()
    all_prices = intra["价格"].astype(float).to_numpy()

    def future_price(ts, mode=None, minutes_ahead=None):
        if mode == "day_close":
            day_rows = intra[intra["day"] == pd.Timestamp(ts).normalize()]
            return float(day_rows["价格"].iloc[-1])
        if mode == "window_end":
            return float(intra["价格"].iloc[-1])
        target = pd.Timestamp(ts) + pd.Timedelta(minutes=minutes_ahead)
        pos = int(np.searchsorted(all_times, target.to_datetime64()))
        if pos >= len(all_times):
            return np.nan
        return float(all_prices[pos])

    signals = []
    last_signal = {}
    for day, group in intra.groupby("day"):
        group = group.sort_values("时间").reset_index(drop=True)
        prices = group["价格"].astype(float).reset_index(drop=True)
        volumes = group["成交量"].fillna(0).astype(float).reset_index(drop=True)
        vwap = (prices * volumes).cumsum() / volumes.cumsum().replace(0, np.nan)
        ema12 = prices.ewm(span=12, adjust=False).mean()
        ema26 = prices.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26
        dea = dif.ewm(span=9, adjust=False).mean()
        delta = prices.diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi = (100 - 100 / (1 + rs)).fillna(50)
        prev_rows = daily[daily["日期"].dt.date < day.date()]
        trend_up = False
        if not prev_rows.empty:
            prev = prev_rows.iloc[-1]
            trend_up = float(prev["收盘"]) > float(prev["MA20"])
        for i in range(20, len(group) - 3):
            ts = group.loc[i, "时间"]
            price = float(prices.iloc[i])
            if dif.iloc[i] > dea.iloc[i] and dif.iloc[i - 1] <= dea.iloc[i - 1]:
                direction = "买"
            elif dif.iloc[i] < dea.iloc[i] and dif.iloc[i - 1] >= dea.iloc[i - 1]:
                direction = "卖"
            else:
                continue
            if direction == "买" and not (price > vwap.iloc[i] and rsi.iloc[i] < 65):
                continue
            if direction == "卖" and not (price < vwap.iloc[i] and rsi.iloc[i] > 35):
                continue
            if daily_filter:
                if direction == "买" and not trend_up:
                    continue
                if direction == "卖" and trend_up:
                    continue
            if ts - last_signal.get(direction, pd.Timestamp("2000-01-01")) < pd.Timedelta(minutes=20):
                continue
            last_signal[direction] = ts
            signals.append({"code": code, "name": name, "时间": ts, "方向": direction, "价格": price,
                            "日线趋势": "多头" if trend_up else "空头"})
    rows = []
    for s in signals:
        ts, price, direction = s["时间"], s["价格"], s["方向"]
        fp = future_price(ts, mode="window_end")
        same = future_price(ts, mode="day_close")
        r5 = (fp / price - 1) * 100 if not np.isnan(fp) else np.nan
        rsame = (same / price - 1) * 100 if not np.isnan(same) else np.nan
        if direction == "卖":
            r5, rsame = -r5, -rsame
        future_rows = intra[intra["时间"] >= ts]
        if direction == "买":
            ideal = float(future_rows["价格"].min())
            dev = (price - ideal) / price * 100
        else:
            ideal = float(future_rows["价格"].max())
            dev = (ideal - price) / price * 100
        rows.append({**s, "5日末%": r5, "当日收盘%": rsame, "偏差%": dev, "有效": bool(r5 > 0) if not np.isnan(r5) else False})
    sig_df = pd.DataFrame(rows)
    # Pair long-only strategy
    holding = False
    entry = None
    total = 1.0
    for s in signals:
        if s["方向"] == "买" and not holding:
            holding = True; entry = s["价格"]
        elif s["方向"] == "卖" and holding:
            total *= s["价格"] / entry; holding = False; entry = None
    if holding and entry:
        total *= float(intra["价格"].iloc[-1]) / entry
    return {"code": code, "name": name, "rows": len(intra), "signals": sig_df,
            "actual": (float(intra["价格"].iloc[-1]) / base - 1) * 100 if base else np.nan,
            "strategy": (total - 1) * 100,
            "first": float(intra["价格"].iloc[0]), "last": float(intra["价格"].iloc[-1])}

for filter_name, flag in [("纯分时", False), ("日线过滤", True)]:
    all_sigs = []
    summaries = []
    for code in codes:
        res = simulate(code, flag)
        if not res["signals"].empty:
            all_sigs.append(res["signals"])
        summaries.append(res)
    sig = pd.concat(all_sigs, ignore_index=True) if all_sigs else pd.DataFrame()
    print("===", filter_name, "===")
    print("codes", len(summaries), "signals", len(sig))
    if not sig.empty:
        for direction in ["买", "卖"]:
            part = sig[sig["方向"] == direction]
            if len(part):
                print(direction, "n", len(part), "5日胜率", round(part["有效"].mean()*100,1),
                      "5日均值", round(part["5日末%"].mean(),2), "当日胜率", round((part["当日收盘%"]>0).mean()*100,1),
                      "偏差均值", round(part["偏差%"].mean(),2))
        print("总体5日胜率", round(sig["有效"].mean()*100,1), "均值", round(sig["5日末%"].mean(),2),
              "中位", round(sig["5日末%"].median(),2), "偏差均值", round(sig["偏差%"].mean(),2))
    print("actual 5d mean", round(pd.Series([s.get("actual") for s in summaries]).mean(),2))
    print("strategy mean", round(pd.Series([s.get("strategy") for s in summaries]).mean(),2))
    if not sig.empty:
        sig.to_csv(REPORTS_DIR / f"simulate_5d_all_{'trend' if flag else 'pure'}.csv", index=False, encoding="utf-8-sig")
