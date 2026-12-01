from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


import pandas as pd
import requests

try:
    from streamlit_searchbox import st_searchbox
    SEARCHBOX_AVAILABLE = True
except Exception:  # noqa: BLE001
    st_searchbox = None  # type: ignore
    SEARCHBOX_AVAILABLE = False

try:
    from pypinyin import Style as PinyinStyle, lazy_pinyin
    PYPINYIN_AVAILABLE = True
except Exception:  # noqa: BLE001
    PinyinStyle = None  # type: ignore
    lazy_pinyin = None  # type: ignore
    PYPINYIN_AVAILABLE = False

try:
    from sts.strategy import scanner as mkt_scanner
    SCANNER_AVAILABLE = True
except Exception:  # noqa: BLE001
    mkt_scanner = None  # type: ignore
    SCANNER_AVAILABLE = False

try:
    from sts.strategy import strategies as stg
    STRATEGIES_AVAILABLE = True
except Exception:  # noqa: BLE001
    stg = None  # type: ignore
    STRATEGIES_AVAILABLE = False

try:
    from sts.strategy import signal_engine as sig2
    SIGNAL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    sig2 = None  # type: ignore
    SIGNAL_ENGINE_AVAILABLE = False

try:
    from sts.strategy import entry_rules as entry
    ENTRY_RULES_AVAILABLE = True
except Exception:  # noqa: BLE001
    entry = None  # type: ignore
    ENTRY_RULES_AVAILABLE = False

try:
    from sts.strategy import ignition as coil_engine
    COIL_ENGINE_AVAILABLE = True
except Exception:  # noqa: BLE001
    coil_engine = None  # type: ignore
    COIL_ENGINE_AVAILABLE = False

try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except Exception as exc:  # noqa: BLE001
    ak = None  # type: ignore
    AKSHARE_AVAILABLE = False
    AKSHARE_IMPORT_ERROR = str(exc)

from sts.core.common import _fmt_amount, _fmt_pct, _fmt_price, _fmt_volume, _human_error
from sts.core.constants import DEFAULT_BASE_URL

SYSTEM_PROMPT = (
    "你是一名严谨、客观的 A 股技术面研究员。"
    "只依据用户提供的行情、技术指标与融资融券数据分析；"
    "不得编造公告或基本面细节，也不得编造未提供的资金流向。"
    "不要给出确定性收益承诺，也不要发布具体买卖指令；用“观察 / 若…则…”的表述，"
    "并始终提醒“技术分析不构成投资建议”。输出为中文 Markdown。"
)

def _compact_recent(df: pd.DataFrame, n: int = 20) -> str:
    rows = []
    for _, r in df.tail(n).iterrows():
        rows.append(
            f"{r['日期'].strftime('%m-%d')} 开{_fmt_price(r['开盘'])} 高{_fmt_price(r['最高'])} "
            f"低{_fmt_price(r['最低'])} 收{_fmt_price(r['收盘'])} "
            f"涨{_fmt_pct(r['涨跌幅'])} 量{_fmt_volume(r['成交量'])} 换{_fmt_pct(r['换手率'], signed=False)}"
        )
    return "\n".join(rows)

def _today_ops_text(symbol: str) -> str:
    """单标的多空分析里的「今日操作」。

    原先这里直接引用了一个未定义的 ``ops_text``，导致点击「让 AI 诊断盘面」必抛
    NameError；现在从本地成交记录里按代码取当天的卖出/买入，取不到就明确写「无」。
    """
    try:
        from sts.data.portfolio_store import load_trade_log

        log = load_trade_log()
        if log.empty:
            return "今日无该标的的成交记录"
        today = pd.Timestamp.now().normalize()
        rows = log[(log["日期"].dt.normalize() == today) & (log["代码"] == str(symbol))]
        if rows.empty:
            return "今日无该标的的成交记录"
        return "\n".join(
            f"- {r['方向']} {r['名称']}（{r['代码']}）@{float(r['价格']):.3f}"
            for _, r in rows.iterrows()
        )
    except Exception:  # noqa: BLE001
        return "今日操作数据不可用"

