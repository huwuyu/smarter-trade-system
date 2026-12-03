#!/usr/bin/env python3
"""把 Stitch 导出 HTML 里的 Material Symbols 字体图标换成内联 1.5px 线性 SVG。

背景：Stitch 生成的图标是字体承载的（<span class="material-symbols-outlined">search</span>），
依赖 Google Fonts CDN，离线打开会整片缺图标。DESIGN.md 要求「1.5px 线性图标」，
所以这里在导出后做一次确定性替换，产物不再有任何字体图标依赖。

用法：
    python3 scripts/inline_icons.py design/stitch/html/*.html
    python3 scripts/inline_icons.py --check design/stitch/html/*.html   # 只检查不写
"""

from __future__ import annotations

import argparse
import os
import re
import sys

# 24x24 视图框，统一 stroke-width 1.5、圆头圆角、fill none。
# 每个图标只描述几何，颜色由 currentColor 继承原有 text-* 类。
ICONS: dict[str, str] = {
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
    "star": '<path d="M12 3.4l2.65 5.37 5.93.86-4.29 4.18 1.01 5.9L12 16.93l-5.3 2.78 1.01-5.9-4.29-4.18 5.93-.86z"/>',
    "settings": (
        '<circle cx="12" cy="12" r="3"/>'
        '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1.08-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>'
    ),
    "light_mode": (
        '<circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2.5v2M12 19.5v2M4.4 4.4l1.4 1.4M18.2 18.2l1.4 1.4M2.5 12h2M19.5 12h2M4.4 19.6l1.4-1.4M18.2 5.8l1.4-1.4"/>'
    ),
    "swap_horiz": '<path d="M3.5 8.5h13M13 5l3.5 3.5L13 12"/><path d="M20.5 15.5h-13M11 12l-3.5 3.5L11 19"/>',
    "sync_alt": '<path d="M6.5 4.5l-3 3 3 3"/><path d="M3.5 7.5h11a4.5 4.5 0 0 1 0 9h-1"/><path d="M17.5 19.5l3-3-3-3"/><path d="M20.5 16.5h-6"/>',
    "sync": (
        '<path d="M20.5 12a8.5 8.5 0 0 1-14.4 6.1L3.5 15.6"/>'
        '<path d="M3.5 12a8.5 8.5 0 0 1 14.4-6.1l2.6 2.5"/>'
        '<path d="M3.5 20.5v-4.9h4.9M20.5 3.5v4.9h-4.9"/>'
    ),
    "refresh": (
        '<path d="M20.5 12a8.5 8.5 0 1 1-2.5-6l2.5 2.5"/>'
        '<path d="M20.5 3.5v5h-5"/>'
    ),
    "trending_up": '<path d="M3 17l6-6 4 4 7.5-7.5"/><path d="M15 7.5h5.5V13"/>',
    "show_chart": '<path d="M3 20V4"/><path d="M3 20h18"/><path d="M6.5 15.5l4-4.5 3.5 3 5.5-6.5"/>',
    "candlestick_chart": (
        '<path d="M7 4v3.5M7 16.5V20M17 4v2.5M17 15.5V20"/>'
        '<rect x="4.5" y="7.5" width="5" height="9" rx="1"/>'
        '<rect x="14.5" y="6.5" width="5" height="9" rx="1"/>'
    ),
    "monitoring": (
        '<rect x="2.5" y="4.5" width="19" height="13" rx="2"/>'
        '<path d="M7 20.5h10"/>'
        '<path d="M6 12h2.2l1.3-3 2.2 6 1.6-3H18"/>'
    ),
    "monitor_heart": (
        '<rect x="2.5" y="4.5" width="19" height="13" rx="2"/>'
        '<path d="M7 20.5h10"/>'
        '<path d="M6 12.5h2.5l1.4-3.2 2.2 6.4 1.6-3.2H18"/>'
    ),
    "sensors": (
        '<circle cx="12" cy="12" r="2"/>'
        '<path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7"/>'
        '<path d="M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8"/>'
    ),
    "radar": (
        '<circle cx="12" cy="12" r="8.5"/>'
        '<circle cx="12" cy="12" r="4.5"/>'
        '<circle cx="12" cy="12" r="1"/>'
        '<path d="M12 12l6-6"/>'
    ),
    "add": '<path d="M12 5v14M5 12h14"/>',
    "expand_more": '<path d="M6 9.5l6 6 6-6"/>',
    "expand_circle_down": '<circle cx="12" cy="12" r="8.5"/><path d="M8.5 10.5l3.5 3.5 3.5-3.5"/>',
    "chevron_right": '<path d="M9.5 6l6 6-6 6"/>',
    "chevron_left": '<path d="M14.5 6l-6 6 6 6"/>',
    "download": '<path d="M12 3.5v11"/><path d="M7.5 10.5l4.5 4.5 4.5-4.5"/><path d="M4 19.5h16"/>',
    "cloud_upload": (
        '<path d="M7 17.5h10a4 4 0 0 0 .6-7.96 5.5 5.5 0 0 0-10.66-1.2A4.2 4.2 0 0 0 7 17.5z"/>'
        '<path d="M12 20v-7"/><path d="M9.5 15.5L12 13l2.5 2.5"/>'
    ),
    "tune": (
        '<path d="M4 7h9M17 7h3M4 12h3M11 12h9M4 17h9M17 17h3"/>'
        '<circle cx="15" cy="7" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="15" cy="17" r="2"/>'
    ),
    "filter_list": '<path d="M4 6.5h16M7 12h10M10 17.5h4"/>',
    "reorder": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "table_view": (
        '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/>'
        '<path d="M3.5 9.5h17M9.5 9.5v10"/>'
    ),
    "verified_user": (
        '<path d="M12 3l7 2.8v6c0 4.3-2.9 7.6-7 9.2-4.1-1.6-7-4.9-7-9.2v-6z"/>'
        '<path d="M9 12l2.2 2.2L15.5 10"/>'
    ),
    "check_circle": '<circle cx="12" cy="12" r="8.5"/><path d="M8.2 12.2l2.6 2.6 5-5.2"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5"/><path d="M12 7.8v.4"/>',
    "history": (
        '<path d="M3.6 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5"/>'
        '<path d="M3.5 4v4.5H8"/>'
        '<path d="M12 7.5V12l3.2 2"/>'
    ),
    "restart_alt": (
        '<path d="M20.5 12a8.5 8.5 0 1 1-2.5-6l2.5 2.5"/>'
        '<path d="M20.5 3.5v5h-5"/>'
    ),
    "settings_backup_restore": (
        '<path d="M3.6 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5"/>'
        '<path d="M3.5 4v4.5H8"/>'
        '<path d="M12 8.5v4l2.8 1.7"/>'
    ),
    "progress_activity": (
        '<path d="M12 3.5a8.5 8.5 0 1 1-6 2.5"/>'
    ),
    "cleaning_services": (
        '<path d="M9 3.5l3.2 6.3-4.6 2.4L4.4 5.9z"/>'
        '<path d="M11.4 12.2l6.2 6.2a1.6 1.6 0 0 1-2.3 2.3l-6.2-6.2"/>'
        '<path d="M8 20.5h6"/>'
    ),
    "calendar_today": (
        '<rect x="3.5" y="5.5" width="17" height="15" rx="2"/>'
        '<path d="M3.5 10.5h17M8 3.5v4M16 3.5v4"/>'
    ),
}

