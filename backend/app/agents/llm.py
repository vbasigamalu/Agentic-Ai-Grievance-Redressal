"""Unified OpenAI-compatible LLM client supporting Ollama (primary) and Groq (fallback)."""

from __future__ import annotations

import json
import re
from typing import Any, Optional, Type, TypeVar

from openai import OpenAI
from pydantic import BaseModel

from app.config import settings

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
            try:
                client = OpenAI(
                    base_url=base_url,
                    api_key=api_key,
                    timeout=float(settings.llm_timeout_seconds),
                    max_retries=1,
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
                model_name = settings.ollama_vision_model
            elif provider.strip().lower() == "groq":
                model_name = settings.groq_vision_model

            try:
                client = OpenAI(
                    base_url=base_url,
                    api_key=api_key,
                    timeout=float(settings.llm_timeout_seconds),
                    max_retries=1,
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
