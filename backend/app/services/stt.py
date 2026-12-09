"""Voice-to-Text service: Groq whisper-large-v3-turbo (primary) -> local faster-whisper fallback."""

from __future__ import annotations

import os
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from app.config import settings

OpenAI: Any = None  # Lazily imported unless patched by tests

if TYPE_CHECKING:  # pragma: no cover
    import numpy as np

SUPPORTED_LANGUAGES = {"mr", "hi", "en"}


@lru_cache(maxsize=1)
def _load_local_whisper(model_size: str):
    from faster_whisper import WhisperModel

    try:
        return WhisperModel(model_size, device="cpu", compute_type="int8", local_files_only=True)
    except Exception:
        return WhisperModel(model_size, device="cpu", compute_type="int8")


def _decode_audio_to_float32(file_path: str, sampling_rate: int = 16000) -> "np.ndarray":
    """
    Decode audio file (webm/opus, wav, mp3, ogg, etc.) to mono float32 16kHz numpy array.

    Decodes directly with PyAV without passing deprecated `metadata_errors="ignore"`
    that causes `TypeError` on PyAV >= 17 / 19 with faster-whisper 1.2.x.
    """
    import av
    import numpy as np

    resampler = av.audio.resampler.AudioResampler(
        format="s16",
        layout="mono",
        rate=sampling_rate,
    )
    chunks: list[np.ndarray] = []

    with av.open(file_path, mode="r") as container:
        if not container.streams.audio:
            raise ValueError("No audio stream found in uploaded recording")
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                arr = resampled.to_ndarray()
                if arr.size:
                    chunks.append(arr.reshape(-1))
        for resampled in resampler.resample(None):
            arr = resampled.to_ndarray()
            if arr.size:
                chunks.append(arr.reshape(-1))

    if not chunks:
        return np.zeros(0, dtype=np.float32)

    pcm = np.concatenate(chunks)
    audio_f32 = pcm.astype(np.float32) / 32768.0
    if audio_f32.size:
        audio_f32 = audio_f32 - float(np.mean(audio_f32))
        peak = float(np.max(np.abs(audio_f32)))
        # Boost quiet laptop microphone signals gently without amplifying dead silence
        if 1e-4 < peak < 0.25:
            audio_f32 = audio_f32 * min(0.6 / peak, 12.0)
    return audio_f32


_PROMPT_BY_LANG = {
    "mr": "नागरिक तक्रार, पाणी पुरवठा, रस्ता, खड्डे, वीज, कचरा, गटार, तालुका, गाव.",
    "hi": "नागरिक शिकायत, पानी की समस्या, सड़क, गड्ढे, बिजली, कचरा, नाली, तालुका, मोहल्ला।",
    "en": "Civic grievance complaint in Marathi, Hindi, or English. नागरिक तक्रार, शिकायत.",
}


def _resolve_stt_modes() -> list[str]:
    primary = settings.stt_primary.strip().lower()
    whisper_mode = settings.whisper_mode.strip().lower()
    modes: list[str] = []

    if primary in {"groq", "local"}:
        modes.append(primary)
    elif primary == "auto":
        # Prefer free Groq whisper-large-v3-turbo when GROQ_API_KEY is configured, else local faster-whisper
        if settings.groq_api_key.strip():
            modes.append("groq")

    if whisper_mode in {"groq", "local"} and whisper_mode not in modes:
        modes.append(whisper_mode)

    for fallback in ("groq", "local"):
        if fallback not in modes:
            modes.append(fallback)
    return modes


def transcribe_audio_bytes(
    audio_bytes: bytes,
    *,
    filename: str = "recording.webm",
    language_hint: Optional[str] = None,
) -> dict[str, Any]:
    """
    Transcribe spoken citizen complaint (Marathi/Hindi/English).
    Order: Groq whisper-large-v3-turbo (when configured) -> local faster-whisper fallback.
    """
    if not audio_bytes:
        raise ValueError("Empty audio payload provided")

    lang = language_hint if language_hint in SUPPORTED_LANGUAGES else None
    suffix = Path(filename).suffix or ".webm"

    errors: list[str] = []
    modes = _resolve_stt_modes()

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    try:
        for mode in modes:
            if mode == "local":
                try:
                    audio_np = _decode_audio_to_float32(tmp_path)
                    if audio_np.size == 0:
                        return {
                            "text": "",
                            "language": lang or "en",
                            "provider_used": "local_faster_whisper",
                            "model_used": settings.whisper_local_model,
                        }

                    prompt_hint = _PROMPT_BY_LANG.get(lang or "en", _PROMPT_BY_LANG["en"])
                    model = _load_local_whisper(settings.whisper_local_model)
                    segments, info = model.transcribe(
                        audio_np,
                        language=lang if lang in {"mr", "hi"} else None,
                        initial_prompt=prompt_hint,
                        beam_size=3,
                        condition_on_previous_text=False,
                        vad_filter=True,
                    )
                    transcript = " ".join(seg.text.strip() for seg in segments).strip()

                    # Retry once without VAD if a short/quiet clip was clipped by VAD
                    if not transcript:
                        segments, info = model.transcribe(
                            audio_np,
                            language=lang if lang in {"mr", "hi"} else None,
                            initial_prompt=prompt_hint,
                            beam_size=3,
                            condition_on_previous_text=False,
                            vad_filter=False,
                        )
                        transcript = " ".join(seg.text.strip() for seg in segments).strip()

                    return {
                        "text": transcript,
                        "language": getattr(info, "language", lang or "en") or (lang or "en"),
                        "provider_used": "local_faster_whisper",
                        "model_used": settings.whisper_local_model,
                    }
                except Exception as exc:
                    errors.append(f"local_faster_whisper: {exc}")

            elif mode == "groq":
                if not settings.groq_api_key:
                    errors.append("groq_stt: GROQ_API_KEY not configured")
                    continue
                try:
                    openai_cls = OpenAI
                    if openai_cls is None:
                        from openai import OpenAI as _OpenAI

                        openai_cls = _OpenAI

                    client = openai_cls(
                        base_url=settings.groq_base_url,
                        api_key=settings.groq_api_key,
                        timeout=float(settings.llm_timeout_seconds),
                    )
                    prompt_hint = _PROMPT_BY_LANG.get(lang or "en", _PROMPT_BY_LANG["en"])
                    with open(tmp_path, "rb") as audio_file:
                        groq_kwargs: dict[str, Any] = {
                            "model": settings.groq_stt_model,
                            "file": audio_file,
                            "prompt": prompt_hint,
                            "response_format": "verbose_json",
                        }
                        if lang in {"mr", "hi"}:
                            groq_kwargs["language"] = lang
                        resp = client.audio.transcriptions.create(**groq_kwargs)
                    transcript = (getattr(resp, "text", None) or "").strip()
                    detected_lang = getattr(resp, "language", None) or lang or "en"
                    if detected_lang not in SUPPORTED_LANGUAGES:
                        detected_lang = {"marathi": "mr", "hindi": "hi", "english": "en"}.get(
                            str(detected_lang).lower(), lang or "en"
                        )
                    if transcript:
                        return {
                            "text": transcript,
                            "language": detected_lang,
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
