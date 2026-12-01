"""决策闸门可视化：把 ``decision["trace"]`` 画成一条可读的流程链。

数据本来就是现成的（每个节点有 node / name / passed / detail），这里只做两件事：

1. 把「通过了哪些闸门、在哪一步被拦下」画成 Sankey，颜色区分通过/拦截；
2. 悬浮显示该节点的具体依据，避免只看到结论。

纯函数、不依赖 Streamlit，单测可以直接断言图的数据结构。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import plotly.graph_objects as go

PASS_COLOR = "rgba(46,125,50,0.88)"
FAIL_COLOR = "rgba(198,40,40,0.92)"
LINK_PASS = "rgba(120,140,150,0.28)"
LINK_FAIL = "rgba(198,40,40,0.35)"


def _wrap(text: str, width: int = 18) -> str:
    text = str(text or "").strip()
    if len(text) <= width:
        return text
    return "<br>".join(text[i:i + width] for i in range(0, len(text), width))


def build_gate_figure(
    trace: Optional[List[Dict[str, Any]]],
    title: str = "决策闸门链",
    height: Optional[int] = None,
) -> go.Figure:
    """``trace`` 为 ``ai_diagnosis.decide()`` 返回的 gate_trace。"""
    steps = [t for t in (trace or []) if isinstance(t, dict)]
    if not steps:
        fig = go.Figure()
        fig.add_annotation(text="本次没有闸门记录", showarrow=False,
                           font={"size": 13, "color": "#78909c"})
        fig.update_layout(height=160, margin={"l": 10, "r": 10, "t": 30, "b": 10},
                          title={"text": title, "font": {"size": 14}})
        return fig

    labels: List[str] = []
    colors: List[str] = []
    custom: List[str] = []
    for t in steps:
        node = str(t.get("node") or "")
        name = str(t.get("name") or "")
        labels.append(_wrap(f"{node}｜{name}" if name else node))
        colors.append(PASS_COLOR if t.get("passed") else FAIL_COLOR)
        custom.append(f"<b>{node} {name}</b><br>{t.get('detail', '')}")

    n = len(steps)
    sources = list(range(n - 1))
    targets = list(range(1, n))
    values = [1] * (n - 1)
    link_colors = [
        LINK_PASS if steps[i + 1].get("passed") else LINK_FAIL for i in range(n - 1)
    ]

    # 首节点前加一个「开始」节点，让图有明确的入口
    labels = ["开始"] + labels
    colors = ["rgba(84,110,122,0.9)"] + colors
    custom = ["本轮分析入口"] + custom
    sources = [0] + [s + 1 for s in sources]
    targets = [1] + [t + 1 for t in targets]
    values = [1] + values
    link_colors = [LINK_PASS] + link_colors

    fig = go.Figure(go.Sankey(
        arrangement="snap",
        node={
            "label": labels,
            "color": colors,
            "customdata": custom,
            "hovertemplate": "%{customdata}<extra></extra>",
            "pad": 16,
            "thickness": 20,
            "line": {"color": "rgba(255,255,255,0.4)", "width": 0.5},
        },
        link={
            "source": sources,
            "target": targets,
            "value": values,
            "color": link_colors,
            "hovertemplate": "走向：%{target.label}<extra></extra>",
        },
    ))
    last = steps[-1]
    status = "通过" if last.get("passed") else "拦截"
    fig.update_layout(
        title={"text": f"{title} · 终态：{status}（{last.get('node')}）",
               "font": {"size": 14}},
        font={"size": 11},
        height=height or max(300, 96 + 42 * len(labels)),
        margin={"l": 12, "r": 12, "t": 48, "b": 12},
        paper_bgcolor="rgba(0,0,0,0)",
    )
    return fig
