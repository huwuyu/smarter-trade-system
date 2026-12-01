"""形态拦截的预注册检验（通用版）—— 被拦下的多头候选，未来 5 日真的更差/更好吗？

一次完整流程：

1. 先 `prereg.register()` 写死假设、样本、统计量、成功标准、安慰剂方案；
2. 再跑这个脚本（不得回改 `pa_structure.py` / `ai_diagnosis.py`，否则 code_hash 对不上）；
3. 用 `prereg.verdict()` + 方向/经济意义检查给判定，结果写进 `reports/<tag>_study.{json,md}`。

脚本从卡片 ``extra`` 读取口径（股票数、子集、预期方向、阈值），所以同一份代码可以跑：

- H1（全样本、预期为负）：卡片 7958637994，tag=pa_n3b；
- H2（尖峰/极端区间子集、预期为正）：卡片 25e7590312，tag=pa_n3b_regime。

用法::

    cd sts && .venv/bin/python scripts/pa_n3b_study.py                 # 最新一张卡
    cd sts && .venv/bin/python scripts/pa_n3b_study.py --card <path>   # 指定卡片
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sts.backtest import prereg  # noqa: E402
from sts.data.market import _fetch_history, _read_cached_history  # noqa: E402
from sts.paths import DATA_DIR, REPORTS_DIR  # noqa: E402
from sts.strategy import pa_structure as pa  # noqa: E402

DEFAULTS = {
    "tag": "pa_n3b",
    "subset": None,
    "expected_sign": "-",
    "universe_n": 60,
    "seed": 20261129,
    "min_blocked": 100,
    "min_effect": 0.0,
    "step": 2,
    "fwd": 5,
    "start": "20220101",
    "end": "20261128",
    "placebo_reps": 300,
    "boot_reps": 500,
}
PREFIXES = ("000", "001", "002", "003", "300", "301", "600", "601", "603", "605")


def load_card(path: str | None = None) -> tuple[dict, Path]:
    if path:
        p = Path(path)
        return json.loads(p.read_text("utf-8")), p
    cards = sorted(prereg.PREREG_DIR.glob("*.json"),
                   key=lambda p: json.loads(p.read_text("utf-8")).get("registered_at", ""))
    if not cards:
        raise SystemExit("没有预注册卡片，先 register()")
    return json.loads(cards[-1].read_text("utf-8")), cards[-1]


def pick_universe(n: int, seed: int) -> list[str]:
    df = pd.read_csv(DATA_DIR / "stock_universe.csv", dtype={"代码": str})
    df = df[df["类型"] == "股票"]
    df = df[df["代码"].str.startswith(PREFIXES)]
    df = df[~df["名称"].str.contains("ST|退", na=False)]
    codes = sorted(df["代码"].unique())
    return random.Random(seed).sample(codes, min(n, len(codes)))


def load_history(code: str, start: str, end: str) -> pd.DataFrame | None:
    cached = _read_cached_history(code, "qfq")
    if cached is not None and len(cached) > 300:
        return cached
    try:
        payload = _fetch_history(code, start, end, "qfq")
    except Exception:  # noqa: BLE001
        return None
    if not payload.get("ok") or payload.get("data") is None:
        return None
    return payload["data"]


def collect(codes: list[str], cfg: dict) -> pd.DataFrame:
    rows = []
    step, fwd = int(cfg["step"]), int(cfg["fwd"])
    for n, code in enumerate(codes, 1):
        df = load_history(code, cfg["start"], cfg["end"])
        if df is None or len(df) < 70:
            print(f"  [{n}/{len(codes)}] {code} 跳过（无数据）", flush=True)
            continue
        df = df.copy()
        df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
        df = df.dropna(subset=["日期"]).sort_values("日期").reset_index(drop=True)
        close = df["收盘"].astype(float)
        for k in range(60, len(df) - fwd, step):
            snap = pa.snapshot(df.iloc[: k + 1])
            if not snap:
                continue
            if not str(snap.get("always_in") or "").startswith("long"):
                continue
            labels = [p for p in (snap.get("patterns") or []) if p.get("tighten_for") == "long"]
            blocked = any(p.get("block") for p in labels)
            rows.append({
                "date": df["日期"].iloc[k].strftime("%Y-%m-%d"),
                "code": code,
                "regime": snap.get("regime"),
                "blocked": bool(blocked),
                "watch": bool(labels) and not blocked,
                "labels": "|".join(str(p.get("key")) for p in labels),
                "fwd5": float(close.iloc[k + fwd] / close.iloc[k] - 1),
            })
        print(f"  [{n}/{len(codes)}] {code} 完成，累计 {len(rows)} 样本", flush=True)
    return pd.DataFrame(rows)


def diff_of(df: pd.DataFrame) -> float | None:
    b = df[df["blocked"]]["fwd5"]
    c = df[~df["blocked"]]["fwd5"]
    if len(b) == 0 or len(c) == 0:
        return None
    return float(b.mean() - c.mean())


def split_half(df: pd.DataFrame) -> tuple[float | None, float | None, str]:
    dates = sorted(df["date"].unique())
    if len(dates) < 10:
        return None, None, ""
    mid = dates[len(dates) // 2]
    return diff_of(df[df["date"] < mid]), diff_of(df[df["date"] >= mid]), mid


def placebo_p(df: pd.DataFrame, obs: float, reps: int, seed: int = 7) -> dict:
    """日期分层置换：保持每个交易日的样本构成，只打乱 blocked 标签。"""
    rng = random.Random(seed)
    groups = {k: list(v) for k, v in df.groupby("date").indices.items()}
    labels = df["blocked"].to_numpy()
    fwd = df["fwd5"].to_numpy()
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
        return {"p": None, "reps": 0, "mean": None}
    extreme = sum(1 for d in diffs if abs(d) >= abs(obs))
    return {
        "p": round((extreme + 1) / (len(diffs) + 1), 4),
        "reps": len(diffs),
        "mean": round(statistics.fmean(diffs), 6),
    }


def bootstrap_ci(df: pd.DataFrame, reps: int, seed: int = 11) -> dict:
    """按股票重采样，处理同日横截面与重叠窗口的相关性。"""
    rng = random.Random(seed)
    codes = sorted(df["code"].unique())
    diffs = []
    for _ in range(reps):
        sample = [rng.choice(codes) for _ in codes]
        sub = pd.concat([df[df["code"] == c] for c in sample])
        d = diff_of(sub)
        if d is not None:
            diffs.append(d)
    if not diffs:
        return {"low": None, "high": None}
    diffs.sort()
    return {
        "low": round(diffs[int(0.025 * len(diffs))], 6),
        "high": round(diffs[int(0.975 * len(diffs)) - 1], 6),
        "mean": round(statistics.fmean(diffs), 6),
    }


def judge(card: dict, cfg: dict, stats: dict) -> dict:
    v = prereg.verdict(
        card, real=stats["diff"],
        is_value=stats["is_diff"], oos_value=stats["oos_diff"],
        p_value=stats["placebo"].get("p"),
    )
    reasons = list(v.get("reasons") or [])
    diff = stats["diff"]
    if stats["blocked_n"] < cfg["min_blocked"]:
        v["verdict"] = "not_found"
        reasons.append(f"blocked 样本 {stats['blocked_n']} < {cfg['min_blocked']}，功效不足，不下结论")
    if diff is None:
        v["verdict"] = "not_found"
        reasons.append("无法计算差值")
    elif cfg["expected_sign"] == "+" and diff <= 0:
        v["verdict"] = "not_found"
        reasons.append("方向与假设相反（diff ≤ 0）")
    elif cfg["expected_sign"] == "-" and diff >= 0:
        v["verdict"] = "not_found"
        reasons.append("方向与假设相反（diff ≥ 0）")
    elif abs(diff) < cfg["min_effect"]:
        v["verdict"] = "not_found"
        reasons.append(f"效应量 {diff:+.4f} 低于经济意义阈值 {cfg['min_effect']:+.4f}")
    v["reasons"] = reasons
    return v


def run(card_path: str | None = None, limit: int | None = None, dry: bool = False) -> dict:
    card, path = load_card(card_path)
    cfg = {**DEFAULTS, **(card.get("extra") or {})}
    ok, msg = prereg.verify_code(card)
    print(f"卡片 {card['id']}：{msg}")
    if not ok:
        raise SystemExit("代码已变，预注册失效：请重新登记，而不是沿用旧卡。")

    n = limit or int(cfg["universe_n"])
    codes = pick_universe(n, int(cfg["seed"]))
    print(f"股票池 {len(codes)} 只（seed={cfg['seed']}）：{', '.join(codes[:6])} …", flush=True)
    obs = collect(codes, cfg)
    if obs.empty:
        raise SystemExit("没有样本")

    subset = cfg.get("subset")
    sub = obs if not subset else obs[obs["regime"].isin(subset)]
    if sub.empty:
        raise SystemExit(f"子集 {subset} 没有样本")

    blocked = sub[sub["blocked"]]["fwd5"]
    control = sub[~sub["blocked"]]["fwd5"]
    diff = diff_of(sub)
    is_diff, oos_diff, mid = split_half(sub)
    p_info = placebo_p(sub, diff, int(cfg["placebo_reps"]))
    boot = bootstrap_ci(sub, int(cfg["boot_reps"]))

    stats = {
        "blocked_n": int(len(blocked)), "control_n": int(len(control)),
        "blocked_mean": round(float(blocked.mean()), 6),
        "control_mean": round(float(control.mean()), 6),
        "diff": None if diff is None else round(diff, 6),
        "is_diff": None if is_diff is None else round(is_diff, 6),
        "oos_diff": None if oos_diff is None else round(oos_diff, 6),
        "split_date": mid,
        "placebo": p_info,
        "bootstrap_ci": boot,
    }
    verdict = judge(card, cfg, stats)

    by_regime = []
    for regime, part in obs.groupby("regime"):
        d = diff_of(part)
        by_regime.append({
            "regime": regime, "n": int(len(part)),
            "blocked_n": int(part["blocked"].sum()),
            "diff": None if d is None else round(d, 6),
        })
    by_regime.sort(key=lambda x: -x["n"])

    result = {
        "card_id": card["id"],
        "registered_at": card["registered_at"],
        "code_hash": card["code_hash"],
        "tag": cfg["tag"],
        "subset": subset,
        "expected_sign": cfg["expected_sign"],
        "universe_n": len(codes),
        "samples_all": int(len(obs)),
        "samples_subset": int(len(sub)),
        **stats,
        "full_diff": None if diff_of(obs) is None else round(diff_of(obs), 6),
        "watch_diff": (round(float(obs[obs["watch"]]["fwd5"].mean() - obs[~obs["blocked"]]["fwd5"].mean()), 6)
                       if len(obs[obs["watch"]]) else None),
        "by_regime": by_regime,
        "verdict": verdict["verdict"],
        "verdict_reasons": verdict["reasons"],
        "checked_at": verdict["checked_at"],
    }

    if dry:
        print(json.dumps({k: result[k] for k in ("samples_all", "samples_subset", "blocked_n",
                                                 "diff", "is_diff", "oos_diff", "verdict")},
                         ensure_ascii=False, indent=2))
        return result

    obs.to_csv(REPORTS_DIR / f"{cfg['tag']}_observations.csv.gz", index=False, compression="gzip")
    card = prereg.record_result(card, result, path=path)
    (REPORTS_DIR / f"{cfg['tag']}_study.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    (REPORTS_DIR / f"{cfg['tag']}_study.md").write_text(render_md(result, card, cfg), "utf-8")
    return result


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:+.2f}%"


def render_md(r: dict, card: dict, cfg: dict) -> str:
    subset_txt = "、".join(r["subset"]) if r["subset"] else "全样本"
    lines = [
        f"# 形态拦截预注册检验：{subset_txt}",
        "",
        f"> 卡片 `{r['card_id']}`（{r['registered_at']}），代码哈希 `{r['code_hash']}`；"
        "登记后未修改被哈希的代码。",
        "",
        "## 假设",
        "",
        card["hypothesis"],
        "",
        "## 样本",
        "",
        f"- 股票：{r['universe_n']} 只沪深 A 股（seed={cfg['seed']}）",
        f"- 全部切片：{r['samples_all']}；分析子集：{r['samples_subset']}"
        f"（被拦 {r['blocked_n']} / 对照 {r['control_n']}）",
        "- 仅保留 Always-In 偏多；每 2 个交易日一个样本，未来 5 日收益",
        "",
        "## 结果",
        "",
        "| 组 | 未来 5 日平均收益 |",
        "|---|---|",
        f"| 被 N3b 拦下 | {pct(r['blocked_mean'])} |",
        f"| 未拦下对照 | {pct(r['control_mean'])} |",
        f"| **差值** | **{pct(r['diff'])}** |",
        "",
        f"- 分半：IS {pct(r['is_diff'])}（截至 {r['split_date']}）/ OOS {pct(r['oos_diff'])}",
        f"- 日期分层置换：p = {r['placebo'].get('p')}（{r['placebo'].get('reps')} 次）",
        f"- 按股票 bootstrap 95% CI：[{pct(r['bootstrap_ci'].get('low'))}, {pct(r['bootstrap_ci'].get('high'))}]",
        f"- 全样本复核（次要）：{pct(r['full_diff'])}",
        "",
        "## 分周期（探索性）",
        "",
        "| 周期 | 样本 | 被拦 | 差值 |",
        "|---|---|---|---|",
    ]
    for row in r["by_regime"]:
        lines.append(f"| {row['regime']} | {row['n']} | {row['blocked_n']} | {pct(row['diff'])} |")
    lines += [
        "",
        "## 判定",
        "",
        f"**{r['verdict']}**",
        "",
    ]
    lines += [f"- {x}" for x in r["verdict_reasons"]]
    lines += [
        "",
        f"> 预注册口径：子集 blocked ≥{cfg['min_blocked']}、IS/OOS 同号、p<0.05、"
        f"效应量 ≥{cfg['min_effect']:+.2%}，四条同时满足才是 confirmed。",
        "> 探索性结果不参与判定。",
        "",
        "## 局限",
        "",
        "- 未扣交易成本；比较的是「标签是否有信息」，不是策略收益。",
        "- 5 日窗口在相邻样本间重叠，已用按股票 bootstrap 与日期分层置换缓解。",
        f"- 只覆盖 {r['universe_n']} 只股票，结论不能外推到全市场。",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--card", default=None)
    ap.add_argument("--limit", type=int, default=None, help="只跑前 N 只（仅用于冒烟测试）")
    ap.add_argument("--dry", action="store_true", help="不写文件、不回写卡片")
    args = ap.parse_args()
    out = run(args.card, args.limit, args.dry)
    print(json.dumps({k: out[k] for k in ("samples_subset", "blocked_n", "diff",
                                          "is_diff", "oos_diff", "verdict")},
                     ensure_ascii=False, indent=2))
