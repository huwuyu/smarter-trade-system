"""退出规则实验：止损宽度 × 移动止损 × 「卖出后更低才买回」。

用法：cd sts && .venv/bin/python backtest_exits.py [交易日数]

背景：组合回测显示亏损主要来自止损（20 笔全亏、平均 -8.9%），
而卖点退出是赚钱的（+3.97 万）。所以这里只改退出与再入场，不动入场信号。

再入场规则（对应「出了后不会马上买」）：
  卖出后记录 gate = 卖出价 × (1 - reentry_drop)，
  之后必须等到收盘价 ≤ gate 才允许再次买入；未触发就一直空仓等。
"""
from __future__ import annotations

import itertools
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import backtest_portfolio as bp  # noqa: E402

CAPITAL = bp.CAPITAL


@dataclass
class ExitConfig:
    stop_mode: str = "atr"           # atr / fixed
    stop_pct: float = 0.06           # fixed 模式下的止损宽度
    trailing: bool = False           # 移动止损
    trail_breakeven_r: float = 1.0   # 盈利达到 1R 后止损上移到成本
    reentry_drop: Optional[float] = None  # None=立即可买；0.03=比卖价低 3% 才买
    regime_conditional: bool = False     # True=只在 risk_off 时要求低买回
    skip_regime: Optional[str] = None    # 例如 "risk_off"：该状态下不开新仓
    risk_off_scale: float = 1.0          # risk_off 时的仓位缩放
    neutral_scale: float = 1.0           # neutral（震荡）时的仓位缩放
    time_stop: Optional[int] = None      # 持有超过 N 个交易日强制退出
    time_stop_regime: Optional[str] = None  # 仅在该市场状态下启用时间止损
    dd_governor: bool = False            # 组合回撤触发降杠杆
    dd_soft: float = 0.10                # 回撤 10% 起减半
    dd_hard: float = 0.20                # 回撤 20% 起降到 1/4


