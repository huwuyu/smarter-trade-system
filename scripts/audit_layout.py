#!/usr/bin/env python3
"""排版审计：用 CDP 在多个视口下量真实 DOM 几何，找窄列竖排、折行、裁切、重叠、贴边、横向滚动。

和 scripts/check_layout.py 的区别：那个只查「折行 + 右边界裁切」两件事，靠
`--dump-dom` + 改 title 回传，能力受限于 DOM 快照。这个脚本走 DevTools Protocol，
可以：

- 多视口（1180 / 1280 / 1366 / 1440 / 1512）批量扫，不用一屏一进程；
- 量 Range 的真实行盒，区分「设计上两行」和「被挤成两行」；
- 查 CJK 竖排（一字一行）、日期被拆断、按钮内换行；
- 查元素级横向溢出（scrollWidth > clientWidth）与文字贴边；
- 查同级元素的几何重叠；
- 顺带截每个视口的图，供人眼复核。

用法：
    python3 scripts/audit_layout.py                     # 全部画布 × 全部视口
    python3 scripts/audit_layout.py 08b-交易记录 09-*   # 按名字筛
    python3 scripts/audit_layout.py --viewport 1280     # 只跑一个视口
    python3 scripts/audit_layout.py --shots             # 顺便存截图
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import subprocess
import sys
import time
import urllib.request

try:
    import websockets
except ImportError:  # pragma: no cover
    print("需要 websockets：.venv/bin/pip install websockets", file=sys.stderr)
    raise SystemExit(2)

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_DIR = os.path.join(ROOT, "design", "stitch", "html")
OUT_DIR = os.path.join(ROOT, ".cache", "layout-audit")
SHOT_DIR = os.path.join(OUT_DIR, "shots")
PROFILE = os.path.join(ROOT, ".cache", "chrome-audit")

VIEWPORTS = (1180, 1280, 1366, 1440, 1512)

# ---------------------------------------------------------------- 页面内探针

PROBE_JS = r"""
(() => {
  const issues = [];
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  const sel = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    const cls = (typeof el.className === 'string' ? el.className : '').trim();
    if (cls) s += '.' + cls.split(/\s+/).slice(0, 4).join('.');
    return s;
  };
  const vis = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0.5 && r.height > 0.5;
  };
  const add = (kind, el, detail, text) => {
    const r = el.getBoundingClientRect();
    issues.push({
      kind, sel: sel(el),
      text: (text !== undefined ? text : (el.textContent || '')).trim().replace(/\s+/g, ' ').slice(0, 40),
      detail,
      x: Math.round(r.left), y: Math.round(r.top),
      w: Math.round(r.width), h: Math.round(r.height),
    });
  };

  // 只取「纯文本叶子」：没有子元素，或子元素全是行内文本
  // 「文字叶子」= 自身直接持有文本节点，且没有块级/布局子元素。
  // 注意：flex-col 容器里塞两个 span 是「两行设计」（股票名 + 代码），不能当一个文本量。
  const textLeaf = (el) => {
    const hasOwnText = [...el.childNodes].some((n) => n.nodeType === 3 && n.nodeValue.trim());
    const cs = getComputedStyle(el);
    const layout = cs.display === 'flex' || cs.display === 'grid' || cs.display === 'inline-flex';
    if (layout) return false;
    for (const c of el.children) {
      if (c.tagName === 'SVG' || c.tagName === 'IMG' || c.tagName === 'INPUT') continue;
      const ccs = getComputedStyle(c);
      const inline = ccs.display === 'inline' || ccs.display === 'inline-block';
      // 行内 span 可以合并；但如果父容器是块级且 span 是块级，就分开看
      if (inline) continue;
      return false;
    }
    return hasOwnText || el.children.length === 0;
  };

  const leaves = [];
  document.querySelectorAll('body *').forEach((el) => {
    if (!vis(el) || !textLeaf(el)) return;
    const t = (el.textContent || '').trim();
    if (t) leaves.push([el, t]);
  });

  // 文本节点的真实行盒（忽略 SVG/图标产生的 rect）
  const textLineRects = (el) => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const rects = [];
    let n;
    while ((n = walker.nextNode())) {
      if (!n.nodeValue.trim()) continue;
      const r = document.createRange();
      r.selectNodeContents(n);
      for (const rc of r.getClientRects()) {
        if (rc.width > 0.5 && rc.height > 0.5) rects.push(rc);
      }
    }
    // 按 top 聚类成行
    const rows = [];
    for (const rc of rects.sort((a, b) => a.top - b.top)) {
      const hit = rows.find((row) => Math.abs(row.top - rc.top) < rc.height * 0.6);
      if (hit) { hit.top = Math.min(hit.top, rc.top); hit.right = Math.max(hit.right, rc.right); hit.left = Math.min(hit.left, rc.left); }
      else rows.push({ top: rc.top, left: rc.left, right: rc.right });
    }
    return rows;
  };

  // ---- 0. 全局横向滚动
  const de = document.documentElement;
  if (de.scrollWidth > vw + 1) {
    issues.push({ kind: 'hscroll', sel: 'html', text: '', detail: `文档 ${de.scrollWidth}px > 视口 ${vw}px（多 ${de.scrollWidth - vw}px）`, x: 0, y: 0, w: de.scrollWidth, h: 0 });
  }

  // ---- 1. 文字行盒：折行 / 竖排 / 日期拆断
  const DATE_RE = /(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})|(\d{1,2}:\d{2}(:\d{2})?)|(\d{4}年\d{1,2}月)/;
  const ALLOW_TWO_LINE = /^\d{6}(\.(SH|SZ|BJ))?$/;
  const AMOUNT_RE = /^[+\-−]?[¥￥]?[\d,]+(\.\d+)?%?$/;

  for (const [el, t] of leaves) {
    if (t.length > 30) continue;
    const cs = getComputedStyle(el);
    if (cs.whiteSpace === 'nowrap' || cs.whiteSpace === 'pre') continue;
    const rows = textLineRects(el);
    if (rows.length < 2) continue;
    if (ALLOW_TWO_LINE.test(t)) continue;

    const fs = parseFloat(cs.fontSize) || 12;
    const maxRowW = Math.max(...rows.map((r) => r.right - r.left));
    const charsPerRow = t.length / rows.length;
    const hasCJK = /[\u4e00-\u9fa5]/.test(t);

    if (hasCJK && rows.length >= 3 && maxRowW < fs * 2.0) {
      add('vertical', el, `${t.length} 字被压成 ${rows.length} 行，最宽行仅 ${maxRowW.toFixed(0)}px（字号 ${fs}px）`, t);
    } else if (DATE_RE.test(t)) {
      add('date-break', el, `日期「${t}」被拆成 ${rows.length} 行`, t);
    } else if (AMOUNT_RE.test(t)) {
      add('amount-break', el, `金额「${t}」被拆成 ${rows.length} 行`, t);
    } else {
      // 说明性长句折行是正常的；只有「短词被折」才算问题
      const sev = (hasCJK && t.length <= 12) ? 'wrap' : 'wrap-long';
      add(sev, el, `${t.length} 字折成 ${rows.length} 行，最宽行 ${maxRowW.toFixed(0)}px（字号 ${fs}px）`, t);
    }
  }

  // ---- 2. 裁切（overflow:hidden 且内容更大）
  document.querySelectorAll('body *').forEach((el) => {
    if (!vis(el)) return;
    const cs = getComputedStyle(el);
    const isScrollX = cs.overflowX === 'auto' || cs.overflowX === 'scroll';
    const isScrollY = cs.overflowY === 'auto' || cs.overflowY === 'scroll';
    if (isScrollX && el.scrollWidth > el.clientWidth + 1) {
      add('inner-scroll-x', el, `可横向滚动：内容 ${el.scrollWidth}px / 可见 ${el.clientWidth}px`);
    }
    if ((cs.overflowX === 'hidden' || cs.overflowX === 'clip') && el.scrollWidth > el.clientWidth + 2) {
      add('clip-x', el, `内容 ${el.scrollWidth}px 被 ${el.clientWidth}px 裁掉 ${el.scrollWidth - el.clientWidth}px`);
    }
    if ((cs.overflowY === 'hidden' || cs.overflowY === 'clip') && el.scrollHeight > el.clientHeight + 2) {
      add('clip-y', el, `内容 ${el.scrollHeight}px 被 ${el.clientHeight}px 裁掉 ${el.scrollHeight - el.clientHeight}px`);
    }
    if (cs.textOverflow === 'ellipsis' && el.children.length === 0 && el.scrollWidth > el.clientWidth + 1) {
      add('ellipsis', el, `文字被省略号截断（${el.scrollWidth} > ${el.clientWidth}）`);
    }
  });

  // ---- 3. 越界
  for (const [el, t] of leaves) {
    const r = el.getBoundingClientRect();
    if (r.right > vw + 1.5) add('offscreen-right', el, `右边界 ${r.right.toFixed(0)} > 视口 ${vw}`, t);
    if (r.left < -1.5) add('offscreen-left', el, `左边界 ${r.left.toFixed(0)} < 0`, t);
  }

  // ---- 4. 文字贴边：只看「卡片类」容器（有背景/描边 + 圆角），量其内部文字到内边距的最小距离
  const CARD_SKIP = new Set(['TD', 'TH', 'TR', 'TBODY', 'THEAD', 'TABLE', 'LI', 'A', 'SPAN', 'B', 'I', 'STRONG', 'EM']);
  const cards = [];
  document.querySelectorAll('body *').forEach((el) => {
    if (!vis(el) || CARD_SKIP.has(el.tagName)) return;
    const cs = getComputedStyle(el);
    const radius = parseFloat(cs.borderTopLeftRadius) || 0;
    const hasBg = cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent';
    const hasBorder = (parseFloat(cs.borderTopWidth) || 0) > 0;
    const hasShadow = cs.boxShadow !== 'none';
    if (radius < 4 || !(hasBg || hasBorder || hasShadow)) return;
    cards.push([el, cs]);
  });
  for (const [el, cs] of cards) {
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 30) continue;
    const bl = parseFloat(cs.borderLeftWidth) || 0;
    const br = parseFloat(cs.borderRightWidth) || 0;
    const bt = parseFloat(cs.borderTopWidth) || 0;
    const bb = parseFloat(cs.borderBottomWidth) || 0;
    const inner = { left: r.left + bl, right: r.right - br, top: r.top + bt, bottom: r.bottom - bb };
    // 该卡片自己的文字（不含嵌套卡片）
    let minL = Infinity, minR = Infinity, minT = Infinity, minB = Infinity;
    let sample = '';
    const walk = (node) => {
      for (const c of node.children) {
        if (!vis(c)) continue;
        const ccs = getComputedStyle(c);
        if (parseFloat(ccs.borderTopLeftRadius) >= 4 && ccs.backgroundColor !== 'rgba(0, 0, 0, 0)') continue; // 嵌套卡片
        const leaf = c.children.length === 0;
        if (leaf) {
          const t = (c.textContent || '').trim();
          if (!t) continue;
          // 用 Range 量文字自身盒，避开单元格 padding
          const rg = document.createRange();
          rg.selectNodeContents(c);
          const cr = rg.getBoundingClientRect();
          if (cr.width < 1 || cr.height < 1) continue;
          const dl = cr.left - inner.left, dr = inner.right - cr.right;
          const dt = cr.top - inner.top, db = inner.bottom - cr.bottom;
          if (dl < minL) { minL = dl; sample = t.slice(0, 14); }
          if (dr < minR) minR = dr;
          if (dt < minT) minT = dt;
          if (db < minB) minB = db;
        } else {
          walk(c);
        }
      }
    };
    walk(el);
    if (!isFinite(minL)) continue;
    if (minL < -3 || minR < -3 || minT < -3 || minB < -3) {
      add('edge-bleed', el, `内部文字溢出卡片 左${minL.toFixed(1)} 右${minR.toFixed(1)} 上${minT.toFixed(1)} 下${minB.toFixed(1)}`, sample);
    } else if (Math.min(minL, minR) < 2 || Math.min(minT, minB) < 1.5) {
      add('edge-tight', el, `内部文字贴卡片边 左${minL.toFixed(1)} 右${minR.toFixed(1)} 上${minT.toFixed(1)} 下${minB.toFixed(1)}`, sample);
    }
  }

  // ---- 5. 重叠（文本叶子两两比，同一水平带）
  const boxes = leaves.map(([el, t]) => [el, t, el.getBoundingClientRect()]).filter(([, , r]) => r.width >= 4 && r.height >= 4);
  const seenOverlap = new Set();
  for (let i = 0; i < boxes.length; i++) {
    const [a, ta, ra] = boxes[i];
    for (let j = i + 1; j < boxes.length; j++) {
      const [b, tb, rb] = boxes[j];
      if (a.contains(b) || b.contains(a)) continue;
      if (Math.abs((ra.top + ra.height / 2) - (rb.top + rb.height / 2)) > Math.min(ra.height, rb.height) / 2) continue;
      const ox = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
      const oy = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
      if (ox > 2 && oy > 2) {
        const k = ta.slice(0, 10) + '|' + tb.slice(0, 10);
        if (seenOverlap.has(k)) continue;
        seenOverlap.add(k);
        add('overlap', a, `与「${tb.slice(0, 16)}」重叠 ${ox.toFixed(0)}×${oy.toFixed(0)}px`, ta);
      }
    }
  }

  // ---- 6. 按钮 / chip / 徽标：文字换行、被压扁
  document.querySelectorAll('button, a[role="button"], [role="button"], [role="tab"], [role="switch"], button *').forEach((el) => {
    if (!vis(el)) return;
    if (el.closest('[role="button"]') && el !== el.closest('[role="button"]')) return;
    if (el.tagName === 'BUTTON' || el.tagName === 'A') { /* ok */ }
    else if (!el.closest('button, a')) return;
    const t = (el.innerText || '').trim();
    if (!t || t.length > 28) return;
    const rows = textLineRects(el);
    if (rows.length > 1) {
      const cs = getComputedStyle(el);
      const fs = parseFloat(cs.fontSize) || 12;
      const maxW = Math.max(...rows.map((r) => r.right - r.left));
      if (/[\u4e00-\u9fa5]/.test(t) && rows.length >= 3 && maxW < fs * 2) {
        add('chip-vertical', el, `「${t}」竖排 ${rows.length} 行`, t);
      } else {
        add('btn-wrap', el, `「${t}」在控件内折成 ${rows.length} 行`, t);
      }
    }
  });

  // ---- 7. 表格
  document.querySelectorAll('table').forEach((tbl) => {
    if (!vis(tbl)) return;
    if (tbl.scrollWidth > tbl.clientWidth + 1) {
      add('table-overflow', tbl, `表格 ${tbl.scrollWidth}px > 容器 ${tbl.clientWidth}px`);
    }
    const ths = [...tbl.querySelectorAll('thead th')];
    ths.forEach((th) => {
      const t = (th.innerText || '').trim();
      if (!t) return;
      const rows = textLineRects(th);
      if (rows.length > 1) add('th-wrap', th, `表头「${t}」折成 ${rows.length} 行`, t);
      const r = th.getBoundingClientRect();
      const cs = getComputedStyle(th);
      const padL = parseFloat(cs.paddingLeft) || 0;
      const padR = parseFloat(cs.paddingRight) || 0;
      const inner = r.width - padL - padR;
      if (inner < 30 && t.length >= 2) add('th-narrow', th, `表头「${t}」可用宽仅 ${inner.toFixed(0)}px`, t);
    });

    // 数字列：等宽 + 对齐一致性
    const numCells = [...tbl.querySelectorAll('tbody td, tbody th')].filter((td) => {
      const t = (td.innerText || '').trim();
      return AMOUNT_RE.test(t) || /^[+\-−]?[\d,]+(\.\d+)?$/.test(t);
    });
    const noTnum = numCells.filter((td) => {
      const cs = getComputedStyle(td);
      return cs.fontVariantNumeric.indexOf('tabular-nums') < 0 && cs.fontFeatureSettings.indexOf('tnum') < 0;
    });
    if (numCells.length >= 3 && noTnum.length) {
      add('num-align', tbl, `${noTnum.length}/${numCells.length} 个数字单元格未开 tabular-nums`, (noTnum[0].innerText || '').trim());
    }
    // 同一列里的数字对齐是否一致
    const cols = new Map();
    [...tbl.querySelectorAll('tbody tr')].forEach((tr) => {
      [...tr.children].forEach((td, ci) => {
        const t = (td.innerText || '').trim();
        if (!AMOUNT_RE.test(t) && !/^[+\-−]?[\d,]+(\.\d+)?$/.test(t)) return;
        if (!cols.has(ci)) cols.set(ci, new Set());
        cols.get(ci).add(getComputedStyle(td).textAlign);
      });
    });
    cols.forEach((aligns, ci) => {
      if (aligns.size > 1) add('num-align-mixed', tbl, `第 ${ci + 1} 列数字对齐方式不一致：${[...aligns].join('/')}`);
    });

    // 单元格内容溢出
    tbl.querySelectorAll('td, th').forEach((td) => {
      if (!vis(td)) return;
      const t = (td.innerText || '').trim();
      if (!t) return;
      if (td.scrollWidth > td.clientWidth + 2) {
        add('td-overflow', td, `「${t.slice(0, 14)}」${td.scrollWidth} > ${td.clientWidth}`, t);
      }
    });
  });

  // ---- 8. 弹窗 / 抽屉 / 浮层
  const hasSurface = (el) => {
    const cs = getComputedStyle(el);
    const bw = (parseFloat(cs.borderLeftWidth) || 0) + (parseFloat(cs.borderTopWidth) || 0);
    const bg = cs.backgroundColor;
    const transparent = bg === 'rgba(0, 0, 0, 0)' || bg === 'transparent';
    return bw > 0 || !transparent || cs.boxShadow !== 'none';
  };
  const surfaces = [...document.querySelectorAll('*')].filter((el) => {
    if (!vis(el)) return false;
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' && cs.position !== 'absolute') return false;
    const r = el.getBoundingClientRect();
    if (r.width < 120 || r.height < 120) return false;
    return hasSurface(el);
  });
  surfaces.forEach((el) => {
    const r = el.getBoundingClientRect();
    if (r.right > vw + 1) add('dialog-offscreen', el, `右边界 ${r.right.toFixed(0)} > 视口 ${vw}`);
    if (r.top < -1) add('dialog-top-clip', el, `顶部 ${r.top.toFixed(0)} < 0`);
    if (r.bottom > vh + 1) add('dialog-bottom-clip', el, `底部 ${r.bottom.toFixed(0)} > 视口高 ${vh}（超出 ${(r.bottom - vh).toFixed(0)}px）`);
    el.querySelectorAll('*').forEach((c) => {
      if (!vis(c)) return;
      const ccs = getComputedStyle(c);
      if ((ccs.overflowY === 'auto' || ccs.overflowY === 'scroll') && c.scrollHeight > c.clientHeight + 2) {
        add('dialog-inner-scroll', c, `浮层内部滚动 ${c.scrollHeight} > ${c.clientHeight}`);
      }
    });
  });

  // ---- 9. 金额字号被缩
  document.querySelectorAll('.autofit').forEach((el) => {
    if (!vis(el)) return;
    const fs = parseFloat(getComputedStyle(el).fontSize);
    const base = parseFloat(el.dataset.baseFs || 0);
    if (base && fs < base - 0.5) {
      add('autofit-shrink', el, `字号 ${fs.toFixed(1)}px（基准 ${base}px，缩 ${(base - fs).toFixed(1)}px）`);
    }
  });

  // ---- 10. 行高异常：行高/字号 < 1.15 或 > 2.4
  for (const [el, t] of leaves) {
    if (t.length < 4) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'inline') continue;
    if (cs.whiteSpace === 'nowrap' || cs.whiteSpace === 'pre') continue;  // 单行金额 leading-none 是设计意图
    if (textLineRects(el).length < 2) continue;                            // 只有多行才谈行高
    const fs = parseFloat(cs.fontSize) || 0;
    const lh = parseFloat(cs.lineHeight);
    if (!fs || !lh || cs.lineHeight === 'normal') continue;
    const ratio = lh / fs;
    if (ratio < 1.05) add('lineheight-tight', el, `行高 ${lh}px / 字号 ${fs}px = ${ratio.toFixed(2)}，可能叠字`, t);
    if (ratio > 2.4) add('lineheight-loose', el, `行高 ${lh}px / 字号 ${fs}px = ${ratio.toFixed(2)}`, t);
  }

  // ---- 11. 同行元素基线不齐（同一 flex 行内，文字 top 差异 > 3px）
  document.querySelectorAll('[class*="flex"]').forEach((row) => {
    if (!vis(row)) return;
    const rcs = getComputedStyle(row);
    if (rcs.flexDirection !== 'row') return;                     // 竖排堆叠不是基线问题
    if (rcs.alignItems === 'baseline' || rcs.alignItems === 'flex-start') return;  // 有意为之
    const kids = [...row.children].filter((c) => vis(c) && !c.querySelector('svg,img'));
    if (kids.length < 2 || kids.length > 10) return;
    const rects = kids.map((k) => k.getBoundingClientRect());
    if (rects.some((r) => r.height > 60)) return;
    const centers = rects.map((r) => r.top + r.height / 2);
    const spread = Math.max(...centers) - Math.min(...centers);
    if (spread > 3) {
      add('baseline-misalign', row, `同一行内 ${kids.length} 个子元素中线最大偏差 ${spread.toFixed(1)}px`);
    }
  });

  // 去重
  const seen = new Set();
  const out = [];
  for (const i of issues) {
    const k = i.kind + '|' + i.sel + '|' + i.text;
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(i);
  }
  return {
    viewport: { w: vw, h: vh },
    docScrollWidth: de.scrollWidth,
    docClientWidth: de.clientWidth,
    issues: out,
  };
})()
"""


# ---------------------------------------------------------------- CDP 客户端

class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.id = 0
        self.pending = {}

    async def send(self, method, params=None, timeout=30):
        self.id += 1
        mid = self.id
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        t0 = time.time()
        while time.time() - t0 < timeout:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=timeout)
            msg = json.loads(raw)
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(method)


async def wait_for_target(port, timeout=25):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as f:
                tabs = json.load(f)
            for t in tabs:
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        await asyncio.sleep(0.25)
    raise TimeoutError("Chrome 没起来")


async def measure(cdp, url, width, height, shot_path=None, settle=2600):
    await cdp.send("Emulation.setDeviceMetricsOverride", {
        "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False,
    })
    await cdp.send("Page.navigate", {"url": url})
    # 等 load + 字体 + Tailwind CDN 注入的样式生效
    await asyncio.sleep(settle / 1000.0)
    # 再等一帧，确保 autofit 之类的脚本跑完
    await asyncio.sleep(0.35)
    res = await cdp.send("Runtime.evaluate", {
        "expression": PROBE_JS, "returnByValue": True, "awaitPromise": False,
    })
    if res.get("exceptionDetails"):
        ed = res["exceptionDetails"]
        msg = (ed.get("exception") or {}).get("description") or ed.get("text")
        raise RuntimeError(f"probe 抛错: {msg}")
    data = res.get("result", {}).get("value") or {}
    if shot_path:
        try:
            shot = await cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
            import base64
            with open(shot_path, "wb") as f:
                f.write(base64.b64decode(shot["data"]))
        except Exception as e:
            data.setdefault("shotError", str(e))
    return data


async def run(files, viewports, do_shots, height):
    port = 9333
    subprocess.run(["pkill", "-f", f"remote-debugging-port={port}"], capture_output=True)
    os.makedirs(PROFILE, exist_ok=True)
    os.makedirs(SHOT_DIR, exist_ok=True)
    proc = subprocess.Popen([
        CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
        "--hide-scrollbars", "--disable-lcd-text",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={PROFILE}",
        f"--window-size={max(viewports)},{height}",
        "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ws_url = await wait_for_target(port)
        async with websockets.connect(ws_url, max_size=80 * 1024 * 1024, ping_interval=None) as ws:
            cdp = CDP(ws)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            results = {}
            for path in files:
                name = os.path.basename(path).replace(".html", "")
                url = "file://" + os.path.abspath(path)
                per = {}
                for w in viewports:
                    shot = None
                    if do_shots:
                        shot = os.path.join(SHOT_DIR, f"{name}@{w}.png")
                    try:
                        per[w] = await measure(cdp, url, w, height, shot)
                    except Exception as e:
                        per[w] = {"error": str(e), "issues": []}
                    print(f"    {name} @{w}", flush=True)
                results[name] = per
            return results
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


# ---------------------------------------------------------------- 报告

SEVERITY = {
    "hscroll": 1, "offscreen-right": 1, "offscreen-left": 1,
    "vertical": 1, "date-break": 1, "overlap": 1, "btn-wrap": 1,
    "chip-vertical": 1, "amount-break": 1, "edge-bleed": 1,
    "lineheight-tight": 2, "inner-scroll-x": 2, "num-align-mixed": 3,
    "baseline-misalign": 3, "lineheight-loose": 4,
    "clip-x": 2, "clip-y": 2, "table-overflow": 2, "td-overflow": 2,
    "dialog-offscreen": 2, "dialog-bottom-clip": 2, "dialog-top-clip": 2,
    "inner-scroll": 2, "dialog-inner-scroll": 2,
    "wrap": 3, "wrap-long": 4, "th-wrap": 3, "th-narrow": 3, "ellipsis": 3,
    "edge-bleed": 3, "edge-tight": 4, "squeezed": 3,
    "btn-tall": 4, "num-align": 4, "autofit-shrink": 4,
}

LABEL = {
    "hscroll": "横向滚动", "offscreen-right": "超出右边界", "offscreen-left": "超出左边界",
    "vertical": "窄列竖排", "date-break": "日期被拆断", "overlap": "元素重叠",
    "btn-wrap": "按钮内换行", "clip-x": "横向裁切", "clip-y": "纵向裁切",
    "table-overflow": "表格溢出", "td-overflow": "单元格溢出",
    "dialog-offscreen": "弹窗越界", "dialog-bottom-clip": "弹窗底部截断",
    "dialog-top-clip": "弹窗顶部截断", "inner-scroll": "容器内滚动",
    "dialog-inner-scroll": "弹窗内滚动", "wrap": "文字折行", "th-wrap": "表头折行",
    "wrap-long": "长句折行", "th-narrow": "表头列过窄", "ellipsis": "省略号截断", "edge-bleed": "溢出父容器",
    "edge-tight": "文字贴边", "squeezed": "文字被压扁", "btn-tall": "按钮过高",
    "num-align": "数字未等宽对齐", "autofit-shrink": "金额字号被缩",
    "chip-vertical": "chip 竖排", "amount-break": "金额被拆断",
    "lineheight-tight": "行高过紧", "lineheight-loose": "行高过松",
    "inner-scroll-x": "容器内横向滚动", "num-align-mixed": "数字对齐不一致",
    "baseline-misalign": "同行基线不齐",
}


def report(results, viewports):
    total = 0
    lines = []
    for name, per in results.items():
        bad = []
        for w in viewports:
            d = per.get(w) or {}
            if d.get("error"):
                bad.append((w, 0, "error", {"detail": d["error"], "text": "", "sel": ""}))
                continue
            for i in d.get("issues", []):
                bad.append((w, SEVERITY.get(i["kind"], 5), i["kind"], i))
        if not bad:
            lines.append(f"  ok    {name}")
            continue
        total += len(bad)
        lines.append(f"  FAIL  {name}  ({len(bad)} 处)")
        for w, sev, kind, i in sorted(bad, key=lambda x: (x[1], x[0])):
            lines.append(
                f"        [{w}] P{sev} {LABEL.get(kind, kind):<8} {i.get('sel','')[:46]:<46} "
                f"{(i.get('text') or '')[:22]:<22} {i.get('detail','')}"
            )
    return "\n".join(lines), total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("wanted", nargs="*", help="按文件名筛")
    ap.add_argument("--viewport", type=int, action="append", help="只跑指定视口，可重复")
    ap.add_argument("--shots", action="store_true", help="顺便截图")
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--json", default=os.path.join(OUT_DIR, "audit.json"))
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(HTML_DIR, "*.html")))
    if args.wanted:
        files = [f for f in files if any(w in os.path.basename(f) for w in args.wanted)]
    if not files:
        print("没有匹配的画布", file=sys.stderr)
        return 2
    viewports = tuple(args.viewport) if args.viewport else VIEWPORTS

    os.makedirs(OUT_DIR, exist_ok=True)
    print(f"审计 {len(files)} 个画布 × {len(viewports)} 个视口 {viewports}")
    results = asyncio.run(run(files, viewports, args.shots, args.height))
    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    text, total = report(results, viewports)
    print()
    print(text)
    print()
    print(f"合计 {total} 处问题；明细写入 {os.path.relpath(args.json, ROOT)}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
