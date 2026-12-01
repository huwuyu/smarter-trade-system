"""闸门可视化测试：只断言图的数据结构，不渲染到浏览器。

运行：cd sts && .venv/bin/python -m unittest tests.test_gate_flow -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.ui.gate_flow import FAIL_COLOR, PASS_COLOR, build_gate_figure  # noqa: E402


TRACE = [
    {"node": "N0", "name": "数据可用", "passed": True, "detail": "收盘 2026-11-27"},
    {"node": "N1", "name": "周期可识别", "passed": True, "detail": "cycle=normal_channel"},
    {"node": "N3b", "name": "无末端反转形态", "passed": False, "detail": "最终旗形"},
    {"node": "N3b·终止", "name": "终态", "passed": False, "detail": "不追单"},
]


class GateFigureTest(unittest.TestCase):
    def test_empty_trace(self):
        fig = build_gate_figure([])
        self.assertEqual(len(fig.data), 0)
        self.assertIn("没有闸门记录", fig.layout.annotations[0].text)

    def test_nodes_and_links(self):
        fig = build_gate_figure(TRACE)
        node = fig.data[0].node
        # 4 个节点 + 一个「开始」入口
        self.assertEqual(len(node.label), 5)
        self.assertEqual(len(fig.data[0].link.source), 4)
        self.assertEqual(list(fig.data[0].link.target), [1, 2, 3, 4])

    def test_colors_follow_pass_fail(self):
        fig = build_gate_figure(TRACE)
        colors = list(fig.data[0].node.color)
        self.assertEqual(colors[0], "rgba(84,110,122,0.9)")
        self.assertEqual(colors[1], PASS_COLOR)
        self.assertEqual(colors[3], FAIL_COLOR)

    def test_terminal_state_in_title(self):
        fig = build_gate_figure(TRACE)
        self.assertIn("拦截", fig.layout.title.text)
        ok = [dict(t, passed=True) for t in TRACE]
        self.assertIn("通过", build_gate_figure(ok).layout.title.text)

    def test_hover_has_detail(self):
        fig = build_gate_figure(TRACE)
        self.assertTrue(any("收盘 2026-11-27" in str(c) for c in fig.data[0].node.customdata))

    def test_long_label_wrapped(self):
        long_trace = [{"node": "N1", "name": "这是一个非常非常长的闸门名称用于测试换行",
                       "passed": True, "detail": "x"}]
        fig = build_gate_figure(long_trace)
        self.assertIn("<br>", fig.data[0].node.label[1])


if __name__ == "__main__":
    unittest.main()
