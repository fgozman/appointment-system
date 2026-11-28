"""T-D-10: the restore drill restores the latest backup to a scratch database, passes the
migrations check and the smoke suite, then removes it (DEPLOYMENT.md 14; drill.yml monthly).

Locally: a smoke run puts the synthetic company into the staging database, the backup job
dumps it to an rclone crypt remote over a directory, and `scripts/restore_drill.sh`
restores the newest dump next to it and checks it.
"""

import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.deploy.docker import docker, requires_docker
from tests.deploy.stack import ROOT
from tests.deploy.staging import NETWORK, StagingTarget
from tests.deploy.test_backup import RCLONE_IMAGE

pytestmark = [pytest.mark.drill, pytest.mark.docker, pytest.mark.slow, requires_docker]


def _writable(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o777)
    return path


def _env_file(path: Path, values: dict[str, str]) -> Path:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    path.chmod(0o600)
    return path


@pytest.fixture
def drill_setup(staging: StagingTarget, tmp_path: Path) -> dict[str, Path | str]:
    if staging.local is None:
        pytest.skip("on real environments drill.yml runs the drill with their backups")
    stack = staging.local
    store = _writable(tmp_path / "store")
    textfile = _writable(tmp_path / "textfile")
    crypt = docker("run", "--rm", RCLONE_IMAGE, "obscure", "drill-crypt-test").strip()
    backup_env = _env_file(
        tmp_path / "backup.env",
        {
            "PGHOST": "postgres",
            "PGUSER": "postgres",
            "PGPASSWORD": stack.passwords["postgres"],
            "BACKUP_DATABASES": "appointments",
            "BACKUP_PREFIX": "drill-test",
            "RCLONE_CONFIG_STORE_TYPE": "local",
            "RCLONE_CONFIG_BACKUP_TYPE": "crypt",
            "RCLONE_CONFIG_BACKUP_REMOTE": "store:/backups",
            "RCLONE_CONFIG_BACKUP_PASSWORD": crypt,
        },
    )
    return {"store": store, "textfile": textfile, "backup_env": backup_env, "tmp": tmp_path}


def _run_backup(staging: StagingTarget, setup: dict[str, Path | str]) -> None:
    assert staging.local is not None
    docker(
        "run", "--rm", "--network", NETWORK, "--read-only", "--tmpfs", "/tmp",  # noqa: S108
        "--env-file", str(setup["backup_env"]),
        "--volume", f"{setup['store']}:/backups", "--volume", f"{setup['textfile']}:/textfile",
        staging.local.env["BACKUP_IMAGE"], "once", timeout=600,
    )  # fmt: skip


def _drill(
    staging: StagingTarget, setup: dict[str, Path | str]
) -> subprocess.CompletedProcess[str]:
    assert staging.local is not None
    stack = staging.local
    drill_env = _env_file(
        Path(setup["tmp"]) / "drill.env",
        {
            "APP_OWNER_PASSWORD": stack.passwords["owner"],
            "APP_API_PASSWORD": stack.passwords["api"],
            "APP_READONLY_PASSWORD": stack.passwords["readonly"],
            "SMOKE_API_KEY": staging.smoke_env["SMOKE_API_KEY"],
        },
    )
    env = os.environ | {
        "APP_IMAGE": stack.env["APP_IMAGE"],
        "BACKUP_IMAGE": stack.env["BACKUP_IMAGE"],
        "DRILL_NETWORK": NETWORK,
        "DRILL_DB_HOST": "postgres",
        "BACKUP_ENV_FILE": str(setup["backup_env"]),
        "DRILL_ENV_FILE": str(drill_env),
        "BACKUP_STORE_VOLUME": f"{setup['store']}:/backups",
        "TEXTFILE_DIR": str(setup["textfile"]),
        "DRILL_ID": uuid.uuid4().hex[:8],
    }
    return subprocess.run(
        [str(ROOT / "scripts" / "restore_drill.sh")],
        env=env, capture_output=True, text=True, timeout=1800, check=False,
    )  # fmt: skip


def test_T_D_10_restore_drill_restores_checks_and_cleans_up(
    staging: StagingTarget, drill_setup: dict[str, Path | str]
) -> None:
    assert staging.run_smoke()[0] == 0  # the smoke company and its catalogue are in the data
    _run_backup(staging, drill_setup)
    result = _drill(staging, drill_setup)
    assert result.returncode == 0, result.stderr[-4000:]
    lines = result.stdout
    assert '"check": "migrations", "ok": true' in lines
    assert '"check": "hold_and_book", "ok": true' in lines
    assert '"check": "reminders_cancelled", "ok": true' in lines
    assert staging.psql("SELECT count(*) FROM pg_database WHERE datname LIKE 'drill\\_%'") == "0"
    metric = (Path(drill_setup["textfile"]) / "restore_drill.prom").read_text()
    assert re.search(r"^restore_drill_last_success_timestamp_seconds \d+$", metric, re.M)


def test_T_D_10_drill_fails_without_a_backup(
    staging: StagingTarget, drill_setup: dict[str, Path | str]
) -> None:
    result = _drill(staging, drill_setup)  # the store is empty
    assert result.returncode != 0
    assert not (Path(drill_setup["textfile"]) / "restore_drill.prom").exists()
    assert staging.psql("SELECT count(*) FROM pg_database WHERE datname LIKE 'drill\\_%'") == "0"
