"""CI/CD workflows of DEPLOYMENT.md 12: ci, nightly, release, the reusable deploy, the
monthly restore drill (14) and weekly dependency updates (5.3). A configuration test: each
workflow has the steps the table lists, in order; third-party actions are pinned."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict[str, Any]:
    raw: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text())
    document: dict[str, Any] = {str(k): v for k, v in raw.items() if k is not True}
    document["on"] = raw.get(True, raw.get("on"))  # YAML 1.1 reads the key `on` as true
    return document


def _runs(workflow: dict[str, Any], job: str) -> str:
    return "\n".join(str(step.get("run", "")) for step in workflow["jobs"][job]["steps"])


def _in_order(text: str, *needles: str) -> bool:
    positions = [text.find(n) for n in needles]
    return all(p >= 0 for p in positions) and positions == sorted(positions)


def test_P10_every_workflow_exists() -> None:
    names = {p.name for p in WORKFLOWS.glob("*.yml")}
    assert names == {"ci.yml", "nightly.yml", "release.yml", "deploy.yml", "drill.yml"}


@pytest.mark.parametrize(
    "name", ["ci.yml", "nightly.yml", "release.yml", "deploy.yml", "drill.yml"]
)
def test_P10_actions_are_pinned_and_permissions_minimal(name: str) -> None:
    text = (WORKFLOWS / name).read_text()
    for action in re.findall(r"uses:\s*([^\s#]+)", text):
        if action.startswith("./"):
            continue
        assert re.search(r"@(v\d+(\.\d+)*|[0-9a-f]{40})$", action), action
        assert not action.endswith(("@main", "@master", "@latest"))
    assert "permissions" in _workflow(name)


def test_P10_nightly_runs_the_full_suite_audits_and_schemathesis() -> None:
    nightly = _workflow("nightly.yml")
    assert "schedule" in nightly["on"]
    runs = "\n".join(_runs(nightly, job) for job in nightly["jobs"])
    # Everything but real-model evaluations: slow, docker, network (pip-audit T-P10-03,
    # Trivy T-D-02), staging and drill on the local stack, schemathesis in-process T-P10-01.
    assert 'pytest -m "not eval"' in runs
    assert "schemathesis run" in runs  # and against a staging-like container stack


def test_P10_release_builds_scans_pushes_deploys_staging_then_production() -> None:
    release = _workflow("release.yml")
    assert release["on"]["push"]["branches"] == ["main"]
    build = _runs(release, "build")
    assert _in_order(build, "app.Dockerfile", "keycloak.Dockerfile")
    steps = json.dumps(release["jobs"]["build"]["steps"])
    assert _in_order(steps, "sbom", "trivy", "docker push")
    assert "--ignore-unfixed" in steps
    assert "--severity CRITICAL,HIGH" in steps
    assert "trivyignore.yaml" in steps
    staging = release["jobs"]["staging"]
    production = release["jobs"]["production"]
    assert staging["uses"] == production["uses"] == "./.github/workflows/deploy.yml"
    assert staging["with"]["environment"] == "staging"
    assert production["needs"] == ["build", "staging"]
    assert production["with"]["environment"] == "production"
    assert production["secrets"] == staging["secrets"] == "inherit"


def test_P10_deploy_is_reusable_and_runs_the_deploy_script_and_staging_tests() -> None:
    deploy = _workflow("deploy.yml")
    assert "workflow_call" in deploy["on"]
    # The `production` environment requires approval by a second person (DEPLOYMENT.md 12).
    assert deploy["jobs"]["deploy"]["environment"] == "${{ inputs.environment }}"
    runs = "\n".join(_runs(deploy, job) for job in deploy["jobs"])
    assert "wg-quick up" in runs  # deploys reach the VMs over WireGuard
    assert "scripts/deploy.sh release" in runs
    assert "PREVIOUS_SHA" in json.dumps(deploy)
    assert "pytest -m staging" in runs  # T-D-07..T-D-17 against the deployed staging


def test_P10_restore_drill_is_monthly() -> None:
    drill = _workflow("drill.yml")
    crons = [entry["cron"] for entry in drill["on"]["schedule"]]
    assert crons
    assert all(cron.split()[2] != "*" for cron in crons)  # a day of the month
    assert "scripts/restore_drill.sh" in "\n".join(_runs(drill, job) for job in drill["jobs"])


def test_P10_dependency_updates_are_weekly() -> None:
    renovate = json.loads((ROOT / "renovate.json").read_text())
    assert renovate["schedule"] == ["before 6am on monday"]
    assert renovate["pinDigests"] is True
