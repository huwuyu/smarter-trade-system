"""用统一执行假设评估 PA_Agent 的决策记录（不改它的代码）。

背景：PA_Agent 的「买卖点好不好」目前只有主观体验，没有可复现的统计。它的
`trade_records/*.csv` 已经记录了每笔计划的 order_type / entry / stop / TP，
但 CSV 里没有「后来走成什么样」。本工具把决策记录和独立 K 线合起来，按统一规则
撮合，算出胜率、期望 R、盈亏比、最大回撤，并支持多次运行比较方差。

它**不**调用 PA_Agent 的模型、不依赖 PyQt：只读它的记录格式。

用法::

    # 评估一个目录下的全部 trade_records CSV
    python tools/pa_agent_eval.py \
        --records /path/to/PA_Agent/trade_records \
        --bars-dir /path/to/bars \
        --timeout 10 --cost-bps 2 \
        --out reports/pa_agent_eval.md

    # 没有真实记录时，先看工具本身是否跑通
    python tools/pa_agent_eval.py --demo

K 线目录约定：每只票一个 CSV，文件名包含品种代码即可（如 ``XAUUSDm_15m.csv``），
列名支持 date/time/datetime + open/high/low/close（大小写不敏感）。

执行假设（保守、固定，不因结果调整）：
- 信号在决策 K 线收盘后产生，从下一根开始撮合；
- 市价单：下一根开盘成交；限价单：价格触及才成交；突破单：价格越过才成交；
- 同一根内同时触及止损与目标 → **按止损处理**；
- 超时未触发止损/目标 → 按第 N 根收盘平仓；
- 成本按往返 bps 从 R 中扣除。
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import random
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]

ORDER_LIMIT = {"限价单", "limit", "buy_limit", "sell_limit"}
ORDER_STOP = {"突破单", "stop", "buy_stop", "sell_stop"}
ORDER_MARKET = {"市价单", "market"}
LONG_WORDS = {"buy", "long", "做多", "多", "bullish", "ail"}
SHORT_WORDS = {"sell", "short", "做空", "空", "bearish", "ais"}

BAR_ALIASES = {
    "date": ("date", "datetime", "time", "日期", "时间", "ts", "timestamp"),
    "open": ("open", "开盘"),
    "high": ("high", "最高"),
    "low": ("low", "最低"),
    "close": ("close", "收盘"),
}


def _norm_direction(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in LONG_WORDS:
        return "long"
    if s in SHORT_WORDS:
        return "short"
    return ""


def _norm_order_type(raw: Any) -> str:
    s = str(raw or "").strip()
    if s in ORDER_LIMIT:
        return "limit"
    if s in ORDER_STOP:
        return "stop"
    if s in ORDER_MARKET:
        return "market"
    return ""


def _num(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def load_records(path: Path) -> pd.DataFrame:
    """读 trade_records：单文件或目录下的 *.csv。"""
    files: List[Path]
    if path.is_dir():
        files = sorted(path.glob("*.csv"))
    else:
        files = [path]
    if not files:
        raise SystemExit(f"没有找到 CSV：{path}")
    frames = []
    for f in files:
        try:
            df = pd.read_csv(f, dtype=str)
        except Exception:  # noqa: BLE001
            continue
        df["_source"] = f.name
        frames.append(df)
    if not frames:
        raise SystemExit("CSV 都无法读取")
    raw = pd.concat(frames, ignore_index=True)

    def col(name: str) -> pd.Series:
        if name in raw.columns:
            return raw[name]
        return pd.Series([""] * len(raw), index=raw.index)

    out = pd.DataFrame(index=raw.index)
    out["record_time"] = pd.to_datetime(col("record_time"), errors="coerce")
    out["symbol"] = col("symbol").astype(str).str.strip()
    out["timeframe"] = col("timeframe").astype(str).str.strip()
    out["direction"] = col("order_direction").map(_norm_direction)
    out["order_type"] = col("order_type").map(_norm_order_type)
    for src, dst in (
        ("entry_price", "entry"), ("stop_loss_price", "stop"),
        ("take_profit_price", "tp1"), ("take_profit_price_2", "tp2"),
    ):
        out[dst] = pd.to_numeric(col(src), errors="coerce")
    out["run_id"] = col("run_id").where(col("run_id") != "", raw["_source"]).astype(str)
    out["terminal_node"] = col("terminal_node_id").astype(str)
    out = out.dropna(subset=["record_time"])
    out = out[(out["direction"] != "") & (out["order_type"] != "")]
    out = out.dropna(subset=["entry", "stop"])
    return out.reset_index(drop=True)


def load_bars(path: Path) -> Dict[str, pd.DataFrame]:
    """读 K 线：单文件或目录。目录下按文件名匹配品种。"""
    files = sorted(path.glob("*.csv")) if path.is_dir() else [path]
    out: Dict[str, pd.DataFrame] = {}
    for f in files:
        try:
            df = pd.read_csv(f)
        except Exception:  # noqa: BLE001
            continue
        cols = {k: next((c for c in v if c in df.columns), None)
                for k, v in BAR_ALIASES.items()}
        if any(v is None for v in cols.values()):
            continue
        d = pd.DataFrame({
            "dt": pd.to_datetime(df[cols["date"]], errors="coerce"),
            "open": pd.to_numeric(df[cols["open"]], errors="coerce"),
            "high": pd.to_numeric(df[cols["high"]], errors="coerce"),
            "low": pd.to_numeric(df[cols["low"]], errors="coerce"),
            "close": pd.to_numeric(df[cols["close"]], errors="coerce"),
        }).dropna().sort_values("dt").reset_index(drop=True)
        if d.empty:
            continue
        # 文件名可能是 SYMBOL_TF.csv，取第一个下划线前作为代码
        key = f.stem.split("_")[0]
        out[key] = d
        out[f.stem] = d
    return out


def simulate(
    decision: pd.Series,
    bars: pd.DataFrame,
    *,
    timeout: int = 10,
    cost_bps: float = 2.0,
    tp_field: str = "tp1",
) -> Dict[str, Any]:
    """按固定假设撮合一笔计划，返回 R 倍数与退出原因。"""
    long = decision["direction"] == "long"
    entry = float(decision["entry"])
    stop = float(decision["stop"])
    tp = _num(decision.get(tp_field))
    risk = abs(entry - stop)
    if risk <= 0 or tp is None:
        return {"status": "invalid", "reason": "risk/tp 无效"}

    # 决策 K 线：最后一根 <= record_time
    idx = bars["dt"].searchsorted(decision["record_time"], side="right") - 1
    if idx < 0 or idx >= len(bars) - 1:
        return {"status": "no_bars", "reason": "缺少决策后的 K 线"}
    start = idx + 1
    end = min(len(bars), start + timeout)

    fill_i: Optional[int] = None
    fill_px: Optional[float] = None
    kind = decision["order_type"]
    for i in range(start, end):
        row = bars.iloc[i]
        if kind == "market":
            fill_i, fill_px = i, float(row["open"])
            break
        if kind == "limit":
            if long and row["low"] <= entry:
                fill_i, fill_px = i, min(entry, float(row["open"]))
                break
            if not long and row["high"] >= entry:
                fill_i, fill_px = i, max(entry, float(row["open"]))
                break
        if kind == "stop":
            if long and row["high"] >= entry:
                fill_i, fill_px = i, max(entry, float(row["open"]))
                break
            if not long and row["low"] <= entry:
                fill_i, fill_px = i, min(entry, float(row["open"]))
                break

    if fill_i is None or fill_px is None:
        return {"status": "unfilled", "reason": f"{timeout} 根内未触发"}

    exit_px, exit_i, reason = None, end - 1, "timeout"
    for i in range(fill_i, end):
        row = bars.iloc[i]
        hit_stop = (row["low"] <= stop) if long else (row["high"] >= stop)
        hit_tp = (row["high"] >= tp) if long else (row["low"] <= tp)
        if hit_stop:  # 同根双触按止损，保守
            exit_px, exit_i, reason = stop, i, "stop"
            break
        if hit_tp:
            exit_px, exit_i, reason = tp, i, "tp"
            break
    if exit_px is None:
        exit_px = float(bars.iloc[exit_i]["close"])

    gross_r = ((exit_px - fill_px) if long else (fill_px - exit_px)) / risk
    cost_r = (cost_bps / 10000.0) * fill_px / risk
    net_r = gross_r - cost_r
    return {
        "status": "filled",
        "side": "long" if long else "short",
        "order_type": kind,
        "fill_price": round(fill_px, 6),
        "exit_price": round(float(exit_px), 6),
        "exit_reason": reason,
        "bars_held": int(exit_i - fill_i + 1),
        "gross_r": round(gross_r, 4),
        "net_r": round(net_r, 4),
    }


def metrics(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    rows = list(rows)
    filled = [r for r in rows if r.get("status") == "filled"]
    n = len(rows)
    if not filled:
        return {"records": n, "filled": 0, "fill_rate": 0.0}
    rs = [float(r["net_r"]) for r in filled]
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x < 0]
    eq, peak, max_dd = 0.0, 0.0, 0.0
    for x in rs:
        eq += x
        peak = max(peak, eq)
        max_dd = min(max_dd, eq - peak)
    return {
        "records": n,
        "filled": len(filled),
        "fill_rate": round(len(filled) / n, 3),
        "win_rate": round(len(wins) / len(filled), 3),
        "avg_r": round(sum(rs) / len(rs), 4),
        "median_r": round(sorted(rs)[len(rs) // 2], 4),
        "expectancy_r": round(sum(rs) / len(rs), 4),
        "profit_factor": round(sum(wins) / abs(sum(losses)), 2) if losses else None,
        "max_drawdown_r": round(max_dd, 3),
        "avg_bars": round(sum(r["bars_held"] for r in filled) / len(filled), 1),
        "stop_rate": round(sum(1 for r in filled if r["exit_reason"] == "stop") / len(filled), 3),
        "tp_rate": round(sum(1 for r in filled if r["exit_reason"] == "tp") / len(filled), 3),
    }


def demo() -> tuple[pd.DataFrame, Dict[str, pd.DataFrame]]:
    """合成一段行情与几条计划，用来验证撮合逻辑。"""
    rng = random.Random(7)
    rows = []
    price = 100.0
    for i in range(200):
        drift = 0.15 if i < 120 else -0.12
        price *= 1 + (drift + rng.gauss(0, 0.8)) / 100
        rows.append({"dt": pd.Timestamp("2026-01-01") + pd.Timedelta(days=i),
                     "open": price * 1.001, "high": price * 1.01,
                     "low": price * 0.99, "close": price})
    bars = pd.DataFrame(rows)
    decisions = []
    for k in range(20, 150, 10):
        dt = bars.iloc[k]["dt"]
        c = float(bars.iloc[k]["close"])
        decisions.append({
            "record_time": dt, "symbol": "DEMO", "timeframe": "1d",
            "direction": "long", "order_type": "market",
            "entry": c, "stop": c * 0.98, "tp1": c * 1.04, "tp2": c * 1.08,
            "run_id": "demo", "terminal_node": "N9",
        })
    return pd.DataFrame(decisions), {"DEMO": bars}


def evaluate(records: pd.DataFrame, bars_map: Dict[str, pd.DataFrame],
             timeout: int, cost_bps: float, tp_field: str) -> Dict[str, Any]:
    results = []
    for _, d in records.iterrows():
        bars = bars_map.get(str(d["symbol"]))
        if bars is None:
            bars = bars_map.get(f"{d['symbol']}_{d['timeframe']}")
        if bars is None:
            results.append({"status": "no_bars", "reason": "无该品种 K 线"})
            continue
        r = simulate(d, bars, timeout=timeout, cost_bps=cost_bps, tp_field=tp_field)
        r.update({"symbol": d["symbol"], "timeframe": d["timeframe"],
                  "run_id": d.get("run_id"), "direction": d["direction"],
                  "order_type": d["order_type"], "record_time": str(d["record_time"])})
        results.append(r)
    out = {"overall": metrics(results), "by_type": {}, "by_direction": {}, "rows": results}
    for key, bucket in (("order_type", out["by_type"]), ("direction", out["by_direction"])):
        for val in sorted({r.get(key) for r in results if r.get(key)}):
            bucket[val] = metrics([r for r in results if r.get(key) == val])
    # 多次运行的方差（LLM 重跑时按 run_id 区分）
    runs = {}
    for r in results:
        runs.setdefault(str(r.get("run_id")), []).append(r)
    if len(runs) > 1:
        per_run = {k: metrics(v) for k, v in runs.items()}
        avgs = [m["avg_r"] for m in per_run.values() if "avg_r" in m]
        out["run_variance"] = {
            "runs": len(runs),
            "avg_r_mean": round(sum(avgs) / len(avgs), 4) if avgs else None,
            "avg_r_std": round(pd.Series(avgs).std(ddof=0), 4) if len(avgs) > 1 else 0.0,
            "per_run": {k: {"avg_r": m.get("avg_r"), "win_rate": m.get("win_rate")}
                        for k, m in per_run.items()},
        }
    return out


def render_md(res: Dict[str, Any]) -> str:
    o = res["overall"]
    lines = [
        "# PA_Agent 决策回放评估",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 计划数 / 成交数 | {o.get('records')} / {o.get('filled')} |",
        f"| 成交率 | {o.get('fill_rate')} |",
        f"| 胜率 | {o.get('win_rate')} |",
        f"| 平均 R（净） | {o.get('avg_r')} |",
        f"| 盈亏比 | {o.get('profit_factor')} |",
        f"| 最大回撤（R） | {o.get('max_drawdown_r')} |",
        f"| 止损/目标/超时 | {o.get('stop_rate')} / {o.get('tp_rate')} / "
        f"{round(1 - (o.get('stop_rate') or 0) - (o.get('tp_rate') or 0), 3)} |",
        "",
        "## 分单型",
        "",
        "| 单型 | n | 胜率 | 平均 R |",
        "|---|---|---|---|",
    ]
    for k, m in res["by_type"].items():
        lines.append(f"| {k} | {m.get('filled')} | {m.get('win_rate')} | {m.get('avg_r')} |")
    lines += ["", "## 分方向", "", "| 方向 | n | 胜率 | 平均 R |", "|---|---|---|---|"]
    for k, m in res["by_direction"].items():
        lines.append(f"| {k} | {m.get('filled')} | {m.get('win_rate')} | {m.get('avg_r')} |")
    if "run_variance" in res:
        v = res["run_variance"]
        lines += ["", "## 多次运行的方差", "",
                  f"- 运行次数 {v['runs']}，平均 R 的均值 {v['avg_r_mean']}，标准差 {v['avg_r_std']}"]
    lines += ["", "> 执行假设见脚本头部；同根双触按止损；成本已扣。", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", type=Path, help="PA_Agent trade_records 目录或单个 CSV")
    ap.add_argument("--bars-dir", type=Path, help="K 线 CSV 目录")
    ap.add_argument("--timeout", type=int, default=10)
    ap.add_argument("--cost-bps", type=float, default=2.0)
    ap.add_argument("--tp", choices=("tp1", "tp2"), default="tp1")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--demo", action="store_true", help="用合成数据自检")
    args = ap.parse_args()

    if args.demo:
        records, bars_map = demo()
    else:
        if not args.records or not args.bars_dir:
            ap.error("非 demo 模式需要 --records 和 --bars-dir")
        records = load_records(args.records)
        bars_map = load_bars(args.bars_dir)
    if records.empty:
        print("没有可评估的记录（order_type 需为 限价单/突破单/市价单）")
        return 1
    res = evaluate(records, bars_map, args.timeout, args.cost_bps, args.tp)
    md = render_md(res)
    print(md)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
        args.out.with_suffix(".json").write_text(
            json.dumps({k: v for k, v in res.items() if k != "rows"},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
