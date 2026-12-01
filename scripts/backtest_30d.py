import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd

from sts.paths import REPORTS_DIR
from sts.core.indicators import calculate_indicators
from sts.data.market import _fetch_history
from sts.strategy.daily import evaluate_trade_signal
CODE = "002384"
NAME = "东山精密"
payload = _fetch_history(CODE, "20250101", "20261113", "qfq")
df = calculate_indicators(payload["data"]).reset_index(drop=True)
df["日期"] = pd.to_datetime(df["日期"])
df["涨跌幅"] = df["收盘"].pct_change() * 100
df["量比"] = df["成交量"] / df["成交量"].rolling(5).mean().shift(1)
df["高20"] = df["最高"].rolling(20).max()
df["低20"] = df["最低"].rolling(20).min()

start_i = len(df) - 35
end_i = len(df) - 6
rows = []
for i in range(start_i, end_i + 1):
    row = df.iloc[i]
    if pd.isna(row["MA20"]) or pd.isna(row["RSI14"]):
        continue
    sig = evaluate_trade_signal(
        float(row["收盘"]),
        float(row["MA5"]),
        float(row["MA20"]),
        float(row["DIF"]),
        float(row["DEA"]),
        float(row["MACD"]),
        float(row["RSI14"]),
        float(row["涨跌幅"]) if pd.notna(row["涨跌幅"]) else None,
        float(row["量比"]) if pd.notna(row["量比"]) else None,
        float(row["高20"]) if pd.notna(row["高20"]) else None,
        float(row["低20"]) if pd.notna(row["低20"]) else None,
    )
    future = df.iloc[i + 1 : i + 6]
    if future.empty:
        continue
    entry = float(row["收盘"])
    f_high = float(future["最高"].max())
    f_low = float(future["最低"].min())
    f_close = float(future["收盘"].iloc[-1])
    raw_ret = (f_close / entry - 1) * 100
    if sig["score"] >= 2:
        action = "买点"
        hit = raw_ret > 0
        direction_ret = raw_ret
        deviation = (entry - f_low) / entry * 100
        fav = (f_high - entry) / entry * 100
        adverse = (entry - f_low) / entry * 100
    elif sig["score"] <= -2:
        action = "卖点"
        hit = raw_ret < 0
        direction_ret = -raw_ret
        deviation = (f_high - entry) / entry * 100
        fav = (entry - f_low) / entry * 100
        adverse = (f_high - entry) / entry * 100
    else:
        action = "观望"
        hit = None
        direction_ret = np.nan
        deviation = np.nan
        fav = np.nan
        adverse = np.nan
    confidence = min(100.0, abs(int(sig["score"])) / 6 * 100)
    rows.append({
        "日期": row["日期"].date(),
        "收盘": round(entry, 2),
        "信号": action,
        "模型分": int(sig["score"]),
        "可信度(模型)": round(confidence, 1),
        "5日收盘": round(f_close, 2),
        "5日涨跌%": round(raw_ret, 2),
        "方向收益%": round(direction_ret, 2) if not np.isnan(direction_ret) else None,
        "5日最高": round(f_high, 2),
        "5日最低": round(f_low, 2),
        "最大有利%": round(fav, 2) if not np.isnan(fav) else None,
        "最大不利%": round(adverse, 2) if not np.isnan(adverse) else None,
        "偏离度%": round(deviation, 2) if not np.isnan(deviation) else None,
        "是否命中": hit,
    })

out = pd.DataFrame(rows)
out.to_csv(REPORTS_DIR / "backtest_30d_002384.csv", index=False, encoding="utf-8-sig")
print("rows", len(out), "range", out["日期"].min(), out["日期"].max())
print("signals", out["信号"].value_counts().to_dict())
sig = out[out["信号"].isin(["买点", "卖点"])].copy()
for kind in ["买点", "卖点"]:
    part = sig[sig["信号"] == kind]
    if len(part):
        print(kind, "n", len(part), "hit", round(part["是否命中"].mean() * 100, 1),
              "mean_dir", round(part["方向收益%"].mean(), 2),
              "dev", round(part["偏离度%"].mean(), 2),
              "model_conf", round(part["可信度(模型)"].mean(), 1))
print(sig.to_string(index=False))
