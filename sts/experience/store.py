"""经验库 —— 按「周期位置」检索历史成败案例，给诊断提供对照。

PA_Agent 的经验库是 ``experience/<cycle_position>/{success_cases,failure_cases}/``
的目录树，程序只读、人工维护。它的两个明显短板也被一起修掉了：

1. **没有写入器**：本模块用 append-only JSONL，一行一例，追加不重写；
2. **成功/失败标签没进 prompt**：:func:`format_cases` 会把「成功案例 / 失败案例」
   和结果数值一起渲染，模型看得到结果，而不是只看到一段结构化文本。

一条案例的字段（全部可选，缺失不阻塞）::

    id, created_at, date, symbol,
    regime, regime_cn, direction, always_in, h_label,
    action, entry, stop, target,
    outcome,          # 事后 N 日收益（小数，0.032 = +3.2%）
    case_type,        # success / failure / pending
    note, source

存储位置默认 ``data/experience/cases.jsonl``（已 gitignore）。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from sts.paths import DATA_DIR

EXPERIENCE_DIR = DATA_DIR / "experience"
CASES_PATH = EXPERIENCE_DIR / "cases.jsonl"


def _path(path: Optional[Path] = None) -> Path:
    p = Path(path) if path else CASES_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """读全部案例；坏行跳过（经验库不能因为一行脏数据让页面挂掉）。"""
    p = _path(path)
    if not p.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in p.read_text("utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def make_case(
    *,
    date: str,
    symbol: str = "",
    regime: str = "unknown",
    regime_cn: str = "",
    direction: str = "neutral",
    entry: Optional[float] = None,
    stop: Optional[float] = None,
    target: Optional[float] = None,
    action: str = "",
    outcome: Optional[float] = None,
    case_type: Optional[str] = None,
    note: str = "",
    source: str = "decision",
    **extra: Any,
) -> Dict[str, Any]:
    """构造一条案例；``case_type`` 缺省时按 outcome 正负推断。"""
    if case_type is None:
        if outcome is None:
            case_type = "pending"
        else:
            case_type = "success" if outcome > 0 else "failure"
    case = {
        "id": uuid.uuid4().hex[:12],
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "date": date,
        "symbol": symbol,
        "regime": regime,
        "regime_cn": regime_cn,
        "direction": direction,
        "entry": entry,
        "stop": stop,
        "target": target,
        "action": action,
        "outcome": outcome,
        "case_type": case_type,
        "note": note,
        "source": source,
    }
    case.update({k: v for k, v in extra.items() if k not in case})
    return case


def append(case: Dict[str, Any], path: Optional[Path] = None) -> Dict[str, Any]:
    """追加一例；同一 (symbol, date) 已存在则跳过，避免重复分析把库灌满。"""
    p = _path(path)
    key = (str(case.get("symbol") or ""), str(case.get("date") or ""))
    for old in load(p):
        if (str(old.get("symbol") or ""), str(old.get("date") or "")) == key and key != ("", ""):
            return old
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(case, ensure_ascii=False) + "\n")
    return case


def from_analysis(
    snap: Dict[str, Any],
    diagnosis: Dict[str, Any],
    decision: Dict[str, Any],
    symbol: str = "",
) -> Dict[str, Any]:
    """把一次两阶段分析转成案例（此时 outcome 未知，标 pending）。"""
    return make_case(
        date=str(snap.get("as_of") or ""),
        symbol=symbol or str(snap.get("symbol") or ""),
        regime=str(diagnosis.get("cycle_position") or snap.get("regime") or "unknown"),
        regime_cn=str(snap.get("regime_cn") or ""),
        direction=str(diagnosis.get("direction") or "neutral"),
        entry=decision.get("entry"),
        stop=decision.get("stop"),
        target=decision.get("target"),
        action=decision.get("action") or "",
        note=str(diagnosis.get("structure_notes") or "")[:120],
        source="two_stage",
    )


def mark_outcome(
    case_id: str, outcome: float, note: str = "", path: Optional[Path] = None
) -> Optional[Dict[str, Any]]:
    """回填结果：把 pending 案例改成 success/failure（重写文件，规模小可接受）。"""
    p = _path(path)
    cases = load(p)
    hit = None
    for c in cases:
        if c.get("id") == case_id:
            c["outcome"] = float(outcome)
            c["case_type"] = "success" if outcome > 0 else "failure"
            if note:
                c["note"] = note
            hit = c
            break
    if hit is None:
        return None
    p.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases), "utf-8")
    return hit


def query(
    cases: Iterable[Dict[str, Any]],
    regime: Optional[str] = None,
    direction: Optional[str] = None,
    k: int = 5,
) -> List[Dict[str, Any]]:
    """按相似度打分检索：同周期 +2，同方向 +1，有结果 +1，越新越靠前。"""
    scored = []
    for idx, c in enumerate(cases):
        if c.get("case_type") == "pending":
            continue
        score = 0.0
        if regime and c.get("regime") == regime:
            score += 2
        if direction and c.get("direction") == direction:
            score += 1
        if c.get("outcome") is not None:
            score += 1
        if score <= 0:
            continue
        scored.append((score, str(c.get("date") or ""), -idx, c))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return [x[3] for x in scored[: max(0, k)]]


def stats(cases: Iterable[Dict[str, Any]], regime: Optional[str] = None) -> Dict[str, Any]:
    """某周期（或全部）的样本数、胜率、平均结果。样本 < 5 时不给胜率，避免小样本幻觉。"""
    rows = [c for c in cases if c.get("outcome") is not None]
    if regime:
        rows = [c for c in rows if c.get("regime") == regime]
    n = len(rows)
    out = {"n": n, "win_rate": None, "avg_outcome": None, "regime": regime or "all"}
    if n == 0:
        return out
    wins = sum(1 for c in rows if float(c["outcome"]) > 0)
    out["avg_outcome"] = round(sum(float(c["outcome"]) for c in rows) / n, 4)
    if n >= 5:
        out["win_rate"] = round(wins / n, 3)
    return out


def format_cases(cases: List[Dict[str, Any]]) -> str:
    """渲染成 prompt 片段；成功/失败标签与结果必须可见。"""
    if not cases:
        return "无"
    lines = []
    for c in cases:
        tag = "成功案例" if c.get("case_type") == "success" else "失败案例"
        outcome = c.get("outcome")
        lines.append(
            f"- [{tag}] {c.get('date', '')} {c.get('symbol', '')}｜"
            f"{c.get('regime_cn') or c.get('regime')}｜方向 {c.get('direction')}"
            f"｜入场 {c.get('entry')} 止损 {c.get('stop')} 目标 {c.get('target')}"
            f"｜结果 {('%.2f%%' % (float(outcome) * 100)) if isinstance(outcome, (int, float)) else '未知'}"
        )
        if c.get("note"):
            lines.append(f"  备注：{c['note']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    """命令行：统计经验库。``python -m sts.experience.store``"""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    cases = load()
    if args and args[0] == "stats":
        regimes = sorted({str(c.get("regime") or "unknown") for c in cases})
        print(f"共 {len(cases)} 例，含结果 {sum(1 for c in cases if c.get('outcome') is not None)} 例")
        for r in regimes:
            s = stats(cases, r)
            wr = f"{s['win_rate']:.0%}" if s["win_rate"] is not None else "样本不足"
            print(f"  {r:14s} n={s['n']:3d}  胜率 {wr:>6s}  平均 {s['avg_outcome']}")
        return 0
    print(format_cases(query(cases, k=10)) or "经验库为空")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
