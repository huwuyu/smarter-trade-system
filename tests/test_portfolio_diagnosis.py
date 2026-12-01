"""portfolio_diagnosis 单元测试：逐只结构、组合闸门、校验与降级，不联网。

运行：cd sts && .venv/bin/python -m unittest tests.test_portfolio_diagnosis -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import portfolio_diagnosis as pf  # noqa: E402


def make_df(closes, wick=0.004, seed=7):
    closes = np.asarray(closes, dtype=float)
    rng = np.random.default_rng(seed)
    n = len(closes)
    op = np.r_[closes[0], closes[:-1]]
    hi = np.maximum(op, closes) * (1 + wick * rng.random(n))
    lo = np.minimum(op, closes) * (1 - wick * rng.random(n))
    return pd.DataFrame({
        "日期": pd.date_range("2026-01-01", periods=n, freq="B"),
        "开盘": op, "收盘": closes, "最高": hi, "最低": lo,
        "成交量": np.full(n, 1e6), "成交额": np.full(n, 1e8),
    })


UP = make_df([10 * 1.006 ** k for k in range(80)])
DOWN = make_df([20 * 0.994 ** k for k in range(80)])

LOW_RISK_STATS = {
    "as_of": "2026-11-28",
    "position_ratio": 55.0,
    "top1": 20.0,
    "top3": 30.0,
    "hhi": 0.08,
    "floating_pnl_pct": 3.0,
    "day_pnl_pct": 0.5,
    "sectors": [{"name": "银行", "pct": 20.0}],
    "sector_coverage": 80.0,
}


def make_holdings(bars_map=None, weights=(50.0, 50.0), pnl=(4.0, -2.0)):
    bars_map = bars_map or {}
    df = pd.DataFrame([
        {"代码": "600000", "名称": "甲", "盈亏比例": pnl[0], "板块": "银行", "资产类型": "股票"},
        {"代码": "600001", "名称": "乙", "盈亏比例": pnl[1], "板块": "科技", "资产类型": "股票"},
    ])
    return pf.build_holdings(df, pd.Series(weights, index=df.index), bars_map)


def good_diag(holdings):
    return {
        "portfolio_stance": "neutral",
        "structure_read": "两只持仓结构都还在趋势里。",
        "concentration_risk": "low",
        "dominant_risk": "没有显著风险。",
        "holding_views": [
            {"code": h["code"], "view": "hold", "reason": "结构未破"}
            for h in holdings if h.get("code")
        ],
        "watch_points": ["关注 MA20"],
    }


class StructureVoteTest(unittest.TestCase):
    def _snap(self, **kw):
        base = {
            "regime": "tight_channel", "regime_cn": "紧通道",
            "always_in": "long", "always_in_cn": "多头",
            "atr_pct": 1.0, "breakout": {}, "always_in_detail": {"dist_ema_pct": 2.0},
        }
        base.update(kw)
        return base

    def test_long_is_hold(self):
        self.assertEqual(pf.structure_vote(self._snap())["view"], "hold")

    def test_short_is_exit_watch(self):
        vote = pf.structure_vote(self._snap(always_in="short", always_in_cn="空头"))
        self.assertEqual(vote["view"], "exit_watch")

    def test_short_weak_is_trim(self):
        vote = pf.structure_vote(self._snap(always_in="short_weak", always_in_cn="偏空"))
        self.assertEqual(vote["view"], "trim")

    def test_failed_breakout_is_trim(self):
        vote = pf.structure_vote(self._snap(breakout={"failed": True}))
        self.assertEqual(vote["view"], "trim")

    def test_below_ema_beyond_3pct_is_trim(self):
        vote = pf.structure_vote(self._snap(always_in_detail={"dist_ema_pct": -3.5}))
        self.assertEqual(vote["view"], "trim")

    def test_extreme_regime_is_observe(self):
        vote = pf.structure_vote(self._snap(regime="extreme_tr", regime_cn="极端区间"))
        self.assertEqual(vote["view"], "observe")

    def test_no_snap_is_observe(self):
        self.assertEqual(pf.structure_vote(None)["view"], "observe")

    def test_stop_is_two_atr(self):
        self.assertEqual(pf.structure_vote(self._snap(atr_pct=1.25))["stop_pct"], 2.5)


class BuildHoldingsTest(unittest.TestCase):
    def test_missing_bars_keeps_holding(self):
        holdings = make_holdings({"600000": UP})
        self.assertEqual(len(holdings), 2)
        by_code = {h["code"]: h for h in holdings}
        self.assertTrue(by_code["600000"]["snap"])
        self.assertIsNone(by_code["600001"]["snap"])
        self.assertEqual(by_code["600001"]["vote"]["view"], "observe")

    def test_empty_code_is_kept_for_display(self):
        df = pd.DataFrame([{"代码": "", "名称": "ETF", "盈亏比例": 1.0,
                            "板块": "宽基", "资产类型": "ETF"}])
        holdings = pf.build_holdings(df, None, {})
        self.assertEqual(len(holdings), 1)
        self.assertEqual(holdings[0]["weight"], 0.0)


class DecideTest(unittest.TestCase):
    def _snapshot(self, stats):
        holdings = make_holdings({"600000": UP, "600001": UP})
        return pf.portfolio_snapshot(holdings, stats)

    def test_low_risk_is_constructive(self):
        decision = pf.decide_portfolio(self._snapshot(LOW_RISK_STATS))
        self.assertEqual(decision["stance"], "constructive")
        self.assertTrue(decision["trace"][-1]["passed"])

    def test_medium_risk_is_neutral(self):
        stats = dict(LOW_RISK_STATS, top3=50.0)
        decision = pf.decide_portfolio(self._snapshot(stats))
        self.assertEqual(decision["stance"], "neutral")

    def test_high_concentration_is_defensive(self):
        stats = dict(LOW_RISK_STATS, top1=45.0, top3=80.0)
        decision = pf.decide_portfolio(self._snapshot(stats))
        self.assertEqual(decision["stance"], "defensive")
        self.assertFalse(decision["trace"][-1]["passed"])

    def test_unknown_sector_is_not_treated_as_industry(self):
        holdings = make_holdings({"600000": UP, "600001": UP})
        stats = dict(
            LOW_RISK_STATS,
            sectors=[{"name": "未分类", "pct": 100.0}],
            sector_coverage=0.0,
        )
        snapshot = pf.portfolio_snapshot(holdings, stats)
        decision = pf.decide_portfolio(snapshot)
        p3 = next(t for t in decision["trace"] if t["node"] == "P3")
        self.assertTrue(p3["passed"])
        self.assertIn("没有可识别", p3["detail"])
        self.assertEqual(decision["stance"], "constructive")

    def test_partial_sector_coverage_skips_industry_gate(self):
        holdings = make_holdings({"600000": UP, "600001": UP})
        stats = dict(
            LOW_RISK_STATS,
            sectors=[{"name": "银行", "pct": 50.0}],
            sector_coverage=50.0,
        )
        decision = pf.decide_portfolio(pf.portfolio_snapshot(holdings, stats))
        p3 = next(t for t in decision["trace"] if t["node"] == "P3")
        self.assertTrue(p3["passed"])
        self.assertIn("覆盖 50.0%", p3["detail"])

    def test_weak_weight_is_defensive(self):
        holdings = make_holdings({"600000": DOWN, "600001": DOWN})
        snapshot = pf.portfolio_snapshot(holdings, LOW_RISK_STATS)
        decision = pf.decide_portfolio(snapshot)
        self.assertGreaterEqual(snapshot["weak_weight"], 90)
        self.assertEqual(decision["stance"], "defensive")

    def test_no_structure_data_is_defensive(self):
        holdings = make_holdings({})
        snapshot = pf.portfolio_snapshot(holdings, LOW_RISK_STATS)
        decision = pf.decide_portfolio(snapshot)
        self.assertEqual(decision["stance"], "defensive")
        self.assertEqual(decision["trace"][0]["node"], "P0")

    def test_conflict_flag_when_model_differs(self):
        snapshot = self._snapshot(LOW_RISK_STATS)
        diag = {
            "portfolio_stance": "defensive",
            "holding_views": [{"code": "600000", "view": "trim", "reason": "x"}],
        }
        decision = pf.decide_portfolio(snapshot, diag)
        self.assertTrue(decision["stance_conflict"])
        action = next(a for a in decision["actions"] if a["code"] == "600000")
        self.assertTrue(action["conflict"])


class BuildStatsTest(unittest.TestCase):
    def test_placeholder_sector_is_excluded_and_coverage_computed(self):
        summary = {
            "sector_pct": pd.Series({"—": 80.0, "银行": 20.0}),
            "position_ratio": 50.0,
        }
        stats = pf.build_stats(summary)
        self.assertEqual([s["name"] for s in stats["sectors"]], ["银行"])
        self.assertEqual(stats["sector_coverage"], 20.0)

    def test_all_unknown_sector_has_zero_coverage(self):
        summary = {"sector_pct": pd.Series({"未分类": 100.0}), "position_ratio": 50.0}
        stats = pf.build_stats(summary)
        self.assertEqual(stats["sectors"], [])
        self.assertEqual(stats["sector_coverage"], 0.0)


class PortfolioSummarySectorTest(unittest.TestCase):
    def test_placeholder_sector_is_relabelled(self):
        from sts.data.portfolio_store import portfolio_summary

        df = pd.DataFrame([
            {"代码": "510310", "名称": "沪深300ETF", "市值": 1000.0,
             "持仓数量": 100, "成本价": 10.0, "浮动盈亏": 0.0, "板块": "—"},
            {"代码": "600000", "名称": "甲", "市值": 1000.0,
             "持仓数量": 100, "成本价": 10.0, "浮动盈亏": 0.0, "板块": "银行"},
        ])
        summary = portfolio_summary(df, {"available_cash": 0.0})
        self.assertNotIn("—", summary["sector_pct"].index)
        self.assertIn("未分类", summary["sector_pct"].index)
        self.assertIn("银行", summary["sector_pct"].index)


class ValidateTest(unittest.TestCase):
    def setUp(self):
        holdings = make_holdings({"600000": UP, "600001": UP})
        self.snapshot = pf.portfolio_snapshot(holdings, LOW_RISK_STATS)

    def test_local_diagnosis_passes(self):
        diag = pf.local_diagnosis(self.snapshot)
        result = pf.validate_diagnosis(diag, self.snapshot)
        self.assertTrue(result["ok"], result["errors"])

    def test_unknown_code_is_error(self):
        diag = good_diag(self.snapshot["holdings"])
        diag["holding_views"].append({"code": "999999", "view": "hold", "reason": "x"})
        result = pf.validate_diagnosis(diag, self.snapshot)
        self.assertFalse(result["ok"])
        self.assertTrue(any("999999" in e for e in result["errors"]))

    def test_bad_stance_is_error(self):
        diag = good_diag(self.snapshot["holdings"])
        diag["portfolio_stance"] = "bullish"
        result = pf.validate_diagnosis(diag, self.snapshot)
        self.assertFalse(result["ok"])

    def test_forbidden_field_is_safety_error(self):
        diag = good_diag(self.snapshot["holdings"])
        diag["weight"] = 30
        result = pf.validate_diagnosis(diag, self.snapshot)
        self.assertFalse(result["ok"])
        self.assertTrue(any(e.startswith("safety:") for e in result["errors"]))

    def test_missing_holding_is_warning(self):
        diag = good_diag(self.snapshot["holdings"])
        diag["holding_views"] = [diag["holding_views"][0]]
        result = pf.validate_diagnosis(diag, self.snapshot)
        self.assertTrue(result["ok"])
        self.assertTrue(any("未覆盖" in w for w in result["warnings"]))

    def test_normalize_chinese_enums(self):
        raw = {
            "portfolio_stance": "防守",
            "concentration_risk": "高",
            "structure_read": "结构弱",
            "dominant_risk": "集中",
            "holding_views": [{"code": "600000", "view": "减仓", "reason": "破位"}],
        }
        diag, notes = pf.normalize_diagnosis(raw, self.snapshot)
        self.assertEqual(diag["portfolio_stance"], "defensive")
        self.assertEqual(diag["holding_views"][0]["view"], "trim")
        self.assertEqual(notes, [])


class RunTwoStageTest(unittest.TestCase):
    def setUp(self):
        self.holdings = make_holdings({"600000": UP, "600001": UP})

    def test_local_run_renders_report(self):
        result = pf.run_portfolio_two_stage(
            self.holdings, LOW_RISK_STATS, llm=None, audit=False
        )
        md = result["markdown"]
        self.assertEqual(result["diagnosis"]["_source"], "local")
        self.assertIn("## 二、持仓结构（PA 特征）", md)
        self.assertIn("## 三、决策（确定性闸门", md)
        self.assertIn("600000", md)

    def test_good_llm_json_is_used(self):
        payload = (
            '{"portfolio_stance":"neutral","structure_read":"两只都在通道里",'
            '"concentration_risk":"low","dominant_risk":"无明显风险",'
            '"holding_views":[{"code":"600000","view":"hold","reason":"结构未破"},'
            '{"code":"600001","view":"hold","reason":"结构未破"}],'
            '"watch_points":["关注 MA20"]}'
        )
        calls = []

        def llm(system, user):
            calls.append(user)
            return payload

        result = pf.run_portfolio_two_stage(self.holdings, LOW_RISK_STATS, llm=llm, audit=False)
        self.assertEqual(result["diagnosis"]["_source"], "llm")
        self.assertEqual(len(calls), 1)
        self.assertIn("两只都在通道里", result["markdown"])

    def test_llm_router_object_is_accepted(self):
        from sts.services import llm_router as lr

        payload = (
            '{"portfolio_stance":"neutral","structure_read":"两只都在通道里",'
            '"concentration_risk":"low","dominant_risk":"无明显风险",'
            '"holding_views":[{"code":"600000","view":"hold","reason":"结构未破"},'
            '{"code":"600001","view":"hold","reason":"结构未破"}],'
            '"watch_points":["关注 MA20"]}'
        )
        router = lr.LLMRouter(
            [lr.LLMProvider(name="fake", base_url="https://example.com/v1",
                            api_key="k", model="m")],
            transport={"openai": lambda *a: payload},
            sleep=lambda s: None,
        )
        result = pf.run_portfolio_two_stage(
            self.holdings, LOW_RISK_STATS, llm=router, audit=False
        )
        self.assertEqual(result["diagnosis"]["_source"], "llm")
        self.assertEqual(result["attempts"][0]["ok"], True)

    def test_bad_json_retries_then_falls_back(self):
        calls = []

        def llm(system, user):
            calls.append(user)
            return "这不是 JSON"

        result = pf.run_portfolio_two_stage(self.holdings, LOW_RISK_STATS, llm=llm, audit=False)
        self.assertEqual(result["diagnosis"]["_source"], "local_fallback")
        self.assertEqual(len(calls), 2)
        self.assertIn("已降级", result["markdown"])

    def test_stance_mutation_on_retry_is_blocked(self):
        calls = []

        def llm(system, user):
            calls.append(user)
            if len(calls) == 1:
                # 未知代码 → schema 错误，允许重试
                return (
                    '{"portfolio_stance":"neutral","structure_read":"x",'
                    '"concentration_risk":"low","dominant_risk":"y",'
                    '"holding_views":[{"code":"999999","view":"hold","reason":"z"}]}'
                )
            # 重试时改了结论 → safety 错误，不再重试
            return (
                '{"portfolio_stance":"defensive","structure_read":"x",'
                '"concentration_risk":"low","dominant_risk":"y",'
                '"holding_views":[{"code":"600000","view":"trim","reason":"z"}]}'
            )

        result = pf.run_portfolio_two_stage(self.holdings, LOW_RISK_STATS, llm=llm, audit=False)
        self.assertEqual(result["diagnosis"]["_source"], "local_fallback")
        self.assertEqual(len(calls), 2)
        last_attempt = result["attempts"][-1]
        self.assertTrue(any("safety:" in e for e in last_attempt["errors"]))

    def test_audit_writes_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = pf.run_portfolio_two_stage(
                self.holdings, LOW_RISK_STATS, audit=True, audit_root=Path(tmp)
            )
            self.assertTrue(result["audit_path"])
            path = Path(result["audit_path"])
            self.assertTrue(path.exists())
            self.assertIn("portfolio", path.name)


if __name__ == "__main__":
    unittest.main()
