"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
DATA_DIR = PROJECT_ROOT / "data"

load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    """Central runtime configuration without hardcoded secrets."""

    project_root: Path = PROJECT_ROOT
    data_dir: Path = DATA_DIR
    database_url: str = os.getenv(
        "DATABASE_URL",
        f"sqlite:///{(BACKEND_DIR / 'grievance_system.db').as_posix()}",
    )
    chroma_persist_dir: str = os.getenv(
        "CHROMA_PERSIST_DIR",
        (BACKEND_DIR / "chroma_db").as_posix(),
    )
    embedding_model: str = os.getenv(
        "EMBEDDING_MODEL",
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    )

    # LLM settings (Primary + Automatic Fallback)
    llm_provider: str = os.getenv("LLM_PROVIDER", "ollama")
    llm_fallback_provider: str = os.getenv("LLM_FALLBACK_PROVIDER", "groq")
    llm_timeout_seconds: int = int(os.getenv("LLM_TIMEOUT_SECONDS", "45"))

    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
    ollama_vision_model: str = os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl:7b")

    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    groq_model: str = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
    groq_vision_model: str = os.getenv(
        "GROQ_VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct"
    )

    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # Voice / Speech-to-Text & TTS settings
    stt_primary: str = os.getenv("STT_PRIMARY", "auto")  # auto (groq -> local) | groq | local
    whisper_mode: str = os.getenv("WHISPER_MODE", "groq")
    whisper_local_model: str = os.getenv("WHISPER_LOCAL_MODEL", "small")
    groq_stt_model: str = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")
    tts_mode: str = os.getenv("TTS_MODE", "edge")  # edge (free neural TTS)

    # Policy & Agent Thresholds
    policy_confidence_threshold: float = float(
        os.getenv("POLICY_CONFIDENCE_THRESHOLD", "0.75")
    )
    duplicate_similarity_threshold: float = float(
        os.getenv("DUPLICATE_SIMILARITY_THRESHOLD", "0.82")
    )
    duplicate_time_window_days: int = int(
        os.getenv("DUPLICATE_TIME_WINDOW_DAYS", "14")
    )
    sla_scan_interval_seconds: int = int(
        os.getenv("SLA_SCAN_INTERVAL_SECONDS", "300")
    )

    # Observability
    langfuse_public_key: str = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    langfuse_secret_key: str = os.getenv("LANGFUSE_SECRET_KEY", "")
    langfuse_host: str = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
    langfuse_enabled: bool = os.getenv("LANGFUSE_ENABLED", "true").lower() == "true"

    mock_backend_url: str = os.getenv("MOCK_BACKEND_URL", "http://127.0.0.1:8000")
    external_webhook_url: str = os.getenv("EXTERNAL_WEBHOOK_URL", "")
    upload_dir: str = os.getenv("UPLOAD_DIR", (BACKEND_DIR / "uploads").as_posix())
    reverse_geocode_enabled: bool = (
        os.getenv("REVERSE_GEOCODE_ENABLED", "true").lower() == "true"
    )

    # Authentication (bcrypt + JWT)
    jwt_secret_key: str = os.getenv(
        "JWT_SECRET_KEY",
        "civic-grievance-dev-jwt-secret-change-in-prod-32bytes",
    )
    jwt_expire_minutes: int = int(os.getenv("JWT_EXPIRE_MINUTES", "720"))
    auth_required: bool = os.getenv("AUTH_REQUIRED", "true").lower() == "true"


settings = Settings()
