"""预注册研究工具 —— 先写下假设，再跑回测。

移植自 PA_Agent 的 ``research/pa_validation/PREREG.md``：那份文件在跑任何统计之前
写定「假设 / 样本 / 统计量 / 阈值 / 安慰剂对照 / 什么算失败」，跑完不得改定义。
它的价值不在结论，而在**让「什么都没发现」也可信**。

STS 的回测已经很多（README 里有 8 组），但都是「跑完再解释」，缺三样东西：

1. 假设与成功标准没有在跑之前固定 → 事后容易挑一个好看的窗口；
2. 没有安慰剂对照 → 分不清「规则有效」和「行情本身就这样」；
3. 没有分半/样本外的一致性判定 → 容易把前半段的运气当成规律。

本模块提供最小可用的三件套：

- :func:`register`：把假设、样本、指标、成功标准、安慰剂方案写成一张 JSON 卡片，
  同时记录**登记时的代码哈希**；跑完 :func:`verify_code` 能发现「改代码再跑」。
- :func:`placebo_p`：用同一套指标在打乱/镜像的对照序列上重复跑，给出经验 p 值。
- :func:`split_half` + :func:`verdict`：按 PA_Agent 的三分判定表给出
  ``confirmed / overfit / not_found``，并要求「未发现」时报告功效。

用法::

    card = register(
        hypothesis="5 日缩量回调后放量突破，未来 5 日收益为正",
        sample="沪深 300 成分股 2022-01 ~ 2025-12，日线",
        metric="5 日均值收益（扣 0.15% 成本）",
        success="IS 与 OOS 同号，且安慰剂 p < 0.05",
        placebo="个股收益按日随机打乱，重复 200 次",
    )
    # ...跑回测，得到 real=0.012, placebo=[...], halves=(0.015, 0.008)
    report(card, real=0.012, placebo=placebo_values, halves=(0.015, 0.008))
"""

from __future__ import annotations

import hashlib
import json
import random
import statistics
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sts.paths import PROJECT_ROOT, REPORTS_DIR

PREREG_DIR = REPORTS_DIR / "prereg"

DEFAULT_CODE_PATHS = (
    "sts/strategy/signal_engine.py",
    "sts/strategy/entry_rules.py",
    "sts/backtest/portfolio.py",
)


def code_hash(paths: Iterable[str] = DEFAULT_CODE_PATHS) -> str:
    """对参与判定的源码做哈希；登记后改代码会在这里暴露。"""
    h = hashlib.sha256()
    for rel in paths:
        p = PROJECT_ROOT / rel
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(rel.encode())
    return h.hexdigest()[:16]


