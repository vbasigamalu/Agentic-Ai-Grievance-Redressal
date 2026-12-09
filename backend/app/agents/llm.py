"""Unified OpenAI-compatible LLM client supporting Ollama (primary) and Groq (fallback)."""

from __future__ import annotations

import json
import re
import socket
from typing import Any, Optional, Type, TypeVar
from urllib.parse import urlparse

from pydantic import BaseModel

from app.config import settings

OpenAI: Any = None  # Lazily imported unless patched by tests

T = TypeVar("T", bound=BaseModel)


def _extract_json_block(raw_text: str) -> dict[str, Any]:
    """Parse JSON even if wrapped in markdown code fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _provider_config(provider: str) -> Optional[tuple[str, str, str]]:
    """Return (base_url, api_key, model) for a configured provider, or None if unavailable."""
    name = provider.strip().lower()
    if name == "ollama":
        return (settings.ollama_base_url, "ollama", settings.ollama_model)
    if name == "groq":
        if not settings.groq_api_key:
            return None
        return (settings.groq_base_url, settings.groq_api_key, settings.groq_model)
    if name == "gemini":
        if not settings.gemini_api_key:
            return None
        return (
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            settings.gemini_api_key,
            settings.gemini_model,
        )
    if name == "openai":
        if not settings.openai_api_key:
            return None
        return ("https://api.openai.com/v1", settings.openai_api_key, settings.openai_model)
    return None


def _get_openai_cls() -> Any:
    if OpenAI is not None:
        return OpenAI
    from openai import OpenAI as _OpenAI

    return _OpenAI


def _is_ollama_reachable(base_url: str, timeout: float = 0.35) -> bool:
    """Fast TCP probe so offline Ollama never stalls failover for 45s."""
    try:
        parsed = urlparse(base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class UnifiedLLMClient:
    """Calls primary provider (Ollama) and fails over cleanly to fallback (Groq)."""

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema: Type[T],
        temperature: float = 0.1,
    ) -> tuple[Optional[T], str, str, Optional[str]]:
        """
        Return (parsed_model_or_None, provider_used, model_used, error_note).
        Tries primary provider first, then fallback provider if primary fails.
        """
        candidates: list[str] = [settings.llm_provider]
        if (
            settings.llm_fallback_provider
            and settings.llm_fallback_provider != settings.llm_provider
        ):
            candidates.append(settings.llm_fallback_provider)

        errors: list[str] = []
        for provider in candidates:
            cfg = _provider_config(provider)
            if cfg is None:
                errors.append(f"{provider}: not configured")
                continue

            base_url, api_key, model_name = cfg
            if (
                provider.strip().lower() == "ollama"
                and OpenAI is None
                and not _is_ollama_reachable(base_url)
            ):
                errors.append("ollama: local server not running on configured port")
                continue

            try:
                client = _get_openai_cls()(
                    base_url=base_url,
                    api_key=api_key,
                    timeout=float(settings.llm_timeout_seconds),
                    max_retries=1 if OpenAI is not None else 0,
                )
                kwargs: dict[str, Any] = {
                    "model": model_name,
                    "temperature": temperature,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                if provider in {"groq", "openai", "ollama"}:
                    kwargs["response_format"] = {"type": "json_object"}

                resp = client.chat.completions.create(**kwargs)
                raw = resp.choices[0].message.content or ""
                data = _extract_json_block(raw)
                parsed = schema.model_validate(data)
                return (parsed, provider, model_name, None)
            except Exception as exc:
                errors.append(f"{provider}({model_name}): {exc}")

        return (None, "offline_fallback", "semantic-rule-fallback", "; ".join(errors))

    def generate_vision_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_base64: str,
        mime_type: str,
        schema: Type[T],
        temperature: float = 0.1,
    ) -> tuple[Optional[T], str, str, Optional[str]]:
        """Call a vision-capable model (Ollama vision -> Groq vision -> Gemini/OpenAI) with base64 image."""
        candidates: list[str] = [settings.llm_provider]
        if (
            settings.llm_fallback_provider
            and settings.llm_fallback_provider != settings.llm_provider
        ):
            candidates.append(settings.llm_fallback_provider)

        errors: list[str] = []
        data_url = f"data:{mime_type};base64,{image_base64}"
        for provider in candidates:
            cfg = _provider_config(provider)
            if cfg is None:
                errors.append(f"{provider}: not configured")
                continue

            base_url, api_key, model_name = cfg
            if provider.strip().lower() == "ollama":
                if OpenAI is None and not _is_ollama_reachable(base_url):
                    errors.append("ollama: local server not running on configured port")
                    continue
                model_name = settings.ollama_vision_model
            elif provider.strip().lower() == "groq":
                model_name = settings.groq_vision_model

            try:
                client = _get_openai_cls()(
                    base_url=base_url,
                    api_key=api_key,
                    timeout=float(settings.llm_timeout_seconds),
                    max_retries=1 if OpenAI is not None else 0,
                )
                kwargs: dict[str, Any] = {
                    "model": model_name,
                    "temperature": temperature,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": user_prompt},
                                {"type": "image_url", "image_url": {"url": data_url}},
                            ],
                        },
                    ],
                }
                if provider in {"groq", "openai", "ollama"}:
                    kwargs["response_format"] = {"type": "json_object"}

                resp = client.chat.completions.create(**kwargs)
                raw = resp.choices[0].message.content or ""
                data = _extract_json_block(raw)
                parsed = schema.model_validate(data)
                return (parsed, provider, model_name, None)
            except Exception as exc:
                errors.append(f"{provider}({model_name}): {exc}")

        return (None, "offline_fallback", "exif-vision-fallback", "; ".join(errors))


llm_client = UnifiedLLMClient()
