"""后台任务表：AI 报告等长耗时计算放线程里跑，页面轮询结果。

替代原来 ``analysis._AI_JOBS`` 的做法（模块级字典 + 只在成功时 pop + 无 TTL）。
这里统一：

- ``start()`` 起线程并返回 ``job_id``；
- ``get()`` / ``pop()`` 读结果、清记录；
- 任务完成超过 ``TTL`` 秒仍没人取，会被 ``sweep()`` 清掉（页面切走也不泄漏）。
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional, Tuple

TTL_SECONDS = 1800

_JOBS: Dict[str, Dict[str, Any]] = {}
_LOCK = threading.Lock()

Result = Tuple[str, str, str, Any]  # (report, engine, notice, extra)


def start(runner: Callable[[], Result]) -> str:
    """在后台线程执行 ``runner``，返回 job_id。结果通过 :func:`get` 读取。"""
    job_id = uuid.uuid4().hex
    with _LOCK:
        _JOBS[job_id] = {"status": "running", "started": time.time()}
    sweep()

    def worker() -> None:
        started = time.time()
        try:
            report, engine, notice, extra = runner()
            payload: Dict[str, Any] = {
                "status": "done", "report": report, "engine": engine,
                "notice": notice, "extra": extra, "ok": True,
            }
        except Exception as exc:  # noqa: BLE001 - 失败也要落状态，页面好提示
            payload = {
                "status": "done", "report": "", "engine": "",
                "notice": str(exc), "extra": None, "ok": False,
            }
        payload.update({
            "elapsed": time.time() - started,
            "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_ts": time.time(),
        })
        with _LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job.update(payload)

    threading.Thread(target=worker, daemon=True, name=f"sts-job-{job_id[:8]}").start()
    return job_id


def get(job_id: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def pop(job_id: str) -> None:
    with _LOCK:
        _JOBS.pop(job_id, None)


def sweep(max_age: float = TTL_SECONDS) -> int:
    """清掉已完成且超过 ``max_age`` 秒的记录，返回清理条数。"""
    now = time.time()
    with _LOCK:
        stale = [
            key for key, job in _JOBS.items()
            if job.get("status") == "done" and now - float(job.get("finished_ts") or now) > max_age
        ]
        for key in stale:
            _JOBS.pop(key, None)
    return len(stale)


def size() -> int:
    with _LOCK:
        return len(_JOBS)
