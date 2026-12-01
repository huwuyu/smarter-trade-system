import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json
import re
import numpy as np
import pandas as pd
import requests

from sts.paths import REPORTS_DIR
from sts.core.indicators import calculate_indicators
from sts.data.market import _fetch_history
def sina_minute(symbol: str) -> pd.DataFrame:
    url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData"
    resp = requests.get(
        url,
        params={"symbol": symbol, "scale": "10", "ma": "no", "datalen": "1023"},
        timeout=15,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
    )
    data = json.loads(re.search(r"\((\[.*\])\)", resp.text, re.S).group(1))
    df = pd.DataFrame(data)
    df["时间"] = pd.to_datetime(df["day"])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.sort_values("时间").reset_index(drop=True)
    df["date"] = df["时间"].dt.normalize()
    return df


def run(code: str, name: str, symbol: str, filters: bool = True) -> pd.DataFrame:
    daily = calculate_indicators(_fetch_history(code, "20250101", "20261113", "qfq")["data"]).reset_index(drop=True)
    daily["日期"] = pd.to_datetime(daily["日期"])
    minute = sina_minute(symbol)
    prices = minute["close"].astype(float)
    volumes = minute["volume"].fillna(0).astype(float)
    ema12 = prices.ewm(span=12, adjust=False).mean()
    ema26 = prices.ewm(span=26, adjust=False).mean()
    minute["DIF"] = ema12 - ema26
    minute["DEA"] = minute["DIF"].ewm(span=9, adjust=False).mean()
    delta = prices.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    minute["RSI"] = (100 - 100 / (1 + gain / loss.replace(0, np.nan))).fillna(50)
    minute["VC"] = (volumes / volumes.rolling(12).mean().shift(1).replace(0, np.nan)).fillna(1.0)
    minute["VWAP"] = (prices * volumes).groupby(minute["date"]).cumsum() / volumes.groupby(minute["date"]).cumsum().replace(0, np.nan)

    all_dates = sorted(minute["date"].unique())
    dates = [d for d in all_dates if pd.Timestamp(d).date() <= pd.Timestamp("2026-11-06").date()][-30:]
    rows = []
    for day in dates:
        group = minute[minute["date"] == day].reset_index(drop=True)
        if len(group) < 6:
            continue
        prev_rows = daily[daily["日期"].dt.date < pd.Timestamp(day).date()]
        if prev_rows.empty:
            continue
        prev = prev_rows.iloc[-1]
        daily_up = float(prev["收盘"]) > float(prev["MA20"])
        daily_macd_up = float(prev["DIF"]) > float(prev["DEA"])
        daily_bear = bool(
            float(prev["收盘"]) < float(prev["MA20"])
            and (
                float(prev["MA5"]) < float(prev["MA20"])
                or (float(prev["DIF"]) < float(prev["DEA"]) and float(prev["MACD"]) < 0)
            )
        )
        daily_bull = bool(
            float(prev["收盘"]) > float(prev["MA20"])
            and float(prev["MA5"]) > float(prev["MA20"])
            and float(prev["DIF"]) > float(prev["DEA"])
        )
        prev_returns = prev_rows["收盘"].astype(float).pct_change() * 100
        vol20 = float(prev_returns.tail(20).std())
        big_ratio = float((prev_returns.tail(60).abs() >= 5).mean())
        high_vol = vol20 >= 3.5 or big_ratio >= 0.20
        cycle_high = float(prev_rows["最高"].tail(60).max())
        cycle_low = float(prev_rows["最低"].tail(60).min())
        five_high_base = float(prev_rows["最高"].tail(5).max())
        five_low_base = float(prev_rows["最低"].tail(5).min())

        signal = None
        for i in range(len(group)):
            price = float(group.loc[i, "close"])
            score = 0
            if price > float(group.loc[i, "VWAP"]):
                score += 1
            else:
                score -= 1
            if group.loc[i, "DIF"] > group.loc[i, "DEA"]:
                score += 1
            else:
                score -= 1
            if i > 0 and group.loc[i, "DIF"] > group.loc[i, "DEA"] and group.loc[i - 1, "DIF"] <= group.loc[i - 1, "DEA"]:
                score += 1
            if i > 0 and group.loc[i, "DIF"] < group.loc[i, "DEA"] and group.loc[i - 1, "DIF"] >= group.loc[i - 1, "DEA"]:
                score -= 1
            if group.loc[i, "RSI"] <= 35:
                score += 1
            elif group.loc[i, "RSI"] >= 65:
                score -= 1
            if group.loc[i, "VC"] >= 1.5:
                score += 1 if price >= float(group.loc[i, "VWAP"]) else -1
            score += 1 if daily_up else -1
            score += 1 if daily_macd_up else -1

            five_high = max(five_high_base, price)
            five_low = min(five_low_base, price)
            five_pos = (price - five_low) / (five_high - five_low) * 100 if five_high > five_low else 50.0
            cycle_pos = (price - cycle_low) / (cycle_high - cycle_low) * 100 if cycle_high > cycle_low else 50.0

            if filters:
                buy_ok = score >= 4 and not daily_bear and cycle_pos < 85
                if high_vol:
                    buy_ok = score >= 5 and five_pos <= 60 and cycle_pos <= 75 and not daily_bear
                sell_ok = score <= -4 and not daily_bull
                if high_vol:
                    sell_ok = score <= -4 and not daily_bull
            else:
                buy_ok = score >= 4
                sell_ok = score <= -4

            if buy_ok:
                signal = ("买点", i, price, score); break
            if sell_ok:
                signal = ("卖点", i, price, score); break

        if signal is None:
            rows.append({"代码": code, "名称": name, "日期": pd.Timestamp(day).date(), "信号": "观望", "时间": "", "价格": None,
                         "模型分": 0, "模型可信度": 0, "5日涨跌%": None, "方向收益%": None, "偏离度%": None, "是否命中": None})
            continue
        action, idx, entry, score = signal
        future = daily[daily["日期"].dt.date > pd.Timestamp(day).date()].head(5)
        if future.empty:
            continue
        f_close = float(future["收盘"].iloc[-1]); f_high = float(future["最高"].max()); f_low = float(future["最低"].min())
        raw_ret = (f_close / entry - 1) * 100
        if action == "买点":
            hit = raw_ret > 0; direction_ret = raw_ret; deviation = max(0.0, (entry - f_low) / entry * 100)
        else:
            hit = raw_ret < 0; direction_ret = -raw_ret; deviation = max(0.0, (f_high - entry) / entry * 100)
        rows.append({"代码": code, "名称": name, "日期": pd.Timestamp(day).date(), "信号": action,
                     "时间": group.loc[idx, "时间"].strftime("%H:%M"), "价格": round(entry, 2),
                     "模型分": int(score), "模型可信度": round(min(100.0, abs(score) / 6 * 100), 1),
                     "5日收盘": round(f_close, 2), "5日涨跌%": round(raw_ret, 2), "方向收益%": round(direction_ret, 2),
                     "5日最高": round(f_high, 2), "5日最低": round(f_low, 2), "偏离度%": round(deviation, 2),
                     "是否命中": hit, "波动状态": "高波动" if high_vol else "中/低波动", "60日位置": round(cycle_pos, 1)})
    return pd.DataFrame(rows)


for code, name, symbol in [("002086", "东方海洋", "sz002086"), ("603366", "日出东方", "sh603366")]:
    for filters in [True, False]:
        out = run(code, name, symbol, filters)
        suffix = "filtered" if filters else "raw"
        out.to_csv(REPORTS_DIR / f"backtest_30d_{code}_{suffix}.csv", index=False, encoding="utf-8-sig")
        sig = out[out["信号"].isin(["买点", "卖点"])]
        print("===", name, code, suffix, "rows", len(out), "signals", len(sig), out["信号"].value_counts().to_dict())
        for kind in ["买点", "卖点"]:
            part = sig[sig["信号"] == kind]
            if len(part):
                print(kind, "n", len(part), "hit", round(part["是否命中"].mean() * 100, 1),
                      "ret", round(part["方向收益%"].mean(), 2), "dev", round(part["偏离度%"].mean(), 2),
                      "model", round(part["模型可信度"].mean(), 1))
        if filters and not sig.empty:
            print(sig[["日期", "信号", "时间", "价格", "5日涨跌%", "偏离度%", "是否命中"]].to_string(index=False))
