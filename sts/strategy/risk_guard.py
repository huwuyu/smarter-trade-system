"""组合级动态风控：行业集中度、总敞口上限、组合回撤熔断。

单股风控（跌停/公告/ATR 止损）解决"这一笔该不该做"，
组合风控解决"这一笔做了之后，整个账户还活着吗"：

- **行业集中度**：加入后单一行业占比不得超过 ``max_industry_weight``（默认 30%）；
- **总敞口**：按市场状态限制总仓位（risk_off 默认 30%、neutral 70%）；
- **回撤熔断**：账户总资产从峰值回撤超过 ``max_drawdown``（默认 15%）后，
  新增买入一律归零，只保留防守；
- **数据缺失**：持仓读不到 / 格式非法时，按保守单票上限（默认 5%）处理，
  宁可少买，不可因为"没数据"而放大风险。

只依赖 pandas 与本地 JSON，不引入任何组合管理中间件。
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from sts.paths import DATA_DIR

_UNKNOWN_INDUSTRIES = {"", "—", "-", "--", "nan", "none", "null", "未分类", "未知", "其他", "其它"}
_STATE_LOCK = threading.Lock()
DEFAULT_STATE_PATH = DATA_DIR / "risk_state.json"

# 与 portfolio_store 相同的口径：取不到行业时不能把"没有行业"当成一个行业。
UNKNOWN_INDUSTRY = "未分类"

# 全局开关：STS_RISK_GUARD=0 可临时关闭组合修正（回滚用），默认开启。
RISK_GUARD_ENABLED = os.getenv("STS_RISK_GUARD", "1").strip().lower() not in (
    "0", "false", "no", "off",
)


@dataclass(frozen=True)
class RiskLimits:
    max_industry_weight: float = 0.30
    max_total_exposure: Dict[str, float] = field(default_factory=lambda: {
        "risk_on": 0.90,
        "neutral": 0.70,
        "unknown": 0.60,
        "risk_off": 0.30,
    })
    fallback_single_weight: float = 0.05
    max_drawdown: float = 0.15

    def exposure_cap(self, regime: str) -> float:
        return float(self.max_total_exposure.get(str(regime or "unknown"), 0.60))


@dataclass
class GuardResult:
    position: float
    raw_position: float
    reasons: list
    blocked: bool = False
    industry: Optional[str] = None
    industry_weight: Optional[float] = None
    total_exposure: Optional[float] = None
    drawdown: Optional[float] = None
    valid: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "position": round(self.position, 4),
            "raw_position": round(self.raw_position, 4),
            "reasons": list(self.reasons),
            "blocked": bool(self.blocked),
            "industry": self.industry,
            "industry_weight": None if self.industry_weight is None else round(self.industry_weight, 4),
            "total_exposure": None if self.total_exposure is None else round(self.total_exposure, 4),
            "drawdown": None if self.drawdown is None else round(self.drawdown, 4),
            "valid": bool(self.valid),
        }


def _clean_industry(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return None if text.lower() in _UNKNOWN_INDUSTRIES else text


class PortfolioRiskGuard:
    """持仓快照 + 限额，对单股建议仓位做组合维度修正。"""

    def __init__(
        self,
        *,
        sector_weights: Dict[str, float],
        total_exposure: float,
        total_assets: float,
        peak_assets: Optional[float] = None,
        limits: Optional[RiskLimits] = None,
        valid: bool = True,
        holdings: Optional[pd.DataFrame] = None,
    ) -> None:
        self.sector_weights = dict(sector_weights or {})
        self.total_exposure = max(0.0, float(total_exposure or 0.0))
        self.total_assets = max(0.0, float(total_assets or 0.0))
        self.peak_assets = float(peak_assets or self.total_assets or 0.0)
        self.limits = limits or RiskLimits()
        self.valid = bool(valid)
        self.holdings = holdings

    # -- 构造 ---------------------------------------------------------------
    @classmethod
    def from_portfolio(
        cls,
        df: Optional[pd.DataFrame],
        meta: Optional[Dict[str, Any]] = None,
        *,
        limits: Optional[RiskLimits] = None,
        state_path: Optional[Path] = DEFAULT_STATE_PATH,
    ) -> "PortfolioRiskGuard":
        limits = limits or RiskLimits()
        meta = meta or {}
        try:
            if df is None or df.empty:
                raise ValueError("empty portfolio")
            from sts.data.portfolio_store import portfolio_summary

            summary = portfolio_summary(df, meta)
            total_assets = float(summary.get("total_assets") or 0.0)
            market_value = float(summary.get("market_value") or 0.0)
            if total_assets <= 0:
                raise ValueError("total assets unavailable")
            sector = {}
            sector_pct = summary.get("sector_pct")
            if sector_pct is not None:
                # 行业集中度统一按「占总资产」口径，与单股仓位保持同一分母
                scale = (market_value / total_assets) if total_assets else 0.0
                for name, pct in sector_pct.items():
                    key = _clean_industry(name)
                    if key:
                        sector[key] = float(pct) / 100.0 * scale
            peak = _read_peak(state_path)
            peak = max(peak or 0.0, total_assets)
            _write_peak(state_path, peak)
            return cls(
                sector_weights=sector,
                total_exposure=market_value / total_assets if total_assets else 0.0,
                total_assets=total_assets,
                peak_assets=peak,
                limits=limits,
                valid=True,
                holdings=df,
            )
        except Exception:  # noqa: BLE001 - 任何异常都降级为保守模式
            return cls(
                sector_weights={},
                total_exposure=0.0,
                total_assets=0.0,
                peak_assets=0.0,
                limits=limits,
                valid=False,
                holdings=df,
            )

    # -- 核心 ---------------------------------------------------------------
    def adjust(
        self,
        code: str,
        raw_position: float,
        *,
        industry: Any = None,
        regime: str = "unknown",
    ) -> GuardResult:
        """返回组合约束后的仓位（占总资产比例）与触发原因。"""
        reasons: list = []
        try:
            raw = max(0.0, float(raw_position or 0.0))
        except (TypeError, ValueError):
            raw = 0.0

        if raw <= 0:
            return GuardResult(0.0, raw, [], industry=_clean_industry(industry))

        if not self.valid or self.total_assets <= 0:
            allowed = min(raw, self.limits.fallback_single_weight)
            if allowed < raw:
                reasons.append(
                    f"持仓数据缺失/非法，按保守单票上限 {self.limits.fallback_single_weight * 100:.0f}% 处理"
                )
            return GuardResult(allowed, raw, reasons, blocked=allowed <= 0,
                               industry=_clean_industry(industry), valid=False)

        drawdown = 0.0
        if self.peak_assets > 0:
            drawdown = max(0.0, 1.0 - self.total_assets / self.peak_assets)
        if drawdown >= self.limits.max_drawdown:
            return GuardResult(
                0.0, raw,
                [f"组合回撤 {drawdown * 100:.1f}% 超过上限 {self.limits.max_drawdown * 100:.0f}%，"
                 "暂停新增买入"],
                blocked=True, drawdown=drawdown, industry=_clean_industry(industry),
                total_exposure=self.total_exposure,
            )

        position = raw
        sector = _clean_industry(industry)
        industry_weight = self.sector_weights.get(sector, 0.0) if sector else None

        if sector:
            room = max(0.0, self.limits.max_industry_weight - industry_weight)
            if position > room:
                position = room
                reasons.append(
                    f"行业「{sector}」占比 {industry_weight * 100:.1f}%，"
                    f"加入后超过 {self.limits.max_industry_weight * 100:.0f}% 上限"
                )

        cap = self.limits.exposure_cap(regime)
        room_total = max(0.0, cap - self.total_exposure)
        if position > room_total:
            position = room_total
            reasons.append(
                f"总仓位 {self.total_exposure * 100:.1f}%，"
                f"当前市场（{regime}）上限 {cap * 100:.0f}%"
            )

        blocked = position <= 0
        if blocked and not reasons:
            reasons.append("组合风险配额已用尽")
        return GuardResult(
            position, raw, reasons, blocked=blocked,
            industry=sector, industry_weight=industry_weight,
            total_exposure=self.total_exposure, drawdown=drawdown,
        )


def _read_peak(path: Optional[Path]) -> Optional[float]:
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text("utf-8"))
        return float(data.get("peak_total_assets") or 0.0) or None
    except Exception:  # noqa: BLE001
        return None


def _write_peak(path: Optional[Path], peak: float) -> None:
    if not path:
        return
    try:
        with _STATE_LOCK:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(
                json.dumps({"peak_total_assets": round(float(peak), 2)}, ensure_ascii=False),
                "utf-8",
            )
    except Exception:  # noqa: BLE001
        pass
