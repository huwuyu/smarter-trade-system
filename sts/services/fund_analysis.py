"""场外基金分析：按基金类型输出净值技术面、行业/债券暴露与 AI 上下文。

注意：场外基金只有每日净值，没有分时/成交量/盘口；这里的“技术面”是净值级，
不是股票盘中技术面。数据格式按 equity / bond / mixed 分流。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd

from sts.core.common import _safe_float
from sts.data import bond_cycle, funds as fund_data


FUND_CLASS_LABELS = {
    "index": "指数基金",
    "stock": "股票基金",
    "bond": "债券基金",
    "qdii": "QDII 基金",
    "mixed": "混合基金",
    "money": "货币基金",
    "other": "其他基金",
}


def classify_fund(basic: Optional[Dict[str, Any]], name: str = "", note: str = "") -> str:
    text = " ".join(str(x or "") for x in (
        (basic or {}).get("type"), name, note,
    ))
    if "QDII" in text.upper() or "海外" in text:
        return "qdii"
    # 先判混合，避免“混合型-偏债”被当成纯债基金。
    if "混合" in text:
        return "mixed"
    if "债" in text or "固收" in text:
        return "bond"
    if "指数" in text or "ETF" in text.upper() or "联接" in text:
        return "index"
    if "股票" in text:
        return "stock"
    if "货币" in text:
        return "money"
    return "other"


def _nav_metrics(history: pd.DataFrame) -> Dict[str, Any]:
    if history is None or history.empty:
        return {}
    frame = history.dropna(subset=["日期", "净值"]).sort_values("日期").copy()
    if frame.empty:
        return {}
    nav = frame["净值"].astype(float)
    last = float(nav.iloc[-1])
    prev = float(nav.iloc[-2]) if len(nav) >= 2 else last
    daily = (last / prev - 1) * 100 if prev else None
    out: Dict[str, Any] = {
        "date": frame["日期"].iloc[-1].strftime("%Y-%m-%d"),
        "nav": last,
        "daily_pct": daily,
        "ma20": float(nav.tail(20).mean()) if len(nav) >= 20 else None,
        "ma60": float(nav.tail(60).mean()) if len(nav) >= 60 else None,
    }
    for key in ("return_1m", "return_3m", "return_6m", "return_1y", "return_2y"):
        out.setdefault(key, None)
    for label, days in (("1m", 21), ("3m", 63), ("6m", 126), ("1y", 252), ("2y", 504)):
        if len(nav) > days:
            base = float(nav.iloc[-days - 1])
            out[f"return_{label}"] = (last / base - 1) * 100 if base else None
    window = nav.tail(252)
    if len(window) >= 2:
        peak = window.cummax()
        drawdown = (window / peak - 1) * 100
        out["max_drawdown_1y"] = float(drawdown.min())
        rets = window.pct_change().dropna()
        out["volatility_1y"] = float(rets.std() * (252 ** 0.5) * 100) if len(rets) > 1 else None
    # MACD / RSI
    ema12 = nav.ewm(span=12, adjust=False).mean()
    ema26 = nav.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    out["macd_dif"] = float(dif.iloc[-1])
    out["macd_dea"] = float(dea.iloc[-1])
    out["macd"] = float(2 * (dif.iloc[-1] - dea.iloc[-1]))
    delta = nav.diff()
    gain = delta.clip(lower=0).tail(14).mean()
    loss = (-delta.clip(upper=0)).tail(14).mean()
    out["rsi14"] = (
        float(100 - 100 / (1 + gain / loss)) if loss and loss > 0
        else (100.0 if gain and gain > 0 else 50.0)
    )
    return out


def _sector_exposure(stock_rows: pd.DataFrame, top_n: int = 8) -> List[Dict[str, Any]]:
    if stock_rows is None or stock_rows.empty:
        return []
    try:
        from sts.data.industry_map import load_map

        mapping = load_map()
    except Exception:  # noqa: BLE001
        mapping = {}
    latest_q = fund_data.latest_quarter(stock_rows)
    latest = stock_rows[stock_rows["季度"] == latest_q].copy()
    buckets: Dict[str, float] = {}
    for _, row in latest.iterrows():
        code = str(row.get("股票代码") or "").strip()
        if code.isdigit():
            code = code.zfill(6)
        weight = _safe_float(row.get("占净值比例")) or 0.0
        industry = (mapping.get(code) or {}).get("industry_name") or "海外/未映射"
        buckets[industry] = buckets.get(industry, 0.0) + weight
    return [
        {"行业": name, "占净值比例": round(weight, 2)}
        for name, weight in sorted(buckets.items(), key=lambda x: x[1], reverse=True)[:top_n]
    ]


_BENCHMARKS = (
    ("沪深300", "510300", "沪深300ETF"),
    ("A500", "512050", "中证A500ETF"),
    ("中证500", "510500", "中证500ETF"),
    ("中证1000", "512100", "中证1000ETF"),
    ("创业板", "159915", "创业板ETF"),
    ("科创50", "588000", "科创50ETF"),
)


def benchmark_for_fund(name: str, kind: str) -> Dict[str, Any]:
    text = str(name or "")
    for keyword, code, label in _BENCHMARKS:
        if keyword in text:
            return {"code": code, "name": label, "kind": "equity_index"}
    if kind in ("index", "stock", "mixed"):
        return {"code": "510300", "name": "沪深300ETF（宽基参考）", "kind": "equity_index"}
    return {"code": None, "name": "无统一基准", "kind": "none"}


def _clean_records(frame: pd.DataFrame, columns: tuple[str, ...], *, limit: int | None = None) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    source = frame[list(columns)].head(limit) if limit else frame[list(columns)]
    for record in source.to_dict("records"):
        code = str(record.get(columns[0]) or "").strip()
        if code.isdigit():
            code = code.zfill(6)
        clean = {columns[0]: code, columns[1]: str(record.get(columns[1]) or "").strip()}
        clean[columns[2]] = _safe_float(record.get(columns[2]))
        rows.append(clean)
    return rows


def analyze_fund(code: str, *, basic: Optional[Dict[str, Any]] = None, name: str = "", note: str = "") -> Dict[str, Any]:
    """返回按类型分流的分析数据；equity/bond 字段只在对应类型出现。"""
    basic = basic or fund_data.fund_basic(code)
    kind = classify_fund(basic, name=name, note=note)
    history = fund_data.fund_nav_history(code)
    metrics = _nav_metrics(history)
    data: Dict[str, Any] = {
        "schema_version": 1,
        "code": code,
        "name": name or basic.get("name") or code,
        "type": basic.get("type") or "",
        "kind": kind,
        "kind_label": FUND_CLASS_LABELS.get(kind, "基金"),
        "metrics": metrics,
    }
    if kind in ("index", "stock", "qdii", "mixed"):
        holdings = fund_data.fund_stock_holdings(code)
        rows = holdings.get("rows")
        if rows is not None and not rows.empty:
            latest_q = fund_data.latest_quarter(rows)
            latest = rows[rows["季度"] == latest_q]
            data["equity"] = {
                "quarter": str(latest_q).replace("股票投资明细", ""),
                "holdings": _clean_records(latest, ("股票代码", "股票名称", "占净值比例")),
                "top_holdings": _clean_records(latest, ("股票代码", "股票名称", "占净值比例"), limit=10),
                "sectors": _sector_exposure(rows),
            }
        data["benchmark"] = benchmark_for_fund(name or basic.get("name", ""), kind)
    elif kind == "bond":
        bond = fund_data.fund_bond_holdings(code)
        rows = bond.get("rows")
        data["bond"] = {
            "quarter": bond.get("quarter") or "",
            "holdings": (
                _clean_records(rows, ("债券代码", "债券名称", "占净值比例"))
                if rows is not None and not rows.empty else []
            ),
            "top_holdings": (
                _clean_records(rows, ("债券代码", "债券名称", "占净值比例"), limit=10)
                if rows is not None and not rows.empty else []
            ),
            "cycle": bond_cycle.load_bond_cycle(),
        }
        data["benchmark"] = {"code": None, "name": "债券基金净值", "kind": "bond"}
    return data


def build_ai_prompt(analysis: Dict[str, Any]) -> str:
    m = analysis.get("metrics") or {}
    kind = analysis.get("kind")
    lines = [
        f"基金：{analysis.get('name')}（{analysis.get('code')}）",
        f"类型：{analysis.get('kind_label')} / {analysis.get('type')}",
        "说明：场外基金只有每日净值，没有分时、成交量、盘口；不要引用成交量或盘中资金流。",
        f"最新净值：{m.get('nav')}（{m.get('date')}），日涨跌：{m.get('daily_pct')}%",
        f"基准：{(analysis.get('benchmark') or {}).get('name') or '—'}",
        f"区间收益：1月 {m.get('return_1m')}%，3月 {m.get('return_3m')}%，"
        f"6月 {m.get('return_6m')}%，1年 {m.get('return_1y')}%，2年 {m.get('return_2y')}%",
        f"MA20：{m.get('ma20')}，MA60：{m.get('ma60')}；"
        f"RSI14：{m.get('rsi14')}；MACD：{m.get('macd')}",
        f"近1年最大回撤：{m.get('max_drawdown_1y')}%；年化波动率：{m.get('volatility_1y')}%",
    ]
    if kind in ("index", "stock", "qdii", "mixed") and analysis.get("equity"):
        eq = analysis["equity"]
        lines.append(f"最近持仓季度：{eq.get('quarter')}；行业暴露：{eq.get('sectors')}")
        lines.append(f"前十大持仓：{eq.get('top_holdings') or eq.get('holdings')}")
        lines.append("请用行业周期/风格/相对基准强弱解释，不要只凭 MACD 给买卖指令。")
    if kind == "bond":
        bond = analysis.get("bond") or {}
        lines.append(f"最近债券持仓：{bond.get('top_holdings') or bond.get('holdings')}")
        lines.append(f"债券周期：{bond.get('cycle')}")
        lines.append("请用利率周期、信用周期、久期和回撤解释；债券净值波动小，RSI/MACD 只能辅助。")
    return "\n".join(lines)


def local_report(analysis: Dict[str, Any]) -> str:
    m = analysis.get("metrics") or {}
    kind = analysis.get("kind_label")
    nav = m.get("nav")
    ma20 = m.get("ma20")
    trend = "MA20 上方" if nav and ma20 and nav >= ma20 else "MA20 下方"
    drawdown = m.get("max_drawdown_1y")
    drawdown_text = f"{drawdown:.2f}%" if drawdown is not None else "—"
    nav_text = f"{nav:.4f}" if nav is not None else "—"
    return (
        f"### {analysis.get('name')}（{analysis.get('code')}）净值技术面\n\n"
        f"- 类型：{kind}\n"
        f"- 最新净值：{nav_text}，趋势：{trend}\n"
        f"- 近1年最大回撤：{drawdown_text}\n"
        f"- 说明：本报告基于每日净值，不含分时、成交量和盘口；"
        "债券基金请结合利率/信用环境判断。"
    )
