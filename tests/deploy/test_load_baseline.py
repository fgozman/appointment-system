"""T-P10-02: a load test at the baseline volume meets SPEC 13's targets (k6,
deploy/load/baseline.js; DEPLOYMENT.md 15: run on staging before the first production
launch and after major changes).

Per synthetic company: 1,000 appointments a day (peak hour share) and 100 concurrent chat
sessions, plus reads; `LOAD_COMPANIES` sets the planned number of companies (1 locally),
`LOAD_DURATION` the length (2m locally). k6 runs inside the staging network against the
edge and fails on any threshold: reads p95 < 300 ms, commit p95 < 1 s, chat p95 < 3 s,
< 1% failed requests.
"""

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from appointments.domain.api_keys import generate_api_key
from scripts.smoke_test import Config, Edge, Smoke
from tests.deploy.docker import docker, requires_docker
from tests.deploy.stack import HTTPS_PORT, ROOT
from tests.deploy.staging import NETWORK, StagingTarget
from tests.fakes.random import FakeRandomSource

K6_IMAGE = (
    "grafana/k6:1.8.3@sha256:2cd9cd09e4119340a122aaf06f30cf3009c19db23b87954909fba0d3eda58e08"
)
THRESHOLDS = (
    "http_req_duration{kind:read}",
    "http_req_duration{kind:commit}",
    "http_req_duration{kind:chat}",
    "http_req_failed",
    "checks",
)

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]


def _company(staging: StagingTarget, index: int) -> dict[str, str]:
    """A synthetic load company with a booking key (admin, booking, staff) and a
    conversation key, each with its own rate limit (SPEC 10.1)."""
    keys = {
        name: generate_api_key(FakeRandomSource(seed=1000 + 10 * index + n), "secret")
        for n, name in enumerate(("booking_key", "conversation_key"))
    }
    scopes = {"booking_key": "admin,booking,staff", "conversation_key": "conversation"}
    inserts = " UNION ALL ".join(
        f"SELECT '{name}', '{k.key_id}', '\\x{k.key_hash.hex()}'::bytea, "
        f"string_to_array('{scopes[name]}', ',')"
        for name, k in keys.items()
    )
    staging.psql(f"""
        WITH company AS (
          INSERT INTO companies (name, slug, default_language, idp_organization_id)
          VALUES ('Load {index}', 'load-{index}-{uuid.uuid4().hex[:6]}', 'en', '{uuid.uuid4()}')
          RETURNING id
        ), admin AS (
          INSERT INTO company_users (company_id, idp_subject, email, roles, status)
          SELECT id, '{uuid.uuid4()}', 'load-admin-{index}@example.invalid',
                 ARRAY['company_admin'], 'active' FROM company RETURNING id, company_id
        ), new_keys(name, key_id, key_hash, scopes) AS ({inserts})
        INSERT INTO api_keys (company_id, name, kind, key_id, key_hash, scopes, expires_at,
                              created_by)
        SELECT admin.company_id, new_keys.name, 'secret', new_keys.key_id, new_keys.key_hash,
               new_keys.scopes::text[], '2099-01-01', admin.id FROM admin, new_keys
    """)  # fmt: skip
    target = {name: key.key for name, key in keys.items()}
    if staging.local is None:
        config = Config(staging.api_url, staging.auth_url, target["booking_key"], "")
    else:
        assert staging.local.root_ca is not None
        config = Config(
            staging.api_url, staging.auth_url, target["booking_key"], "",
            connect=f"127.0.0.1:{HTTPS_PORT}", ca_file=str(staging.local.root_ca),
        )  # fmt: skip
    smoke = Smoke(config, Edge(config))
    smoke.catalogue()  # service, resource and opening hours through the API
    return target | {"service_id": smoke.service_id, "resource_id": smoke.resource_id}


def _k6(staging: StagingTarget, targets: list[dict[str, str]], out: Path) -> int:
    env = {
        "API_URL": staging.api_url,
        "LOAD_TARGETS": json.dumps(targets),
        "LOAD_DURATION": os.environ.get("LOAD_DURATION", "2m"),
    }
    out.chmod(0o777)
    args = [
        "docker", "run", "--rm", "--volume", f"{ROOT / 'deploy/load'}:/load:ro",
        "--volume", f"{out}:/out",
        *[a for k, v in env.items() for a in ("--env", f"{k}={v}")],
    ]  # fmt: skip
    if staging.local is not None:
        assert staging.local.root_ca is not None
        caddy = staging.local.compose("ps", "--quiet", "caddy").strip()
        address = docker(
            "inspect", "--format",
            f'{{{{(index .NetworkSettings.Networks "{NETWORK}").IPAddress}}}}', caddy,
        ).strip()  # fmt: skip
        host = staging.api_url.removeprefix("https://")
        args += [
            "--network", NETWORK, "--add-host", f"{host}:{address}",
            "--volume", f"{staging.local.root_ca}:/ca/root.crt:ro",
            "--env", "SSL_CERT_FILE=/ca/root.crt",
        ]  # fmt: skip
    args += [K6_IMAGE, "run", "--quiet", "--summary-export", "/out/summary.json",
             "/load/baseline.js"]  # fmt: skip
    return subprocess.run(
        args, capture_output=True, text=True, timeout=3600, check=False
    ).returncode


def test_T_P10_02_baseline_load_meets_the_targets(staging: StagingTarget, tmp_path: Path) -> None:
    companies = int(os.environ.get("LOAD_COMPANIES", "1"))
    targets = [_company(staging, index) for index in range(companies)]
    code = _k6(staging, targets, tmp_path)
    summary = json.loads((tmp_path / "summary.json").read_text())
    metrics = summary["metrics"]
    for name in THRESHOLDS:
        assert name in metrics, f"{name} was not measured"
    # k6's summary marks a *crossed* threshold as true.
    crossed = {
        f"{name} {threshold}": {k: v for k, v in metrics[name].items() if k != "thresholds"}
        for name in THRESHOLDS
        for threshold, hit in metrics[name].get("thresholds", {}).items()
        if hit
    }
    assert crossed == {}, crossed
    print(json.dumps({n: metrics[n] for n in THRESHOLDS[:3]}))  # shown with -s
    assert metrics["http_reqs"]["count"] > 1000
    assert code == 0
