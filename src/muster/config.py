"""Settings.

Everything that differs between a laptop, a design-partner pilot and a regulated
customer's own cloud lives here, read from the environment with a ``MUSTER_`` prefix.
Defaults are the safe ones: fail closed, drills on, no cross-tenant shortcuts.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MUSTER_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    environment: Literal["dev", "test", "staging", "production"] = "dev"
    service_name: str = "muster"
    log_level: str = "INFO"
    log_json: bool = True

    database_url: str = "postgresql+asyncpg://muster:muster@localhost:5432/muster"
    database_pool_size: int = 10
    database_statement_timeout_ms: int = 15_000
    redis_url: str = "redis://localhost:6379/0"
    use_redis: bool = True

    api_host: str = "0.0.0.0"  # noqa: S104 - container-facing by design
    api_port: int = 8080
    console_enabled: bool = True
    docs_enabled: bool = True
    # The built website, served at / when the directory exists (see web/).
    web_dir: Path | None = Path("web/out")
    cors_origins: list[str] = Field(default_factory=list)

    secret_key: SecretStr = SecretStr("dev-only-change-me")
    webhook_signing_key: SecretStr = SecretStr("dev-only-change-me")
    export_signing_key: SecretStr = SecretStr("dev-only-change-me")
    dev_auth_enabled: bool = True

    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None

    model_provider: Literal["echo", "litellm", "passthrough"] = "echo"
    model_upstream_base_url: str | None = None
    model_upstream_api_key: SecretStr | None = None
    model_fallback_base_url: str | None = None
    model_fallback_api_key: SecretStr | None = None
    require_worker_heartbeat: bool = False

    # The attack range's optional real model (muster.shield.model_agent). Off without a key.
    # Any endpoint that speaks the OpenAI chat format works; the default is Google Gemini's.
    agent_api_key: SecretStr | None = None
    agent_model: str = "gemini-3.8-flash"
    agent_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    agent_runs_per_day: int = 200
    replay_cache_enabled: bool = True
    replay_cache_ttl: timedelta = timedelta(hours=24)

    drill_rate: float = 0.015
    drill_warmup_rate: float = 0.05
    drills_enabled: bool = True

    card_ttl: timedelta = timedelta(minutes=30)
    two_approver_threshold: Decimal = Decimal("25000.00")
    loaded_wage_per_hour: Decimal = Decimal("65.00")

    breaker_idle_cycles: int = 4
    breaker_budget_fraction: Decimal = Decimal("0.25")
    tool_timeout_seconds: float = 20.0
    tool_max_attempts: int = 3

    journal_retention_days: int = 400
    pii_masking_enabled: bool = True
    object_store_bucket: str | None = None
    object_store_endpoint: str | None = None

    metrics_enabled: bool = True
    otel_exporter_endpoint: str | None = None

    # Where people reach this deployment, used for links in chat messages and as the
    # default SSO redirect. No trailing slash.
    public_url: str | None = None
    # Run the worker loops inside the API process. For single-process deployments (a
    # free-tier host, a demo box); a real deployment runs `muster worker` separately.
    embedded_worker: bool = False
    # Set by `muster start`: open the port first, then apply migrations and the
    # first-boot bootstrap in the background. Requests wait for that to finish, so a
    # host that wakes the service on demand never sees a closed port.
    prepare_on_start: bool = False
    # Self-serve sign-up: anyone can create a private workspace of their own from the
    # home page and becomes its admin. Off by default; a hosted product turns it on.
    signup_enabled: bool = False
    signup_limit_per_hour: int = 5
    session_ttl: timedelta = timedelta(hours=8)
    oidc_redirect_url: str | None = None
    oidc_scopes: str = "openid email profile"

    # First boot without a shell (see muster.bootstrap).
    bootstrap_workspace: str | None = None
    bootstrap_admin_email: str | None = None
    bootstrap_admin_key: SecretStr | None = None
    bootstrap_agent_key: SecretStr | None = None
    seed_demo: bool = False

    # Record-source connectors. Each is used only by sources whose `system` names it.
    stripe_api_key: SecretStr | None = None
    stripe_api_base: str = "https://api.stripe.com"
    shopify_shop_domain: str | None = None
    shopify_access_token: SecretStr | None = None
    shopify_api_version: str = "2025-01"
    erp_base_url: str | None = None
    erp_api_key: SecretStr | None = None
    erp_auth_header: str = "authorization"
    erp_auth_scheme: str = "Bearer"
    connector_timeout_seconds: float = 15.0
    connector_max_pages: int = 10

    # Chat approvals.
    slack_bot_token: SecretStr | None = None
    slack_signing_secret: SecretStr | None = None
    slack_team_id: str | None = None
    slack_api_base: str = "https://slack.com/api"

    # The built-in AI checker: "heuristic" ships in the box and needs nothing; "model"
    # also asks the configured model provider for a second opinion; "off" disables it.
    checker: Literal["heuristic", "model", "off"] = "heuristic"

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        """Accept the plain URLs hosting providers hand out (postgres://, postgresql://).

        The journal is accessed through asyncpg, so a URL without a driver is rewritten
        rather than failing at the first query with an unhelpful import error.
        """
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+asyncpg://" + value[len(prefix) :]
        return value

    @field_validator("drill_rate", "drill_warmup_rate")
    @classmethod
    def _rate_range(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("drill rates must lie in [0, 1]")
        return value

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    def production_warnings(self) -> list[str]:
        """Settings that must not stay at their development defaults in production."""
        problems: list[str] = []
        if not self.is_production:
            return problems
        for name in ("secret_key", "webhook_signing_key", "export_signing_key"):
            value = getattr(self, name)
            if value.get_secret_value().startswith("dev-only"):
                problems.append(f"{name} is still the development default")
        if self.dev_auth_enabled:
            problems.append("dev_auth_enabled must be false in production")
        if self.sqlite:
            problems.append("sqlite is not a production database for the journal")
        if self.docs_enabled:
            problems.append("docs_enabled exposes the schema publicly; disable it")
        if self.slack_bot_token and not self.slack_signing_secret:
            problems.append("slack_bot_token is set without slack_signing_secret")
        if self.oidc_issuer and not (self.oidc_client_id and self.oidc_client_secret):
            problems.append("oidc_issuer is set without oidc_client_id and oidc_client_secret")
        return problems


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
