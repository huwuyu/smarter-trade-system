import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

from sts.paths import REPORTS_DIR
from sts.core.indicators import calculate_indicators
from sts.data.market import _fetch_history, _fetch_intraday, _prev_close_before
CODE = "002384"
NAME = "东山精密"
intra = _fetch_intraday(CODE, 5).copy()
minutes = intra["时间"].dt.hour * 60 + intra["时间"].dt.minute
intra = intra[((minutes >= 570) & (minutes <= 690)) | ((minutes >= 780) & (minutes <= 900))]
intra = intra.sort_values("时间").reset_index(drop=True)
intra["day"] = intra["时间"].dt.normalize()

raw = _fetch_history(CODE, "20250101", "20261113", "qfq")
daily = calculate_indicators(raw["data"])
daily["日期"] = pd.to_datetime(daily["日期"])

all_times = intra["时间"].to_numpy()
all_prices = intra["价格"].astype(float).to_numpy()

def future_price(ts, minutes_ahead=None, mode=None):
    if mode == "day_close":
        day_rows = intra[intra["day"] == pd.Timestamp(ts).normalize()]
        return float(day_rows["价格"].iloc[-1])
    if mode == "next_close":
        days = list(dict.fromkeys(intra["day"]))
        d = pd.Timestamp(ts).normalize()
        if d not in days:
            return np.nan
        i = days.index(d)
        if i + 1 >= len(days):
            return np.nan
        return float(intra[intra["day"] == days[i + 1]]["价格"].iloc[-1])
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
    group = group.sort_values("时间").reset_index(drop=False)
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
    vol_ma = volumes.rolling(30, min_periods=10).mean().shift(1)
    vc = (volumes / vol_ma.replace(0, np.nan)).fillna(1.0)

    prev_daily = daily[daily["日期"].dt.date < day.date()].iloc[-1]
    trend_up = float(prev_daily["收盘"]) > float(prev_daily["MA20"])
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
        key = direction
        if ts - last_signal.get(key, pd.Timestamp("2000-01-01")) < pd.Timedelta(minutes=20):
            continue
        last_signal[key] = ts
        signals.append({
            "时间": ts,
            "方向": direction,
            "价格": price,
            "分时涨幅%": (price / 80.19 - 1) * 100,
            "RSI": float(rsi.iloc[i]),
            "成交对比": float(vc.iloc[i]),
            "日线趋势": "多头" if trend_up else "空头",
        })

rows = []
for s in signals:
    ts = s["时间"]; price = s["价格"]; direction = s["方向"]
    def ret(mode=None, minutes_ahead=None):
        fp = future_price(ts, minutes_ahead=minutes_ahead, mode=mode)
        if np.isnan(fp):
            return np.nan
        r = fp / price - 1
        return r * 100 if direction == "买" else -r * 100
    future_rows = intra[intra["时间"] >= ts]
    if direction == "买":
        ideal = future_rows["价格"].min()
        deviation = (price - ideal) / price * 100
    else:
        ideal = future_rows["价格"].max()
        deviation = (ideal - price) / price * 100
    rows.append({
        **s,
        "30分钟%": ret(minutes_ahead=30),
        "当日收盘%": ret(mode="day_close"),
        "次日收盘%": ret(mode="next_close"),
        "5日末%": ret(mode="window_end"),
        "偏差%": deviation,
        "方向有效": bool(ret(mode="window_end") > 0) if not np.isnan(ret(mode="window_end")) else False,
    })

out = pd.DataFrame(rows)
print("days", intra["day"].nunique(), "rows", len(intra))
print("prev_close_before", _prev_close_before(CODE, intra["day"].iloc[0].date(), "qfq"))
print("window first/last", intra["价格"].iloc[0], intra["价格"].iloc[-1])
print("actual_5d%", (intra["价格"].iloc[-1] / _prev_close_before(CODE, intra["day"].iloc[0].date(), "qfq") - 1) * 100)
print("signals", len(out))
if not out.empty:
    print(out.to_string(index=False))
    for horizon in ["30分钟%", "当日收盘%", "次日收盘%", "5日末%"]:
        series = out[horizon].dropna()
        if len(series):
            print(horizon, "hit", (series > 0).mean() * 100, "mean", series.mean(), "median", series.median())
    print("deviation mean", out["偏差%"].mean(), "median", out["偏差%"].median())
out.to_csv(REPORTS_DIR / "simulate_5d_002384.csv", index=False, encoding="utf-8-sig")
