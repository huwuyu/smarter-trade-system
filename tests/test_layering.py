"""分层护栏：领域层不得反向依赖 UI。

报告 P0-3 的回归测试。这条不变量一旦破了，UI 会重新变成"全应用门面"，
后台进程/回测/单测都会被 Streamlit 绑架。
"""
from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
UI_DIR = ROOT / "sts" / "ui"


def _non_ui_files():
    for path in (ROOT / "sts").rglob("*.py"):
        if UI_DIR in path.parents or path.parent == UI_DIR:
            continue
        if "__pycache__" in str(path):
            continue
        yield path


class LayeringTest(unittest.TestCase):
    def test_domain_does_not_import_ui(self):
        offenders = []
        for path in _non_ui_files():
            text = path.read_text("utf-8")
            if "from sts.ui" in text or "import sts.ui" in text:
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [], f"领域层反向依赖 UI：{offenders}")

    def test_legacy_dashboard_facade_is_gone(self):
        self.assertFalse(
            (UI_DIR / "dashboard.py").exists(),
            "sts/ui/dashboard.py 应该已删除；不要再恢复这个门面",
        )
        for path in (ROOT / "sts").rglob("*.py"):
            if "__pycache__" in str(path):
                continue
            self.assertNotIn(
                "sts.ui.dashboard",
                path.read_text("utf-8"),
                f"{path} 仍引用已删除的 sts.ui.dashboard",
            )

    def test_pages_do_not_import_each_other(self):
        pages_dir = UI_DIR / "pages"
        offenders = []
        for path in pages_dir.glob("*.py"):
            text = path.read_text("utf-8")
            if "sts.ui.pages." in text:
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [], f"页面互相 import：{offenders}")


if __name__ == "__main__":
    unittest.main()
