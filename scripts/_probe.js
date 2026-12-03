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
  const textLeaf = (el) => {
    for (const c of el.children) {
      if (c.tagName === 'SVG' || c.tagName === 'IMG' || c.tagName === 'INPUT') continue;
      if (c.tagName === 'SPAN' || c.tagName === 'B' || c.tagName === 'I' || c.tagName === 'STRONG' || c.tagName === 'EM') continue;
      return false;
    }
    return true;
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
      add('wrap', el, `${t.length} 字折成 ${rows.length} 行，最宽行 ${maxRowW.toFixed(0)}px（字号 ${fs}px）`, t);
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

  // ---- 4. 文字贴边：与最近的「有视觉边界」的祖先比较（border box）
  const hasSurface = (el) => {
    const cs = getComputedStyle(el);
    const bw = (parseFloat(cs.borderLeftWidth) || 0) + (parseFloat(cs.borderTopWidth) || 0);
    const bg = cs.backgroundColor;
    const transparent = bg === 'rgba(0, 0, 0, 0)' || bg === 'transparent';
    return bw > 0 || !transparent || cs.boxShadow !== 'none';
  };
  for (const [el, t] of leaves) {
    if (t.length < 1) continue;
    let p = el.parentElement;
    let depth = 0;
    while (p && depth < 6 && !hasSurface(p)) { p = p.parentElement; depth++; }
    if (!p || depth >= 6) continue;
    const pcs = getComputedStyle(p);
    const pr = p.getBoundingClientRect();
    const er = el.getBoundingClientRect();
    if (pr.width < 12 || pr.height < 12) continue;
    const bl = parseFloat(pcs.borderLeftWidth) || 0;
    const br = parseFloat(pcs.borderRightWidth) || 0;
    const bt = parseFloat(pcs.borderTopWidth) || 0;
    const bb = parseFloat(pcs.borderBottomWidth) || 0;
    const gapL = er.left - (pr.left + bl);
    const gapR = (pr.right - br) - er.right;
    const gapT = er.top - (pr.top + bt);
    const gapB = (pr.bottom - bb) - er.bottom;
    if (gapL < -2 || gapR < -2 || gapT < -2 || gapB < -2) {
      add('edge-bleed', el, `溢出容器 左${gapL.toFixed(1)} 右${gapR.toFixed(1)} 上${gapT.toFixed(1)} 下${gapB.toFixed(1)}`, t);
    } else if (gapL < 3 || gapR < 3 || gapT < 2 || gapB < 2) {
      add('edge-tight', el, `紧贴容器边 左${gapL.toFixed(1)} 右${gapR.toFixed(1)} 上${gapT.toFixed(1)} 下${gapB.toFixed(1)}`, t);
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
  document.querySelectorAll('button, a, [role="button"], [class*="rounded-full"], [class*="rounded-lg"]').forEach((el) => {
    if (!vis(el)) return;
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
