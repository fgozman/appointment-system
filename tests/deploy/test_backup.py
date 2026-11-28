"""Backup job (DEPLOYMENT.md 14, 13.1): `deploy/backup/backup.sh` in the backup image dumps
each database to the `backup` rclone remote (a crypt remote, so object storage only sees
ciphertext), deletes dumps older than the retention, and writes
backup_last_success_timestamp_seconds{kind} for node-exporter's textfile collector
(BackupMissing, T-D-20). Here the crypt remote wraps a local directory instead of S3.
"""

import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.db import POSTGRES_IMAGE
from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
TAG = "appointments-backup:test"
RCLONE_IMAGE = (
    "rclone/rclone:1.76.0@sha256:7cbeec24a44f206067597c0368be4de90ae19a64d5113c7d1938bd737a81e466"
)
PASSWORD = "local-test-only"
MARKER = "marker-7f3a"

pytestmark = [pytest.mark.docker, pytest.mark.slow, requires_docker]


def _writable(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o777)
    return path


@pytest.fixture(scope="module")
def image() -> str:
    docker(
        "build",
        "--file",
        str(ROOT / "deploy/docker/backup.Dockerfile"),
        "--tag",
        TAG,
        str(ROOT),
        timeout=900,
    )
    return TAG


@pytest.fixture(scope="module")
def network() -> Iterator[str]:
    name = f"backup-test-{uuid.uuid4().hex[:8]}"
    docker("network", "create", name)
    yield name
    docker("network", "rm", name, check=False)


def _psql(container: str, database: str, sql: str) -> None:
    docker(
        "exec",
        container,
        "psql",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        sql,
    )


def wait_for_postgres(container: str) -> None:
    """pg_isready twice in a row: the entrypoint restarts the server once after initdb."""
    ready = 0
    for _ in range(120):
        ok = "accepting" in docker("exec", container, "pg_isready", "-U", "postgres", check=False)
        ready = ready + 1 if ok else 0
        if ready >= 3:
            return
        time.sleep(1)
    raise AssertionError("postgres did not start")


@pytest.fixture(scope="module")
def postgres(network: str) -> Iterator[str]:
    name = f"pg-{uuid.uuid4().hex[:8]}"
    docker(
        "run",
        "--detach",
        "--name",
        name,
        "--network",
        network,
        "--env",
        f"POSTGRES_PASSWORD={PASSWORD}",
        "--env",
        "POSTGRES_DB=appointments",
        POSTGRES_IMAGE,
    )
    try:
        wait_for_postgres(name)
        _psql(name, "postgres", "CREATE DATABASE keycloak")
        _psql(
            name,
            "appointments",
            f"CREATE TABLE marker(v text); INSERT INTO marker VALUES ('{MARKER}')",
        )
        yield name
    finally:
        docker("rm", "--force", name, check=False)


def _obscured(secret: str) -> str:
    return docker("run", "--rm", RCLONE_IMAGE, "obscure", secret).strip()


def backup_env(postgres: str, kinds: str = "logical") -> dict[str, str]:
    return {
        "PGHOST": postgres,
        "PGUSER": "postgres",
        "PGPASSWORD": PASSWORD,
        "BACKUP_DATABASES": "appointments keycloak",
        "BACKUP_PREFIX": "test",
        "BACKUP_KINDS": kinds,
        "BACKUP_RETENTION_DAYS": "14",
        "TEXTFILE_DIR": "/textfile",
        "RCLONE_CONFIG_STORE_TYPE": "local",
        "RCLONE_CONFIG_BACKUP_TYPE": "crypt",
        "RCLONE_CONFIG_BACKUP_REMOTE": "store:/backups",
        "RCLONE_CONFIG_BACKUP_PASSWORD": _obscured(PASSWORD + "-crypt"),
    }


def run_backup(
    image: str,
    network: str,
    env: dict[str, str],
    store: Path,
    textfile: Path,
    *args: str,
    check: bool = True,
) -> str:
    flags = [arg for key, value in env.items() for arg in ("--env", f"{key}={value}")]
    return docker(
        "run",
        "--rm",
        "--network",
        network,
        "--read-only",
        "--tmpfs",
        "/tmp",  # noqa: S108 - the container's tmpfs
        "--volume",
        f"{store}:/backups",
        "--volume",
        f"{textfile}:/textfile",
        *flags,
        image,
        *args,
        check=check,
        timeout=300,
    )


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    return _writable(tmp_path / "store"), _writable(tmp_path / "textfile")


def _metrics(textfile: Path) -> dict[str, int]:
    text = (textfile / "backup.prom").read_text()
    return {
        kind: int(value)
        for kind, value in re.findall(
            r'^backup_last_success_timestamp_seconds\{kind="(\w+)"\} (\d+)$', text, re.MULTILINE
        )
    }


def _stored(store: Path) -> list[Path]:
    return [p for p in store.rglob("*") if p.is_file()]


def test_P10_backup_dumps_every_database_encrypted_and_records_success(
    image: str, network: str, postgres: str, dirs: tuple[Path, Path]
) -> None:
    store, textfile = dirs
    before = int(time.time())
    run_backup(image, network, backup_env(postgres, "logical,base"), store, textfile, "once")
    files = _stored(store)
    assert len(files) == 2  # appointments and keycloak
    for path in files:
        content = path.read_bytes()
        assert b"PGDMP" not in content  # ciphertext only
        assert MARKER.encode() not in content
        assert "appointments" not in str(path.relative_to(store))  # names encrypted too
    metrics = _metrics(textfile)
    assert set(metrics) == {"logical", "base"}
    assert all(value >= before for value in metrics.values())
    listed = run_backup(
        image, network, backup_env(postgres), store, textfile, "latest", "appointments"
    )
    assert re.fullmatch(r"test/appointments/appointments-\d{8}T\d{6}Z\.dump\n", listed)


def test_P10_backup_deletes_dumps_past_the_retention(
    image: str, network: str, postgres: str, dirs: tuple[Path, Path]
) -> None:
    store, textfile = dirs
    run_backup(image, network, backup_env(postgres), store, textfile, "once")
    old = time.time() - 15 * 86400
    for path in _stored(store):
        os.utime(path, (old, old))
    time.sleep(1)  # the next dump gets a new name (second resolution)
    run_backup(image, network, backup_env(postgres), store, textfile, "once")
    files = _stored(store)
    assert len(files) == 2
    assert all(p.stat().st_mtime > old + 86400 for p in files)


def test_P10_failed_backup_exits_non_zero_and_keeps_the_last_success(
    image: str, network: str, postgres: str, dirs: tuple[Path, Path]
) -> None:
    store, textfile = dirs
    run_backup(image, network, backup_env(postgres), store, textfile, "once")
    recorded = _metrics(textfile)
    time.sleep(1.1)  # a rewritten metric would carry a later second
    broken = backup_env(postgres) | {"BACKUP_DATABASES": "appointments missing_database"}
    with pytest.raises(AssertionError, match="missing_database"):
        run_backup(image, network, broken, store, textfile, "once")
    assert _metrics(textfile) == recorded


def test_P10_daily_loop_beats_for_the_healthcheck(image: str) -> None:
    script = (
        "/usr/local/bin/backup.sh health; echo before=$?; "
        "BACKUP_AT=$(date -u -d @$(( $(date -u +%s) + 7200 )) +%H:%M) "
        "timeout 3 /usr/local/bin/backup.sh daily; "
        "/usr/local/bin/backup.sh health; echo after=$?"
    )
    output = docker("run", "--rm", "--entrypoint", "sh", image, "-c", script, check=False)
    assert "before=1" in output
    assert "after=0" in output
