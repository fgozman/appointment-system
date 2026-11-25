"""Access token validation, SPEC 10.4 checks 1-7 (T-P2-19 ... T-P2-23)."""

import base64
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
import respx

from appointments.adapters.http_jwks import HttpJwksSource
from appointments.auth.errors import AuthenticationFailed
from appointments.auth.tokens import AccessTokenValidator, RealmConfig
from tests.auth.tokens import (
    AUDIENCE,
    CUSTOMERS_ISSUER,
    PLATFORM_ISSUER,
    JwksServer,
    SigningKey,
    TokenFactory,
    jwks_url,
    organization,
)
from tests.fakes.clock import FakeClock

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
ORG = organization("org-1")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def key() -> SigningKey:
    return SigningKey.rsa("key-1")


@pytest.fixture
def tokens(clock: FakeClock, key: SigningKey) -> TokenFactory:
    return TokenFactory(clock, key)


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mock:
        yield mock


@pytest.fixture
def jwks(router: respx.MockRouter, key: SigningKey) -> JwksServer:
    return JwksServer(router, [key])


@pytest.fixture
async def validator(clock: FakeClock, jwks: JwksServer) -> AsyncIterator[AccessTokenValidator]:
    async with httpx.AsyncClient() as http:

        def realm(name: str, issuer: str, clients: set[str]) -> RealmConfig:
            source = HttpJwksSource(http, jwks_url(issuer), clock)
            return RealmConfig(name, issuer, frozenset(clients), source)  # type: ignore[arg-type]

        yield AccessTokenValidator(
            realms=[
                realm("platform", PLATFORM_ISSUER, {"platform-console", "appointments-cli"}),
                realm("customers", CUSTOMERS_ISSUER, {"admin-console", "appointments-cli"}),
            ],
            audience=AUDIENCE,
            allowed_algs=frozenset({"RS256", "ES256"}),
            clock=clock,
        )


async def _rejected(validator: AccessTokenValidator, token: str) -> str:
    with pytest.raises(AuthenticationFailed) as error:
        await validator.validate(token)
    return error.value.code


async def test_T_P2_18_valid_customers_token_is_accepted(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    verified = await validator.validate(tokens.make_token(organization=ORG, sub="user-1"))
    assert verified.realm == "customers"
    assert verified.subject == "user-1"
    assert verified.claims["organization"] == ORG
    assert verified.expires_at == NOW + timedelta(minutes=5)


async def test_T_P2_18_es256_tokens_are_accepted(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer
) -> None:
    ec_key = SigningKey.ec("ec-1")
    for issuer in jwks.keys:
        jwks.keys[issuer].append(ec_key)
    verified = await validator.validate(tokens.make_token(realm="platform", key=ec_key))
    assert verified.realm == "platform"


# --- T-P2-19: expiry and not-before with at most 60 s leeway ------------------------------


@pytest.mark.parametrize(
    ("claims", "accepted"),
    [
        ({"exp": NOW - timedelta(seconds=59)}, True),
        ({"exp": NOW - timedelta(seconds=61)}, False),
        ({"nbf": NOW + timedelta(seconds=59)}, True),
        ({"nbf": NOW + timedelta(seconds=61)}, False),
        ({"iat": NOW + timedelta(seconds=61)}, False),
    ],
)
async def test_T_P2_19_time_claims_checked_with_60s_leeway(
    validator: AccessTokenValidator,
    tokens: TokenFactory,
    claims: dict[str, datetime],
    accepted: bool,
) -> None:
    token = tokens.make_token(organization=ORG, **claims)  # type: ignore[arg-type]
    if accepted:
        await validator.validate(token)
    else:
        assert await _rejected(validator, token) == "token_expired"


async def test_T_P2_19_missing_exp_is_unauthorized(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    token = tokens.make_token(organization=ORG, drop=("exp",))
    assert await _rejected(validator, token) == "unauthorized"


# --- T-P2-20: issuer, audience, authorized party ------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"iss": "https://auth.test/realms/other"}, id="unknown-issuer"),
        pytest.param({"iss": CUSTOMERS_ISSUER + "/"}, id="issuer-not-exact"),
        pytest.param({"aud": "account"}, id="audience-missing"),
        pytest.param({"aud": ["account", "other-api"]}, id="audience-list-without-api"),
        pytest.param({"drop": ("aud",)}, id="no-aud-claim"),
        pytest.param({"azp": "some-other-client"}, id="unknown-azp"),
        pytest.param({"azp": "platform-console"}, id="azp-of-other-realm"),
        pytest.param({"drop": ("azp",)}, id="no-azp"),
    ],
)
async def test_T_P2_20_wrong_iss_aud_or_azp_is_unauthorized(
    validator: AccessTokenValidator, tokens: TokenFactory, overrides: dict[str, object]
) -> None:
    token = tokens.make_token(organization=ORG, **overrides)  # type: ignore[arg-type]
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_20_audience_list_containing_api_is_accepted(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    await validator.validate(tokens.make_token(organization=ORG, aud=["account", AUDIENCE]))


async def test_T_P2_20_platform_token_signed_by_customers_key_only_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer
) -> None:
    other = SigningKey.rsa("customers-only")
    jwks.keys[CUSTOMERS_ISSUER].append(other)
    token = tokens.make_token(realm="platform", key=other)
    assert await _rejected(validator, token) == "unauthorized"


