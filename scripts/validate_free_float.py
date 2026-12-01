"""用真实数据验证「融资余额/自由流通市值」是否比「/流通市值」更能刻画波动。

步骤：
1. 取一批有代表性的股票（含持仓、两融标的）
2. 拉流通市值、融资余额、前十大股东 → 自由流通比例
3. 计算两种杠杆率（流通口径 / 自由流通口径）与 20 日波动率、最大单日涨跌的关系
4. 输出相关性 + 分组对比，用来校准阈值
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sts.data.market import _fetch_history, _normalize_history  # noqa: E402
from sts.data import free_float, margin_data  # noqa: E402
from sts.strategy import scanner  # noqa: E402

CODES = [
    "600030", "601318", "600036", "601398", "600519", "600276",
    "601138", "002384", "002475", "300750", "002594", "000858",
    "600887", "601012", "600438", "300059", "002415", "600048",
    "000002", "601899", "600111", "601857", "600028", "000001",
    "601166", "600000", "603366", "588160", "516920", "159202",
    "600900", "600309", "600585", "601088", "600104", "601633",
    "000725", "002304", "600690", "601601", "601628", "000063",
    "600050", "601728", "600941", "688981", "300124", "002230",
    "000568", "600809",
]


def vol20(code: str):
    payload = _fetch_history(code, "20260101", "20261119", "qfq")
    if not payload.get("ok") or payload["data"] is None or payload["data"].empty:
        return None, None
    df = _normalize_history(payload["data"]).tail(160)
    rets = df["收盘"].astype(float).pct_change().dropna()
    if len(rets) < 25:
        return None, None
    vol = float(rets.tail(20).std() * np.sqrt(252) * 100)
    max_move = float(rets.abs().tail(20).max() * 100)
    vol_long = float(rets.tail(120).std() * np.sqrt(252) * 100) if len(rets) >= 100 else vol
    return round(vol, 1), round(max_move, 1), round(vol_long, 1)


def main() -> None:
    quotes = scanner.fetch_quotes(list(dict.fromkeys(CODES)))
    snap = margin_data.snapshot()
    rows = []
    for code in CODES:
        q = quotes.get(code) or {}
        m = snap.get(code) or {}
        if not q.get("float_mv") or not m.get("balance"):
            continue
        ratio_ff = free_float.get_ratio(code)
        vol, max_move, vol_long = vol20(code)
        float_cap = q["float_mv"] * 1e8
        free_cap = float_cap * ratio_ff if ratio_ff else None
        rows.append({
            "code": code, "name": q.get("name"),
            "流通市值亿": round(q["float_mv"], 1),
            "自由流通比例": ratio_ff,
            "融资余额亿": round(m["balance"] / 1e8, 1),
            "杠杆率(流通)%": round(m["balance"] / float_cap * 100, 2) if float_cap else None,
            "杠杆率(自由流通)%": round(m["balance"] / free_cap * 100, 2) if free_cap else None,
            "20日波动%": vol, "20日最大单日%": max_move, "120日波动%": vol_long,
        })
    d = pd.DataFrame(rows)
    if d.empty:
        print("没有取到样本")
        return
    print(d.to_string(index=False))

    a = d.dropna(subset=["杠杆率(自由流通)%", "20日波动%"])
    b = d.dropna(subset=["杠杆率(流通)%", "20日波动%"])
    print("\n=== 相关性（杠杆率 vs 波动率）===")
    if len(a) >= 5:
        print(f"  自由流通 vs 20日:  r = {a['杠杆率(自由流通)%'].corr(a['20日波动%']):+.3f}  (n={len(a)})")
        a120 = a.dropna(subset=["120日波动%"])
        if len(a120) >= 5:
            print(f"  自由流通 vs 120日: r = {a120['杠杆率(自由流通)%'].corr(a120['120日波动%']):+.3f}  (n={len(a120)})")
    if len(b) >= 5:
        print(f"  流通口径 vs 20日:  r = {b['杠杆率(流通)%'].corr(b['20日波动%']):+.3f}  (n={len(b)})")
        b120 = b.dropna(subset=["120日波动%"])
        if len(b120) >= 5:
            print(f"  流通口径 vs 120日: r = {b120['杠杆率(流通)%'].corr(b120['120日波动%']):+.3f}  (n={len(b120)})")

    if len(a) >= 9:
        a = a.copy()
        a["组"] = pd.qcut(a["杠杆率(自由流通)%"], 3, labels=["低杠杆", "中杠杆", "高杠杆"])
        g = a.groupby("组", observed=True).agg(
            样本=("code", "size"),
            杠杆率均值=("杠杆率(自由流通)%", "mean"),
            波动率均值=("20日波动%", "mean"),
            最大单日均值=("20日最大单日%", "mean"),
        ).round(2)
        print("\n=== 按自由流通杠杆率分三组 ===")
        print(g.to_string())

    d.to_csv("/tmp/free_float_validation.csv", index=False, encoding="utf-8-sig")
    print("\n明细已写入 /tmp/free_float_validation.csv")


if __name__ == "__main__":
    main()
