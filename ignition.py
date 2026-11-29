"""蓄势观察池：盘前用五日数据建池，盘中交给 :mod:`entry_rules` 判触发。

这里只负责「数据读写 + 建池编排」，不掺策略阈值：
- 读 ``.cache/history_<code>_qfq.csv``（app 落的日线缓存）
- 用 ``entry_rules.five_day_metrics / five_day_check`` 做五日位置过滤
- 池子落盘到 ``data/cache/coil_pool.json``，供监控线程和页面共用
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import pandas as pd

import entry_rules as entry

HERE = Path(__file__).resolve().parent
POOL_FILE = HERE / "data" / "cache" / "coil_pool.json"
HISTORY_CACHE = HERE / ".cache"


def read_cached_history(
    code: str, adjust: str = "qfq", cache_dir: Optional[Path] = None
) -> Optional[pd.DataFrame]:
    """读取 app 落盘的日线缓存并清洗。"""
    code = str(code).zfill(6)
    path = Path(cache_dir or HISTORY_CACHE) / f"history_{code}_{adjust or 'none'}.csv"
    if not path.exists():
        return None
    try:
        return entry.prepare_frame(pd.read_csv(path))
    except Exception:  # noqa: BLE001
        return None


def build_rows(
    codes: Sequence[str],
    history_fn: Callable[[str], Optional[pd.DataFrame]],
    *,
    rules: entry.EntryRules = entry.DEFAULT_RULES,
    names: Optional[Dict[str, str]] = None,
    as_of: Optional[date] = None,
    deadline: Optional[float] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    on_item: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """逐只跑五日位置过滤，返回按分数降序的入池清单。

    ``deadline`` 是 ``time.monotonic()`` 口径；盘前时间窗有限，到点就停。
    """
    items: List[Dict[str, Any]] = []
    scanned = 0
    missing = 0
    total = len(codes)
    for idx, code in enumerate(codes, start=1):
        if deadline is not None and time.monotonic() > deadline:
            break
        if progress:
            try:
                progress(idx, total)
            except Exception:  # noqa: BLE001
                pass
        df = None
        try:
            df = history_fn(str(code).zfill(6))
        except Exception:  # noqa: BLE001
            df = None
        if df is None or len(df) == 0:
            missing += 1
            continue
        scanned += 1
        metrics = entry.five_day_metrics(df, rules=rules, as_of=as_of)
        verdict = entry.five_day_check(metrics, rules)
        if not verdict["passed"]:
            continue
        item = {
            "code": str(code).zfill(6),
            "name": (names or {}).get(str(code).zfill(6), ""),
            "score": verdict["score"],
            "reasons": verdict["reasons"],
            "fails": verdict["fails"],
            "levels": verdict["levels"],
            "metrics": verdict["metrics"],
            "passed": True,
        }
        items.append(item)
        if on_item:
            try:
                on_item(item)
            except Exception:  # noqa: BLE001
                pass
    items.sort(key=lambda x: x["score"], reverse=True)
    return {"items": items, "scanned": scanned, "missing": missing, "total": total}


def pool_message(
    pool: Dict[str, Any], now: Optional[datetime] = None,
    rules: entry.EntryRules = entry.DEFAULT_RULES, limit: int = 8,
) -> str:
    """盘前把当日观察池推给机器人，让人知道今天在等哪几只。"""
    now = now or datetime.now()
    items = (pool or {}).get("items") or []
    lines = [
        f"【STS 蓄势池】{now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"今日入池 {len(items)} 只（五日位置过滤：MA5附近 / 5日中低位 / 缩量回调）：",
    ]
    for it in items[:limit]:
        m = it.get("metrics") or {}
        bits = [f"{float(it.get('score') or 0):.0f}分"]
        if m.get("ma5_dev") is not None:
            bits.append(f"MA5偏离{m['ma5_dev']:+.1f}%")
        if m.get("pos5") is not None:
            bits.append(f"5日位置{m['pos5']:.0f}%")
        if m.get("pullback_count") is not None:
            bits.append(f"缩量{m['pullback_count']}/{rules.pullback_days}日")
        if m.get("amp5") is not None:
            bits.append(f"振幅{m['amp5']:.1f}%")
        lines.append(f"{it.get('code')} {it.get('name') or ''}｜" + "｜".join(bits))
    if len(items) > limit:
        lines.append(f"…另 {len(items) - limit} 只，详见页面「蓄势观察池」")
    lines += [
        "",
        "盘中 09:30–10:30：量比≥1.5、现价/均价 +0.5%~+1.5%、"
        "涨幅过 1.2×5日振幅 → 启动观察；主力净流出或大盘 risk_off 直接拦截",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 观察池文件
# ---------------------------------------------------------------------------
_POOL_MEM: Dict[str, Any] = {"mtime": None, "data": {}}


def load_pool(path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(path or POOL_FILE)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _POOL_MEM.get("mtime") == mtime:
        return _POOL_MEM.get("data") or {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    _POOL_MEM.update({"mtime": mtime, "data": data})
    return data


def save_pool(pool: Dict[str, Any], path: Optional[Path] = None) -> None:
    path = Path(path or POOL_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pool, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def pool_map(pool: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(it.get("code")): it for it in (pool or {}).get("items") or []}


def pool_codes(pool: Dict[str, Any]) -> List[str]:
    return [str(it.get("code")) for it in (pool or {}).get("items") or [] if it.get("code")]