# --- T-P2-21: algorithm allowlist ---------------------------------------------------------


def _b64(data: dict[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def _payload(tokens: TokenFactory) -> dict[str, object]:
    token = tokens.make_token(organization=ORG)
    payload: dict[str, object] = jwt.decode(token, options={"verify_signature": False})
    return payload


async def test_T_P2_21_alg_none_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    token = f"{_b64({'alg': 'none', 'typ': 'JWT', 'kid': 'key-1'})}.{_b64(_payload(tokens))}."
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_21_hs256_signed_with_the_public_key_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory, key: SigningKey
) -> None:
    import hashlib
    import hmac

    signing_input = (
        f"{_b64({'alg': 'HS256', 'typ': 'JWT', 'kid': key.kid})}.{_b64(_payload(tokens))}"
    )
    signature = hmac.new(key.public_pem(), signing_input.encode(), hashlib.sha256).digest()
    token = f"{signing_input}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_21_algorithm_outside_allowlist_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory, key: SigningKey
) -> None:
    token = jwt.encode(
        _payload(tokens), key.private_key, algorithm="RS512", headers={"kid": key.kid}
    )
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_21_header_alg_must_match_the_key_type(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer
) -> None:
    ec_key = SigningKey.ec("ec-2")
    jwks.keys[CUSTOMERS_ISSUER].append(ec_key)
    # RS256 header naming an EC key id
    token = jwt.encode(
        _payload(tokens), SigningKey.rsa().private_key, algorithm="RS256", headers={"kid": "ec-2"}
    )
    assert await _rejected(validator, token) == "unauthorized"