def simulate(dfs: Dict[str, pd.DataFrame], sigs: Dict[str, List[dict]],
             cfg: ExitConfig, name: str,
             start: Optional[str] = None, end: Optional[str] = None) -> bp.BacktestResult:
    dates = sorted(set().union(*[set(df["日期"].dt.strftime("%Y-%m-%d")) for df in dfs.values()]))
    if start:
        dates = [d for d in dates if d >= start]
    if end:
        dates = [d for d in dates if d <= end]
    idx_by_code = {c: {d: i for i, d in enumerate(df["日期"].dt.strftime("%Y-%m-%d"))}
                   for c, df in dfs.items()}
    sig_by_code = {c: dict(zip(dfs[c]["日期"].dt.strftime("%Y-%m-%d").iloc[21:], sigs[c]))
                   for c in dfs}

    cash = CAPITAL
    positions: Dict[str, dict] = {}
    gates: Dict[str, float] = {}
    last_equity = CAPITAL
    peak_equity = CAPITAL
    trades: List[bp.Trade] = []
    curve = []
    blocked_buys = blocked_sells = 0

    for d_i, day in enumerate(dates):
        prev_day = dates[d_i - 1] if d_i > 0 else None

        # ---- 1) 上一日信号 → 今日开盘成交 ----
        if prev_day:
            for code, df in dfs.items():
                i, ip = idx_by_code[code].get(day), idx_by_code[code].get(prev_day)
                if i is None or ip is None or ip < 21:
                    continue
                sig = sig_by_code[code].get(prev_day)
                if not sig:
                    continue
                o, h, low = (float(df["开盘"].iloc[i]), float(df["最高"].iloc[i]),
                             float(df["最低"].iloc[i]))
                pc = float(df["收盘"].iloc[ip])
                one_word = abs(h - low) < 1e-9
                limit_up = o >= pc * (1 + bp.LIMIT_BAND)
                limit_dn = o <= pc * (1 - bp.LIMIT_BAND)

                if code in positions and sig["signal"] == "卖点信号":
                    if limit_dn or one_word:
                        blocked_sells += 1
                    else:
                        pos = positions.pop(code)
                        px = o * (1 - bp.SLIPPAGE)
                        cash += px * pos["qty"] - bp.trade_cost(code, "sell", px * pos["qty"])
                        pnl = ((px - pos["px"]) * pos["qty"]
                               - bp.trade_cost(code, "sell", px * pos["qty"]) - pos["fee"])
                        trades.append(bp.Trade(code, pos["date"], day, pos["px"], px, pos["qty"],
                                               pnl, pnl / (pos["px"] * pos["qty"]) * 100,
                                               d_i - pos["day_idx"], "卖点"))
                        if cfg.reentry_drop is not None:
                            if not cfg.regime_conditional or sig.get("regime") == "risk_off":
                                gates[code] = px * (1 - cfg.reentry_drop)

                if code not in positions and sig["signal"] == "买点信号" and sig["position"] > 0:
                    if cfg.skip_regime and sig.get("regime") == cfg.skip_regime:
                        continue
                    close_t = float(df["收盘"].iloc[ip])
                    gate = gates.get(code)
                    if gate is not None and close_t > gate:
                        continue  # 还没跌到目标价，不买回
                    if limit_up or one_word:
                        blocked_buys += 1
                        continue
                    px = o * (1 + bp.SLIPPAGE)
                    scale = 1.0
                    if sig.get("regime") == "risk_off":
                        scale = cfg.risk_off_scale
                    elif sig.get("regime") == "neutral":
                        scale = cfg.neutral_scale
                    dd_mult = 1.0
                    if cfg.dd_governor and peak_equity and last_equity:
                        dd = last_equity / peak_equity - 1
                        if dd <= -cfg.dd_hard:
                            dd_mult = 0.25
                        elif dd <= -cfg.dd_soft:
                            dd_mult = 0.5
                    budget = min(CAPITAL * sig["position"] * scale * dd_mult, cash)
                    qty = int(budget / px / 100) * 100
                    if qty < 100:
                        continue
                    amount = px * qty
                    fee = bp.trade_cost(code, "buy", amount)
                    if amount + fee > cash:
                        continue
                    cash -= amount + fee
                    if cfg.stop_mode == "fixed":
                        stop = close_t * (1 - cfg.stop_pct)
                    else:
                        stop = sig["stop"]
                    positions[code] = {"qty": qty, "px": px, "fee": fee, "stop": stop,
                                       "date": day, "day_idx": d_i, "high": close_t,
                                       "regime": sig.get("regime"),
                                       "time_stop": sig.get("time_stop"),
                                       "regime": sig.get("regime"),
                                       "time_stop": sig.get("time_stop"),
                                       "r": (close_t - stop) if stop and stop < close_t else None}
                    gates.pop(code, None)

        # ---- 2) 盘中止损 ----
        for code in list(positions):
            df = dfs[code]
            i = idx_by_code[code].get(day)
            if i is None:
                continue
            pos = positions[code]
            if pos["day_idx"] == d_i or not pos["stop"]:
                continue
            low = float(df["最低"].iloc[i])
            o = float(df["开盘"].iloc[i])
            h = float(df["最高"].iloc[i])
            if low <= pos["stop"]:
                if abs(h - low) < 1e-9 and low <= o * 0.905:
                    continue
                px = min(pos["stop"], o) * (1 - bp.SLIPPAGE)
                amount = px * pos["qty"]
                fee = bp.trade_cost(code, "sell", amount)
                cash += amount - fee
                pnl = (px - pos["px"]) * pos["qty"] - fee - pos["fee"]
                trades.append(bp.Trade(code, pos["date"], day, pos["px"], px, pos["qty"],
                                       pnl, pnl / (pos["px"] * pos["qty"]) * 100,
                                       d_i - pos["day_idx"], "止损"))
                positions.pop(code)
                if cfg.reentry_drop is not None:
                    gates[code] = px * (1 - cfg.reentry_drop)

        # ---- 2.5) 时间止损 ----
        if cfg.time_stop:
            for code in list(positions):
                pos = positions[code]
                i = idx_by_code[code].get(day)
                if i is None or pos["day_idx"] == d_i:
                    continue
                if cfg.time_stop_regime and pos.get("regime") != cfg.time_stop_regime:
                    continue
                ts = pos.get("time_stop") or cfg.time_stop
                if ts and d_i - pos["day_idx"] >= ts:
                    px = float(dfs[code]["收盘"].iloc[i]) * (1 - bp.SLIPPAGE)
                    amount = px * pos["qty"]
                    fee = bp.trade_cost(code, "sell", amount)
                    cash += amount - fee
                    pnl = (px - pos["px"]) * pos["qty"] - fee - pos["fee"]
                    trades.append(bp.Trade(code, pos["date"], day, pos["px"], px, pos["qty"],
                                           pnl, pnl / (pos["px"] * pos["qty"]) * 100,
                                           d_i - pos["day_idx"], "时间止损"))
                    positions.pop(code)

        # ---- 3) 收盘估值 + 移动止损 ----
        mv = 0.0
        for code, pos in positions.items():
            i = idx_by_code[code].get(day)
            if i is None:
                mv += pos["qty"] * pos["px"]
                continue
            close = float(dfs[code]["收盘"].iloc[i])
            mv += pos["qty"] * close
            if cfg.trailing and pos.get("r"):
                pos["high"] = max(pos["high"], close)
                if pos["high"] - pos["px"] >= cfg.trail_breakeven_r * pos["r"]:
                    pos["stop"] = max(pos["stop"], pos["px"])
                pos["stop"] = max(pos["stop"], pos["high"] - pos["r"])
        last_equity = cash + mv
        peak_equity = max(peak_equity, last_equity)
        curve.append({"date": day, "equity": last_equity})

    eq = pd.DataFrame(curve).set_index("date")["equity"]
    return bp.BacktestResult(name, eq, trades, blocked_buys, blocked_sells)