SPAN_RE = re.compile(
    r'<span\s+class="material-symbols-outlined(?P<cls>[^"]*)"[^>]*>\s*(?P<name>[a-z_]*)\s*</span>'
)
SIZE_RE = re.compile(r"text-\[(\d+)px\]")
FONT_LINK_RE = re.compile(
    r'<link[^>]*href="https://fonts\.googleapis\.com/css2\?family=Material\+Symbols[^"]*"[^>]*/>'
)
# 有的屏把 Inter 和 Material Symbols 写在同一个 css2 URL 里，只能摘掉图标那一段
MERGED_FONT_RE = re.compile(
    r'(<link[^>]*href="https://fonts\.googleapis\.com/css2\?family=Inter[^"]*?)'
    r'&amp;family=Material\+Symbols[^"]*("[^>]*/>)'
)
# 图标全部换掉后，这条字体规则就成了死代码，一并清掉
FONT_CSS_RE = re.compile(
    r"\.material-symbols-outlined\{[^}]*\}"
)


def build_svg(cls: str, name: str) -> str:
    size = SIZE_RE.search(cls)
    px = size.group(1) if size else "18"
    body = ICONS[name]
    # 保留原有 class（颜色/边距/定位/动画都靠它），只补一个 shrink-0 防止被压扁
    kept = (cls + " shrink-0").strip()
    return (
        f'<svg class="{kept}" viewBox="0 0 24 24" width="{px}" height="{px}" '
        f'fill="none" stroke="currentColor" stroke-width="1.5" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{body}</svg>'
    )


def convert(html: str) -> tuple[str, list[str]]:
    unknown: list[str] = []

    def repl(m: re.Match[str]) -> str:
        name = m.group("name")
        if not name:
            return m.group(0)
        if name not in ICONS:
            unknown.append(name)
            return m.group(0)
        return build_svg(m.group("cls"), name)

    out = SPAN_RE.sub(repl, html)
    out = MERGED_FONT_RE.sub(r"\1\2", out)
    out = FONT_LINK_RE.sub("", out)
    out = FONT_CSS_RE.sub("", out)
    return out, unknown


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只报告，不写文件")
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args()

    rc = 0
    for path in args.paths:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        # 即使没有字体图标 span，也可能残留 css2 的 <link>，所以一律跑一遍清理
        out, unknown = convert(src)
        left = out.count("material-symbols-outlined") + out.count("Material+Symbols")
        converted = src.count("material-symbols-outlined") - left
        status = "ok" if not unknown and not left else "WARN"
        if status == "WARN":
            rc = 1
        note = f"转换 {converted} 处" if converted else "无需转换"
        print(f"  {status:4}  {os.path.basename(path):28} {note}  残留={left} 未知={sorted(set(unknown))}")
        if not args.check and out != src:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(out)
    return rc


if __name__ == "__main__":
    sys.exit(main())
