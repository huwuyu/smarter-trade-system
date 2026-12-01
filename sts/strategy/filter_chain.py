"""可配置的选股规则链（Filter Chain）。

把原来散落在 ``scanner.py`` / ``entry_rules.py`` 里的硬编码条件拆成可插拔关卡：

    FundamentalFilter -> TechnicalFilter -> PAStructureFilter

- 每关只回答"通过 / 拦截 / 数据不足跳过"，并给出可展示的理由；
- 关卡开关与参数放 ``data/filter_chain.json``，不重启代码也能调；
- **数据不足不误杀**：基本面/日线拉不到时标记 ``skipped`` 并放行，
  只在扫描报告里提示"该关未生效"，避免因为接口抖动把好票全滤掉；
- 每次扫描累计各关的 checked/passed/blocked/skipped，满足"能打印拦截分布"。

默认参数刻意保守：只拦 ST/退市、微盘（流通市值 < 15 亿）、明显破位，
不引入新的网络请求（基本面覆盖表是可选的本地 CSV）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

import pandas as pd

from sts.paths import DATA_DIR

CONFIG_PATH = DATA_DIR / "filter_chain.json"
FUNDAMENTALS_PATH = DATA_DIR / "fundamentals.csv"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "filters": {
        "fundamental": {
            "enabled": True,
            "exclude_st": True,
            "min_float_cap_yi": 15.0,
            "min_net_profit": 0.0,      # 本地 fundamentals.csv 中净利润低于此值拦截
            "min_revenue_yoy": -30.0,   # 营收同比低于此值拦截
        },
        "technical": {
            "enabled": True,
            "max_bias20": 0.10,         # 离 MA20 超过 10% 不追
            "min_ret20": -15.0,         # 20 日跌幅超过 15% 视为下跌未止
        },
        "pa": {
            "enabled": False,           # 结构否决默认关闭，由 scanner 的 pa_veto 单独控制
            "veto": True,
        },
    },
}


@dataclass
class FilterContext:
    code: str
    name: str = ""
    quote: Dict[str, Any] = field(default_factory=dict)
    df: Optional[pd.DataFrame] = None
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class FilterResult:
    key: str
    label: str
    passed: bool = True
    skipped: bool = False
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key, "label": self.label, "passed": self.passed,
            "skipped": self.skipped, "reason": self.reason,
        }


class BaseFilter:
    key = "base"
    label = "基础过滤"

    def __init__(self, enabled: bool = True, **params: Any) -> None:
        self.enabled = bool(enabled)
        self.params = dict(params)

    def evaluate(self, ctx: FilterContext) -> FilterResult:  # pragma: no cover - 抽象
        raise NotImplementedError

    def skipped(self, reason: str) -> FilterResult:
        return FilterResult(self.key, self.label, True, True, reason)

    def block(self, reason: str) -> FilterResult:
        return FilterResult(self.key, self.label, False, False, reason)

    def ok(self, reason: str = "") -> FilterResult:
        return FilterResult(self.key, self.label, True, False, reason)


class FundamentalFilter(BaseFilter):
    """基本面防雷：ST/退市、微盘、可选本地财务覆盖表。"""

    key = "fundamental"
    label = "基本面"

    _cache: Dict[str, Any] = {"mtime": None, "rows": {}}

    @classmethod
    def _load_fundamentals(cls, path: Path = FUNDAMENTALS_PATH) -> Dict[str, Dict[str, Any]]:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {}
        if cls._cache.get("mtime") == mtime:
            return cls._cache.get("rows") or {}
        try:
            df = pd.read_csv(path, dtype={"代码": str})
        except Exception:  # noqa: BLE001
            return {}
        rows: Dict[str, Dict[str, Any]] = {}
        for _, row in df.iterrows():
            code = str(row.get("代码") or "").strip().zfill(6)
            if code:
                rows[code] = row.to_dict()
        cls._cache.update({"mtime": mtime, "rows": rows})
        return rows

    def evaluate(self, ctx: FilterContext) -> FilterResult:
        name = str(ctx.name or ctx.quote.get("name") or "").upper()
        if bool(self.params.get("exclude_st", True)) and ("ST" in name or "退" in name):
            return self.block(f"名称含 ST/退市标记：{ctx.name or ctx.quote.get('name')}")

        float_cap = ctx.quote.get("float_mv")  # 腾讯字段单位：亿元
        min_cap = float(self.params.get("min_float_cap_yi", 0) or 0)
        if min_cap > 0:
            try:
                cap = float(float_cap) if float_cap is not None else None
            except (TypeError, ValueError):
                cap = None
            if cap is None:
                return self.skipped("流通市值缺失，基本面关卡未生效")
            if cap < min_cap:
                return self.block(f"流通市值 {cap:.1f} 亿 < {min_cap:.0f} 亿（微盘风险）")

        rows = self._load_fundamentals()
        if not rows:
            return self.skipped("无本地 fundamentals.csv，财务面未检查")
        row = rows.get(str(ctx.code).zfill(6))
        if not row:
            return self.skipped("该股无本地财务数据")
        profit = _num(row.get("净利润"))
        revenue_yoy = _num(row.get("营收同比"))
        min_profit = self.params.get("min_net_profit")
        if profit is not None and min_profit is not None and profit < float(min_profit):
            return self.block(f"净利润 {profit / 1e8:.2f} 亿元为负")
        min_yoy = self.params.get("min_revenue_yoy")
        if revenue_yoy is not None and min_yoy is not None and revenue_yoy < float(min_yoy):
            return self.block(f"营收同比 {revenue_yoy:.1f}% < {float(min_yoy):.0f}%")
        return self.ok()


class TechnicalFilter(BaseFilter):
    """技术面去雷：远离 MA20 不追、20 日破位不接。"""

    key = "technical"
    label = "技术面"

    def evaluate(self, ctx: FilterContext) -> FilterResult:
        df = ctx.df
        if df is None or df.empty or "收盘" not in df.columns:
            return self.skipped("日线数据缺失，技术面关卡未生效")
        close = pd.to_numeric(df["收盘"], errors="coerce").dropna()
        if close.empty:
            return self.skipped("收盘价为空")
        price = float(close.iloc[-1])
        if "MA20" in df.columns:
            ma20 = pd.to_numeric(df["MA20"], errors="coerce").dropna()
            ma20_last = float(ma20.iloc[-1]) if not ma20.empty else None
        else:
            ma20_last = float(close.iloc[-20:].mean()) if len(close) >= 20 else None
        max_bias = self.params.get("max_bias20")
        if ma20_last and max_bias is not None:
            bias = price / ma20_last - 1
            if bias > float(max_bias):
                return self.block(f"偏离 MA20 {bias * 100:+.1f}% > {float(max_bias) * 100:.0f}%")
        min_ret20 = self.params.get("min_ret20")
        if min_ret20 is not None and len(close) >= 21:
            ret20 = (price / float(close.iloc[-21]) - 1) * 100
            if ret20 < float(min_ret20):
                return self.block(f"20 日收益 {ret20:+.1f}% < {float(min_ret20):.0f}%")
        return self.ok()


class PAStructureFilter(BaseFilter):
    """价格行为结构否决（极端区间、止损装不下时拦截）。"""

    key = "pa"
    label = "PA结构"

    def evaluate(self, ctx: FilterContext) -> FilterResult:
        df = ctx.df
        if df is None or df.empty:
            return self.skipped("日线数据缺失，结构关卡未生效")
        try:
            from sts.strategy import pa_structure as pa

            snap = pa.snapshot(df)
            if not snap:
                return self.skipped("结构数据不足")
            if not bool(self.params.get("veto", True)):
                return self.ok()
            veto = pa.entry_veto(snap)
            if veto.get("veto"):
                return self.block("结构否决：" + "；".join(veto.get("reasons") or [])[:120])
            return self.ok(f"结构 {snap.get('regime_cn') or snap.get('regime')}")
        except Exception:  # noqa: BLE001
            return self.skipped("结构计算异常，关卡未生效")


_FILTER_TYPES = {
    "fundamental": FundamentalFilter,
    "technical": TechnicalFilter,
    "pa": PAStructureFilter,
}


@dataclass
class ChainResult:
    passed: bool
    results: List[FilterResult]
    blocked_by: str = ""
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "blocked_by": self.blocked_by,
            "reason": self.reason,
            "results": [r.to_dict() for r in self.results],
        }


class FilterChain:
    """按顺序执行各关卡，短路于第一个拦截。"""

    def __init__(self, filters: Iterable[BaseFilter], enabled: bool = True) -> None:
        self.filters = list(filters)
        self.enabled = bool(enabled)
        self.counts: Dict[str, Dict[str, int]] = {
            f.key: {"checked": 0, "passed": 0, "blocked": 0, "skipped": 0}
            for f in self.filters
        }
        self.blocked_examples: List[Dict[str, Any]] = []

    @classmethod
    def from_config(cls, config: Optional[Mapping[str, Any]] = None,
                    path: Optional[Path] = None) -> "FilterChain":
        cfg = dict(config) if config is not None else load_config(path)
        specs = cfg.get("filters") or {}
        filters: List[BaseFilter] = []
        if isinstance(specs, Mapping):
            for key, spec in specs.items():
                klass = _FILTER_TYPES.get(str(key))
                if not klass or not isinstance(spec, Mapping):
                    continue
                params = {k: v for k, v in spec.items() if k != "enabled"}
                filters.append(klass(enabled=bool(spec.get("enabled", True)), **params))
        elif isinstance(specs, list):
            for spec in specs:
                if not isinstance(spec, Mapping):
                    continue
                klass = _FILTER_TYPES.get(str(spec.get("key")))
                if not klass:
                    continue
                params = dict(spec.get("params") or {})
                filters.append(klass(enabled=bool(spec.get("enabled", True)), **params))
        return cls(filters, enabled=bool(cfg.get("enabled", True)))

    def run(self, ctx: FilterContext) -> ChainResult:
        if not self.enabled:
            return ChainResult(True, [])
        results: List[FilterResult] = []
        for flt in self.filters:
            if not flt.enabled:
                continue
            try:
                res = flt.evaluate(ctx)
            except Exception as exc:  # noqa: BLE001 - 单关异常不拖垮整条链
                res = flt.skipped(f"关卡异常：{type(exc).__name__} {str(exc)[:60]}")
            results.append(res)
            stat = self.counts.setdefault(
                flt.key, {"checked": 0, "passed": 0, "blocked": 0, "skipped": 0}
            )
            stat["checked"] += 1
            if res.skipped:
                stat["skipped"] += 1
            elif res.passed:
                stat["passed"] += 1
            else:
                stat["blocked"] += 1
                if len(self.blocked_examples) < 50:
                    self.blocked_examples.append({
                        "code": ctx.code, "name": ctx.name,
                        "by": flt.key, "reason": res.reason,
                    })
                return ChainResult(False, results, blocked_by=flt.key, reason=res.reason)
        return ChainResult(True, results)

    def stats(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "counts": {k: dict(v) for k, v in self.counts.items()},
            "blocked_examples": list(self.blocked_examples),
        }

    def describe(self) -> str:
        lines = []
        for key, stat in self.counts.items():
            label = next((f.label for f in self.filters if f.key == key), key)
            lines.append(
                f"{label}：检查 {stat['checked']}，通过 {stat['passed']}，"
                f"拦截 {stat['blocked']}，数据不足 {stat['skipped']}"
            )
        return "\n".join(lines)


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """读取本地配置；文件不存在/损坏时用默认值，保证扫描永远能跑。"""
    target = Path(path) if path else CONFIG_PATH
    try:
        data = json.loads(target.read_text("utf-8"))
        if isinstance(data, dict):
            merged = json.loads(json.dumps(DEFAULT_CONFIG))
            merged.update({k: v for k, v in data.items() if k != "filters"})
            base_filters = merged.get("filters") or {}
            for key, spec in (data.get("filters") or {}).items():
                if key in base_filters and isinstance(spec, Mapping):
                    base_filters[key].update(spec)
                else:
                    base_filters[key] = spec
            merged["filters"] = base_filters
            return merged
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        pass
    return json.loads(json.dumps(DEFAULT_CONFIG))


def _num(value: Any) -> Optional[float]:
    try:
        if value is None or str(value).strip() in ("", "-", "--", "nan"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
