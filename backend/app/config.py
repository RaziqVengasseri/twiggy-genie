"""Application settings, read from environment variables (and backend/.env in development).

Every business threshold lives here so tests and deployments can change it without code edits.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BACKEND_DIR / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore")

    # App
    app_env: str = "development"
    public_base_url: str = "http://localhost:8000"
    cors_origins: str = "http://localhost:5173"
    cookie_secure: bool = False
    session_cookie_name: str = "twiggy_session"
    frontend_dist_dir: str | None = None  # serve a built SPA from here when set

    # Database
    database_url: str = "sqlite:///./twiggy.db"
    db_pool: Literal["queue", "null"] = "queue"

    # Token lifetimes
    session_ttl_hours: int = 24 * 7
    eval_token_ttl_hours: int = 24 * 30
    agent_token_ttl_minutes: int = 15

    # LLM (OpenAI-compatible; Groq by default)
    llm_api_key: str | None = Field(default=None, validation_alias=AliasChoices("LLM_API_KEY", "GROQ_API_KEY"))
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "openai/gpt-oss-20b"
    llm_fallback_model: str = "openai/gpt-oss-120b"  # asked once when the first model answers 429; empty = off
    llm_timeout_seconds: float = 10.0
    llm_input_price_per_million: float = 0.17
    llm_output_price_per_million: float = 0.36
    llm_fallback_input_price_per_million: float = 0.33
    llm_fallback_output_price_per_million: float = 0.71
    llm_max_output_tokens: int = 800
    # False: the model reads what the rules are unsure about. True: it reads every message except a plain yes, no or number, and the rules
    # still win every clear command. That needs a plan with more than Groq's 100 free calls a day.
    llm_reads_all: bool = False

    # Chat
    turn_wait_seconds: float = 8.0  # how long a message waits for the one before it in the same conversation

    # Speech-to-text
    stt_model: str = "whisper-large-v3-turbo"
    stt_max_upload_bytes: int = 4_000_000  # Vercel refuses request bodies above 4.5 MB

    # Business rules
    confirmation_ttl_seconds: int = 300
    approval_ttl_seconds: int = 300
    high_value_threshold: int = 2000
    average_speed_kmph: float = 20.0
    max_line_quantity: int = 25
    sim_time_scale: float = 1.0
    sim_accept_minutes: float = 1.0
    sim_preparing_minutes: float = 2.0

    # MCP
    mcp_client_mode: Literal["asgi", "http"] = "asgi"
    mcp_allowed_hosts: str = ""
    mcp_allowed_origins: str = ""  # extra web pages that may call /mcp from a browser

    # Rate limits per minute: login and eval tokens per address, chat and voice per user. The evaluator limits are wide,
    # because an automated test sends its requests as fast as it can.
    rate_limit_enabled: bool = True
    rate_limit_auth_per_minute: int = 20
    rate_limit_eval_token_per_minute: int = 300
    rate_limit_chat_per_minute: int = 120
    rate_limit_voice_per_minute: int = 10

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def trusted_origins(self) -> set[str]:
        """Web pages that may call /mcp from a browser: this app, its dev server and any added in the settings."""
        own = "/".join(self.public_base_url.split("/")[:3])
        extra = [o.strip() for o in self.mcp_allowed_origins.split(",") if o.strip()]
        return {o.rstrip("/").lower() for o in (own, *self.cors_origin_list, *extra)}

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key)

    @property
    def sqlalchemy_url(self) -> str:
        """Normalise provider URLs (Neon gives postgres://...) to the psycopg 3 driver."""
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
