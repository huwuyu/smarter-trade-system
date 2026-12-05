"""期货详情接口：报价 + 日 K + 分时 + 本地指标 + AI 分析。

- 只接受 :data:`COMMODITY_GROUPS` 里登记的合约代码，其余一律 404，避免任意代码请求上游。
- 上游读取经 :mod:`sts.api.cache` 缓存；AI 分析与股票详情一样按 ``use_llm`` / ``force`` 进缓存键。
- AI 输出固定附「非投资建议」标注；无 Key 或调用失败时降级为本地规则结论，不报 500。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from sts.api.cache import cached, invalidate
from sts.api.serializers import clean

router = APIRouter(tags=["futures"])

QUOTE_TTL = 30
HISTORY_TTL = 300
AI_TTL = 120
DISCLAIMER = "以上仅为技术面信息整理，不构成投资建议。"


def _resolve(code: str) -> dict[str, str]:
    from sts.data.futures_detail import contract_meta

    meta = contract_meta(code)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"未知期货合约：{code}")
    return meta


def _load_detail(meta: dict[str, str], lookback: int = 250) -> dict[str, Any]:
    from sts.data import futures_detail as fd
    from sts.data.global_market import _get_text

    code, kind = meta["code"], meta["kind"]
    quote_text = _get_text("https://hq.sinajs.cn/list=" + code)
    quote = fd.parse_quote(code, quote_text)

    try:
        daily_text = _get_text(fd._DAILY_URL[kind].format(symbol=code.split("_", 1)[1]), referer="https://finance.sina.com.cn/")
        bars = fd.parse_daily(daily_text, kind)
    except Exception:  # noqa: BLE001 - 日 K 失败降级为空，报价仍可显示
        bars = []
    return fd.build_detail(code, meta, bars, quote, lookback=lookback)


@router.get("/futures/{code}/detail")
def futures_detail(code: str, lookback: int = Query(250, ge=60, le=1200)) -> dict[str, Any]:
    """期货详情一次性数据（报价条 + 日 K + 本地指标 + 本地规则）。

    lookback 控制返回给前端的 K 线根数；切周 K / 月 K 时传 1200 保证均线算得出来。
    """
    meta = _resolve(code)
    detail = cached(f"futures-detail:{code}:{lookback}", QUOTE_TTL, lambda: _load_detail(meta, lookback))
    intra = cached(f"futures-intraday:{code}", QUOTE_TTL, lambda: _load_intraday(meta))
    return clean({**detail, "intraday": intra})


def _load_intraday(meta: dict[str, str]) -> list[dict[str, Any]]:
    from sts.data import futures_detail as fd
    from sts.data.global_market import _get_text

    code, kind = meta["code"], meta["kind"]
    try:
        text = _get_text(fd._MINUTE_URL[kind].format(symbol=code.split("_", 1)[1]), referer="https://finance.sina.com.cn/")
        return fd.parse_minute(text, kind)
    except Exception:  # noqa: BLE001 - 分时失败不影响主图以外的内容
        return []


@router.get("/futures/{code}/intraday")
def futures_intraday(code: str) -> dict[str, Any]:
    meta = _resolve(code)
    return clean({"rows": cached(f"futures-intraday:{code}", QUOTE_TTL, lambda: _load_intraday(meta))})


def _ai_text(detail: dict[str, Any], use_llm: bool) -> dict[str, Any]:
    """本地规则结论永远可用；大模型只做叙述性整理，失败则降级。"""
    from sts.data import futures_detail as fd

    rules = detail.get("rules") or []
    local_lines = [f"- **{r['item']}**：{r['view']}（{r['basis']}）" for r in rules]
    local_md = "\n".join(local_lines) or "- 暂无可用的本地规则结论"

    if not use_llm:
        return {"engine": "本地规则引擎", "source": "local", "model": "", "fallback_reason": [], "markdown": local_md}

    from sts.services import llm_router
    from sts.services.app_settings import effective_ai_config

    try:
        cfg = effective_ai_config()
        if not cfg.get("api_key"):
            return {"engine": "本地规则引擎", "source": "local", "model": "", "fallback_reason": ["未配置大模型 API Key"], "markdown": local_md}
        router_obj = llm_router.build_router(cfg["base_url"], cfg["api_key"], cfg["model"])
        system, user = fd.ai_prompt_payload(detail)
        text = router_obj.complete(system, user)
        return {
            "engine": "大模型",
            "source": "llm",
            "model": str(cfg.get("model") or ""),
            "fallback_reason": [],
            "markdown": text,
        }
    except Exception as exc:  # noqa: BLE001 - 大模型失败降级为本地规则，不报 500
        return {
            "engine": "本地规则（大模型降级）",
            "source": "local_fallback",
            "model": "",
            "fallback_reason": [str(exc)[:160]],
            "markdown": local_md,
        }


@router.post("/futures/{code}/ai")
def futures_ai(code: str, use_llm: bool = Query(True), force: bool = Query(False)) -> dict[str, Any]:
    """期货 AI 分析。``use_llm`` 进缓存键，避免本地结论与大模型结论互相覆盖。"""
    meta = _resolve(code)
    key = f"futures-ai:{code}:{'llm' if use_llm else 'local'}"
    if force:
        invalidate(key)

    def _load() -> dict[str, Any]:
        detail = cached(f"futures-detail:{code}", QUOTE_TTL, lambda: _load_detail(meta))
        payload = _ai_text(detail, use_llm)
        return {
            "code": code,
            "name": meta["name"],
            "asof": (detail.get("quote") or {}).get("asof", ""),
            "disclaimer": DISCLAIMER,
            "data_source": "新浪期货行情与日 K（本地计算）",
            **payload,
        }

    return clean(cached(key, AI_TTL, _load))
