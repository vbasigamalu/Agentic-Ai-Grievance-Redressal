"""Text-to-Speech (TTS) service using free edge-tts neural Indian voices."""

from __future__ import annotations

import re

VOICE_BY_LANG = {
    "mr": "mr-IN-AarohiNeural",
    "hi": "hi-IN-SwaraNeural",
    "en": "en-IN-NeerjaNeural",
}

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_AI_PREFIX_RE = re.compile(r"^\[AI-Generated[^\]]*\]\s*", flags=re.IGNORECASE)


def sanitize_summary_for_speech(text: str) -> str:
    """Remove bracketed system prefixes so the spoken AI summary sounds natural."""
    cleaned = _AI_PREFIX_RE.sub("", (text or "").strip())
    return re.sub(r"\s+", " ", cleaned).strip()


def select_voice(text: str, language: str = "en") -> str:
    """Pick the most natural Indian neural voice matching script and language."""
    lang = language if language in VOICE_BY_LANG else "en"
    if lang in {"mr", "hi"} and not _DEVANAGARI_RE.search(text):
        # Summaries normalized in English sound clearer with an Indian English neural voice
        return VOICE_BY_LANG["en"]
    return VOICE_BY_LANG[lang]


async def synthesize_summary_speech(text: str, *, language: str = "en") -> bytes:
    """Synthesize spoken MP3 bytes for the AI summary using edge-tts."""
    import edge_tts

    clean_text = sanitize_summary_for_speech(text)
    if not clean_text:
        raise ValueError("Empty summary text for speech synthesis")

    voice = select_voice(clean_text, language)
    communicate = edge_tts.Communicate(clean_text, voice=voice)
    chunks: list[bytes] = []
    async for msg in communicate.stream():
        if msg.get("type") == "audio" and msg.get("data"):
            chunks.append(msg["data"])

    audio_bytes = b"".join(chunks)
    if not audio_bytes:
        raise RuntimeError("TTS provider returned empty audio stream")
    return audio_bytes
