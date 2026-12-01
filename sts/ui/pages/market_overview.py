"""市场全景：一页看全「全球指数 / 大宗商品 / A 股行业板块」的涨跌。

布局自上而下：
1. 三张汇总卡（三类行情各自的涨跌家数、平均涨跌幅、领涨领跌）；
2. 全球指数：按地区分组的涨跌幅表（含背离式红绿条）；
3. 大宗商品：横向涨跌柱 + 明细表；
4. A 股行业：热力矩阵（颜色=涨跌幅）+ 领涨领跌 + 全量列表。

数据来自 :mod:`sts.data.global_market`，缓存与刷新交给 ``st.cache_data``。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence

import plotly.graph_objects as go
import streamlit as st

from sts.core.common import _safe_float
from sts.data.global_market import (
    COMMODITY_GROUPS,
    INDEX_GROUPS,
    board_breadth,
    load_commodities,
    load_indices,
    load_industry_boards,
)
from sts.ui import router
from sts.ui.styles import _metric_card

PROFIT = "#e5484d"
LOSS = "#16a34a"
NEUTRAL = "#94a3b8"


# ---------------------------------------------------------------------------
# 格式化
# ---------------------------------------------------------------------------
def _tone(value: Any) -> str:
    """指标卡用的 tone（``_metric_card`` 会拼成 ``tone-up``）。"""
    number = _safe_float(value)
    if number is None or number == 0:
        return "flat"
    return "up" if number > 0 else "down"


def _tcls(value: Any) -> str:
    """HTML 单元格用的红绿类名（``.tone-up`` / ``.tone-down`` 是全局样式）。"""
    return f"tone-{_tone(value)}"


def _pct_text(value: Any, digits: int = 2) -> str:
    number = _safe_float(value)
    return f"{number:+.{digits}f}%" if number is not None else "—"


def _price_text(value: Any, digits: int = 2) -> str:
    number = _safe_float(value)
    if number is None:
        return "—"
    return f"{number:,.{digits}f}"


def _signed(value: Any, digits: int = 2) -> str:
    number = _safe_float(value)
    return f"{number:+,.{digits}f}" if number is not None else "—"


def _bar(value: Any, scale: float) -> str:
    """背离式涨跌条：零轴在中间，向右红、向左绿。"""
    number = _safe_float(value)
    if number is None or scale <= 0:
        return ""
    width = min(abs(number) / scale, 1.0) * 50
    if number >= 0:
        style = f"left:50%;width:{width:.1f}%;background:{PROFIT}"
    else:
        style = f"right:50%;width:{width:.1f}%;background:{LOSS}"
    return f'<div class="mkt-bar"><span class="mkt-bar-in" style="{style}"></span></div>'


def _max_abs(rows: Sequence[Dict[str, Any]]) -> float:
    values = [abs(float(r["pct"])) for r in rows
              if _safe_float(r.get("pct")) is not None]
    return max(values + [0.5])


def _table(headers: Sequence[str], body: str, compact: bool = False) -> None:
    """渲染一张红绿涨跌表；``compact`` 用于窄列（去掉 780px 最小宽度）。"""
    head = "".join(f"<th>{h}</th>" for h in headers)
    cls = "holdings-app compact" if compact else "holdings-app"
    st.markdown(
        f'<div class="holdings-wrap"><table class="{cls}">'
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>",
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# 汇总卡
# ---------------------------------------------------------------------------
def _summary_cards(indices: Sequence[Dict[str, Any]],
                   commodities: Sequence[Dict[str, Any]],
                   boards: Sequence[Dict[str, Any]]) -> None:
    def _stat(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        return board_breadth(rows)

    def _label(rows: Sequence[Dict[str, Any]]) -> str:
        ranked = [r for r in rows if _safe_float(r.get("pct")) is not None]
        if not ranked:
            return "暂无有效报价"
        best = max(ranked, key=lambda r: float(r["pct"]))
        worst = min(ranked, key=lambda r: float(r["pct"]))
        return (f"领涨 {best['name']} {_pct_text(best['pct'])}"
                f" · 领跌 {worst['name']} {_pct_text(worst['pct'])}")

    index_stat, comm_stat, board_stat = _stat(indices), _stat(commodities), _stat(boards)
    cards = [
        _metric_card(
            "全球指数",
            f"{index_stat['up']} 涨 / {index_stat['down']} 跌",
            f"均 {_pct_text(index_stat['avg'])} · {index_stat['count']} 个指数",
            _tone(index_stat["avg"]),
        ),
        _metric_card(
            "大宗商品",
            f"{comm_stat['up']} 涨 / {comm_stat['down']} 跌",
            f"均 {_pct_text(comm_stat['avg'])} · {comm_stat['count']} 个品种",
            _tone(comm_stat["avg"]),
        ),
        _metric_card(
            "A股行业板块",
            (f"{board_stat['up']} 涨 / {board_stat['down']} 跌"
             if board_stat["count"] else "—"),
            _label(boards),
            _tone(board_stat["avg"]),
        ),
        _metric_card(
            "板块中位数",
            _pct_text(board_stat["median"]),
            "涨跌幅中位数（抗极值）" if board_stat["count"] else "暂无板块数据",
            _tone(board_stat["median"]),
        ),
    ]
    st.markdown('<div class="metrics-grid">' + "".join(cards) + "</div>",
                unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# 全球指数
# ---------------------------------------------------------------------------
def _index_section(rows: Sequence[Dict[str, Any]], title: str = "全球市场主要指数") -> None:
    if title:
        st.markdown(f"#### {title}")
    if not rows:
        st.info("暂时拿不到指数报价，请稍后重试或点上方「刷新」。")
        return

    scale = _max_abs(rows)
    body: List[str] = []
    for group in INDEX_GROUPS:
        members = [r for r in rows if r.get("group") == group]
        if not members:
            continue
        avg = board_breadth(members)["avg"]
        body.append(
            f'<tr class="grp"><td colspan="4">{group}'
            f'<span class="dim"> · {len(members)} 个 · 均 {_pct_text(avg)}</span></td></tr>'
        )
        for row in members:
            pct = row.get("pct")
            body.append(
                f'<tr><td class="name"><span class="n">{row["name"]}</span></td>'
                f'<td class="v">{_price_text(row.get("price"))}</td>'
                f'<td class="v {_tcls(row.get("change"))}">{_signed(row.get("change"))}</td>'
                f'<td class="v pct-cell"><span class="{_tcls(pct)}">{_pct_text(pct)}</span>'
                f'{_bar(pct, scale)}</td></tr>'
            )
    _table(["指数", "最新价", "涨跌", "涨跌幅"], "".join(body))


# ---------------------------------------------------------------------------
# 大宗商品
# ---------------------------------------------------------------------------
def _commodity_chart(rows: Sequence[Dict[str, Any]]) -> go.Figure:
    ordered = sorted(rows, key=lambda r: float(r["pct"] or 0))
    names = [r["name"] for r in ordered]
    pcts = [float(r["pct"] or 0) for r in ordered]
    colors = [PROFIT if p >= 0 else LOSS for p in pcts]
    fig = go.Figure(go.Bar(
        x=pcts, y=names, orientation="h",
        marker=dict(color=colors, line=dict(width=0)),
        text=[f"{p:+.2f}%" for p in pcts],
        textposition="outside", cliponaxis=False,
        hovertemplate="%{y}<br>涨跌幅 %{x:+.2f}%<extra></extra>",
    ))
    span = max([abs(p) for p in pcts] + [0.5]) * 1.45
    fig.update_layout(
        height=36 * len(ordered) + 56,
        margin=dict(l=6, r=30, t=6, b=6),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        showlegend=False,
        xaxis=dict(range=[-span, span], ticksuffix="%", zeroline=True,
                   zerolinecolor="rgba(128,128,128,0.45)",
                   gridcolor="rgba(128,128,128,0.12)"),
        yaxis=dict(tickfont=dict(size=11)),
        bargap=0.25,
    )
    return fig


def _commodity_section(rows: Sequence[Dict[str, Any]], title: str = "大宗商品指数") -> None:
    if title:
        st.markdown(f"#### {title}")
    if not rows:
        st.info("暂时拿不到商品报价，请稍后重试。")
        return
    left, right = st.columns([1.15, 1], gap="large")
    with left:
        st.plotly_chart(_commodity_chart(rows), width="stretch",
                        config={"displaylogo": False})
        strip = "".join(
            f'<div class="item"><span class="k">{group}</span>'
            f'<span class="v {_tcls(board_breadth(members)["avg"])}">'
            f'{_pct_text(board_breadth(members)["avg"])}</span></div>'
            for group in COMMODITY_GROUPS
            if (members := [r for r in rows if r.get("group") == group])
        )
        if strip:
            st.markdown(f'<div class="quote-strip">{strip}</div>',
                        unsafe_allow_html=True)
            st.caption("上表为各分组平均涨跌幅（不同品种等权）。")
    with right:
        body: List[str] = []
        for group in COMMODITY_GROUPS:
            members = [r for r in rows if r.get("group") == group]
            if not members:
                continue
            avg = board_breadth(members)["avg"]
            body.append(
                f'<tr class="grp"><td colspan="3">{group}'
                f'<span class="dim"> · 均 {_pct_text(avg)}</span></td></tr>'
            )
            for row in members:
                pct = row.get("pct")
                body.append(
                    f'<tr><td class="name"><span class="n">{row["name"]}</span></td>'
                    f'<td class="v">{_price_text(row.get("price"), 2)}</td>'
                    f'<td class="v pct-cell"><span class="{_tcls(pct)}">'
                    f'{_pct_text(pct)}</span></td></tr>'
                )
        _table(["商品", "最新价", "涨跌幅"], "".join(body), compact=True)
    st.caption(
        "外盘取新浪期货连续报价，国内取主力连续合约；不同品种计价单位不同"
        "（元/吨、元/克、美元/盎司等），只比较涨跌幅、不直接比较价格绝对值。"
    )


# ---------------------------------------------------------------------------
# A 股行业板块
# ---------------------------------------------------------------------------
def _industry_heatmap(rows: List[Dict[str, Any]]) -> "go.Figure":
    """行业热力矩阵：每格一个板块，颜色∝涨跌幅，按涨跌幅从高到低铺成网格。

    用 ``go.Bar`` 的浮动条（``base`` + ``y``）画方块，而不是 ``go.Treemap``：
    plotly 7 的 treemap 会画出根节点深色底条与边框，``root.color`` 又不生效，
    看着像渲染故障；方块矩阵读数更直接，也不会在小板块上叠字。
    """
    ordered = sorted(rows, key=lambda r: _safe_float(r.get("pct")) or 0.0, reverse=True)
    span = _max_abs(ordered)
    cols = 7
    n_rows = max(1, math.ceil(len(ordered) / cols))
    xs, ys, colors, texts, hovers, bases = [], [], [], [], [], []
    for idx, row in enumerate(ordered):
        col = idx % cols
        line = idx // cols
        pct = _safe_float(row.get("pct")) or 0.0
        y = n_rows - line
        xs.append(col)
        ys.append(0.86)
        bases.append(y - 0.43)
        colors.append(pct)
        name = row.get("name") or "-"
        texts.append(f"{name}<br>{pct:+.2f}%")
        hovers.append(f"{name}<br>涨跌幅 {_pct_text(pct)}")
    fig = go.Figure(
        go.Bar(
            x=xs,
            y=ys,
            base=bases,
            width=0.9,
            marker=dict(
                color=colors,
                colorscale=[[0, LOSS], [0.5, "#e8edf3"], [1, PROFIT]],
                cmin=-span,
                cmax=span,
                cmid=0,
                line=dict(width=1, color="rgba(255,255,255,0.9)"),
            ),
            text=texts,
            textposition="inside",
            insidetextanchor="middle",
            textfont=dict(size=10, color="#334155"),
            hovertext=hovers,
            hovertemplate="%{hovertext}<extra></extra>",
            showlegend=False,
        )
    )
    fig.update_xaxes(range=[-0.55, cols - 0.45], showgrid=False, visible=False)
    fig.update_yaxes(range=[0.5, n_rows + 0.5], showgrid=False, visible=False)
    fig.update_layout(
        height=max(240, 58 * n_rows),
        margin=dict(l=2, r=2, t=2, b=2),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        bargap=0.04,
    )
    return fig


def _industry_section(result) -> None:
    st.markdown("#### A 股行业板块")
    rows = result.rows
    if not rows:
        st.warning("行业板块数据暂时不可用，请稍后点上方「刷新」重试。")
        if result.note:
            st.caption(f"数据源：{result.source} · {result.note}")
        return

    ranked = [r for r in rows if _safe_float(r.get("pct")) is not None]
    top = ranked[:5]
    bottom = ranked[-5:][::-1]
    chips = "".join(
        f'<span class="chip bull">{r["name"]} {_pct_text(r["pct"])}</span>' for r in top
    ) + "".join(
        f'<span class="chip bear">{r["name"]} {_pct_text(r["pct"])}</span>' for r in bottom
    )
    if chips:
        st.markdown('<div class="chips">' + chips + "</div>", unsafe_allow_html=True)
        st.caption("前 5 个为领涨板块，后 5 个为领跌板块。")

    st.plotly_chart(_industry_heatmap(rows), width="stretch",
                    config={"displaylogo": False})
    st.caption("每格一个行业板块（按涨跌幅从高到低，左上→右下）；越红涨幅越大、越绿跌幅越大。")

    scale = _max_abs(rows)
    has_breadth = any(r.get("up") is not None for r in rows)
    headers = ["板块", "涨跌幅", "领涨股", "领涨涨幅"]
    if has_breadth:
        headers = ["板块", "涨跌幅", "涨/跌家数", "领涨股", "领涨涨幅"]
    body: List[str] = []
    for row in ranked:
        pct = row.get("pct")
        cells = [
            f'<td class="name"><span class="n">{row["name"]}</span></td>',
            f'<td class="v pct-cell"><span class="{_tcls(pct)}">{_pct_text(pct)}</span>'
            f'{_bar(pct, scale)}</td>',
        ]
        if has_breadth:
            up, down = row.get("up"), row.get("down")
            cells.append(
                f'<td class="v"><span class="tone-up">{int(up) if up is not None else "—"}'
                f'</span> / <span class="tone-down">'
                f'{int(down) if down is not None else "—"}</span></td>'
            )
        leader = row.get("leader") or "—"
        cells.append(f'<td class="name">{leader}</td>')
        cells.append(
            f'<td class="v {_tcls(row.get("leader_pct"))}">'
            f'{_pct_text(row.get("leader_pct"))}</td>'
        )
        body.append("<tr>" + "".join(cells) + "</tr>")
    if body:
        with st.expander(f"全部 {len(ranked)} 个行业板块明细（含领涨股）", expanded=False):
            _table(headers, "".join(body))

    note = f"数据源：{result.source}"
    if result.note:
        reason = " ".join(str(result.note).split())
        reason = reason.split("；")[0][:80]
        note += f"（东方财富接口不可用，已自动降级：{reason}…）"
    if result.asof:
        note += f" · 更新 {result.asof}"
    st.caption(note)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
_MARKETS = {"global": "全球", "a": "大A", "futures": "期货"}
_MARKET_KEY = {label: key for key, label in _MARKETS.items()}
_MARKET_DEFAULT_SUB = {"a": "index", "global": "", "futures": "all"}
_A_SUBS = {"index": "大盘", "sectors": "板块", "stocks": "个股", "bonds": "债券"}
_FUTURES_SUBS = {"all": "全部", "precious": "贵金属", "base": "有色", "energy": "能源", "agri": "农产品"}
_FUTURES_GROUPS = {"precious": "贵金属", "base": "工业金属", "energy": "能源", "agri": "农产品"}


def _market_state() -> tuple[str, str]:
    current = router.route().market or "a"
    # 旧深链 ?market=gold 合并到「期货 → 贵金属」。
    if current == "gold":
        current = "futures"
    if current not in _MARKETS:
        current = "a"
    subs = _A_SUBS if current == "a" else _FUTURES_SUBS if current == "futures" else {}
    default_sub = _MARKET_DEFAULT_SUB.get(current, "")
    sub = router.route().sub if current != "futures" else (router.route().sub or default_sub)
    if current == "futures" and router.route().market == "gold":
        sub = router.route().sub or "precious"
    if subs and sub not in subs:
        sub = default_sub
    return current, sub


def _render_a_stocks(cfg: Dict[str, Any]) -> None:
    """大A→个股：复用扫描页的列表/榜单，避免再做一份。"""
    from sts.ui.pages.screener import render_screener_page

    render_screener_page(cfg, embedded=True)


def _breadth_line(rows: Sequence[Dict[str, Any]], label: str) -> None:
    """一块行情的统一汇总：上涨/下跌/平盘家数与平均涨跌幅。"""
    stat = board_breadth(rows)
    if not stat["count"]:
        return
    st.caption(
        f"{label}：{stat['up']} 涨 / {stat['down']} 跌 / {stat['flat']} 平，"
        f"平均 {_pct_text(stat['avg'])}，共 {stat['count']} 个。"
    )


def _render_bond_placeholder() -> None:
    st.info(
        "债券页签的数据源尚未接入。计划先做国债收益率、信用利差、可转债三类，"
        "不把债券做成第二个个股列表。"
    )
    st.caption("需要先确认数据源与口径，再接入；当前不影响股票/ETF 主流程。")


def render_market_page(cfg: Dict[str, Any]) -> None:
    st.subheader("🌍 行情")
    st.caption(
        "全球 / 大A / 期货；A 股再分大盘、板块、个股、债券，"
        "期货内含贵金属、有色、能源、农产品。数据刷新用右上角「刷新」。"
    )

    # 旧 ?market=gold 链接统一迁移到期货，避免 URL 与页面 tab 不一致。
    if router.route().market == "gold":
        router.set_param(market="futures", sub=router.route().sub or "precious")
        st.rerun()

    current, sub = _market_state()
    with st.container(border=True):
        choice = st.segmented_control(
            "市场",
            list(_MARKETS.values()),
            default=_MARKETS[current],
            key=f"market_tab_{current}",
            label_visibility="collapsed",
        )
        target = _MARKET_KEY.get(choice or "", current)
        if target != current:
            router.set_param(market=target, sub=_MARKET_DEFAULT_SUB.get(target, ""))
            st.rerun()

        subs = _A_SUBS if current == "a" else _FUTURES_SUBS if current == "futures" else {}
        if subs:
            sub_choice = st.segmented_control(
                "子页",
                list(subs.values()),
                default=subs[sub],
                key=f"market_sub_{current}_{sub}",
                label_visibility="collapsed",
            )
            sub_key = {label: key for key, label in subs.items()}
            target_sub = sub_key.get(sub_choice or "", sub)
            if target_sub != sub:
                router.set_param(market=current, sub=target_sub)
                st.rerun()

    st.divider()

    indices: List[Dict[str, Any]] = []
    commodities: List[Dict[str, Any]] = []
    boards = None
    try:
        if current in ("global", "a"):
            indices = load_indices()
        if current == "futures":
            commodities = load_commodities()
        if current == "a":
            boards = load_industry_boards()
    except Exception as exc:  # noqa: BLE001
        st.warning(f"行情数据加载失败：{exc}")

    if current == "global":
        st.caption("全球主要指数 · 数据源：腾讯（A股/港股/美股）、新浪（欧洲/日本）")
        _breadth_line(indices, "全球指数")
        _index_section(indices)
    elif current == "a" and sub == "index":
        st.markdown("#### A股大盘")
        a_rows = [r for r in indices if r.get("group") == "A股"]
        _breadth_line(a_rows or indices, "A股指数")
        _index_section(a_rows or indices, title="")
        if boards is not None and boards.rows:
            st.divider()
            st.markdown("##### 行业强弱")
            _breadth_line(boards.rows, "A股行业板块")
            ranked = sorted(
                boards.rows, key=lambda r: _safe_float(r.get("pct")) or 0.0, reverse=True
            )
            lead = "".join(
                f'<span class="chip bull">{r["name"]} {_pct_text(r.get("pct"))}</span>'
                for r in ranked[:6]
            )
            lag = "".join(
                f'<span class="chip bear">{r["name"]} {_pct_text(r.get("pct"))}</span>'
                for r in ranked[-5:]
            )
            if lead or lag:
                st.markdown(f'<div class="chips">{lead}{lag}</div>', unsafe_allow_html=True)
                st.caption("前 6 个领涨行业 · 后 5 个领跌行业")
        st.caption("大盘看指数和行业强弱；个股列表、红黑榜、蓄势池在「个股」页签。")
    elif current == "a" and sub == "sectors":
        if boards is not None:
            _breadth_line(boards.rows, "A股行业板块")
            _industry_section(boards)
        else:
            st.info("行业板块数据暂时不可用。")
    elif current == "a" and sub == "stocks":
        st.markdown("#### 个股与榜单")
        _render_a_stocks(cfg)
    elif current == "a" and sub == "bonds":
        _render_bond_placeholder()
    elif current == "futures":
        if sub == "all":
            rows = commodities
            _breadth_line(rows, "期货 · 全部")
            _commodity_section(rows, title="期货 · 黄金与大宗")
        else:
            rows = [r for r in commodities if r.get("group") == _FUTURES_GROUPS[sub]]
            _breadth_line(rows, f"期货 · {subs[sub]}")
            _commodity_section(rows, title=f"期货 · {subs[sub]}")
        st.caption("期货统一看黄金与大宗：贵金属、有色、能源、农产品；贵金属含黄金/白银。")

    st.divider()
    st.caption(
        "口径说明：涨跌幅均为相对上一交易日收盘价；A 股与国内期货为人民币计价，"
        "外盘商品为美元计价；行业板块为申万/东财口径（降级时新浪口径），"
        "仅作盘面温度参考，不构成投资建议。"
    )
