"""盘后归档：把当日监控/选股/AI 诊断落成一份可复盘 JSON。

为什么不是数据库：STS 的运行单位是"一天一个文件"，
``data/history_signals/YYYY-MM-DD.json`` 可以直接进 Git、发给别人、写脚本统计，
也避免引入 SQLite 迁移与并发写问题。

汇总来源（全部是本地文件，不联网）：

- ``data/cache/push_log.jsonl``：每条推送（成功/失败）
- ``data/cache/scan_log.jsonl``：每次全市场扫描的耗时与入选
- ``data/cache/pa_veto_log.jsonl``：被 PA 结构否决的候选
- ``data/ai_runs/<date>/*.json``：当日 AI 两阶段诊断审计
- ``data/cache/monitor_heartbeat.json``：监控进程最后心跳

用法::

    python -m sts.monitor.archive                # 归档今天
    python -m sts.monitor.archive 2026-11-28    # 归档指定日期
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from sts.paths import DATA_DIR

HISTORY_DIR = DATA_DIR / "history_signals"
CACHE_DIR = DATA_DIR / "cache"


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    rows.append(item)
    except OSError:
        pass
    return rows


def _on_day(item: Dict[str, Any], day: str) -> bool:
    # push/scan 日志用字符串 ts；signal_events 里 ts 是 epoch 浮点、另带 time 字段
    for key in ("ts", "time", "date", "at"):
        stamp = str(item.get(key) or "")
        if stamp.startswith(day):
            return True
    return False


def _load_ai_runs(day: str, root: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    folder = root / "ai_runs" / day
    if not folder.exists():
        return out
    for path in sorted(folder.glob("*.json"))[-300:]:
        try:
            data = json.loads(path.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        decision = data.get("decision") or {}
        diagnosis = data.get("diagnosis") or {}
        validation = data.get("validation") or {}
        out.append({
            "file": path.name,
            "symbol": data.get("symbol"),
            "at": data.get("at"),
            "action": decision.get("action"),
            "label": decision.get("label"),
            "node": decision.get("node"),
            "confidence": diagnosis.get("confidence"),
            "regime": decision.get("regime"),
            "errors": validation.get("errors") or [],
            "grounding": {
                "checked": (data.get("grounding") or {}).get("checked"),
                "unsupported": len((data.get("grounding") or {}).get("unsupported") or []),
                "force_wait": (data.get("grounding") or {}).get("force_wait"),
            } if data.get("grounding") else None,
            "elapsed": data.get("elapsed"),
        })
    return out


def _counts(rows: Iterable[Dict[str, Any]], key: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "—")
        out[value] = out.get(value, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True))


def build_archive(
    day: Optional[str] = None,
    *,
    data_dir: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    write: bool = True,
) -> Dict[str, Any]:
    """生成（并默认写入）某日的归档 JSON，返回内容与输出路径。"""
    base = Path(data_dir) if data_dir else DATA_DIR
    target_dir = Path(out_dir) if out_dir else (base / "history_signals")
    day = day or date.today().isoformat()

    pushes = [r for r in _read_jsonl(base / "cache" / "push_log.jsonl") if _on_day(r, day)]
    events = [r for r in _read_jsonl(base / "cache" / "signal_events.jsonl") if _on_day(r, day)]
    scans = [r for r in _read_jsonl(base / "cache" / "scan_log.jsonl") if _on_day(r, day)]
    vetoes = [r for r in _read_jsonl(base / "cache" / "pa_veto_log.jsonl") if _on_day(r, day)]
    ai_runs = _load_ai_runs(day, base)

    ok_pushes = [r for r in pushes if r.get("ok")]
    failed = [r for r in pushes if not r.get("ok")]
    codes = sorted({str(r.get("code")) for r in ok_pushes if str(r.get("code") or "-") != "-"})

    heartbeat: Dict[str, Any] = {}
    try:
        heartbeat = json.loads((base / "cache" / "monitor_heartbeat.json").read_text("utf-8"))
    except Exception:  # noqa: BLE001
        heartbeat = {}

    payload: Dict[str, Any] = {
        "date": day,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "summary": {
            "pushes": len(pushes),
            "push_ok": len(ok_pushes),
            "push_failed": len(failed),
            "scans": len(scans),
            "picks": sum(int(r.get("picks") or 0) for r in scans),
            "pa_vetoes": len(vetoes),
            "ai_runs": len(ai_runs),
            "events": len(events),
            "distinct_codes": len(codes),
            "event_kinds": _counts(events, "kind"),
            "kinds": _counts(pushes, "kind"),
        },
        "codes": codes,
        "events": events[-1000:],
        "pushes": pushes[-500:],
        "scans": scans[-200:],
        "pa_vetoes": vetoes[-300:],
        "ai_runs": ai_runs,
        "heartbeat": heartbeat,
    }

    path: Optional[Path] = None
    if write:
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            path = target_dir / f"{day}.json"
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            payload["write_error"] = str(exc)[:160]
            path = None
    return {"payload": payload, "path": str(path) if path else None}


def main(argv: Optional[List[str]] = None) -> int:
    args = list(argv or [])
    day = args[0] if args else date.today().isoformat()
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        print(f"日期格式应为 YYYY-MM-DD，收到：{day}")
        return 2
    result = build_archive(day)
    summary = result["payload"]["summary"]
    print(
        f"{day} 归档完成：推送 {summary['push_ok']}/{summary['pushes']}，"
        f"扫描 {summary['scans']} 次/入选 {summary['picks']}，"
        f"PA 否决 {summary['pa_vetoes']}，AI 诊断 {summary['ai_runs']}"
    )
    if result["path"]:
        print(f"已写入 {result['path']}")
    else:
        print("写入失败：" + str(result["payload"].get("write_error") or "未知错误"))
    return 0 if result["path"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
