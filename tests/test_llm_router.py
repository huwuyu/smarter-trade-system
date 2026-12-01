"""LLM 路由测试：顺序切换、熔断、配置解析。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

STS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STS))

from sts.services import llm_router as lr  # noqa: E402


def _provider(name: str, key: str = "k") -> lr.LLMProvider:
    return lr.LLMProvider(name=name, base_url="https://example.com/v1",
                          api_key=key, model="m")


class RouterTest(unittest.TestCase):
    def test_fallback_to_second_provider(self):
        calls = []

        def transport(provider, system, user):
            calls.append(provider.name)
            if provider.name == "主":
                raise RuntimeError("timeout")
            return '{"ok": true}'

        router = lr.LLMRouter([_provider("主"), _provider("备")],
                              transport={"openai": transport},
                              sleep=lambda s: None)
        text = router.complete("sys", "user")
        self.assertIn("ok", text)
        self.assertEqual(calls, ["主", "备"])
        self.assertEqual(router.last_provider, "备(m)")

    def test_all_fail_raises_with_attempts(self):
        def transport(provider, system, user):
            raise RuntimeError("401")

        router = lr.LLMRouter([_provider("a"), _provider("b")],
                              transport={"openai": transport},
                              sleep=lambda s: None)
        with self.assertRaises(lr.LLMUnavailable) as ctx:
            router.complete("s", "u")
        self.assertEqual(len(ctx.exception.attempts), 2)

    def test_breaker_skips_after_three_failures(self):
        calls = []

        def transport(provider, system, user):
            calls.append(1)
            raise RuntimeError("boom")

        router = lr.LLMRouter([_provider("a")], transport={"openai": transport},
                              sleep=lambda s: None)
        for _ in range(5):
            with self.assertRaises(lr.LLMUnavailable):
                router.complete("s", "u")
        self.assertEqual(len(calls), 3)

    def test_router_is_callable_for_diagnosis_pipeline(self):
        router = lr.LLMRouter([_provider("a")],
                              transport={"openai": lambda *a: '{"ok": true}'},
                              sleep=lambda s: None)
        self.assertTrue(callable(router))
        self.assertIn("ok", router("sys", "user"))

    def test_empty_response_is_failure(self):
        router = lr.LLMRouter([_provider("a")],
                              transport={"openai": lambda *a: "  "},
                              sleep=lambda s: None)
        with self.assertRaises(lr.LLMUnavailable):
            router.complete("s", "u")


class ConfigTest(unittest.TestCase):
    def test_collect_primary_fallback_and_ollama(self):
        secrets = {
            "AI_PROVIDERS": '[{"name": "通义", "base_url": "https://dashscope.example/v1",'
                            ' "api_key": "k2", "model": "qwen"}]',
            "AI_FALLBACK_API_KEY": "k3",
            "AI_FALLBACK_BASE_URL": "https://fb.example/v1",
            "AI_FALLBACK_MODEL": "fb-model",
            "AI_OLLAMA_ENABLED": "true",
        }
        providers = lr.collect_providers(
            {"base_url": "https://api.deepseek.com/v1", "api_key": "k1", "model": "deepseek-chat"},
            secrets=secrets, environ={},
        )
        names = [p.name for p in providers]
        self.assertEqual(names[0], "主模型")
        self.assertIn("通义", names)
        self.assertIn("备用1", names)
        self.assertTrue(any(p.kind == "ollama" for p in providers))

    def test_dedup_and_unusable_dropped(self):
        secrets = {
            "AI_FALLBACK_API_KEY": "",
            "AI_FALLBACK_BASE_URL": "",
            "AI_FALLBACK_MODEL": "",
        }
        primary = {"base_url": "https://x/v1", "api_key": "k", "model": "m"}
        providers = lr.collect_providers(primary, secrets=secrets, environ={})
        self.assertEqual(len(providers), 1)

    def test_build_router_with_explicit_secrets(self):
        router = lr.build_router("https://api.deepseek.com/v1", "k", "deepseek-chat",
                                 secrets={}, environ={})
        self.assertTrue(router.available())
        self.assertEqual(router.labels(), ["主模型(deepseek-chat)"])

    def test_provider_without_key_is_unusable(self):
        self.assertFalse(_provider("x", key="").usable())
        ollama = lr.LLMProvider(name="o", base_url="http://127.0.0.1:11434", model="q", kind="ollama")
        self.assertTrue(ollama.usable())


if __name__ == "__main__":
    unittest.main()
