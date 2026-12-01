"""AI/界面设置的读写（secrets.toml + 环境变量）。"""
from __future__ import annotations

import os
import re

from sts.core.constants import DEFAULT_BASE_URL, DEFAULT_MODEL
from sts.paths import PROJECT_ROOT


def secret_value(key: str) -> str:
    try:
        import streamlit as st

        return str(st.secrets.get(key, "") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def env_api_key() -> str:
    return (
        secret_value("AI_API_KEY")
        or secret_value("DEEPSEEK_API_KEY")
        or os.getenv("AI_API_KEY")
        or os.getenv("DEEPSEEK_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()


def default_base_url() -> str:
    return (
        secret_value("AI_BASE_URL")
        or os.getenv("AI_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or DEFAULT_BASE_URL
    ).strip()


def default_model() -> str:
    return secret_value("AI_MODEL") or os.getenv("AI_MODEL") or DEFAULT_MODEL


def save_ai_secrets(api_key: str, base_url: str, model: str) -> None:
    """写回 .streamlit/secrets.toml，保留其他配置。"""
    path = PROJECT_ROOT / ".streamlit" / "secrets.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(
                r"\s*(AI_API_KEY|DEEPSEEK_API_KEY|OPENAI_API_KEY|AI_BASE_URL|AI_MODEL)\s*=",
                line,
            ):
                continue
            lines.append(line)

    def _esc(value: str) -> str:
        return str(value).replace("\\", "\\\\").replace('"', '\\"')

    lines.extend([
        f'AI_API_KEY = "{_esc(api_key)}"',
        f'AI_BASE_URL = "{_esc(base_url)}"',
        f'AI_MODEL = "{_esc(model)}"',
    ])
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def effective_ai_config() -> dict[str, str]:
    """当前生效的 AI 配置：session 优先，其次 secrets/环境变量。"""
    import streamlit as st

    return {
        "engine_choice": str(
            st.session_state.get("settings_engine_choice")
            or "自动（优先大模型）"
        ),
        "api_key": str(st.session_state.get("settings_api_key") or env_api_key()),
        "base_url": str(
            st.session_state.get("settings_base_url") or default_base_url()
        ).strip().rstrip("/"),
        "model": str(st.session_state.get("settings_model") or default_model()).strip(),
    }
