"""Application settings loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV = Path(__file__).resolve().parent.parent.parent / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(_ROOT_ENV, ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie"
    database_url_unpooled: str | None = None
    database_url_test: str = "postgresql+psycopg://twiggy:twiggy@localhost:5439/twiggy_genie_test"

    jwt_secret_key: SecretStr = SecretStr("local-dev-only-change-me")
    jwt_issuer: str = "twiggy-genie"
    jwt_eval_ttl_seconds: int = 3600
    jwt_web_ttl_seconds: int = 86400
    eval_token_rate_limit_per_minute: int = 120

    availability_mode: Literal["challenge", "schedule"] = "challenge"

    gemini_api_key: SecretStr | None = None
    google_genai_use_vertexai: bool = False
    google_cloud_project: str | None = None
    google_cloud_location: str = "global"
    superlinked_api_url: str | None = None
    superlinked_api_key: SecretStr | None = None
    superlinked_model: str = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
    superlinked_timeout_seconds: float = 8.0
    llm_model: str = "gemini-3-flash-preview"
    llm_temperature: float = 0.0
    llm_thinking_level: Literal["minimal", "low", "medium", "high"] | None = "minimal"
    llm_budget_cap_usd: float = 10.0

    dataset_archive_path: str = "./1797832421911-twiggy_genie_v1.zip"
    dataset_archive_sha256: str = (
        "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
    )
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Optional M9 LiveKit voice & Gnani Indian-language STT/TTS configuration
    livekit_url: str | None = None
    livekit_api_key: SecretStr | None = None
    livekit_api_secret: SecretStr | None = None
    livekit_stt_model: str = "deepgram/nova-3"
    livekit_tts_model: str = "cartesia/sonic-3"
    gnani_api_key: SecretStr | None = None
    gnani_stt_language: str = "en-IN"
    gnani_tts_model: str = "timbre-v2.5"
    gnani_tts_voice: str = "Nalini"
    gnani_tts_language: str = "auto"
    voice_min_confidence: float = 0.75

    # Optional M9.1 self-hosted MLflow observability & evaluation tracking (fail-open)
    mlflow_enabled: bool = False
    mlflow_tracking_uri: str = "http://127.0.0.1:5000"
    mlflow_experiment_name: str = "twiggy-genie"
    mlflow_connect_timeout_seconds: float = 1.5


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
