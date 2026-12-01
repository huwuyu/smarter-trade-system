"""用历史区间数据回测「全市场选股器」，并检验 PA 结构否决是否有效。

用法：cd sts && .venv/bin/python -m sts.backtest.scanner [股票数] [交易日数]

复现 scanner 的选股逻辑（用日线数据近似盘中快照）：
  涨幅 1.5%~9.5% + 量比≥1.2 + 成交额≥1.5 亿 + 原始技术面买点 + 无个股级否决

执行假设：T 日收盘出信号 → T+1 开盘买入 → 持有 1/3/5 个交易日收盘卖出。
成本：单次往返 0.15%（佣金+印花税+滑点）。

额外输出 PA 否决对比：买点入选后，再按 `pa_structure.entry_veto`
（extreme_tr/unknown 或 2×ATR>7%）剔一遍，比较被剔与保留样本的未来 5 日收益。
若存在预注册卡片（tag=pa_veto_backtest），同时给出分半、安慰剂与判定。
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from sts.backtest import prereg
from sts.paths import DATA_DIR, REPORTS_DIR
from sts.strategy import pa_structure as pa
from sts.strategy import signal_engine as se
from sts.core.indicators import calculate_indicators
from sts.data.market import _fetch_history, _normalize_history
from sts.strategy.daily import evaluate_trade_signal
COST = 0.0015
MIN_AMOUNT = 1.5e8
MIN_PCT, MAX_PCT = 1.5, 9.5
MIN_VR = 1.2
MIN_BARS_FOR_PA = 60


def pick_universe(n: int, seed: int = 42) -> list[str]:
    df = pd.read_csv(DATA_DIR / "stock_universe.csv", dtype=str)
    df = df[df["类型"] == "股票"]
    codes = [
        str(c).zfill(6) for c, name in zip(df["代码"], df["名称"])
        if str(c).startswith(("60", "00", "30")) and not str(c).startswith(("688", "689"))
        and "ST" not in str(name).upper() and "退" not in str(name)
    ]
    rng = random.Random(seed)
    return rng.sample(codes, min(n, len(codes)))


def load(code: str) -> pd.DataFrame | None:
    try:
        from sts.data.market import _read_cached_history

        cached = _read_cached_history(code, "qfq")
        if cached is not None and len(cached) > 300:
            return calculate_indicators(_normalize_history(cached))
        payload = _fetch_history(code, "20250101", "20261120", "qfq")
        if not payload.get("ok") or payload["data"] is None or payload["data"].empty:
            return None
        return calculate_indicators(_normalize_history(payload["data"]))
    except Exception:  # noqa: BLE001
        return None


def _diff(sub: pd.DataFrame) -> float | None:
    v = sub[sub["pa_veto"]]["fwd5"]
    k = sub[~sub["pa_veto"]]["fwd5"]
    if len(v) == 0 or len(k) == 0:
        return None
    return float(v.mean() - k.mean())


def _split_half(sub: pd.DataFrame) -> tuple[float | None, float | None, str]:
    dates = sorted(sub["date"].unique())
    if len(dates) < 10:
        return None, None, ""
    mid = dates[len(dates) // 2]
    return _diff(sub[sub["date"] < mid]), _diff(sub[sub["date"] >= mid]), mid


def _placebo(sub: pd.DataFrame, obs: float, reps: int = 400, seed: int = 7) -> dict:
    rng = random.Random(seed)
    groups = {k: list(v) for k, v in sub.groupby("date").indices.items()}
    labels = sub["pa_veto"].to_numpy()
    fwd = sub["fwd5"].to_numpy()
    diffs = []
    for _ in range(reps):
        perm = labels.copy()
        for idx in groups.values():
            if len(idx) < 2:
                continue
            vals = [perm[i] for i in idx]
            rng.shuffle(vals)
            for i, v in zip(idx, vals):
                perm[i] = v
        if perm.sum() == 0 or perm.sum() == len(perm):
            continue
        diffs.append(float(fwd[perm].mean() - fwd[~perm].mean()))
    if not diffs:
        return {"p": None, "reps": 0}
    extreme = sum(1 for d in diffs if abs(d) >= abs(obs))
    return {"p": round((extreme + 1) / (len(diffs) + 1), 4), "reps": len(diffs)}


def _load_card() -> tuple[dict | None, Path | None]:
    cards = []
    for p in prereg.PREREG_DIR.glob("*.json"):
        try:
            c = json.loads(p.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if (c.get("extra") or {}).get("tag") == "pa_veto_backtest":
            cards.append((c.get("registered_at", ""), c, p))
    if not cards:
        return None, None
    cards.sort()
    return cards[-1][1], cards[-1][2]


def main(n_stocks: int = 120, days: int = 250) -> None:
    codes = pick_universe(n_stocks)
    print(f"抽样 {len(codes)} 只，加载日线…")
    data = {}
    for i, code in enumerate(codes):
        df = load(code)
        if df is not None and len(df) > MIN_BARS_FOR_PA + 10:
            data[code] = df.tail(days + 80).reset_index(drop=True)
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
            if i < MIN_BARS_FOR_PA or i + 5 >= len(df):
                continue
            try:
                r = se.evaluate(df, int(i), code=code, base_fn=evaluate_trade_signal)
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

            # PA 否决：只用第 i 根及之前的数据，避免未来函数
            snap = pa.snapshot(df.iloc[: i + 1])
            veto = pa.entry_veto(snap)
            rows.append({
                "date": df["日期"].iloc[i].strftime("%Y-%m-%d"),
                "code": code, "pct": float(pct.iloc[i]),
                "vr": float(vr.iloc[i]), "score": r["score"],
                "signal": r["signal"], "base_buy": base_buy,
                "stock_veto": bool(stock_veto),
                "position": r.get("position") or 0,
                "pa_regime": (snap or {}).get("regime"),
                "pa_atr": (snap or {}).get("atr_pct"),
                "pa_veto": bool(veto.get("veto")),
                "pa_reasons": "；".join(veto.get("reasons") or []),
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

    print("=== 买点入选 vs 初筛未入选（同期对比）===")
    stats(d[d["picked"]], "买点入选")
    stats(d[~d["picked"]], "初筛未入选")

    picked = d[d["picked"]].copy()
    print("\n=== PA 否决对比（仅买点入选）===")
    stats(picked[~picked["pa_veto"]], "PA 保留")
    stats(picked[picked["pa_veto"]], "PA 否决")
    if picked["pa_veto"].any():
        print("\n否决原因分布：")
        for reason, cnt in picked[picked["pa_veto"]]["pa_reasons"].value_counts().head(5).items():
            print(f"  {reason}: {cnt}")

    print("\n=== 按评分分组（入选票）===")
    if not picked.empty:
        picked["bucket"] = pd.cut(picked["score"], [-1, 3, 4, 6], labels=["+3", "+4", "+5及以上"])
        for b, sub in picked.groupby("bucket", observed=True):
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

    # ---- PA 否决的预注册检验 ----
    if picked["pa_veto"].sum() >= 5:
        card, card_path = _load_card()
        if card is not None:
            ok, msg = prereg.verify_code(card)
            print(f"\n预注册卡片 {card['id']}：{msg}")
            diff = _diff(picked)
            is_d, oos_d, mid = _split_half(picked)
            ph = _placebo(picked, diff)
            verdict = prereg.verdict(card, real=diff, is_value=is_d, oos_value=oos_d,
                                     p_value=ph.get("p"))
            reasons = list(verdict.get("reasons") or [])
            if int(picked["pa_veto"].sum()) < 60:
                verdict["verdict"] = "not_found"
                reasons.append(f"vetoed 样本 {int(picked['pa_veto'].sum())} < 60，功效不足")
            if diff is not None and diff >= 0:
                verdict["verdict"] = "not_found"
                reasons.append("方向与假设相反（diff ≥ 0）")
            verdict["reasons"] = reasons
            result = {
                "card_id": card["id"], "registered_at": card["registered_at"],
                "code_hash": card["code_hash"],
                "stocks": len(data), "candidates": int(len(d)),
                "picked": int(len(picked)), "vetoed": int(picked["pa_veto"].sum()),
                "kept": int((~picked["pa_veto"]).sum()),
                "vetoed_fwd5": round(float(picked[picked["pa_veto"]]["fwd5"].mean()), 3),
                "kept_fwd5": round(float(picked[~picked["pa_veto"]]["fwd5"].mean()), 3),
                "diff": None if diff is None else round(diff, 3),
                "is_diff": None if is_d is None else round(is_d, 3),
                "oos_diff": None if oos_d is None else round(oos_d, 3),
                "split_date": mid, "placebo": ph,
                "verdict": verdict["verdict"], "verdict_reasons": reasons,
                "checked_at": verdict["checked_at"],
            }
            if card_path:
                prereg.record_result(card, result, path=card_path)
            (REPORTS_DIR / "pa_veto_backtest.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
            (REPORTS_DIR / "pa_veto_backtest.md").write_text(_render(result, card), "utf-8")
            print(json.dumps({k: result[k] for k in ("vetoed", "diff", "is_diff",
                                                     "oos_diff", "verdict")},
                             ensure_ascii=False, indent=2))


def _render(r: dict, card: dict) -> str:
    pct = lambda x: "—" if x is None else f"{x:+.2f}%"
    return "\n".join([
        "# PA 结构否决：回测结果",
        "",
        f"> 卡片 `{r['card_id']}`（{r['registered_at']}），哈希 `{r['code_hash']}`。",
        "",
        "## 假设",
        "",
        card["hypothesis"],
        "",
        "## 样本",
        "",
        f"- {r['stocks']} 只股票，初筛候选 {r['candidates']} 条，买点入选 {r['picked']} 条",
        f"- 被 PA 否决 {r['vetoed']} 条 / 保留 {r['kept']} 条",
        "",
        "## 结果（未来 5 日，扣 0.15% 成本）",
        "",
        "| 组 | 平均收益 |",
        "|---|---|",
        f"| 被否决 | {pct(r['vetoed_fwd5'])} |",
        f"| 保留 | {pct(r['kept_fwd5'])} |",
        f"| **差值** | **{pct(r['diff'])}** |",
        "",
        f"- 分半：IS {pct(r['is_diff'])}（截至 {r['split_date']}）/ OOS {pct(r['oos_diff'])}",
        f"- 日期分层置换：p = {r['placebo'].get('p')}（{r['placebo'].get('reps')} 次）",
        "",
        "## 判定",
        "",
        f"**{r['verdict']}**",
        "",
        *[f"- {x}" for x in r["verdict_reasons"]],
        "",
        "> 口径：vetoed ≥60、IS/OOS 同为负、p<0.05，三条同时满足才是 confirmed。",
        "",
    ])


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 120,
         int(sys.argv[2]) if len(sys.argv) > 2 else 250)
