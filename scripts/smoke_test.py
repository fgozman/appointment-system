"""Smoke suite (T-D-11; DEPLOYMENT.md 12, 14): run after every deploy and by the restore drill.

Checks, in order, and stops at the first failure (exit 1):
  health, ready    /health and /ready through the edge
  oidc             auth serves the customers realm's discovery document (issuer matches)
  token            a token for the test user of the `test` realm (direct-grant test client)
  catalogue        the synthetic smoke company's service, resource and opening hours exist
  hold, book       a hold and a booking with the smoke company's API key
  reminders        the booking created reminder rows (view reminder_counts, as app_readonly)
  cancel           the booking is cancelled and its reminders with it

Configuration (environment; never printed):
  SMOKE_API_URL, SMOKE_AUTH_URL   https://api.<domain>, https://auth.<domain>
  SMOKE_CONNECT                   optional host:port to connect to instead of DNS (the edge
                                  inside a private network); Host and SNI stay the URL's
  SMOKE_CA_FILE                   optional CA bundle (staging-like stacks with internal TLS)
  SMOKE_API_KEY                   API key of the synthetic company (scopes admin, booking,
                                  staff: the smoke booking is cancelled as staff)
  SMOKE_TEST_USER, SMOKE_TEST_PASSWORD   the `test` realm's test user (not in production)
  SMOKE_READONLY_DATABASE_URL     postgresql://app_readonly:...@host/appointments
  SMOKE_SKIP                      optional comma-separated checks to skip (e.g. token in
                                  production, where test-realm does not exist)

Output: one JSON line per check with its name, result and duration; ids only.
"""

import base64
import json
import os
import ssl
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
import psycopg

SERVICE_NAME = "Smoke check"
RESOURCE_NAME = "Smoke room"
SMOKE_CLIENT = {"email": "smoke@example.invalid", "name": "Smoke Check"}
TEST_REALM = "test"
TEST_CLIENT = "test-client"


class SmokeFailure(AssertionError):
    pass


@dataclass(frozen=True)
class Config:
    api_url: str
    auth_url: str
    api_key: str
    readonly_database_url: str
    test_user: str = ""
    test_password: str = ""
    connect: str | None = None
    ca_file: str | None = None
    skip: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Config":
        env = dict(os.environ if env is None else env)
        return cls(
            api_url=env["SMOKE_API_URL"].rstrip("/"),
            auth_url=env["SMOKE_AUTH_URL"].rstrip("/"),
            api_key=env["SMOKE_API_KEY"],
            readonly_database_url=env["SMOKE_READONLY_DATABASE_URL"],
            test_user=env.get("SMOKE_TEST_USER", ""),
            test_password=env.get("SMOKE_TEST_PASSWORD", ""),
            connect=env.get("SMOKE_CONNECT") or None,
            ca_file=env.get("SMOKE_CA_FILE") or None,
            skip=frozenset(s for s in env.get("SMOKE_SKIP", "").split(",") if s),
        )


class Edge:
    """HTTP to a public URL, optionally through another address (Host and SNI unchanged)."""

    def __init__(self, config: Config) -> None:
        verify: ssl.SSLContext | bool = True
        if config.ca_file:
            verify = ssl.create_default_context(cafile=config.ca_file)
        self._client = httpx.Client(verify=verify, timeout=30, follow_redirects=False)
        self._connect = config.connect

    def close(self) -> None:
        self._client.close()

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self._connect:
            parts = urlsplit(url)
            host = parts.hostname or ""
            url = f"{parts.scheme}://{self._connect}{parts.path}"
            if parts.query:
                url += f"?{parts.query}"
            kwargs["headers"] = {"Host": host, **kwargs.get("headers", {})}
            if parts.scheme == "https":
                kwargs["extensions"] = {"sni_hostname": host}
        return self._client.request(method, url, **kwargs)


@dataclass
class Booking:
    appointment_id: str
    start: str


