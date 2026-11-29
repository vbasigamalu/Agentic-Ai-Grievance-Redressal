"""Voice-to-Text service: local faster-whisper with Groq whisper-large-v3-turbo fallback."""

from __future__ import annotations

import os
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from openai import OpenAI

from app.config import settings

SUPPORTED_LANGUAGES = {"mr", "hi", "en"}


@lru_cache(maxsize=1)
def _load_local_whisper(model_size: str):
    from faster_whisper import WhisperModel

    try:
        return WhisperModel(model_size, device="cpu", compute_type="int8", local_files_only=True)
    except Exception:
        return WhisperModel(model_size, device="cpu", compute_type="int8")


def transcribe_audio_bytes(
    audio_bytes: bytes,
    *,
    filename: str = "recording.webm",
    language_hint: Optional[str] = None,
) -> dict[str, Any]:
    """
    Transcribe spoken citizen complaint (Marathi/Hindi/English).
    Tries local faster-whisper when WHISPER_MODE=local, then Groq whisper-large-v3-turbo fallback.
    """
    if not audio_bytes:
        raise ValueError("Empty audio payload provided")

    lang = language_hint if language_hint in SUPPORTED_LANGUAGES else None
    suffix = Path(filename).suffix or ".webm"

    errors: list[str] = []
    modes = [settings.whisper_mode]
    if "groq" not in modes:
        modes.append("groq")

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    try:
        for mode in modes:
            if mode == "local":
                try:
                    model = _load_local_whisper(settings.whisper_local_model)
                    segments, info = model.transcribe(
                        tmp_path,
                        language=lang,
                        beam_size=1,
                        vad_filter=True,
                    )
                    transcript = " ".join(seg.text.strip() for seg in segments).strip()
                    if transcript:
                        return {
                            "text": transcript,
                            "language": getattr(info, "language", lang or "en") or (lang or "en"),
                            "provider_used": "local_faster_whisper",
                            "model_used": settings.whisper_local_model,
                        }
                    errors.append("local_faster_whisper: empty transcript")
                except Exception as exc:
                    errors.append(f"local_faster_whisper: {exc}")

            elif mode == "groq":
                if not settings.groq_api_key:
                    errors.append("groq_stt: GROQ_API_KEY not configured")
                    continue
                try:
                    client = OpenAI(
                        base_url=settings.groq_base_url,
                        api_key=settings.groq_api_key,
                        timeout=float(settings.llm_timeout_seconds),
                    )
                    with open(tmp_path, "rb") as audio_file:
                        resp = client.audio.transcriptions.create(
                            model=settings.groq_stt_model,
                            file=audio_file,
                            language=lang,
                        )
                    transcript = (resp.text or "").strip()
                    if transcript:
                        return {
                            "text": transcript,
                            "language": lang or "auto",
                            "provider_used": "groq_whisper",
                            "model_used": settings.groq_stt_model,
                        }
                    errors.append("groq_whisper: empty transcript")
                except Exception as exc:
                    errors.append(f"groq_whisper: {exc}")
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    raise RuntimeError(f"Speech-to-text failed across all providers: {'; '.join(errors)}")
