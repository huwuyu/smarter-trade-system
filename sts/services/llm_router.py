"""多 LLM 供应商路由：主用 -> 备用 -> 本地 Ollama，带熔断与失败切换。

为什么不用现成的 LiteLLM / OpenRouter：
STS 是纯本地轻量工具，只需要「按顺序试几个 OpenAI 兼容端点」这一件事，
不值得为此引入一个 SDK 和它的传递依赖。这里用标准库 + requests 实现：

- :class:`LLMProvider` 描述一个端点（base_url / api_key / model / kind）；
- :class:`LLMRouter` 依序调用，单个供应商连续失败 3 次后冷却 10 分钟；
- 失败不会抛给页面：全部不可用时抛 :class:`LLMUnavailable`，
  由 ``ai_diagnosis`` 降级为本地规则（页面永远有报告）。

配置方式（``.streamlit/secrets.toml``）::

    AI_API_KEY = "主模型 key"
    AI_BASE_URL = "https://api.deepseek.com/v1"
    AI_MODEL = "deepseek-chat"

    # 方式一：JSON 数组（推荐，字段最全）
    AI_PROVIDERS = '''[
      {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1",
       "api_key": "sk-...", "model": "deepseek-chat"},
      {"name": "通义", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
       "api_key": "sk-...", "model": "qwen-plus"},
      {"name": "Ollama", "kind": "ollama", "base_url": "http://127.0.0.1:11434",
       "model": "qwen2.5:7b"}
    ]'''

    # 方式二：逐个字段（无需 JSON）
    AI_FALLBACK_API_KEY = "..."
    AI_FALLBACK_BASE_URL = "..."
    AI_FALLBACK_MODEL = "..."
    AI_FALLBACK_1_API_KEY = "..."   # 可继续 _2 / _3
    AI_OLLAMA_ENABLED = true
    AI_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
    AI_OLLAMA_MODEL = "qwen2.5:7b"

也可以直接用环境变量 ``LLM_ROUTER``（JSON 数组）或同名 ``AI_FALLBACK_*``。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

import requests

from sts.core.breaker import CircuitBreaker, call_with_backoff

DEFAULT_TIMEOUT = 60
DEFAULT_ATTEMPTS = 1


class LLMUnavailable(RuntimeError):
    """所有供应商都不可用。``attempts`` 记录每个供应商的失败原因。"""

    def __init__(self, message: str, attempts: Optional[List[Dict[str, str]]] = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


@dataclass
class LLMProvider:
    name: str
    base_url: str
    api_key: str = ""
    model: str = "deepseek-chat"
    kind: str = "openai"  # openai | ollama
    timeout: int = DEFAULT_TIMEOUT

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], default_name: str = "") -> "LLMProvider":
        base = str(data.get("base_url") or data.get("base") or "").strip()
        kind = str(data.get("kind") or "").strip().lower()
        if not kind:
            kind = "ollama" if ("ollama" in base.lower() or ":11434" in base) else "openai"
        return cls(
            name=str(data.get("name") or default_name or base or "LLM").strip(),
            base_url=base,
            api_key=str(data.get("api_key") or "").strip(),
            model=str(data.get("model") or "deepseek-chat").strip(),
            kind=kind if kind in ("openai", "ollama") else "openai",
            timeout=int(data.get("timeout") or DEFAULT_TIMEOUT),
        )

    def usable(self) -> bool:
        if not self.base_url or not self.model:
            return False
        return self.kind == "ollama" or bool(self.api_key)

    def label(self) -> str:
        return f"{self.name}({self.model})"

    def fingerprint(self) -> str:
        return f"{self.kind}|{self.base_url.rstrip('/')}|{self.model}"


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "是")


def _parse_provider_list(raw: Any) -> List[LLMProvider]:
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [
        LLMProvider.from_mapping(item, default_name=f"备用{i + 1}")
        for i, item in enumerate(raw)
        if isinstance(item, Mapping)
    ]


def collect_providers(
    primary: Optional[Mapping[str, Any]] = None,
    secrets: Optional[Mapping[str, Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> List[LLMProvider]:
    """合并主用 + 备用 + Ollama 配置，按优先级返回去重后的供应商列表。"""
    secrets = secrets or {}
    environ = environ if environ is not None else os.environ
    providers: List[LLMProvider] = []

    if primary and str(primary.get("api_key") or "").strip():
        providers.append(LLMProvider.from_mapping(primary, default_name="主模型"))

    for raw in (secrets.get("AI_PROVIDERS"), environ.get("LLM_ROUTER")):
        providers.extend(_parse_provider_list(raw))

    def pick(key: str) -> str:
        value = secrets.get(key)
        if value in (None, ""):
            value = environ.get(key, "")
        return str(value or "").strip()

    # AI_FALLBACK_* / AI_FALLBACK_1_* / _2 / _3
    for suffix in ("", "_1", "_2", "_3"):
        key = str(pick(f"AI_FALLBACK{suffix}_API_KEY") or "")
        base = str(pick(f"AI_FALLBACK{suffix}_BASE_URL") or "")
        model = str(pick(f"AI_FALLBACK{suffix}_MODEL") or "")
        if key and base and model:
            providers.append(LLMProvider(
                name=str(pick(f"AI_FALLBACK{suffix}_NAME") or f"备用{suffix or 1}"),
                base_url=base, api_key=key, model=model,
            ))

    ollama_on = _truthy(pick("AI_OLLAMA_ENABLED")) or bool(pick("OLLAMA_BASE_URL"))
    if ollama_on:
        providers.append(LLMProvider(
            name="本地 Ollama",
            base_url=str(pick("AI_OLLAMA_BASE_URL") or pick("OLLAMA_BASE_URL")
                         or "http://127.0.0.1:11434"),
            model=str(pick("AI_OLLAMA_MODEL") or "qwen2.5:7b"),
            kind="ollama",
        ))

    seen: set[str] = set()
    out: List[LLMProvider] = []
    for provider in providers:
        if not provider.usable():
            continue
        mark = provider.fingerprint()
        if mark in seen:
            continue
        seen.add(mark)
        out.append(provider)
    return out


def _post_openai(provider: LLMProvider, system: str, user: str) -> str:
    base = provider.base_url.rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    resp = requests.post(
        endpoint,
        json={
            "model": provider.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": 1200,
            "stream": False,
        },
        headers={
            "Authorization": f"Bearer {provider.api_key}",
            "Content-Type": "application/json",
        },
        timeout=(10, provider.timeout),
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"接口 {resp.status_code}：{resp.text[:160]}")
    data = resp.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")


def _post_ollama(provider: LLMProvider, system: str, user: str) -> str:
    base = provider.base_url.rstrip("/")
    resp = requests.post(
        f"{base}/api/chat",
        json={
            "model": provider.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {"temperature": 0.2},
        },
        timeout=(10, provider.timeout),
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"接口 {resp.status_code}：{resp.text[:160]}")
    return ((resp.json().get("message") or {}).get("content") or "")


class LLMRouter:
    """按优先级调用供应商；任一成功即返回，全部失败抛 :class:`LLMUnavailable`。"""

    def __init__(
        self,
        providers: Sequence[LLMProvider],
        *,
        breaker: Optional[CircuitBreaker] = None,
        attempts: int = DEFAULT_ATTEMPTS,
        base_delay: float = 0.3,
        sleep: Callable[[float], None] = time.sleep,
        transport: Optional[Mapping[str, Callable[[LLMProvider, str, str], str]]] = None,
    ) -> None:
        self.providers = list(providers)
        self.breaker = breaker or CircuitBreaker(fail_threshold=3, cooldown=600.0)
        self.attempts = max(1, int(attempts))
        self.base_delay = max(0.0, float(base_delay))
        self._sleep = sleep
        self._transport = dict(transport or {"openai": _post_openai, "ollama": _post_ollama})
        self.last_provider: str = ""

    def available(self) -> bool:
        return bool(self.providers)

    def labels(self) -> List[str]:
        return [p.label() for p in self.providers]

    def _call(self, provider: LLMProvider, system: str, user: str) -> str:
        fn = self._transport.get(provider.kind) or _post_openai
        text = fn(provider, system, user)
        if not str(text or "").strip():
            raise RuntimeError("返回空内容")
        return str(text)

    def complete(self, system: str, user: str) -> str:
        """与 ``ai_diagnosis.http_llm`` 相同的调用签名，可直接当 ``llm=`` 传入。"""
        if not self.providers:
            raise LLMUnavailable("未配置任何可用的大模型供应商")
        failures: List[Dict[str, str]] = []
        for provider in self.providers:
            key = f"llm|{provider.name}"
            if not self.breaker.allow(key):
                left = int(self.breaker.cooldown_left(key))
                failures.append({"provider": provider.name, "error": f"熔断冷却中（{left}s）"})
                continue
            try:
                text = call_with_backoff(
                    lambda p=provider: self._call(p, system, user),
                    attempts=self.attempts,
                    base_delay=self.base_delay,
                    sleep=self._sleep,
                )
            except Exception as exc:  # noqa: BLE001
                self.breaker.record(key, False, str(exc))
                failures.append({"provider": provider.name, "error": str(exc)[:160]})
                continue
            self.breaker.record(key, True)
            self.last_provider = provider.label()
            return text
        raise LLMUnavailable(
            "所有大模型供应商均不可用：" + "；".join(f"{f['provider']}={f['error']}" for f in failures),
            failures,
        )

    def __call__(self, system: str, user: str) -> str:
        """兼容 ``Callable[[str, str], str]``：可直接 ``llm=router`` 传给诊断流程。"""
        return self.complete(system, user)

    def health(self) -> Dict[str, Any]:
        return {
            "providers": self.labels(),
            "last_provider": self.last_provider,
            "breaker": self.breaker.snapshot(),
        }


def build_router(
    base_url: str,
    api_key: str,
    model: str,
    *,
    secrets: Optional[Mapping[str, Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> LLMRouter:
    """从当前页面的主配置 + secrets/环境变量组装路由（UI 调用的入口）。"""
    if secrets is None:
        try:
            import streamlit as st  # 延迟导入，单元测试不需要 streamlit 上下文

            secrets = dict(st.secrets)
        except Exception:  # noqa: BLE001
            secrets = {}
    primary = {"base_url": base_url, "api_key": api_key, "model": model, "name": "主模型"}
    return LLMRouter(collect_providers(primary, secrets=secrets, environ=environ))
