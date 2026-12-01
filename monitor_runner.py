"""独立监控进程入口：``python monitor_runner.py``。

逻辑在 :mod:`sts.monitor.runner`，不依赖浏览器页面。
"""
from sts.monitor.runner import main

if __name__ == "__main__":
    main()
