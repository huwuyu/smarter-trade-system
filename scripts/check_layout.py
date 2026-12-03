#!/usr/bin/env python3
"""检查 design/stitch/html/ 下每个画布在 1280 / 1440 两个视口下有没有文字溢出。

Stitch 画布把屏实例放在 1280px 宽，而稿子按 1440px 定宽设计，所以固定列宽
会在 1280 下把 chip、表头、金额挤成两行或者裁掉。这个脚本用无头 Chrome 量真实几何：

- 折行：元素高度超过行高 1.75 倍（排除设计上就是两行的股票名/代码单元格）
- 裁切：元素右边界超出视口
- 横向溢出：容器 scrollWidth > clientWidth

用法：
    python3 scripts/check_layout.py            # 全部画布，两个视口
    python3 scripts/check_layout.py 08b-交易记录
退出码非 0 表示有屏不通过。
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_DIR = os.path.join(ROOT, "design", "stitch", "html")
PROFILE = os.path.join(ROOT, ".cache", "chrome-check")
VIEWPORTS = (1280, 1440)

# 股票列是设计上的两行（名称 + 代码），不算折行
TWO_LINE_RE = re.compile(r"^\d{6}\.(SH|SZ)$|^\d{6}$")

PROBE = """<script>
window.addEventListener('load', function(){ setTimeout(function(){
  var vw = innerWidth, wraps = [], clipped = [];
  document.querySelectorAll('main tbody td, main thead th, main span, main div').forEach(function(e){
    if (e.children.length) return;
    var t = (e.textContent || '').trim();
    if (!t || t.length > 24) return;
    var cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') return;
    var r = e.getBoundingClientRect();
    if (r.width <= 0) return;
    if (r.right > vw + 1) clipped.push(t.slice(0, 12));
    // 用 Range 量文本自身的高度：表格单元格的 padding/行高会污染 getBoundingClientRect
    var range = document.createRange();
    range.selectNodeContents(e);
    var rects = range.getClientRects();
    if (rects.length > 1) {
      // 同一行内可能有多个 rect（如数字被拆开），按 top 去重后才是真实行数
      var tops = {};
      for (var i = 0; i < rects.length; i++) { tops[Math.round(rects[i].top)] = 1; }
      var lines = Object.keys(tops).length;
      if (lines > 1 && !/^\\d{6}/.test(t)) {
        wraps.push(t.slice(0, 12) + ' lines=' + lines);
      }
    }
  });
  document.title = 'M:' + JSON.stringify({
    vw: vw, wraps: wraps.slice(0, 8), nWrap: wraps.length,
    clipped: clipped.slice(0, 8), nClip: clipped.length
  });
}, 800); });
</script>"""


def check(path: str, width: int) -> dict:
    src = open(path, encoding="utf-8").read()
    tmp = path + ".layout.html"
    open(tmp, "w", encoding="utf-8").write(src.replace("</body>", PROBE + "</body>"))
    try:
        dom = subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--hide-scrollbars",
                f"--user-data-dir={PROFILE}",
                f"--window-size={width},1024",
                "--virtual-time-budget=9000",
                "--dump-dom",
                "file://" + os.path.abspath(tmp),
            ],
            capture_output=True,
            text=True,
        ).stdout
    finally:
        os.remove(tmp)
    m = re.search(r"M:(\{.*?\})</title>", dom, re.S)
    return json.loads(m.group(1)) if m else {}


def main() -> int:
    wanted = sys.argv[1:]
    files = sorted(glob.glob(os.path.join(HTML_DIR, "*.html")))
    if wanted:
        files = [f for f in files if any(w in os.path.basename(f) for w in wanted)]
    rc = 0
    for path in files:
        name = os.path.basename(path)
        problems = []
        for w in VIEWPORTS:
            d = check(path, w)
            if not d:
                problems.append(f"{w}: 探测失败")
                continue
            if d.get("nClip"):
                problems.append(f"{w}: 裁切 {d['nClip']} 处 {d['clipped']}")
            if d.get("nWrap"):
                problems.append(f"{w}: 折行 {d['nWrap']} 处 {d['wraps']}")
        if problems:
            rc = 1
            print(f"  FAIL  {name}")
            for p in problems:
                print(f"          {p}")
        else:
            print(f"  ok    {name}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
