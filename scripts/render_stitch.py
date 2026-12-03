#!/usr/bin/env python3
"""把 design/stitch/html/ 下的画布渲染成同名 PNG（1440×900，与 13-状态屏.png 同口径）。

Stitch 导出的 HTML 依赖 CDN 上的 Tailwind 与 Google Fonts，所以渲染需要联网；
图标已经内联成 SVG（见 scripts/inline_icons.py），离线打开不会缺图标。

用法：
    python3 scripts/render_stitch.py                  # 渲染全部
    python3 scripts/render_stitch.py 11-监控 09b-*    # 按名字筛选
    python3 scripts/render_stitch.py --scale 2        # 出 2x 高清版
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_DIR = os.path.join(ROOT, "design", "stitch", "html")
OUT_DIR = os.path.join(ROOT, "design", "stitch")

# 画布文件名 -> (输出 PNG 名, 高度)。13 状态屏是本地拼合的，不在这里重渲。
PAGES = {
    "01-交易持仓": ("01-交易持仓.png", 900),
    "02-个股详情": ("02-个股详情.png", 900),
    "02b-行情-大盘": ("02b-行情-大盘.png", 900),
    "03-部件库": ("03-部件库.png", 1200),
    "05-浅色-晨雾醒": ("05-浅色-晨雾醒.png", 900),
    "06-深色-夜盘醒": ("06-深色-夜盘醒.png", 900),
    "07-行情-板块": ("07-行情-板块.png", 900),
    "08-行情-个股": ("08-行情-个股.png", 900),
    "08b-交易记录": ("08b-交易记录.png", 900),
    "09-个股-持仓": ("09-个股-持仓.png", 900),
    "09b-个股-持仓-满宽": ("09b-个股-持仓-满宽.png", 900),
    "10-自选": ("10-自选.png", 900),
    "10b-交易-分析": ("10b-交易-分析.png", 900),
    "11-监控": ("11-监控.png", 900),
    "12-设置": ("12-设置.png", 900),
}


def render(stem: str, out_name: str, height: int, scale: int = 1) -> bool:
    src = os.path.join(HTML_DIR, stem + ".html")
    if not os.path.exists(src):
        print(f"  MISS  {stem}.html")
        return False
    dst = os.path.join(OUT_DIR, out_name)
    cmd = [
        CHROME,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--hide-scrollbars",
        f"--force-device-scale-factor={scale}",
        f"--user-data-dir={os.path.join(ROOT, '.cache', 'chrome-profile')}",
        f"--window-size=1440,{height}",
        f"--screenshot={dst}",
        "--virtual-time-budget=12000",
        "file://" + src,
    ]
    subprocess.run(cmd, capture_output=True)
    ok = os.path.exists(dst)
    print(f"  {'ok  ' if ok else 'FAIL'}  {out_name}")
    return ok


def main() -> int:
    argv = sys.argv[1:]
    scale = 1
    if "--scale" in argv:
        i = argv.index("--scale")
        scale = int(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    wanted = argv
    rc = 0
    for stem, (out_name, height) in PAGES.items():
        if wanted and not any(w in stem or w in out_name for w in wanted):
            continue
        if not render(stem, out_name, height, scale):
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
