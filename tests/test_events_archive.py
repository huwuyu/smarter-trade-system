"""事件队列 / 通知重试 / 盘后归档测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.monitor import archive, events, notifier  # noqa: E402


class EventBusTest(unittest.TestCase):
    def test_emit_is_non_blocking_and_delivers(self):
        received = []
        gate = threading.Event()

        def handler(event):
            gate.wait(2)
            received.append(event.kind)

        bus = events.EventBus(handler).start()
        started = time.time()
        for i in range(20):
            self.assertTrue(bus.emit(events.SignalEvent("选股", f"m{i}")))
        self.assertLess(time.time() - started, 1.0)  # 消费者被阻塞也不影响生产
        gate.set()
        self.assertTrue(bus.drain(3))
        self.assertEqual(len(received), 20)
        bus.stop()

    def test_handler_exception_does_not_kill_consumer(self):
        seen = []

        def handler(event):
            if event.kind == "bad":
                raise RuntimeError("x")
            seen.append(event.kind)

        bus = events.EventBus(handler).start()
        bus.emit(events.SignalEvent("bad", ""))
        bus.emit(events.SignalEvent("good", ""))
        self.assertTrue(bus.drain(2))
        self.assertEqual(seen, ["good"])
        self.assertEqual(bus.stats()["failed"], 1)
        bus.stop()

    def test_full_queue_drops_oldest(self):
        gate = threading.Event()
        bus = events.EventBus(lambda e: gate.wait(1), maxsize=2).start()
        for i in range(5):
            bus.emit(events.SignalEvent("x", f"m{i}"))
        self.assertGreaterEqual(bus.stats()["dropped"], 1)
        gate.set()
        bus.stop()

    def test_event_log_appends_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            events.append_event_log(events.SignalEvent("起爆", "涨了", code="600000"), path)
            events.append_event_log(events.SignalEvent("选股", "入选", code="000001"), path)
            rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["kind"], "起爆")
            self.assertTrue(rows[0]["time"])


class WebhookNotifierTest(unittest.TestCase):
    def test_retries_twice_then_succeeds(self):
        calls = {"n": 0}

        def sender(*args):
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("503")

        logs = []
        n = notifier.WebhookNotifier("飞书", "http://x", sender=sender,
                                     logger=lambda ok, detail: logs.append(ok),
                                     retry_delay=0, sleep=lambda s: None)
        self.assertTrue(n.send_event(events.SignalEvent("选股", "hi")))
        self.assertEqual(calls["n"], 3)
        self.assertEqual(logs, [True])

    def test_gives_up_after_three_attempts(self):
        logs = []

        def sender(*args):
            raise RuntimeError("500")

        n = notifier.WebhookNotifier("飞书", "http://x", sender=sender,
                                     logger=lambda ok, detail: logs.append((ok, detail)),
                                     retry_delay=0, sleep=lambda s: None)
        self.assertFalse(n.send_event(events.SignalEvent("选股", "hi")))
        self.assertEqual(logs[0][0], False)
        self.assertIn("选股", logs[0][1])

    def test_desktop_missing_dependency_is_noop(self):
        d = notifier.DesktopNotifier()
        # 环境里大概率没装 plyer/desktop-notifier；装了也不该抛异常
        self.assertTrue(d.send_event(events.SignalEvent("起爆", "x", level="alert")))

    def test_level_filter_skips_info(self):
        d = notifier.DesktopNotifier(min_level="alert")
        called = []
        d._backend = lambda title, body: called.append(title)
        d._resolved = True
        self.assertTrue(d.send_event(events.SignalEvent("汇总", "x", level="info")))
        self.assertEqual(called, [])
        d.send_event(events.SignalEvent("起爆", "x", level="alert"))
        self.assertEqual(len(called), 1)

    def test_multi_notifier_isolates_failure(self):
        class Boom(notifier.Notifier):
            name = "boom"

            def send_event(self, event):
                raise RuntimeError("x")

        ok = []
        good = notifier.WebhookNotifier("飞书", "http://x", sender=lambda *a: ok.append(1),
                                        logger=lambda *a: None)
        multi = notifier.MultiNotifier([Boom(), good])
        self.assertFalse(multi.send_event(events.SignalEvent("选股", "x")))
        self.assertEqual(ok, [1])


class ArchiveTest(unittest.TestCase):
    def test_build_archive_from_local_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "cache").mkdir(parents=True)
            (base / "ai_runs" / "2026-11-28").mkdir(parents=True)

            with (base / "cache" / "push_log.jsonl").open("w", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": "2026-11-28 09:31:00", "kind": "起爆",
                                     "code": "600000", "ok": True}) + "\n")
                fh.write(json.dumps({"ts": "2026-11-28 09:32:00", "kind": "选股",
                                     "code": "000001", "ok": False}) + "\n")
                fh.write(json.dumps({"ts": "2026-11-27 09:32:00", "kind": "选股",
                                     "code": "000002", "ok": True}) + "\n")
            with (base / "cache" / "scan_log.jsonl").open("w", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": "2026-11-28 10:00:00", "picks": 3,
                                     "codes": ["600000"]}) + "\n")
            with (base / "cache" / "signal_events.jsonl").open("w", encoding="utf-8") as fh:
                # 真实事件日志的 ts 是 epoch 浮点，必须靠 time 字段归日
                fh.write(json.dumps({"ts": 1764283860.0, "time": "2026-11-28 09:31:00",
                                     "kind": "起爆", "code": "600000", "message": "涨"}) + "\n")
            (base / "ai_runs" / "2026-11-28" / "093000_600000.json").write_text(json.dumps({
                "symbol": "600000", "at": "2026-11-28T09:30:00",
                "decision": {"action": "buy_limit", "label": "计划", "node": "N9"},
                "diagnosis": {"confidence": 72}, "validation": {"errors": []},
                "grounding": {"checked": 2, "unsupported": [], "force_wait": False},
            }), "utf-8")

            result = archive.build_archive("2026-11-28", data_dir=base,
                                           out_dir=base / "history")
            payload = result["payload"]
            self.assertEqual(payload["summary"]["pushes"], 2)
            self.assertEqual(payload["summary"]["push_ok"], 1)
            self.assertEqual(payload["summary"]["scans"], 1)
            self.assertEqual(payload["summary"]["picks"], 3)
            self.assertEqual(payload["summary"]["events"], 1)
            self.assertEqual(payload["summary"]["ai_runs"], 1)
            self.assertEqual(payload["codes"], ["600000"])
            self.assertEqual(payload["ai_runs"][0]["confidence"], 72)
            self.assertTrue(Path(result["path"]).exists())

    def test_empty_day_still_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = archive.build_archive("2026-01-02", data_dir=Path(tmp),
                                           out_dir=Path(tmp) / "out")
            self.assertEqual(result["payload"]["summary"]["pushes"], 0)
            self.assertTrue(Path(result["path"]).exists())


if __name__ == "__main__":
    unittest.main()
