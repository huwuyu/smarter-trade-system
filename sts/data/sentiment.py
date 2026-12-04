"""市场情绪数据：乐咕赚钱效应（涨跌/涨停/跌停家数）与东财涨停池（连板 / 炸板）。

设计约定（见 docs/系统优化设计方案-行情信息密度-2026-12-03.md 第四节）：

- 纯函数（``parse_legu_kv`` / ``summarize_sentiment``）与联网函数分开，便于离线单测；
- 联网函数只抛异常，不做降级；降级由聚合层（``sts.services.market_views``）决定；
- 样本口径（D-02）：剔除 ST 与北交所；创业板 20cm 计入但单独计数，供脚注使用。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional

from sts.core.common import _call_with_timeout, _safe_float

LEGU_TIMEOUT = 12.0
POOL_TIMEOUT = 12.0


# ---------------------------------------------------------------------------
# 乐咕赚钱效应
# ---------------------------------------------------------------------------
def fetch_legu_kv() -> Dict[str, Any]:
    """乐咕「赚钱效应」原始键值（item → value）。联网，失败抛异常。"""
    import akshare as ak

    df = _call_with_timeout(ak.stock_market_activity_legu, LEGU_TIMEOUT)
    if df is None or len(df) == 0:
        raise ValueError("乐咕赚钱效应返回空数据")
    return {str(r.get("item")): r.get("value") for r in df.to_dict("records")}


def parse_legu_kv(kv: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """把乐咕键值解析成广度字典；上涨+下跌为 0 视为无效（返回 None）。

    注意：``limit_up`` / ``limit_down`` 缺键时按 0 处理，与历史行为一致；
    需要区分「缺键」的调用方请用 :func:`legu_has_limits`。
    """
    up = int(float(kv.get("上涨") or 0))
    down = int(float(kv.get("下跌") or 0))
    flat = int(float(kv.get("平盘") or 0))
    limit_up = int(float(kv.get("真实涨停") or kv.get("涨停") or 0))
    limit_down = int(float(kv.get("真实跌停") or kv.get("跌停") or 0))
    if up + down == 0:
        return None
    return {
        "up": up, "down": down, "flat": flat,
        "limit_up": limit_up, "limit_down": limit_down,
        "total": up + down + flat,
        "as_of": str(kv.get("统计日期") or "")[:16],
        "source": "乐咕",
    }


def legu_has_limits(kv: Mapping[str, Any]) -> bool:
    """涨跌停字段是否真实存在（区分「0 家」与「上游没给」）。"""
    return ("真实涨停" in kv or "涨停" in kv) and ("真实跌停" in kv or "跌停" in kv)


def fetch_breadth_legu() -> Optional[Dict[str, Any]]:
    return parse_legu_kv(fetch_legu_kv())


# ---------------------------------------------------------------------------
# 东财涨停池（涨停 / 炸板）
# ---------------------------------------------------------------------------
def is_st(name: Any) -> bool:
    return "ST" in str(name or "").upper()


def is_beijing(code: Any) -> bool:
    """北交所代码：4xxxxx / 8xxxxx / 92xxxx。"""
    text = str(code or "").strip()
    return text.startswith(("4", "8", "92"))


def is_gem20(code: Any) -> bool:
    """创业板（20cm 涨跌幅）：300xxx / 301xxx。"""
    return str(code or "").strip().startswith(("300", "301"))


def _in_scope(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [r for r in rows if not is_st(r.get("名称")) and not is_beijing(r.get("代码"))]


def fetch_limit_pools(date_text: str) -> Dict[str, Any]:
    """拉取当日涨停池与炸板池（DataFrame）。联网，失败抛异常。

    跌停池不在运行时路径中拉取：温度条的跌停家数取自乐咕，东财跌停池只用于人工核对。
    """
    import akshare as ak

    zt = _call_with_timeout(ak.stock_zt_pool_em, POOL_TIMEOUT, date=date_text)
    zb = _call_with_timeout(ak.stock_zt_pool_zbgc_em, POOL_TIMEOUT, date=date_text)
    return {"zt": zt, "zbgc": zb}


def _records(df: Any) -> list[dict[str, Any]]:
    if df is None:
        return []
    return df.to_dict("records") if hasattr(df, "to_dict") else list(df)


def summarize_sentiment(zt_df: Any, zbgc_df: Any) -> Dict[str, Any]:
    """由涨停池 / 炸板池计算复盘指标（纯函数）。

    返回字段：
      - limit_up: 涨停家数（样本口径内）
      - gem20_count: 其中创业板 20cm 家数（仅标注，计入 limit_up）
      - blast_count: 炸板家数（样本口径内）
      - max_board: 最高连板数（无涨停时为 0）
      - blast_rate: 炸板率 = 炸板 /（涨停 + 炸板），百分比（0~100）；分母为 0 时 None
      - ladder: {"1板": n, "2板": n, "3板+": n}
    """
    zt_rows = _in_scope(_records(zt_df))
    zb_rows = _in_scope(_records(zbgc_df))

    boards = []
    for row in zt_rows:
        value = _safe_float(row.get("连板数"))
        boards.append(int(value) if value and value > 0 else 1)

    limit_up = len(zt_rows)
    blast = len(zb_rows)
    denom = limit_up + blast
    ladder = {"1板": 0, "2板": 0, "3板+": 0}
    for board in boards:
        if board >= 3:
            ladder["3板+"] += 1
        elif board == 2:
            ladder["2板"] += 1
        else:
            ladder["1板"] += 1

    return {
        "limit_up": limit_up,
        "gem20_count": sum(1 for r in zt_rows if is_gem20(r.get("代码"))),
        "blast_count": blast,
        "max_board": max(boards) if boards else 0,
        "blast_rate": round(blast / denom * 100, 2) if denom else None,
        "ladder": ladder,
    }


# ---------------------------------------------------------------------------
# 北向 / 板块资金流 解析（纯函数，联网函数在 sts.data.flows）
# ---------------------------------------------------------------------------
def parse_northbound_summary(rows: Iterable[Mapping[str, Any]]) -> Optional[float]:
    """从东财沪深港通汇总中取「北向」净流入合计（沪股通 + 深股通）。

    当日数据未披露（北向行全部为 0 或缺失）时返回 None，由调用方标为 unavailable。
    """
    total = 0.0
    seen = False
    for row in rows:
        if str(row.get("资金方向") or "").strip() != "北向":
            continue
        value = _safe_float(row.get("资金净流入"))
        if value is None:
            continue
        seen = True
        total += value
    if not seen or total == 0.0:
        return None
    return round(total, 2)
