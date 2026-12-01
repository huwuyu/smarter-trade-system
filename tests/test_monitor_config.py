"""监控机器人配置与监控范围分离测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.monitor import state  # noqa: E402


class MonitorConfigTest(unittest.TestCase):
    def test_multiple_bots_share_scope(self):
        cfg = {
            "bots": {
                "飞书-1": {"name": "飞书主", "bot_kind": "飞书", "webhook": "https://a"},
                "钉钉-1": {"name": "钉钉备", "bot_kind": "钉钉", "webhook": "https://b"},
            },
            "scope": {"watch_mode": "我的持仓", "interval": 5, "signal_enabled": True},
            "active_bot": "飞书-1",
        }
        feishu = state.monitor_bot_config(cfg, "飞书-1")
        ding = state.monitor_bot_config(cfg, "钉钉-1")
        self.assertEqual(feishu["bot_kind"], "飞书")
        self.assertEqual(ding["bot_kind"], "钉钉")
        self.assertEqual(feishu["watch_mode"], "我的持仓")
        self.assertEqual(ding["interval"], 5)
        self.assertTrue(ding["signal_enabled"])

    def test_legacy_bots_migrate_scope(self):
        raw = {
            "bots": {"飞书": {"webhook": "https://a", "watch_mode": "我的持仓", "interval": 1}},
            "active_bot": "飞书",
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "monitor_config.json"
            path.write_text(json.dumps(raw), "utf-8")
            with patch.object(state, "_MONITOR_CONFIG_PATH", path):
                cfg = state._load_monitor_config()
        self.assertIn("飞书", cfg["bots"])
        self.assertEqual(cfg["scope"]["watch_mode"], "我的持仓")
        self.assertNotIn("watch_mode", cfg["bots"]["飞书"])


if __name__ == "__main__":
    unittest.main()
