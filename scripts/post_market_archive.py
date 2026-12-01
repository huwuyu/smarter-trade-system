#!/usr/bin/env python
"""盘后归档入口：``python scripts/post_market_archive.py [YYYY-MM-DD]``。

真正逻辑在 :mod:`sts.monitor.archive`，这里只做路径兜底，便于 cron / 计划任务调用。
建议在每个交易日 15:30 之后运行一次（收盘数据已落库）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sts.monitor.archive import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
