#!/usr/bin/env python3
"""让画布里的金额永远单行显示：放不下时自动缩小字号。

之前用的是 `clamp(13px, 1.5vw, 22px)` —— 按**视口宽度**猜字号，有两个毛病：
1. 视口变宽不代表这一格变宽（S6 抽屉态内容区只有 772px，视口再宽也没用）；
2. 22px 掉到 19px 仍然是拍脑袋定的，跟实际能不能放下无关。

现在改成**按容器实测收缩**：给金额元素打 `autofit` 类 + `white-space: nowrap`，
运行时二分找出能放下的最大字号（只缩不放，下限 11px），并在字体加载完成、
窗口尺寸变化、容器尺寸变化时重算。

用法：
    python3 scripts/autofit_amounts.py design/stitch/html/*.html
    python3 scripts/autofit_amounts.py --check design/stitch/html/*.html
"""

from __future__ import annotations

import argparse
import os
import re
import sys

# 金额：可带正负号、货币符号、千分位、两位小数，可带 % 后缀
AMOUNT_RE = re.compile(r"^[+\-−]?[¥￥]?[\d,]+(?:\.\d+)?%?$")

# 两种写法都要收：Tailwind 任意值 text-[clamp(...)] 和内联 style="font-size: clamp(...)"
CLAMP_CLASS_RE = re.compile(r"text-\[clamp\([^\]]+\)\]")
CLAMP_STYLE_RE = re.compile(r'\s*style="font-size:\s*clamp\([^"]*\);"')

# 只处理 KPI / 汇总条这类「数值」元素：字号 20–22px 且内容是金额
NUM_CLASS_RE = re.compile(r"text-\[(?:22|20)px\]")

VALUE_RE = re.compile(
    r'<(?P<tag>span|div)(?P<attrs>[^>]*?)\sclass="(?P<cls>[^"]*)"(?P<rest>[^>]*)>'
    r"(?P<text>[^<]+)"
    r"</(?P=tag)>"
)

STYLE = """<style>
  /* autofit */
  .autofit { white-space: nowrap; max-width: 100%; display: inline-block; }
</style>"""

SCRIPT = """<script>
/* autofit */
(function () {
  var MIN = 11;
  function baseOf(el) {
    if (el.dataset.baseFs) return parseFloat(el.dataset.baseFs);
    var base = parseFloat(getComputedStyle(el).fontSize) || 16;
    el.dataset.baseFs = base;
    return base;
  }
  // 用临时探针量「这段文字在该字号下的真实宽度」。
  // 不能直接用 scrollWidth：金额元素是 block + max-width:100%，
  // 内容溢出时它并不会撑大 scrollWidth，量出来是假阴性。
  var probe = null;
  function textWidth(el, fs) {
    if (!probe) {
      probe = document.createElement('span');
      probe.style.cssText = 'position:absolute;left:-9999px;top:0;visibility:hidden;white-space:nowrap;';
      document.body.appendChild(probe);
    }
    var cs = getComputedStyle(el);
    probe.style.font = cs.font || (cs.fontSize + ' ' + cs.fontFamily);
    probe.style.fontWeight = cs.fontWeight;
    probe.style.letterSpacing = cs.letterSpacing;
    probe.style.fontSize = fs + 'px';
    probe.textContent = el.textContent;
    return probe.getBoundingClientRect().width;
  }
  function fit(el) {
    var base = baseOf(el);
    el.style.fontSize = base + 'px';
    var avail = el.clientWidth;
    if (!avail) return;
    if (textWidth(el, base) <= avail + 0.5) return;
    // 二分：找「仍然放得下」的最大字号
    var lo = MIN, hi = base, best = MIN;
    while (hi - lo > 0.25) {
      var mid = (lo + hi) / 2;
      if (textWidth(el, mid) <= avail + 0.5) { best = mid; lo = mid; }
      else { hi = mid; }
    }
    el.style.fontSize = best + 'px';
  }
  function run() { document.querySelectorAll('.autofit').forEach(fit); }
  function schedule() { requestAnimationFrame(function () { requestAnimationFrame(run); }); }
  if (document.fonts && document.fonts.ready) { document.fonts.ready.then(schedule); }
  window.addEventListener('load', schedule);
  window.addEventListener('resize', schedule);
  if (window.ResizeObserver) {
    var ro = new ResizeObserver(schedule);
    document.querySelectorAll('.autofit').forEach(function (el) {
      if (el.parentElement) ro.observe(el.parentElement);
    });
  }
  schedule();
})();
</script>"""


def mark(html: str) -> tuple[str, int]:
    """撤掉按视口猜的 clamp，并给金额元素打 autofit 标记。"""
    changed = 0

    # 1) clamp 类 → 固定 22px（DESIGN.md 的 data-lg），交给运行时按容器收缩
    html, n = CLAMP_CLASS_RE.subn("text-[22px]", html)
    changed += n

    # 2) 内联 style 的 clamp 直接删掉，让 CSS 类里的字号接管
    html, n = CLAMP_STYLE_RE.subn("", html)
    changed += n

    # 3) 去掉内联 clamp 后，若类里没有字号就补一个 22px 基准
    def add_size(m: re.Match[str]) -> str:
        cls = m.group("cls")
        if re.search(r"text-\[\d+px\]", cls):
            return m.group(0)
        if "font-semibold" not in cls:
            return m.group(0)
        return m.group(0).replace('class="' + cls + '"', 'class="' + cls + ' text-[22px]"', 1)

    html = re.sub(r'<div class="(?P<cls>[^"]*font-semibold[^"]*)"', add_size, html)

    # 4) 金额元素补 autofit
    def tag_value(m: re.Match[str]) -> str:
        nonlocal changed
        tag, attrs, cls, rest, text = (
            m.group("tag"), m.group("attrs"), m.group("cls"), m.group("rest"), m.group("text"),
        )
        if "autofit" in cls:
            return m.group(0)
        if not NUM_CLASS_RE.search(cls):
            return m.group(0)
        if not AMOUNT_RE.match(text.strip()):
            return m.group(0)
        changed += 1
        return f'<{tag}{attrs} class="{cls} autofit"{rest}>{text}</{tag}>'

    html = VALUE_RE.sub(tag_value, html)
    return html, changed


INJECT_RE = re.compile(
    r"<!-- autofit:.*?-->\s*<style>\s*/\* autofit \*/.*?</style>\s*<script>\s*/\* autofit \*/.*?</script>",
    re.S,
)


def inject(html: str) -> str:
    """插入共享的样式与运行脚本；已存在则整块替换，保证脚本能升级。"""
    block = "<!-- autofit: 金额永远单行，放不下自动缩小字号 -->\n" + STYLE + SCRIPT
    if INJECT_RE.search(html):
        return INJECT_RE.sub(lambda _: block, html, count=1)
    if "</body>" in html:
        return html.replace("</body>", block + "\n</body>")
    return html + block


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args()

    rc = 0
    for path in args.paths:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        out, n = mark(src)
        out = inject(out)
        left = out.count("clamp(")
        status = "ok" if not left else "WARN"
        if left:
            rc = 1
        print(f"  {status:4}  {os.path.basename(path):28} 标记 {n} 处  残留 clamp={left}")
        if not args.check and out != src:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(out)
    return rc


if __name__ == "__main__":
    sys.exit(main())