@dataclass
class Smoke:
    config: Config
    edge: Edge
    results: list[dict[str, Any]] = field(default_factory=list)
    service_id: str = ""
    resource_id: str = ""

    # --- helpers --------------------------------------------------------------------
    def api(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.config.api_key}", **kwargs.pop("headers", {})}
        return self.edge.request(method, self.config.api_url + path, headers=headers, **kwargs)

    @staticmethod
    def expect(response: httpx.Response, *statuses: int) -> Any:
        if response.status_code not in statuses:
            code = ""
            if "json" in response.headers.get("content-type", ""):
                code = str(response.json().get("code", ""))
            raise SmokeFailure(f"HTTP {response.status_code} {code}".strip())
        return response.json() if response.content else None

    @contextmanager
    def check(self, name: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        except Exception as error:
            self.results.append(_result(name, False, started, type(error).__name__, str(error)))
            raise
        self.results.append(_result(name, True, started))

    # --- checks ---------------------------------------------------------------------
    def health(self) -> None:
        self.expect(self.edge.request("GET", self.config.api_url + "/health"), 200)

    def ready(self) -> None:
        body = self.expect(self.edge.request("GET", self.config.api_url + "/ready"), 200)
        if body != {"status": "ok"}:
            raise SmokeFailure("not ready")

    def oidc(self) -> None:
        realm = f"{self.config.auth_url}/realms/customers"
        body = self.expect(
            self.edge.request("GET", realm + "/.well-known/openid-configuration"), 200
        )
        if body.get("issuer") != realm:
            raise SmokeFailure("unexpected issuer")

    def token(self) -> None:
        url = f"{self.config.auth_url}/realms/{TEST_REALM}/protocol/openid-connect/token"
        body = self.expect(
            self.edge.request(
                "POST",
                url,
                data={
                    "grant_type": "password",
                    "client_id": TEST_CLIENT,
                    "username": self.config.test_user,
                    "password": self.config.test_password,
                    "scope": "openid",
                },
            ),
            200,
        )
        claims = _claims(body["access_token"])
        if claims.get("iss") != f"{self.config.auth_url}/realms/{TEST_REALM}":
            raise SmokeFailure("unexpected token issuer")

    def catalogue(self) -> None:
        """Idempotent: creates the smoke service and resource on first use."""
        services = self.expect(self.api("GET", "/v1/services", params={"limit": 200}), 200)
        service = next((s for s in services["items"] if s["name"] == SERVICE_NAME), None)
        if service is None:
            service = self.expect(
                self.api(
                    "POST",
                    "/v1/services",
                    json={"name": SERVICE_NAME, "slot_type": "interval", "duration_minutes": 30},
                ),
                201,
            )
        resources = self.expect(self.api("GET", "/v1/resources", params={"limit": 200}), 200)
        resource = next((r for r in resources["items"] if r["name"] == RESOURCE_NAME), None)
        if resource is None:
            resource = self.expect(
                self.api("POST", "/v1/resources", json={"kind": "asset", "name": RESOURCE_NAME}),
                201,
            )
        self.service_id, self.resource_id = service["id"], resource["id"]
        self.expect(
            self.api(
                "PUT",
                f"/v1/services/{self.service_id}/resources",
                json={"resource_ids": [self.resource_id]},
            ),
            200,
        )
        path = f"/v1/resources/{self.resource_id}/schedule-blocks"
        blocks = self.expect(self.api("GET", path), 200)["items"]
        for weekday in sorted({1, 2, 3, 4, 5, 6, 7} - {b["weekday"] for b in blocks}):
            block = {
                "weekday": weekday,
                "start": "00:00",
                "end": "24:00",
                "valid_from": "2026-01-01",
            }
            self.expect(self.api("POST", path, json=block), 201)

    def slots(self, days_ahead: int = 3, span_days: int = 20) -> list[str]:
        now = datetime.now(UTC)
        params = {
            "service_id": self.service_id,
            "resource_id": self.resource_id,
            "from": (now + timedelta(days=days_ahead)).isoformat(),
            "to": (now + timedelta(days=days_ahead + span_days)).isoformat(),
            "limit": 200,
        }
        body = self.expect(self.api("GET", "/v1/availability", params=params), 200)
        return [slot["start"] for slot in body["slots"]]

    def book(self, choose: Callable[[list[str]], str] = lambda slots: slots[0]) -> Booking:
        slots = self.slots()
        if not slots:
            raise SmokeFailure("no free slot")
        start = choose(slots)
        hold = self.expect(
            self.api(
                "POST",
                "/v1/holds",
                json={
                    "service_id": self.service_id,
                    "resource_id": self.resource_id,
                    "start": start,
                    "client": SMOKE_CLIENT,
                },
                headers={"Idempotency-Key": str(uuid.uuid4())},
            ),
            201,
        )
        appointment = self.expect(
            self.api(
                "POST",
                "/v1/appointments",
                json={
                    "hold_id": hold["id"],
                    "booking_data": {},
                    "preferred_channel": "email",
                    "consents": ["email"],
                },
                headers={"Idempotency-Key": str(uuid.uuid4())},
            ),
            201,
        )
        return Booking(appointment["id"], start)

    def reminder_counts(self, appointment_id: str) -> dict[str, int]:
        with psycopg.connect(self.config.readonly_database_url, connect_timeout=10) as conn:
            row = conn.execute(
                "SELECT reminders, pending, sent, cancelled, failed FROM reminder_counts "
                "WHERE appointment_id = %s",
                (appointment_id,),
            ).fetchone()
        names = ("reminders", "pending", "sent", "cancelled", "failed")
        return dict(zip(names, row or (0, 0, 0, 0, 0), strict=True))

    def reminders(self, booking: Booking) -> None:
        counts = self.reminder_counts(booking.appointment_id)
        if counts["reminders"] < 1 or counts["pending"] != counts["reminders"]:
            raise SmokeFailure(f"reminders not scheduled: {counts}")

    def cancel(self, booking: Booking) -> None:
        body = self.expect(
            self.api("POST", f"/v1/appointments/{booking.appointment_id}/cancel"), 200
        )
        if body["status"] != "cancelled":
            raise SmokeFailure("not cancelled")

    def reminders_cancelled(self, booking: Booking) -> None:
        counts = self.reminder_counts(booking.appointment_id)
        if counts["pending"] != 0 or counts["cancelled"] != counts["reminders"]:
            raise SmokeFailure(f"reminders not cancelled: {counts}")

    def run(self) -> None:
        simple: list[tuple[str, Callable[[], None]]] = [
            ("health", self.health),
            ("ready", self.ready),
            ("oidc", self.oidc),
            ("token", self.token),
            ("catalogue", self.catalogue),
        ]
        for name, step in simple:
            if name in self.config.skip:
                continue
            with self.check(name):
                step()
        with self.check("hold_and_book"):
            booking = self.book()
        with self.check("reminders"):
            self.reminders(booking)
        with self.check("cancel"):
            self.cancel(booking)
        with self.check("reminders_cancelled"):
            self.reminders_cancelled(booking)


def _claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    claims: dict[str, Any] = json.loads(
        base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    )
    return claims


def _result(
    name: str, ok: bool, started: float, error: str | None = None, detail: str | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "check": name,
        "ok": ok,
        "ms": round((time.monotonic() - started) * 1000),
    }
    if error:
        result["error"] = error
        result["detail"] = (detail or "")[:200]
    return result


def main(env: dict[str, str] | None = None) -> int:
    config = Config.from_env(env)
    edge = Edge(config)
    smoke = Smoke(config, edge)
    try:
        smoke.run()
        return 0
    except Exception:  # every failure is reported as a result line
        return 1
    finally:
        edge.close()
        for result in smoke.results:
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    sys.exit(main())
