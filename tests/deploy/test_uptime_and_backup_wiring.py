"""T-D-20: external uptime probes exist for `api` and `auth`; `CertExpiry` and
`BackupMissing` alerts are wired (DEPLOYMENT.md 13, 14). A configuration test: each alert
reads a series that something in the deployment produces, and each probe's module exists.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import render_config

ROOT = Path(__file__).resolve().parents[2]
OBSERVABILITY = ROOT / "deploy" / "observability"
DOMAIN = "appointments.example.eu"


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text())


def _alert(name: str) -> dict[str, Any]:
    rules = [r for g in _load(OBSERVABILITY / "alerts.yml")["groups"] for r in g["rules"]]
    return next(r for r in rules if r.get("alert") == name)


@pytest.fixture(scope="module", params=["staging", "production"])
def jobs(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Any:
    out = tmp_path_factory.mktemp("prom") / "prometheus.yml"
    render_config.render_prometheus(request.param, DOMAIN, out)
    return {job["job_name"]: job for job in _load(out)["scrape_configs"]}


def _targets(job: dict[str, Any]) -> list[str]:
    return [t for sc in job["static_configs"] for t in sc["targets"]]


def _probes_through_blackbox(job: dict[str, Any], module: str) -> None:
    assert job["metrics_path"] == "/probe"
    assert job["params"]["module"] == [module]
    assert module in _load(OBSERVABILITY / "blackbox.yml")["modules"]
    relabel = {r.get("target_label"): r for r in job["relabel_configs"]}
    assert relabel["__address__"]["replacement"] == "blackbox-exporter:9115"
    assert relabel["__param_target"]["source_labels"] == ["__address__"]


def test_T_D_20_external_uptime_probe_for_api(jobs: dict[str, Any]) -> None:
    job = jobs["probe_api_ready"]
    assert _targets(job) == [f"https://api.{DOMAIN}/ready"]
    _probes_through_blackbox(job, "http_2xx")
    assert 'job="probe_api_ready"' in _alert("ApiDown")["expr"]


def test_T_D_20_external_uptime_probe_for_auth(jobs: dict[str, Any]) -> None:
    job = jobs["probe_auth_discovery"]
    assert _targets(job) == [
        f"https://auth.{DOMAIN}/realms/customers/.well-known/openid-configuration"
    ]
    _probes_through_blackbox(job, "http_2xx")
    assert 'job="probe_auth_discovery"' in _alert("KeycloakDown")["expr"]


def test_T_D_20_cert_expiry_reads_the_certificate_probe(jobs: dict[str, Any]) -> None:
    job = jobs["probe_certificates"]
    assert _targets(job) == [f"api.{DOMAIN}:443", f"auth.{DOMAIN}:443"]
    _probes_through_blackbox(job, "tls_connect")
    alert = _alert("CertExpiry")
    assert 'probe_ssl_earliest_cert_expiry{job="probe_certificates"}' in alert["expr"]
    assert "14 * 86400" in alert["expr"]


def test_T_D_20_backup_missing_covers_both_backup_kinds() -> None:
    expr = _alert("BackupMissing")["expr"]
    for kind in ("base", "logical"):
        assert f'backup_last_success_timestamp_seconds{{kind="{kind}"}}' in expr
    assert "26 * 3600" in expr
    assert "pg_stat_archiver_last_archive_age" in expr  # WAL archive gap > 10 min


def test_T_D_20_backup_metric_reaches_prometheus(jobs: dict[str, Any]) -> None:
    """backup job → textfile dir → node-exporter textfile collector → Prometheus `node`."""
    ops = _load(ROOT / "deploy" / "compose" / "compose.ops.yml")["services"]
    textfile = "/var/lib/node_exporter/textfile"
    assert f"{textfile}:/textfile" in ops["backup"]["volumes"]
    assert ops["backup"]["environment"]["TEXTFILE_DIR"] == "/textfile"
    collector = f"--collector.textfile.directory=/host{textfile}"
    assert collector in ops["node-exporter"]["command"]
    assert "node-exporter:9101" in _targets(jobs["node"])
    script = (ROOT / "deploy" / "backup" / "backup.sh").read_text()
    assert "backup_last_success_timestamp_seconds" in script


def test_T_D_20_alerts_link_existing_runbooks() -> None:
    for name in ("ApiDown", "KeycloakDown", "CertExpiry", "BackupMissing"):
        runbook = _alert(name)["annotations"]["runbook"]
        assert (ROOT / runbook).is_file(), runbook
