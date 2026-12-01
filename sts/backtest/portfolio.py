"""无参数基线组合回测：T+1 开盘成交 + 涨跌停/一字板约束 + 交易成本。

用法：cd sts && .venv/bin/python backtest_portfolio.py [交易日数]

参数全部写死（无调参）：单笔风险 1%、止损 5 日低点/2.5ATR、成本见下方常量。
对比三条曲线：
  v2     —— signal_engine.evaluate（含市场状态/熔断/公告门控）
  v1     —— evaluate_trade_signal（原始 ±3 分制）
  buyhold—— 等权买入持有

成交规则：
  信号在 T 日收盘产生，T+1 开盘成交；
  T+1 开盘接近涨停（≥+9.5%）或一字板 → 买不进；
  T+1 开盘接近跌停（≤-9.5%）或一字板 → 卖不出；
  买入当日的止损不生效（T+1 交割）。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List

import pandas as pd

from sts.core.indicators import calculate_indicators

from sts.data.market import _fetch_history, _normalize_history

from sts.strategy.daily import evaluate_trade_signal
from sts.strategy import signal_engine as se

CAPITAL = 1_000_000.0
COMMISSION_RATE = 0.00025          # 佣金万 2.5（双边）
MIN_COMMISSION = 5.0
STAMP_TAX = 0.0005                 # 印花税，卖出、股票专用（ETF 免）
SLIPPAGE = 0.0005                  # 单边滑点
LIMIT_BAND = 0.095                 # 涨跌停判定阈值（留 0.5% 缓冲）

CODES = ["002384", "601138", "002475", "589120", "515060", "159611",
         "510360", "588160", "560980", "516920", "159202", "603366"]


def is_etf(code: str) -> bool:
    return str(code).startswith(("15", "16", "18", "50", "51", "56", "58"))


def trade_cost(code: str, side: str, amount: float) -> float:
    fee = max(MIN_COMMISSION, amount * COMMISSION_RATE)
    if side == "sell" and not is_etf(code):
        fee += amount * STAMP_TAX
    return fee


@dataclass
class Trade:
    code: str
    entry_date: str
    exit_date: str
    entry_px: float
    exit_px: float
    qty: int
    pnl: float
    pnl_pct: float
    hold_days: int
    reason: str


@dataclass
class BacktestResult:
    name: str
    equity: pd.Series
    trades: List[Trade] = field(default_factory=list)
    blocked_buys: int = 0
    blocked_sells: int = 0

    def stats(self) -> Dict[str, Any]:
        eq = self.equity
        ret = eq.iloc[-1] / eq.iloc[0] - 1
        daily = eq.pct_change().dropna()
        peak = eq.cummax()
        dd = (eq / peak - 1).min()
        sharpe = (daily.mean() / daily.std() * (252 ** 0.5)) if daily.std() else 0.0
        wins = [t for t in self.trades if t.pnl > 0]
        losses = [t for t in self.trades if t.pnl <= 0]
        gross_win = sum(t.pnl for t in wins)
        gross_loss = abs(sum(t.pnl for t in losses))
        days = max(1, len(eq))
        return {
            "总收益": ret,
            "年化": (1 + ret) ** (252 / days) - 1,
            "最大回撤": dd,
            "Sharpe": sharpe,
            "交易数": len(self.trades),
            "胜率": len(wins) / len(self.trades) if self.trades else 0.0,
            "盈亏比": (gross_win / gross_loss) if gross_loss else float("inf"),
            "平均持仓天数": (sum(t.hold_days for t in self.trades) / len(self.trades)) if self.trades else 0.0,
            "单笔平均": (sum(t.pnl_pct for t in self.trades) / len(self.trades)) if self.trades else 0.0,
            "买不进": self.blocked_buys,
            "卖不出": self.blocked_sells,
        }


def load_hist(code: str, days: int) -> pd.DataFrame:
    payload = _fetch_history(code, "20250101", "20261119", "qfq")
    df = calculate_indicators(_normalize_history(payload["data"]))
    return df.tail(days + 1).reset_index(drop=True)


def build_signals(df: pd.DataFrame, mode: str) -> List[Dict[str, Any]]:
    """逐日算出信号与止损，供 T+1 执行。"""
    out = []
    for i in range(21, len(df)):
        if mode == "v2":
            r = se.evaluate(df, i, code=df.attrs.get("code"), base_fn=evaluate_trade_signal,
                            regime=se.index_regime(df["日期"].iloc[i]))
            out.append({"signal": r["signal"], "position": r["position"],
                        "stop": r["stop_loss"], "regime": r.get("regime")})
        else:
            m = dict(
                price=float(df["收盘"].iloc[i]), ma5=float(df["MA5"].iloc[i]),
                ma20=float(df["MA20"].iloc[i]), dif=float(df["DIF"].iloc[i]),
                dea=float(df["DEA"].iloc[i]), macd=float(df["MACD"].iloc[i]),
                rsi=float(df["RSI14"].iloc[i]),
                change_pct=(df["收盘"].iloc[i] / df["收盘"].iloc[i - 1] - 1) * 100,
                volume_ratio=float(df["成交量"].iloc[i] / df["成交量"].iloc[i - 5:i].mean()),
                high20=float(df["最高"].iloc[i - 19:i + 1].max()),
                low20=float(df["最低"].iloc[i - 19:i + 1].min()),
            )
            r = evaluate_trade_signal(**m)
            # v1 没有仓位/止损：按满仓 + 8% 止损，保证可比但有明确规则
            out.append({"signal": r["signal"], "position": 0.20,
                        "stop": round(m["price"] * 0.92, 3), "regime": None})
    return out


def simulate(dfs: Dict[str, pd.DataFrame], sigs: Dict[str, List[Dict[str, Any]]], name: str) -> BacktestResult:
    # 对齐日期
    dates = sorted(set().union(*[set(df["日期"].dt.strftime("%Y-%m-%d")) for df in dfs.values()]))
    idx_by_code = {}
    for code, df in dfs.items():
        idx_by_code[code] = {d: i for i, d in enumerate(df["日期"].dt.strftime("%Y-%m-%d"))}
    # 注意：sigs[c][k] 对应 df 下标 21+k，必须按 date.iloc[21:] 对齐，
    # 曾经写成 iloc[i-21] 会造成「用未来信号交易过去」的前视偏差。
    sig_by_code = {
        c: dict(zip(dfs[c]["日期"].dt.strftime("%Y-%m-%d").iloc[21:], sigs[c]))
        for c in dfs
    }

    cash = CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    trades: List[Trade] = []
    curve = []
    blocked_buys = blocked_sells = 0

    for d_i, day in enumerate(dates):
        prev_day = dates[d_i - 1] if d_i > 0 else None
        # ---- 1) 处理上一日信号：T+1 开盘成交 ----
        if prev_day:
            for code, df in dfs.items():
                i = idx_by_code[code].get(day)
                ip = idx_by_code[code].get(prev_day)
                if i is None or ip is None or ip < 21:
                    continue
                sig = sig_by_code[code].get(prev_day)
                if not sig:
                    continue
                o = float(df["开盘"].iloc[i])
                h = float(df["最高"].iloc[i])
                low = float(df["最低"].iloc[i])
                pc = float(df["收盘"].iloc[ip])
                one_word = abs(h - low) < 1e-9
                limit_up = o >= pc * (1 + LIMIT_BAND)
                limit_dn = o <= pc * (1 - LIMIT_BAND)

                # 卖出
                if code in positions and sig["signal"] == "卖点信号":
                    if limit_dn or one_word:
                        blocked_sells += 1
                    else:
                        pos = positions.pop(code)
                        px = o * (1 - SLIPPAGE)
                        amount = px * pos["qty"]
                        fee = trade_cost(code, "sell", amount)
                        cash += amount - fee
                        pnl = (px - pos["px"]) * pos["qty"] - fee - pos["fee"]
                        trades.append(Trade(code, pos["date"], day, pos["px"], px, pos["qty"],
                                            pnl, pnl / (pos["px"] * pos["qty"]) * 100,
                                            d_i - pos["day_idx"], "卖点"))
                # 买入
                if code not in positions and sig["signal"] == "买点信号" and sig["position"] > 0:
                    if limit_up or one_word:
                        blocked_buys += 1
                    else:
                        px = o * (1 + SLIPPAGE)
                        budget = min(CAPITAL * sig["position"], cash)
                        qty = int(budget / px / 100) * 100
                        if qty >= 100:
                            amount = px * qty
                            fee = trade_cost(code, "buy", amount)
                            if amount + fee <= cash:
                                cash -= amount + fee
                                positions[code] = {"qty": qty, "px": px, "fee": fee,
                                                   "stop": sig["stop"], "date": day,
                                                   "day_idx": d_i}

        # ---- 2) 盘中止损（买入当日不生效）----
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
                    continue  # 一字跌停，卖不出
                px = min(pos["stop"], o) * (1 - SLIPPAGE)
                amount = px * pos["qty"]
                fee = trade_cost(code, "sell", amount)
                cash += amount - fee
                pnl = (px - pos["px"]) * pos["qty"] - fee - pos["fee"]
                trades.append(Trade(code, pos["date"], day, pos["px"], px, pos["qty"],
                                    pnl, pnl / (pos["px"] * pos["qty"]) * 100,
                                    d_i - pos["day_idx"], "止损"))
                positions.pop(code)

        # ---- 3) 收盘估值 ----
        mv = 0.0
        for code, pos in positions.items():
            i = idx_by_code[code].get(day)
            if i is not None:
                mv += pos["qty"] * float(dfs[code]["收盘"].iloc[i])
        curve.append({"date": day, "equity": cash + mv})

    eq = pd.DataFrame(curve).set_index("date")["equity"]
    return BacktestResult(name, eq, trades, blocked_buys, blocked_sells)


def buy_and_hold(dfs: Dict[str, pd.DataFrame]) -> BacktestResult:
    dates = sorted(set().union(*[set(df["日期"].dt.strftime("%Y-%m-%d")) for df in dfs.values()]))
    per = CAPITAL / len(dfs)
    curve = []
    for day in dates:
        mv = 0.0
        for code, df in dfs.items():
            sub = df[df["日期"].dt.strftime("%Y-%m-%d") <= day]
            if sub.empty:
                mv += per
                continue
            first = df[df["日期"].dt.strftime("%Y-%m-%d") == dates[0]]
            base = float(first["收盘"].iloc[0]) if not first.empty else float(sub["收盘"].iloc[0])
            mv += per * float(sub["收盘"].iloc[-1]) / base
        curve.append({"date": day, "equity": mv})
    return BacktestResult("buyhold", pd.DataFrame(curve).set_index("date")["equity"])


def main(days: int = 250) -> None:
    dfs = {}
    for code in CODES:
        df = load_hist(code, days + 5)
        df.attrs["code"] = code
        dfs[code] = df
    print(f"标的 {len(dfs)} 只 · 窗口 {dfs[CODES[0]]['日期'].iloc[0].date()} ~ "
          f"{dfs[CODES[0]]['日期'].iloc[-1].date()} · 初始资金 {CAPITAL:,.0f}")

    sigs_v2 = {c: build_signals(dfs[c], "v2") for c in dfs}
    sigs_v1 = {c: build_signals(dfs[c], "v1") for c in dfs}

    results = [
        simulate(dfs, sigs_v2, "v2"),
        simulate(dfs, sigs_v1, "v1"),
        buy_and_hold(dfs),
    ]

    rows = []
    for r in results:
        s = r.stats()
        rows.append({
            "策略": r.name, "总收益": f"{s['总收益']:+.2%}", "年化": f"{s['年化']:+.2%}",
            "最大回撤": f"{s['最大回撤']:.2%}", "Sharpe": f"{s['Sharpe']:.2f}",
            "交易数": s["交易数"], "胜率": f"{s['胜率']:.0%}", "盈亏比": f"{s['盈亏比']:.2f}",
            "平均持仓": f"{s['平均持仓天数']:.1f}天", "单笔平均": f"{s['单笔平均']:+.2f}%",
            "买不进": s["买不进"], "卖不出": s["卖不出"],
        })
    print("\n=== 组合回测（T+1 开盘成交，含佣金/印花税/滑点）===")
    print(pd.DataFrame(rows).to_string(index=False))

    print("\n=== v2 交易明细（前 10 笔）===")
    for t in results[0].trades[:10]:
        print(f"  {t.code} {t.entry_date} → {t.exit_date}  {t.entry_px:.3f} → {t.exit_px:.3f}  "
              f"{t.pnl:+,.0f} ({t.pnl_pct:+.2f}%)  {t.reason}  持 {t.hold_days} 天")

    out = pd.DataFrame({"date": results[0].equity.index,
                        "v2": results[0].equity.values,
                        "v1": results[1].equity.values,
                        "buyhold": results[2].equity.values})
    out.to_csv("/tmp/backtest_portfolio.csv", index=False, encoding="utf-8-sig")
    print("\n净值曲线已写入 /tmp/backtest_portfolio.csv")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 250)
