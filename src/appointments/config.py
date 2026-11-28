from typing import ClassVar, Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Asymmetric algorithms only: `none` and every HS* are never acceptable (SPEC 10.4 check 1).
SUPPORTED_JWT_ALGS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"})


def _csv(value: str) -> frozenset[str]:
    return frozenset(item.strip() for item in value.split(",") if item.strip())


def realm_of(issuer: str) -> str:
    """`https://auth.example.eu/realms/customers` → `customers`."""
    return issuer.rstrip("/").rsplit("/realms/", 1)[-1]


# Must be set and non-empty in `production` (DEPLOYMENT.md 6.1, T-D-19).
PRODUCTION_REQUIRED = (
    "DATABASE_URL",
    "PLATFORM_DATABASE_URL",
    "OIDC_PLATFORM_ISSUER",
    "OIDC_CUSTOMERS_ISSUER",
    "KEYCLOAK_ADMIN_CLIENT_SECRET",
    "WEBHOOK_SECRET_ENCRYPTION_KEY",
    "PUBLIC_BASE_URL",
)
# The worker needs no Keycloak admin secret and no app_platform connection (least privilege).
WORKER_PRODUCTION_REQUIRED = ("DATABASE_URL", "WEBHOOK_SECRET_ENCRYPTION_KEY", "PUBLIC_BASE_URL")
_PRODUCTION_HTTPS = ("OIDC_PLATFORM_ISSUER", "OIDC_CUSTOMERS_ISSUER", "PUBLIC_BASE_URL")
# Real client data never goes to the direct Anthropic API (SPEC 12.3).
_PRODUCTION_BLOCKED_PROVIDERS = frozenset({"anthropic"})


class DatabaseSettings(BaseSettings):
    """Only the database URL: the one-shot `migrate` service (app_owner) needs nothing else."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", hide_input_in_errors=True)

    database_url: str = Field(min_length=1)


class IdentityProviderSettings(BaseSettings):
    """Issuers and the Keycloak admin client; enough for the admin CLI (no database)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", hide_input_in_errors=True)

    oidc_platform_issuer: str = "http://localhost:8080/realms/platform"
    oidc_customers_issuer: str = "http://localhost:8080/realms/customers"
    keycloak_admin_url: str = "http://localhost:8080"
    keycloak_admin_client_id: str = "appointments-admin"
    keycloak_admin_client_secret: str = ""


class Settings(IdentityProviderSettings):
    """Configuration from environment variables (DEPLOYMENT.md 6.1)."""

    production_required: ClassVar[tuple[str, ...]] = PRODUCTION_REQUIRED

    app_env: Literal["local", "ci", "staging", "production"] = "local"
    database_url: str = Field(min_length=1)
    # Platform routes connect as `app_platform`; unset means `database_url` (local only).
    platform_database_url: str | None = None
    log_level: str = "INFO"
    # /ready answers 503 this long after SIGTERM before shutdown starts.
    shutdown_drain_seconds: float = Field(default=10.0, ge=0)
    # Requests per minute per API key, counted per API process (SPEC 10.1, T-P2-40).
    api_key_rate_limit_per_minute: int = Field(default=600, ge=1)
    publishable_key_rate_limit_per_minute: int = Field(default=60, ge=1)
    # Base64 of 32 bytes; encrypts webhook signing secrets at rest (from SOPS).
    webhook_secret_encryption_key: str | None = None
    # During a key rotation (runbook R-07): the old key, used only to decrypt.
    webhook_secret_encryption_key_previous: str | None = None
    # Links in client messages (DEPLOYMENT.md 6.1).
    public_base_url: str = "http://localhost:8000"
    # Seconds the worker sleeps when no job has due rows.
    worker_poll_seconds: float = Field(default=5.0, gt=0)
    # The worker's plain-text /metrics (healthcheck, DEPLOYMENT.md 3.2); 0 turns it off.
    worker_metrics_port: int = Field(default=9100, ge=0, le=65535)

    # Twilio (WhatsApp, SMS) and Brevo (email); empty means not configured (DEPLOYMENT 6.1).
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = ""
    twilio_sms_from: str = ""
    brevo_api_key: str = ""
    brevo_webhook_token: str = ""
    email_from: str = ""

    # Langfuse traces over OpenTelemetry (DEPLOYMENT.md 9); any empty → no traces exported.
    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    oidc_audience: str = "appointments-api"
    oidc_allowed_algs: str = "RS256,ES256"
    # `azp` values accepted per realm (SPEC 10.4 check 4).
    oidc_platform_clients: str = "platform-console,appointments-cli"
    oidc_customers_clients: str = "admin-console,appointments-cli"

    # Read only to refuse the direct Anthropic API in production; LangChain reads its own copy.
    anthropic_api_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _production_rules(self) -> Self:
        """T-D-19. Names only in the message, never values (they may be secrets)."""
        if self.app_env != "production":
            return self
        problems = [
            f"{name} is required in production"
            for name in self.production_required
            if name.lower() not in self.model_fields_set
            or not str(getattr(self, name.lower()) or "").strip()
        ]
        problems += [
            f"{name} must be an https:// URL in production"
            for name in _PRODUCTION_HTTPS
            if name in self.production_required
            and name.lower() in self.model_fields_set
            and not str(getattr(self, name.lower())).startswith("https://")
        ]
        if self.anthropic_api_key.get_secret_value():
            problems.append(
                "ANTHROPIC_API_KEY must not be set in production (use an EU model route)"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def blocked_model_providers(self) -> frozenset[str]:
        """Registry providers this environment must never call (SPEC 12.3)."""
        return _PRODUCTION_BLOCKED_PROVIDERS if self.app_env == "production" else frozenset()

    @field_validator("oidc_allowed_algs")
    @classmethod
    def _asymmetric_only(cls, value: str) -> str:
        algs = _csv(value)
        if not algs or not algs <= SUPPORTED_JWT_ALGS:
            raise ValueError(f"allowed algorithms must be a subset of {sorted(SUPPORTED_JWT_ALGS)}")
        return value

    @property
    def allowed_algs(self) -> frozenset[str]:
        return _csv(self.oidc_allowed_algs)

    @property
    def platform_clients(self) -> frozenset[str]:
        return _csv(self.oidc_platform_clients)

    @property
    def customers_clients(self) -> frozenset[str]:
        return _csv(self.oidc_customers_clients)


class WorkerSettings(Settings):
    """The job worker's settings: production requires only what the worker uses."""

    production_required: ClassVar[tuple[str, ...]] = WORKER_PRODUCTION_REQUIRED
