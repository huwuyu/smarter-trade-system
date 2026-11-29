"""生成信号分校准表 data/calibration.json。

用法：cd sts && .venv/bin/python build_calibration.py [股票池大小] [交易日数]

做法：在大盘股池上，逐日计算 v1 评分，统计每个分数档的次日涨跌，
得到「同分数历史胜率 / 平均收益」。页面显示的是这个历史统计，而不是拍脑袋的置信度。

注意：样本是大盘股、单一市场环境，属于「参考」，不是概率保证。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import app  # noqa: E402

# 沪深大盘股池（固定写死，避免依赖指数成分接口被限流）
UNIVERSE = [
    "600519", "601318", "600036", "000858", "600900", "601166", "000333", "600276",
    "601012", "600030", "000651", "002594", "300750", "601888", "600887", "601899",
    "600028", "601988", "601398", "601288", "600016", "600000", "601668", "601857",
    "600048", "000002", "000001", "002415", "300059", "002714", "600309", "600585",
    "601088", "600104", "601633", "000725", "002304", "600690", "601601", "601628",
    "000063", "600050", "601728", "600941", "688981", "688111", "300124", "002230",
    "000568", "600809",
]


def main(limit: int = 50, days: int = 250) -> None:
    rows = []
    ok_codes = 0
    for code in UNIVERSE[:limit]:
        try:
            payload = app._fetch_history(code, "20250101", "20261119", "qfq")
            if not payload.get("ok") or payload["data"] is None or payload["data"].empty:
                continue
            df = app.calculate_indicators(app._normalize_history(payload["data"]))
            if len(df) < 30:
                continue
            ok_codes += 1
            start = max(21, len(df) - days - 1)
            for i in range(start, len(df) - 1):
                sig = app.evaluate_trade_signal(
                    float(df["收盘"].iloc[i]),
                    float(df["MA5"].iloc[i]), float(df["MA20"].iloc[i]),
                    float(df["DIF"].iloc[i]), float(df["DEA"].iloc[i]), float(df["MACD"].iloc[i]),
                    float(df["RSI14"].iloc[i]),
                    (df["收盘"].iloc[i] / df["收盘"].iloc[i - 1] - 1) * 100,
                    float(df["成交量"].iloc[i] / df["成交量"].iloc[i - 5:i].mean()),
                    float(df["最高"].iloc[i - 19:i + 1].max()),
                    float(df["最低"].iloc[i - 19:i + 1].min()),
                )
                fwd = (float(df["收盘"].iloc[i + 1]) / float(df["收盘"].iloc[i]) - 1) * 100
                rows.append({"code": code, "date": df["日期"].iloc[i].strftime("%Y-%m-%d"),
                             "score": int(sig["score"]), "fwd": fwd})
        except Exception as exc:  # noqa: BLE001
            print(f"  跳过 {code}: {type(exc).__name__} {str(exc)[:60]}")

    d = pd.DataFrame(rows)
    if d.empty:
        raise SystemExit("没有取到样本，检查网络")

    scores = {}
    for score, sub in d.groupby("score"):
        scores[str(int(score))] = {
            "n": int(len(sub)),
            "hit_rate": round(float((sub["fwd"] > 0).mean() * 100), 1),
            "avg_fwd": round(float(sub["fwd"].mean()), 3),
            "median_fwd": round(float(sub["fwd"].median()), 3),
        }

    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "window": f"{d['date'].min()} ~ {d['date'].max()}",
        "sample": int(len(d)),
        "codes": int(ok_codes),
        "scores": scores,
        "note": "样本为大盘股池，仅作参考；胜率是历史频率，不是概率预测。",
    }
    out = HERE / "data" / "calibration.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    print(f"样本 {len(d)} 条 / {ok_codes} 只 / {payload['window']}")
    for k in sorted(scores, key=int):
        r = scores[k]
        print(f"  {int(k):+d} 分: n={r['n']:>4}  胜率 {r['hit_rate']:>5.1f}%  次日均涨 {r['avg_fwd']:+.2f}%")
    print(f"已写入 {out}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 50,
         int(sys.argv[2]) if len(sys.argv) > 2 else 250)
