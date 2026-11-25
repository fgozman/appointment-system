from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Asymmetric algorithms only: `none` and every HS* are never acceptable (SPEC 10.4 check 1).
SUPPORTED_JWT_ALGS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"})


def _csv(value: str) -> frozenset[str]:
    return frozenset(item.strip() for item in value.split(",") if item.strip())


class Settings(BaseSettings):
    """Configuration from environment variables (DEPLOYMENT.md 6.1)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_env: Literal["local", "ci", "staging", "production"] = "local"
    database_url: str = Field(min_length=1)
    log_level: str = "INFO"
    # /ready answers 503 this long after SIGTERM before shutdown starts.
    shutdown_drain_seconds: float = Field(default=10.0, ge=0)

    oidc_platform_issuer: str = "http://localhost:8080/realms/platform"
    oidc_customers_issuer: str = "http://localhost:8080/realms/customers"
    oidc_audience: str = "appointments-api"
    oidc_allowed_algs: str = "RS256,ES256"
    # `azp` values accepted per realm (SPEC 10.4 check 4).
    oidc_platform_clients: str = "platform-console,appointments-cli"
    oidc_customers_clients: str = "admin-console,appointments-cli"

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