@pytest.mark.parametrize(
    "token",
    ["", "not-a-jwt", "a.b.c", "eyJhbGciOiJSUzI1NiJ9.e30."],
)
async def test_T_P2_01_malformed_jwt_is_unauthorized(
    validator: AccessTokenValidator, token: str
) -> None:
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_01_bad_signature_is_unauthorized(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    forged = SigningKey.rsa("key-1")  # same kid, different key
    token = tokens.make_token(organization=ORG, key=forged)
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_01_missing_kid_is_unauthorized(
    validator: AccessTokenValidator, tokens: TokenFactory, key: SigningKey
) -> None:
    token = jwt.encode(_payload(tokens), key.private_key, algorithm="RS256")
    assert await _rejected(validator, token) == "unauthorized"


# --- T-P2-22: JWKS caching and refetch on unknown kid -------------------------------------


async def test_T_P2_22_unknown_kid_refetches_once_then_rate_limits(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer, clock: FakeClock
) -> None:
    await validator.validate(tokens.make_token(organization=ORG))
    assert jwks.calls() == 1

    clock.advance(timedelta(seconds=61))
    unknown = SigningKey.rsa("unknown")
    assert await _rejected(validator, tokens.make_token(organization=ORG, key=unknown)) == (
        "unauthorized"
    )
    assert jwks.calls() == 2  # one refetch

    clock.advance(timedelta(seconds=30))
    await _rejected(validator, tokens.make_token(organization=ORG, key=unknown))
    assert jwks.calls() == 2  # rate-limited: at most once a minute

    clock.advance(timedelta(seconds=31))
    await _rejected(validator, tokens.make_token(organization=ORG, key=unknown))
    assert jwks.calls() == 3


async def test_T_P2_22_rotated_key_is_found_by_the_refetch(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer, clock: FakeClock
) -> None:
    await validator.validate(tokens.make_token(organization=ORG))
    rotated = SigningKey.rsa("key-2")
    jwks.keys[CUSTOMERS_ISSUER] = [rotated]
    clock.advance(timedelta(seconds=61))
    await validator.validate(tokens.make_token(organization=ORG, key=rotated))
    assert jwks.calls() == 2


async def test_T_P2_22_known_keys_are_cached_for_10_minutes(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer, clock: FakeClock
) -> None:
    await validator.validate(tokens.make_token(organization=ORG))
    clock.advance(timedelta(minutes=9, seconds=59))
    await validator.validate(tokens.make_token(organization=ORG))
    assert jwks.calls() == 1
    clock.advance(timedelta(seconds=1))
    await validator.validate(tokens.make_token(organization=ORG))
    assert jwks.calls() == 2


async def test_T_P2_22_jwks_outage_keeps_cached_keys(
    validator: AccessTokenValidator,
    tokens: TokenFactory,
    jwks: JwksServer,
    clock: FakeClock,
    router: respx.MockRouter,
) -> None:
    await validator.validate(tokens.make_token(organization=ORG))
    jwks.routes[CUSTOMERS_ISSUER].mock(return_value=httpx.Response(503))
    clock.advance(timedelta(minutes=11))
    await validator.validate(tokens.make_token(organization=ORG))
    jwks.routes[CUSTOMERS_ISSUER].mock(side_effect=httpx.ConnectError("down"))
    clock.advance(timedelta(minutes=11))
    await validator.validate(tokens.make_token(organization=ORG))


async def test_T_P2_22_jwks_unreachable_without_cache_is_unauthorized(
    validator: AccessTokenValidator, tokens: TokenFactory, jwks: JwksServer
) -> None:
    jwks.routes[CUSTOMERS_ISSUER].mock(return_value=httpx.Response(200, json={"nope": 1}))
    assert await _rejected(validator, tokens.make_token(organization=ORG)) == "unauthorized"


# --- T-P2-23: only access tokens -----------------------------------------------------------


@pytest.mark.parametrize("typ", ["ID", "Refresh", "Offline", "bearer"])
async def test_T_P2_23_id_or_refresh_token_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory, typ: str
) -> None:
    token = tokens.make_token(organization=ORG, typ=typ)
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_23_token_without_typ_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    token = tokens.make_token(organization=ORG, drop=("typ",))
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_01_token_without_sub_is_unauthorized(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    token = tokens.make_token(organization=ORG, drop=("sub",))
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_21_non_string_alg_header_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    token = f"{_b64({'alg': ['RS256'], 'kid': 'key-1'})}.{_b64(_payload(tokens))}.c2ln"
    assert await _rejected(validator, token) == "unauthorized"


async def test_T_P2_20_non_string_issuer_is_rejected(
    validator: AccessTokenValidator, tokens: TokenFactory
) -> None:
    payload = {**_payload(tokens), "iss": [CUSTOMERS_ISSUER]}
    token = jwt.api_jws.encode(
        json.dumps(payload).encode(), tokens.key.private_key, "RS256", {"kid": tokens.key.kid}
    )
    assert await _rejected(validator, token) == "unauthorized"
