"""Settings, read from environment variables with the SAHAYAK_ prefix (or a .env file)."""
from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SAHAYAK_", env_file=".env", extra="ignore", validate_default=True)

    # "auto" uses Gemini when a key is set, otherwise the offline (no-LLM) mode.
    mode: str = "auto"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_guard_model: str = ""          # empty = same as gemini_model
    gemini_stt_model: str = ""            # empty = same as gemini_model
    gemini_embed_model: str = "gemini-embedding-001"
    gemini_thinking_level: str = "minimal"

    database_url: str = "postgresql://postgres:postgres@localhost:5432/helpdesk"
    # Empty = a random secret per process (sessions reset on restart; fine for a demo).
    session_secret: str = ""

    docs_dir: Path = ROOT / "data" / "policies"
    seed_sql: Path = ROOT / "data" / "seed.sql"
    embed_dim: int = 768
    top_k: int = 4

    max_input_chars: int = 600
    max_agent_steps: int = 5
    max_audio_bytes: int = 2_000_000
    requests_per_ip_per_minute: int = 30

    @field_validator("database_url")
    @classmethod
    def _plain_postgres(cls, v: str) -> str:
        # asyncpg wants postgresql:// (Railway/Heroku sometimes give postgres:// or +asyncpg).
        v = v.replace("postgresql+asyncpg://", "postgresql://")
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        return v

    @field_validator("session_secret")
    @classmethod
    def _random_secret(cls, v: str) -> str:
        return v or secrets.token_urlsafe(32)

    @property
    def use_gemini(self) -> bool:
        if self.mode == "offline":
            return False
        if self.mode == "gemini" and not self.gemini_api_key:
            raise RuntimeError("SAHAYAK_MODE=gemini needs SAHAYAK_GEMINI_API_KEY")
        return bool(self.gemini_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
