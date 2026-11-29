"""Walk-forward 验证：在训练窗口选配置，在下一个窗口用样本外数据检验。

用法：cd sts && .venv/bin/python walkforward.py [12|50]

窗口：训练 240 个交易日 → 测试 60 个交易日 → 步进 60 个交易日。
候选配置只来自退出规则（止损宽度 × 是否「更低才买回」），入场信号保持不变。
选择标准：训练窗口的 Calmar（收益 / 最大回撤），且训练样本至少 5 笔交易。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import backtest_portfolio as bp  # noqa: E402
import backtest_exits as be  # noqa: E402

UNIVERSE_50 = [
    "600519", "601318", "600036", "000858", "600900", "601166", "000333", "600276",
    "601012", "600030", "000651", "002594", "300750", "601888", "600887", "601899",
    "600028", "601988", "601398", "601288", "600016", "600000", "601668", "601857",
    "600048", "000002", "000001", "002415", "300059", "002714", "600309", "600585",
    "601088", "600104", "601633", "000725", "002304", "600690", "601601", "601628",
    "000063", "600050", "601728", "600941", "688981", "688111", "300124", "002230",
    "000568", "600809",
]

CONFIGS = {
    "atr止损/立即": be.ExitConfig("atr", 0, False, 1.0, None),
    "atr止损/低3%": be.ExitConfig("atr", 0, False, 1.0, 0.03),
    "atr止损/低3%仅弱势": be.ExitConfig("atr", 0, False, 1.0, 0.03, regime_conditional=True),
    "5%止损/立即": be.ExitConfig("fixed", 0.05, False, 1.0, None),
    "5%止损/低3%": be.ExitConfig("fixed", 0.05, False, 1.0, 0.03),
    "5%止损/低3%仅弱势": be.ExitConfig("fixed", 0.05, False, 1.0, 0.03, regime_conditional=True),
    "7%止损/立即": be.ExitConfig("fixed", 0.07, False, 1.0, None),
    "7%止损/低3%": be.ExitConfig("fixed", 0.07, False, 1.0, 0.03),
    "7%止损/低3%仅弱势": be.ExitConfig("fixed", 0.07, False, 1.0, 0.03, regime_conditional=True),
}

TRAIN, TEST, STEP = 240, 60, 60


def load_universe(n: int) -> List[str]:
    return bp.CODES if n <= 12 else UNIVERSE_50


def buyhold_window(dfs: Dict[str, pd.DataFrame], start: str, end: str) -> float:
    rets = []
    for df in dfs.values():
        sub = df[(df["日期"] >= start) & (df["日期"] <= end)]
        if len(sub) >= 2:
            rets.append(float(sub["收盘"].iloc[-1]) / float(sub["收盘"].iloc[0]) - 1)
    return sum(rets) / len(rets) if rets else 0.0


def main(n_codes: int = 12) -> None:
    codes = load_universe(n_codes)
    dfs: Dict[str, pd.DataFrame] = {}
    for code in codes:
        payload = bp.app._fetch_history(code, "20240101", "20261119", "qfq")
        df = bp.app.calculate_indicators(bp.app._normalize_history(payload["data"]))
        df.attrs["code"] = code
        dfs[code] = df
    sigs = {c: bp.build_signals(dfs[c], "v2") for c in dfs}
    dates = sorted(set().union(*[set(df["日期"].dt.strftime("%Y-%m-%d")) for df in dfs.values()]))
    print(f"标的 {len(dfs)} 只 · {dates[0]} ~ {dates[-1]} · 共 {len(dates)} 个交易日")
    print(f"训练 {TRAIN} / 测试 {TEST} / 步进 {STEP}\n")

    folds = []
    i = 0
    while i + TRAIN + TEST <= len(dates):
        train_slice = dates[i: i + TRAIN]
        test_slice = dates[i + TRAIN: i + TRAIN + TEST]
        folds.append((train_slice[0], train_slice[-1], test_slice[0], test_slice[-1]))
        i += STEP

    rows = []
    test_by_config: Dict[str, List[float]] = {k: [] for k in CONFIGS}
    wf_returns: List[float] = []
    bh_returns: List[float] = []
    chosen = []

    for tr_s, tr_e, te_s, te_e in folds:
        train_scores = {}
        for name, cfg in CONFIGS.items():
            st = be.simulate(dfs, sigs, cfg, name, start=tr_s, end=tr_e).stats()
            calmar = st["总收益"] / abs(st["最大回撤"]) if st["最大回撤"] else 0.0
            train_scores[name] = (calmar if st["交易数"] >= 5 else -9.9, st)
        best = max(train_scores.items(), key=lambda kv: kv[1][0])[0]
        chosen.append(best)

        test_stats = {}
        for name, cfg in CONFIGS.items():
            st = be.simulate(dfs, sigs, cfg, name, start=te_s, end=te_e).stats()
            test_stats[name] = st
            test_by_config[name].append(st["总收益"])
        wf = test_stats[best]
        wf_returns.append(wf["总收益"])
        bh = buyhold_window(dfs, te_s, te_e)
        bh_returns.append(bh)

        rows.append({
            "训练": f"{tr_s}~{tr_e}", "测试": f"{te_s}~{te_e}",
            "选中": best,
            "训练Calmar": round(train_scores[best][0], 2),
            "测试收益": wf["总收益"], "测试回撤": wf["最大回撤"],
            "测试交易": wf["交易数"], "买入持有": bh,
        })

    view = pd.DataFrame(rows)
    print("=== 逐折结果（测试段全部是样本外）===")
    show = view.copy()
    for c in ("测试收益", "测试回撤", "买入持有"):
        show[c] = show[c].map(lambda v: f"{v:+.2%}" if c != "测试回撤" else f"{v:.2%}")
    print(show.to_string(index=False))

    print("\n=== 汇总（各折测试收益复利）===")
    def compound(rets: List[float]) -> float:
        out = 1.0
        for r in rets:
            out *= 1 + r
        return out - 1

    summary = [("WF 选中配置", wf_returns), ("买入持有", bh_returns)]
    for name in CONFIGS:
        summary.append((f"固定：{name}", test_by_config[name]))
    rows2 = []
    for name, rets in summary:
        rows2.append({
            "策略": name,
            "复合收益": f"{compound(rets):+.2%}",
            "正收益折数": f"{sum(1 for r in rets if r > 0)}/{len(rets)}",
            "单折平均": f"{sum(rets) / len(rets):+.2%}",
            "最差折": f"{min(rets):+.2%}",
        })
    print(pd.DataFrame(rows2).to_string(index=False))

    print("\n=== 参数稳定性 ===")
    print(pd.Series(chosen).value_counts().to_string())

    view.to_csv("/tmp/walkforward.csv", index=False, encoding="utf-8-sig")
    print("\n明细已写入 /tmp/walkforward.csv")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 12)
