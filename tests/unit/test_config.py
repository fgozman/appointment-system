"""Settings guard the token algorithm allowlist (SPEC 10.4 check 1, AGENTS safety rules)."""

import pytest
from pydantic import ValidationError

from appointments.config import Settings

DB = "postgresql+asyncpg://x@localhost/x"


@pytest.mark.parametrize("algs", ["HS256", "RS256,HS512", "none", "RS256,none", "", " , "])
def test_T_P2_21_settings_refuse_symmetric_none_or_empty_algorithms(algs: str) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=DB, oidc_allowed_algs=algs)


def test_T_P2_21_settings_parse_comma_separated_lists() -> None:
    settings = Settings(
        database_url=DB, oidc_allowed_algs=" RS256 , ES256", oidc_customers_clients="a, b"
    )
    assert settings.allowed_algs == {"RS256", "ES256"}
    assert settings.customers_clients == {"a", "b"}
    assert settings.platform_clients == {"platform-console", "appointments-cli"}