def build_context(
    metrics: Dict[str, Any], df: pd.DataFrame, ops_text: Optional[str] = None
) -> str:
    m = metrics
    if ops_text is None:
        ops_text = _today_ops_text(m.get("symbol", ""))
    cross = m["macd_cross"]
    macd_state = "—"
    if cross:
        macd_state = f"{'金叉' if cross['type'] == 'golden' else '死叉'}（{cross['date']}，{cross['bars_ago']}个交易日前）"
    ma_state = "—"
    if m["ma_cross"]:
        ma_state = f"{'金叉' if m['ma_cross']['type'] == 'golden' else '死叉'}（{m['ma_cross']['date']}，{m['ma_cross']['bars_ago']}个交易日前）"

    margin = m.get("margin")
    if margin:
        margin_text = (
            f"{margin.get('date', '')} 融资买入额 {_fmt_amount(margin.get('buy'))}，"
            f"融资余额 {_fmt_amount(margin.get('balance'))}，"
            f"融券余额 {_fmt_amount(margin.get('short_balance'))}，"
            f"融资融券余额 {_fmt_amount(margin.get('total'))}"
        )
    else:
        margin_text = "暂无"

    return f"""
【标的】{m['name']}（{m['symbol']}）｜行业：{m['industry']}
【行情】最新价 ¥{_fmt_price(m['price'])}，涨跌幅 {_fmt_pct(m['change_pct'])}，昨收 ¥{_fmt_price(m['prev_close'])}
【量能】成交量 {_fmt_volume(m['volume_hand'])}，成交额 {_fmt_amount(m['amount'])}，换手率 {_fmt_pct(m['turnover'], signed=False)}，量比 {_fmt_price(m['volume_ratio'], 2)}，5日量比 {_fmt_price(m['volume_ratio_5'], 2)}
【均线】MA5 {_fmt_price(m['ma5'])}，MA20 {_fmt_price(m['ma20'])}，现价偏离 MA20 {_fmt_pct(m['price_vs_ma20'])}；最近 MA5/MA20 交叉：{ma_state}
【MACD】DIF {_fmt_price(m['dif'], 3)}，DEA {_fmt_price(m['dea'], 3)}，柱值 {_fmt_price(m['macd'], 3)}；最近交叉：{macd_state}
【其它】RSI14 {_fmt_price(m['rsi14'], 1)}，ATR14 {_fmt_price(m['atr_pct'], 1)}%，5日涨跌 {_fmt_pct(m['ret5'])}，20日涨跌 {_fmt_pct(m['ret20'])}
【价位】20日高 {_fmt_price(m['high20'])} / 低 {_fmt_price(m['low20'])}，20日区间位置 {_fmt_price(m['pos20'], 1)}%；60日高 {_fmt_price(m['high60'])} / 低 {_fmt_price(m['low60'])}
【市值】总市值 {m['market_cap']}，流通市值 {m['float_market_cap']}
【融资融券】{margin_text}
【今日操作（仅价格，不含数量）】
{ops_text}
【数据】行情日期 {m['data_date']}，抓取时间 {m['quote_time']}，来源 {m['data_source']}
【近20个交易日日线】(月-日 开/高/低/收/涨跌幅/成交量/换手率)
{_compact_recent(df, 20)}
""".strip()

def build_analysis_prompt(context: str) -> str:
    return (
        "请基于以下数据，输出一份多维度技术面诊断报告，结构如下：\n\n"
        "## 一、盘面速览\n"
        "## 二、趋势与均线\n"
        "## 三、MACD 动能\n"
        "## 四、量价与换手\n"
        "## 五、关键价位与波动\n"
        "## 六、综合观察\n"
        "## 七、风险提示与观察清单\n\n"
        "要求：数据引用准确、结论与数据一致、不要过度解读；若数据不足请如实说明。\n\n"
        f"【行情数据】\n{context}"
    )

