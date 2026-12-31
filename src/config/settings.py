from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SUPPORTED_DIALECTS: tuple[str, ...] = ("postgres", "mysql", "sqlite", "bigquery")
DIALECT_LABELS: dict[str, str] = {
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "bigquery": "BigQuery",
}


class Settings(BaseSettings):
    """Environment-backed application configuration."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # LLM configuration
    llm_provider: str = Field(default="groq")
    groq_api_key: str = Field(default="", repr=False)
    groq_model: str = Field(default="openai/gpt-oss-120b")
    llm_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    llm_max_retries: int = Field(default=1, ge=0, le=3)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_reasoning_effort: Literal["low", "medium", "high"] = Field(default="medium")

    # LLM rate limiting (applied on cache misses before calling the LLM API)
    llm_rate_limit_enabled: bool = Field(default=True)
    llm_rate_limit_requests: int = Field(default=10, ge=1, le=1000)
    llm_rate_limit_global_requests: int = Field(default=60, ge=1, le=10000)
    llm_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)

    # Application defaults
    default_sql_dialect: str = Field(default="postgres")
    prompt_version: str = Field(default="text_to_sql_v1")
    response_schema_version: str = Field(default="v1")
    max_schema_chars: int = Field(default=12000, ge=100, le=100000)
    max_question_chars: int = Field(default=1000, ge=20, le=10000)

    # Redis cache
    redis_enabled: bool = Field(default=True)
    redis_url: str = Field(default="redis://localhost:6379/0", repr=False)
    redis_cache_ttl_seconds: int = Field(default=3600, ge=1, le=86400 * 30)
    redis_socket_timeout_seconds: float = Field(default=2.0, gt=0, le=15.0)

    # Langfuse observability
    langfuse_enabled: bool = Field(default=False)
    langfuse_public_key: str = Field(default="", repr=False)
    langfuse_secret_key: str = Field(default="", repr=False)
    langfuse_base_url: str = Field(default="https://cloud.langfuse.com")
    langfuse_capture_content: bool = Field(default=False)

    @property
    def prompt_path(self) -> Path:
        return PROJECT_ROOT / "prompts" / f"{self.prompt_version}.md"

    @property
    def active_model_id(self) -> str:
        return f"{self.llm_provider}:{self.groq_model}"


def get_settings() -> Settings:
    """Load .env (if present) and return a fresh Settings instance."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    return Settings()
