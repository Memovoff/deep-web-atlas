"""Application settings loaded from environment variables / .env."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "DEEP WEB ATLAS"
    app_version: str = "0.3.1"
    app_env: str = "development"
    log_level: str = "INFO"

    # 0.3.0 authentication and multi-user isolation.
    allow_registration: bool = True
    session_cookie_name: str = "atlas_session"
    session_cookie_secure: bool = False
    session_ttl_hours: int = Field(default=168, ge=1, le=24 * 365)
    auth_rate_limit_enabled: bool = True
    auth_rate_limit_window_s: int = Field(default=300, ge=1, le=86_400)
    auth_login_max_attempts: int = Field(default=10, ge=1, le=1000)
    auth_register_max_attempts: int = Field(default=5, ge=1, le=1000)
    auth_password_max_attempts: int = Field(default=5, ge=1, le=1000)
    argon2_time_cost: int = Field(default=2, ge=1, le=10)
    argon2_memory_cost_kib: int = Field(default=19_456, ge=1024, le=1_048_576)
    argon2_parallelism: int = Field(default=1, ge=1, le=16)

    # SQLite is the zero-config local mode. PostgreSQL is the recommended shared mode:
    # postgresql+asyncpg://atlas:atlas@localhost:5432/atlas
    database_url: str = "sqlite+aiosqlite:///./data/atlas.db"
    auto_create_tables: bool = True
    data_dir: Path = Path("data")
    # Seed a clearly-marked synthetic demo workspace into an empty database.
    demo_auto_seed: bool = True

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    api_host: str = "127.0.0.1"
    api_port: int = 8000

    crawler_user_agent: str = "DeepWebAtlasBot/0.1 (+local-research; respects robots.txt)"
    crawler_request_timeout_s: float = 15.0
    crawler_max_response_bytes: int = 1_500_000
    crawler_robots_max_bytes: int = 256_000
    crawler_max_redirects: int = 5
    crawler_max_links_per_page: int = 60
    crawler_request_delay_ms: int = 750
    crawler_robots_ttl_s: int = 3600
    crawler_global_concurrency: int = 2

    crawl_default_max_depth: int = 1
    crawl_max_depth_cap: int = 3
    crawl_default_max_pages: int = 12
    crawl_max_pages_cap: int = 50
    crawl_default_max_pages_per_domain: int = 8
    crawl_max_pages_per_domain_cap: int = 20

    graph_max_nodes: int = 600
    graph_max_edges: int = 1200

    # 0.2 reliability: snapshots, schedules and worker observability.
    snapshot_text_max_chars: int = 4000
    snapshot_retention_max_per_page: int = 0  # 0 = keep all history; future policy hook
    scheduler_enabled: bool = True
    scheduler_poll_s: float = 15.0
    scheduler_min_interval_minutes: int = 15
    scheduler_max_interval_minutes: int = 43200
    worker_heartbeat_timeout_s: float = 30.0
    worker_heartbeat_interval_s: float = 5.0
    worker_lease_ttl_s: float = 30.0
    queue_reconcile_interval_s: float = 5.0

    # Redis: crawl queue for the standalone worker and short-lived cache.
    # CRAWLER_MODE=redis is used in Docker Compose (API enqueues, worker consumes).
    # CRAWLER_MODE=inline keeps zero-config local dev working without Redis.
    redis_enabled: bool = True
    redis_url: str = "redis://localhost:6379/0"
    redis_connect_timeout_s: float = 1.5
    crawler_mode: str = "inline"
    search_cache_ttl_s: int = 300

    # Optional web search provider: "brave" or "tavily".
    search_provider: str = ""
    search_api_key_env: str = "SEARCH_API_KEY"
    search_max_results_cap: int = 10

    # Optional AI provider (OpenAI-compatible chat completions).
    ai_provider: str = "openai_compatible"
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = ""
    ai_api_key_env: str = "OPENAI_API_KEY"
    ai_timeout_s: float = 45.0
    ai_max_output_tokens: int = 1200

    max_upload_bytes: int = Field(default=2_000_000, ge=1_000)

    @field_validator("database_url")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        value = value.strip()
        if value.startswith("postgresql://"):
            value = value.replace("postgresql://", "postgresql+asyncpg://", 1)
        if value.startswith("postgres://"):
            value = value.replace("postgres://", "postgresql+asyncpg://", 1)
        return value

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        if any("*" in item for item in origins):
            raise ValueError("CORS_ORIGINS must be an explicit allowlist without wildcards")
        if any(not item.startswith(("http://", "https://")) for item in origins):
            raise ValueError("CORS_ORIGINS entries must be http:// or https:// origins")
        return value

    @field_validator("crawler_mode")
    @classmethod
    def _normalize_crawler_mode(cls, value: str) -> str:
        normalized = value.strip().lower()
        return normalized if normalized in {"inline", "redis"} else "inline"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def session_ttl_seconds(self) -> int:
        return int(self.session_ttl_hours) * 3600

    @property
    def session_cookie_is_secure(self) -> bool:
        # Explicit opt-in: local Compose/loopback serves plain HTTP; deployments
        # behind HTTPS must set SESSION_COOKIE_SECURE=true (see SECURITY.md).
        return bool(self.session_cookie_secure)

    @property
    def ai_configured(self) -> bool:
        return bool(self.ai_model.strip()) and bool(os.getenv(self.ai_api_key_env, "").strip())

    @property
    def ai_api_key(self) -> str:
        return os.getenv(self.ai_api_key_env, "").strip()

    @property
    def search_configured(self) -> bool:
        return self.search_provider.strip().lower() in {"brave", "tavily"} and bool(
            os.getenv(self.search_api_key_env, "").strip()
        )

    @property
    def search_api_key(self) -> str:
        return os.getenv(self.search_api_key_env, "").strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
