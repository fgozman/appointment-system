"""T-D-15: `promtool test rules` passes for every alert of DEPLOYMENT.md 13.2; the rules read
metrics the app emits; Prometheus scrapes them and routes alerts to Alertmanager."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from appointments.observability.metrics import REGISTRY
from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
OBSERVABILITY = ROOT / "deploy" / "observability"
PROMETHEUS_IMAGE = (
    "prom/prometheus:v3.16.0"
    "@sha256:e04987641b57704f408e31f6373ba4138ecf27cb4a165d24aabb6c38fddd0f06"
)
ALERTMANAGER_IMAGE = (
    "prom/alertmanager:v0.35.1"
    "@sha256:4e3d029e69c7f61dd53a2b31a3dc427a2b81736cffca185c0854075e07969e36"
)


def _load(name: str) -> Any:
    return yaml.safe_load((OBSERVABILITY / name).read_text())


def _specified_alerts() -> list[str]:
    """Alert names of the DEPLOYMENT.md 13.2 table."""
    text = (ROOT / "DEPLOYMENT.md").read_text()
    section = text.split("### 13.2 Alerts", 1)[1].split("Alert rules have", 1)[0]
    return re.findall(r"^\| `(\w+)` \|", section, re.MULTILINE)


def _rules() -> list[dict[str, Any]]:
    return [rule for group in _load("alerts.yml")["groups"] for rule in group["rules"]]


def test_T_D_15_every_specified_alert_has_one_rule() -> None:
    specified = _specified_alerts()
    assert len(specified) == 14
    names = [rule["alert"] for rule in _rules()]
    assert sorted(names) == sorted(specified)


def test_T_D_15_every_rule_has_severity_summary_and_runbook() -> None:
    for rule in _rules():
        assert rule["labels"]["severity"] in {"page", "ticket"}, rule["alert"]
        assert rule["annotations"]["summary"], rule["alert"]
        assert re.match(r"^docs/runbooks/R-\d\d", rule["annotations"]["runbook"]), rule["alert"]


def test_T_D_15_every_alert_is_unit_tested_firing() -> None:
    tests = _load("alerts_test.yml")
    assert tests["rule_files"] == ["alerts.yml"]
    fired = {
        alert["alertname"]
        for case in tests["tests"]
        for alert in case.get("alert_rule_test", [])
        if alert["exp_alerts"]
    }
    assert set(_specified_alerts()) <= fired
    quiet = {
        alert["alertname"]
        for case in tests["tests"]
        for alert in case.get("alert_rule_test", [])
        if alert["exp_alerts"] == []
    }
    assert set(_specified_alerts()) <= quiet  # each also shown not firing below threshold


def test_T_D_15_rules_read_metrics_the_app_emits() -> None:
    emitted = set()
    for line in REGISTRY.render().splitlines():
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            emitted.add(name)
            if kind == "histogram":
                emitted |= {f"{name}_bucket", f"{name}_count", f"{name}_sum"}
    emitted |= {"appointments_worker_up", "appointments_worker_failures_total"}
    used = set()
    for rule in _rules():
        used |= set(re.findall(r"\b(appointments_\w+)", rule["expr"]))
    assert used
    assert used <= emitted, used - emitted


def test_T_D_15_prometheus_scrapes_every_signal_and_alerts_alertmanager() -> None:
    config = _load("prometheus.yml")
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    assert {
        "api",
        "worker",
        "keycloak",
        "node",
        "postgres",
        "probe_api_ready",
        "probe_auth_discovery",
        "probe_certificates",
    } <= set(jobs)
    assert config["rule_files"] == ["/etc/prometheus/alerts.yml"]
    targets = config["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"]
    assert targets == ["alertmanager:9093"]
    for name in ("probe_api_ready", "probe_auth_discovery", "probe_certificates"):
        assert jobs[name]["metrics_path"] == "/probe"


def _promtool(*args: str) -> str:
    return docker(
        "run",
        "--rm",
        "--network",
        "none",
        "-v",
        f"{OBSERVABILITY}:/etc/prometheus:ro",
        "--entrypoint",
        "promtool",
        PROMETHEUS_IMAGE,
        *args,
        timeout=300,
    )


@pytest.mark.docker
@requires_docker
def test_T_D_15_promtool_test_rules_passes() -> None:
    output = _promtool("test", "rules", "/etc/prometheus/alerts_test.yml")
    assert "SUCCESS" in output


@pytest.mark.docker
@requires_docker
def test_T_D_15_prometheus_and_alertmanager_configs_are_valid() -> None:
    _promtool("check", "rules", "/etc/prometheus/alerts.yml")
    _promtool("check", "config", "--syntax-only", "/etc/prometheus/prometheus.yml")
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        "-v",
        f"{OBSERVABILITY}:/etc/alertmanager:ro",
        "--entrypoint",
        "amtool",
        ALERTMANAGER_IMAGE,
        "check-config",
        "/etc/alertmanager/alertmanager.yml",
        timeout=300,
    )


def test_T_D_15_files_are_not_world_secrets() -> None:
    """Alertmanager receivers read their secrets from files mounted at deploy time."""
    text = (OBSERVABILITY / "alertmanager.yml").read_text()
    assert "_file:" in text
    assert not re.search(r"(password|api_url|webhook_url|auth_password):\s*\S", text)


LOKI_IMAGE = (
    "grafana/loki:3.7.11@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e"
)
ALLOY_IMAGE = (
    "grafana/alloy:v1.12.2@sha256:f94b1c82957accb77cd11385fd5e3600758ef1b1ab79557c97319ad28590735a"
)
BLACKBOX_IMAGE = (
    "prom/blackbox-exporter:v0.29.1"
    "@sha256:ea1c7aa3ef3f307cd03e85f34abb604478ccb90b567fc690da0cd9776da76b13"
)


@pytest.mark.docker
@requires_docker
def test_P9_loki_alloy_and_blackbox_configs_are_valid() -> None:
    mount = ["-v", f"{OBSERVABILITY}:/config:ro"]
    s3 = ["LOKI_S3_ENDPOINT=s3.example.eu", "LOKI_S3_REGION=eu", "LOKI_S3_BUCKET=b"]
    s3 += ["LOKI_S3_ACCESS_KEY_ID=x", "LOKI_S3_SECRET_ACCESS_KEY=y"]
    env = [arg for pair in s3 for arg in ("-e", pair)]
    docker(
        "run", "--rm", "--network", "none", *mount, *env, LOKI_IMAGE,
        "-config.file=/config/loki.yml", "-config.expand-env=true", "-verify-config",
    )  # fmt: skip
    docker("run", "--rm", "--network", "none", *mount, ALLOY_IMAGE, "fmt", "/config/alloy.alloy")
    docker(
        "run", "--rm", "--network", "none", *mount, BLACKBOX_IMAGE,
        "--config.file=/config/blackbox.yml", "--config.check",
    )  # fmt: skip


def test_P9_dashboards_are_provisioned_and_read_emitted_metrics() -> None:
    import json

    emitted = {line.split(" ")[2] for line in REGISTRY.render().splitlines() if "# TYPE" in line}
    emitted |= {f"{name}_bucket" for name in emitted}
    emitted |= {"appointments_worker_rows_total", "appointments_worker_failures_total"}
    uids = set()
    for path in sorted((OBSERVABILITY / "dashboards").glob("*.json")):
        dashboard = json.loads(path.read_text())
        uids.add(dashboard["uid"])
        exprs = [t["expr"] for panel in dashboard["panels"] for t in panel["targets"]]
        used = {m for e in exprs for m in re.findall(r"\b(appointments_\w+)", e)}
        assert used <= emitted, (path.name, used - emitted)
    assert uids == {"appointments-api", "appointments-worker"}
    provider = _load("grafana/provisioning/dashboards/dashboards.yml")["providers"][0]
    assert provider["options"]["path"] == "/var/lib/grafana/dashboards"