def register(
    hypothesis: str,
    sample: str,
    metric: str,
    success: str,
    placebo: str = "随机打乱收益序列，重复 200 次",
    mechanism: str = "",
    data_paths: Optional[Sequence[str]] = None,
    root: Optional[Path] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """登记一张预注册卡片（登记即写盘，之后只读）。"""
    folder = Path(root) if root else PREREG_DIR
    folder.mkdir(parents=True, exist_ok=True)
    card = {
        "id": uuid.uuid4().hex[:10],
        "registered_at": datetime.now().isoformat(timespec="seconds"),
        "hypothesis": hypothesis,
        "mechanism": mechanism,
        "sample": sample,
        "metric": metric,
        "success_criteria": success,
        "placebo": placebo,
        "code_hash": code_hash(data_paths or DEFAULT_CODE_PATHS),
        "code_paths": list(data_paths or DEFAULT_CODE_PATHS),
        "status": "registered",
        "result": None,
        "verdict": None,
        "extra": dict(extra or {}),
    }
    path = folder / f"{card['registered_at'][:10]}_{card['id']}.json"
    path.write_text(json.dumps(card, ensure_ascii=False, indent=2), "utf-8")
    card["path"] = str(path)
    return card


def verify_code(card: Dict[str, Any]) -> Tuple[bool, str]:
    """检查登记后代码是否被改过。"""
    now = code_hash(card.get("code_paths") or DEFAULT_CODE_PATHS)
    ok = now == card.get("code_hash")
    return ok, ("代码未变" if ok else f"代码已变：登记 {card.get('code_hash')} → 现在 {now}")


def split_half(values: Sequence[float]) -> Dict[str, Any]:
    """按时间对半切（前半=IS，后半=OOS），要求同号。"""
    vals = [float(v) for v in values if v is not None]
    if len(vals) < 4:
        return {"is": None, "oos": None, "consistent": False, "n": len(vals)}
    mid = len(vals) // 2
    first = statistics.fmean(vals[:mid])
    second = statistics.fmean(vals[mid:])
    consistent = (first > 0) == (second > 0) and abs(first) > 1e-9 and abs(second) > 1e-9
    return {
        "is": round(first, 6), "oos": round(second, 6),
        "consistent": bool(consistent), "n": len(vals),
    }


def placebo_p(real: float, placebo: Sequence[float], higher_is_better: bool = True) -> Dict[str, Any]:
    """经验 p 值：对照序列里至少和真实值一样极端的比例（加一平滑，避免 p=0）。"""
    vals = [float(v) for v in placebo if v is not None]
    if not vals:
        return {"p": None, "n": 0, "null_mean": None, "z": None}
    if higher_is_better:
        extreme = sum(1 for v in vals if v >= real)
    else:
        extreme = sum(1 for v in vals if v <= real)
    p = (extreme + 1) / (len(vals) + 1)
    mean = statistics.fmean(vals)
    sd = statistics.pstdev(vals) or 1e-12
    return {
        "p": round(p, 4),
        "n": len(vals),
        "null_mean": round(mean, 6),
        "z": round((real - mean) / sd, 2),
    }


def verdict(
    card: Dict[str, Any],
    real: float,
    is_value: Optional[float] = None,
    oos_value: Optional[float] = None,
    p_value: Optional[float] = None,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """三分判定：confirmed / overfit / not_found（沿用 PA_Agent 的判定表思路）。

    - IS 与 OOS 同号、且安慰剂 p < alpha → confirmed
    - IS 显著但 OOS 不稳 → overfit（过拟合/不稳定）
    - 其余 → not_found，并提示报告标准误与最小可检测效应
    """
    is_v = is_value if is_value is not None else real
    reasons: List[str] = []
    if oos_value is None:
        out = {"verdict": "not_found", "reasons": ["没有样本外结果：不能判定为成立"]}
    elif is_v is None or abs(is_v) < 1e-12:
        out = {"verdict": "not_found", "reasons": ["样本内效应接近 0"]}
    elif (is_v > 0) != (oos_value > 0):
        out = {"verdict": "overfit", "reasons": [f"IS {is_v:+.4f} 与 OOS {oos_value:+.4f} 反号"]}
    elif p_value is None:
        out = {"verdict": "not_found", "reasons": ["缺少安慰剂对照：无法排除行情本身的基线"]}
    elif p_value >= alpha:
        out = {"verdict": "not_found",
               "reasons": [f"安慰剂 p={p_value:.3f} ≥ {alpha}：与随机基线无差别"]}
    else:
        out = {"verdict": "confirmed",
               "reasons": [f"IS/OOS 同号且 p={p_value:.3f} < {alpha}"]}
    out["is"] = is_v
    out["oos"] = oos_value
    out["p"] = p_value
    out["card_id"] = card.get("id")
    out["checked_at"] = datetime.now().isoformat(timespec="seconds")
    return out


def record_result(card: Dict[str, Any], result: Dict[str, Any], path: Optional[Path] = None) -> Dict[str, Any]:
    """把结果写回卡片文件；卡片从此标记为 completed。"""
    p = Path(path) if path else Path(card.get("path") or "")
    card["result"] = result
    card["verdict"] = result.get("verdict")
    card["status"] = "completed"
    if p and str(p):
        p.write_text(json.dumps(card, ensure_ascii=False, indent=2), "utf-8")
    return card


def demo_placebo(n: int = 200, seed: int = 7) -> List[float]:
    """生成一组安慰剂收益（仅供测试/演示，真实研究应传入自己的对照序列）。"""
    rng = random.Random(seed)
    return [rng.gauss(0, 0.01) for _ in range(n)]


def main() -> int:
    import sys

    cards = sorted(PREREG_DIR.glob("*.json")) if PREREG_DIR.exists() else []
    if not cards:
        print("还没有预注册卡片。先调用 sts.backtest.prereg.register(...)。")
        return 0
    for p in cards:
        try:
            c = json.loads(p.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        print(f"[{c.get('status')}] {c.get('id')} {c.get('hypothesis')[:40]}… → {c.get('verdict')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