def call_llm(
    api_key: str,
    base_url: str,
    model: str,
    prompt: str,
    system_prompt: str = SYSTEM_PROMPT,
) -> str:
    """调用 OpenAI 兼容接口。异常向上抛，由调用方降级。"""
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 1600,
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    resp = requests.post(endpoint, json=payload, headers=headers, timeout=(10, 90))
    if resp.status_code >= 400:
        detail = resp.text[:200].replace("\n", " ")
        raise RuntimeError(f"大模型接口返回 {resp.status_code}：{detail}")
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("大模型接口未返回任何内容")
    content = (choices[0].get("message") or {}).get("content", "").strip()
    if not content:
        raise RuntimeError("大模型返回内容为空")
    return content

def local_analysis(metrics: Dict[str, Any]) -> str:
    """本地规则引擎：基于技术指标生成一份结构化的技术面报告。"""
    m = metrics
    price, ma5, ma20 = m["price"], m["ma5"], m["ma20"]
    dif, dea, macd, rsi = m["dif"], m["dea"], m["macd"], m["rsi14"]

    lines: List[str] = []
    lines.append("## 一、盘面速览")
    lines.append(
        f"- 标的：{m['name']}（{m['symbol']}）｜行业：{m['industry']}｜行情日期：{m['data_date']}"
    )
    lines.append(
        f"- 最新价 ¥{_fmt_price(price)}，涨跌幅 {_fmt_pct(m['change_pct'])}，"
        f"换手率 {_fmt_pct(m['turnover'], signed=False)}，量比 {_fmt_price(m['volume_ratio'], 2)}"
    )
    lines.append(f"- 数据来源：{m['data_source']}；抓取时间 {m['quote_time']}")

    lines.append("\n## 二、趋势与均线")
    if price and ma5 and ma20:
        pos = "上方" if price >= ma5 else "下方"
        lines.append(f"- 现价位于 MA5（{_fmt_price(ma5)}）{pos}，MA5 位于 MA20（{_fmt_price(ma20)}）"
                     f"{'上方' if ma5 >= ma20 else '下方'}。")
        if price > ma5 > ma20:
            lines.append("- 均线呈短期多头排列，短期趋势偏强；但需留意价格与 MA5 的乖离是否过大。")
        elif price < ma5 < ma20:
            lines.append("- 均线呈短期空头排列，短期趋势偏弱；关注是否在支撑位企稳。")
        else:
            lines.append("- 均线相互交织，趋势方向不明确，震荡特征明显。")
        if m["ma_cross"]:
            c = m["ma_cross"]
            lines.append(f"- 最近一次 MA5/MA20 交叉：{'金叉' if c['type'] == 'golden' else '死叉'}（{c['date']}）。")
        if m["price_vs_ma20"] is not None:
            lines.append(f"- 现价相对 MA20 偏离 {_fmt_pct(m['price_vs_ma20'])}。")
    else:
        lines.append("- 均线数据不足，暂无法判断趋势。")

    lines.append("\n## 三、MACD 动能")
    if dif is not None and dea is not None and macd is not None:
        relation = "位于零轴上方" if dif > 0 else "位于零轴下方"
        lines.append(f"- DIF {_fmt_price(dif, 3)}，DEA {_fmt_price(dea, 3)}，DIF {relation}。")
        if dif > dea:
            lines.append(f"- DIF 位于 DEA 之上，动能偏多；柱体为 {_fmt_price(macd, 3)}（多头），做多动能延续。")
        else:
            lines.append(f"- DIF 位于 DEA 之下，动能偏空；柱体为 {_fmt_price(macd, 3)}（空头），做空动能延续。")
        if m["macd_cross"]:
            c = m["macd_cross"]
            lines.append(f"- 最近一次 MACD 交叉：{'金叉' if c['type'] == 'golden' else '死叉'}（{c['date']}，"
                         f"{c['bars_ago']} 个交易日前）。")
    else:
        lines.append("- MACD 数据不足，暂无法判断。")

    lines.append("\n## 四、量价与换手")
    lines.append(
        f"- 今日成交量 {_fmt_volume(m['volume_hand'])}，成交额 {_fmt_amount(m['amount'])}，"
        f"换手率 {_fmt_pct(m['turnover'], signed=False)}。"
    )
    vr = m["volume_ratio"] if m["volume_ratio"] is not None else m["volume_ratio_5"]
    if vr is not None:
        if vr >= 1.5:
            lines.append(f"- 量比 {_fmt_price(m['volume_ratio'], 2)}，明显放量，关注是突破放量还是高位分歧。")
        elif vr <= 0.7:
            lines.append(f"- 量比 {_fmt_price(m['volume_ratio'], 2)}，明显缩量，交投清淡。")
        else:
            lines.append(f"- 量比 {_fmt_price(m['volume_ratio'], 2)}，量能平稳。")

    lines.append("\n## 五、关键价位与波动")
    lines.append(f"- 20 日区间：{_fmt_price(m['low20'])} ~ {_fmt_price(m['high20'])}，"
                 f"当前区间位置约 {_fmt_price(m['pos20'], 1)}%。")
    lines.append(f"- 60 日区间：{_fmt_price(m['low60'])} ~ {_fmt_price(m['high60'])}。")
    if m["atr_pct"] is not None:
        lines.append(f"- 波动率（ATR14）：约 {_fmt_price(m['atr_pct'], 1)}%（相对价格），用于评估日内/隔日波动幅度。")
    if rsi is not None:
        if rsi >= 70:
            lines.append(f"- RSI14 为 {rsi:.1f}，处于超买区，注意短期回调整理风险。")
        elif rsi <= 30:
            lines.append(f"- RSI14 为 {rsi:.1f}，处于超卖区，可能随时出现技术性修复。")
        else:
            lines.append(f"- RSI14 为 {rsi:.1f}，处于中性区间。")

    lines.append("\n## 六、综合观察")
    bulls, bears = 0, 0
    if price and ma5 and ma20 and price > ma5 > ma20:
        bulls += 1
    elif price and ma5 and ma20 and price < ma5 < ma20:
        bears += 1
    if dif is not None and dea is not None and dif > dea:
        bulls += 1
    elif dif is not None and dea is not None:
        bears += 1
    if rsi is not None and rsi >= 70:
        bears += 1
    elif rsi is not None and rsi <= 30:
        bulls += 1
    if vr is not None and vr >= 1.5 and m["change_pct"] is not None and m["change_pct"] > 0:
        bulls += 1
    summary = "偏多" if bulls > bears else ("偏空" if bears > bulls else "多空相对均衡")
    lines.append(f"- 从均线、MACD、RSI、量能等维度看，当前技术面整体{summary}。")
    lines.append("- 技术指标存在滞后性，需结合整体市场环境、公司基本面与自身风险承受能力综合判断。")

    lines.append("\n## 七、风险提示与观察清单")
    lines.append("- 若价格跌破 20 日低点并伴随放量，短期弱势可能延续，需控制风险。")
    lines.append("- 若价格接近 20 日高点但成交量未能有效放大，警惕假突破。")
    lines.append("- 以上内容由本地规则引擎根据历史行情自动生成，不构成任何投资建议。")

    return "\n".join(lines)

def generate_analysis(metrics: Dict[str, Any], df: pd.DataFrame, cfg: Dict[str, Any]) -> Tuple[str, str, str]:
    """返回 (报告, 引擎说明, 降级提示)。"""
    context = build_context(metrics, df)
    prompt = build_analysis_prompt(context)

    use_llm = cfg["engine_choice"] == "自动（优先大模型）" and bool(cfg["api_key"])
    if not use_llm:
        return local_analysis(metrics), "本地规则引擎", ""

    try:
        report = call_llm(cfg["api_key"], cfg["base_url"], cfg["model"], prompt)
        return report, f"大模型 · {cfg['model']}", ""
    except Exception as exc:  # noqa: BLE001
        notice = "大模型调用失败，已自动降级为本地规则引擎：" + _human_error(exc)
        return local_analysis(metrics), "本地规则引擎（降级）", notice