def main(days: int = 250) -> None:
    dfs = {}
    for code in bp.CODES:
        df = bp.load_hist(code, days + 5)
        df.attrs["code"] = code
        dfs[code] = df
    sigs = {c: bp.build_signals(dfs[c], "v2") for c in dfs}

    configs = []
    for stop_mode, stop_pct in (("atr", 0.0), ("fixed", 0.05), ("fixed", 0.07), ("fixed", 0.10)):
        for trailing in (False, True):
            for drop in (None, 0.03, 0.05):
                configs.append(ExitConfig(stop_mode, stop_pct, trailing, 1.0, drop))

    rows = []
    for idx, cfg in enumerate(configs):
        name = f"{cfg.stop_mode if cfg.stop_mode=='atr' else f'{cfg.stop_pct*100:.0f}%'}止损" \
               f"|{'移动' if cfg.trailing else '固定'}" \
               f"|{'立即买回' if cfg.reentry_drop is None else f'低{cfg.reentry_drop*100:.0f}%买回'}"
        res = simulate(dfs, sigs, cfg, name)
        s = res.stats()
        rows.append({
            "配置": name, "总收益": s["总收益"], "最大回撤": s["最大回撤"], "Sharpe": s["Sharpe"],
            "交易": s["交易数"], "胜率": s["胜率"], "盈亏比": s["盈亏比"],
            "平均持仓": s["平均持仓天数"], "单笔": s["单笔平均"],
        })

    d = pd.DataFrame(rows).sort_values("总收益", ascending=False)
    view = d.copy()
    view["总收益"] = view["总收益"].map(lambda v: f"{v:+.2%}")
    view["最大回撤"] = view["最大回撤"].map(lambda v: f"{v:.2%}")
    view["Sharpe"] = view["Sharpe"].map(lambda v: f"{v:.2f}")
    view["胜率"] = view["胜率"].map(lambda v: f"{v:.0%}")
    view["盈亏比"] = view["盈亏比"].map(lambda v: f"{v:.2f}")
    view["平均持仓"] = view["平均持仓"].map(lambda v: f"{v:.1f}天")
    view["单笔"] = view["单笔"].map(lambda v: f"{v:+.2f}%")
    print(f"窗口 {days} 个交易日 · {len(dfs)} 只标的 · {len(configs)} 种配置\n")
    print(view.to_string(index=False))

    base = d[d["配置"].str.startswith("atr止损|固定|立即")]
    print("\n当前线上配置（atr 止损/固定/立即买回）："
          f"{base['总收益'].iloc[0]:+.2%}，回撤 {base['最大回撤'].iloc[0]:.2%}，"
          f"{int(base['交易'].iloc[0])} 笔")
    d.to_csv("/tmp/backtest_exits.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 250)
