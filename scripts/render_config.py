"""Render per-environment deployment files (DEPLOYMENT.md 6.3, 8, 13).

Usage (by scripts/deploy.sh, on the CI runner):
  sops -d --output-type json deploy/secrets/<env>.sops.yaml | \\
    uv run python scripts/render_config.py env --out /run/appointments
  uv run python scripts/render_config.py realms --env staging --domain <domain> --out DIR
  uv run python scripts/render_config.py prometheus --env staging --domain <domain> --out FILE
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
REALMS = ROOT / "deploy" / "keycloak"
PROMETHEUS = ROOT / "deploy" / "observability" / "prometheus.yml"
ENVIRONMENTS = ("staging", "production")
# test-realm (direct-grant test client) never reaches production (AGENTS.md safety rules).
PRODUCTION_REALMS = ("platform-realm.json", "customers-realm.json")

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NOT_IN_DOUBLE_QUOTES = re.compile(r'[$\\"]')

# Placeholder domain in prometheus.yml and the app VM host names per environment.
_PLACEHOLDER_DOMAIN = "example.eu"
_STAGING_TARGETS = {
    "api": ["api-1:8000", "api-2:8000"],
    "worker": ["worker-1:9100", "worker-2:9100"],
    "keycloak": ["keycloak-1:9000", "keycloak-2:9000"],
    "node": ["node-exporter:9101"],
    "probe_keycloak_ready": [
        "http://keycloak-1:9000/health/ready",
        "http://keycloak-2:9000/health/ready",
    ],
}


# --- env ------------------------------------------------------------------------------


def _quoted(key: str, value: str) -> str:
    """A value docker compose reads back verbatim from an env file."""
    if "\n" in value or "\r" in value:
        raise ValueError(f"{key}: multi-line values are not supported")
    if "'" not in value:
        return f"'{value}'"  # single quotes: literal, no interpolation
    if not _NOT_IN_DOUBLE_QUOTES.search(value):
        return f'"{value}"'
    raise ValueError(f"{key}: a value may not mix ' with $, \\ or \"")


def render_env(document: dict[str, Any], out: Path) -> list[Path]:
    """`common` merged into every other role map → `<role>.env` (mode 0600)."""
    common = document.get("common", {})
    written = []
    out.mkdir(parents=True, exist_ok=True)
    for role, values in sorted(document.items()):
        if role in ("common", "sops"):
            continue
        merged = {**common, **values}
        lines = []
        for key, value in merged.items():
            if not _NAME.match(key):
                raise ValueError(f"{key!r} is not a variable name")
            lines.append(f"{key}={_quoted(key, str(value))}")
        path = out / f"{role}.env"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write("\n".join(lines) + "\n")
        path.chmod(0o600)
        written.append(path)
    return written


def read_env(path: Path) -> dict[str, str]:
    """Reads back what render_env writes (tests, and `deploy.sh` sanity checks)."""
    values = {}
    for line in path.read_text().splitlines():
        key, _, raw = line.partition("=")
        values[key] = raw[1:-1] if raw[:1] in "'\"" and raw[-1:] == raw[:1] else raw
    return values


# --- realms ---------------------------------------------------------------------------


def _check_environment(env: str) -> None:
    if env not in ENVIRONMENTS:
        raise ValueError(f"environment {env!r}: expected one of {ENVIRONMENTS} (local uses git)")


def render_realms(env: str, domain: str, out: Path) -> list[Path]:
    """Realm files with the environment's URLs; the files in git keep the local ones."""
    _check_environment(env)
    replacements = {
        "http://localhost:8000": f"https://api.{domain}",
        "http://localhost:3000": f"https://langfuse.{domain}",
    }
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for source in sorted(REALMS.glob("*-realm.json")):
        if env == "production" and source.name not in PRODUCTION_REALMS:
            continue
        text = source.read_text()
        for local, public in replacements.items():
            text = text.replace(local, public)
        if "localhost" in text:
            raise ValueError(f"{source.name}: a localhost URL has no {env} replacement")
        json.loads(text)  # still valid JSON
        target = out / source.name
        target.write_text(text)
        written.append(target)
    return written


# --- prometheus -----------------------------------------------------------------------


def _replace_domain(value: Any, domain: str) -> Any:
    if isinstance(value, str):
        return value.replace(_PLACEHOLDER_DOMAIN, domain)
    if isinstance(value, list):
        return [_replace_domain(v, domain) for v in value]
    if isinstance(value, dict):
        return {k: _replace_domain(v, domain) for k, v in value.items()}
    return value


def render_prometheus(env: str, domain: str, out: Path) -> Path:
    _check_environment(env)
    config = _replace_domain(yaml.safe_load(PROMETHEUS.read_text()), domain)
    if env == "staging":
        for job in config["scrape_configs"]:
            if job["job_name"] in _STAGING_TARGETS:
                job["static_configs"] = [{"targets": _STAGING_TARGETS[job["job_name"]]}]
    out.parent.mkdir(parents=True, exist_ok=True)
    header = f"# Rendered by scripts/render_config.py for {env} ({domain}); do not edit.\n"
    out.write_text(header + yaml.safe_dump(config, sort_keys=False))
    return out


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    env = commands.add_parser("env", help="decrypted SOPS JSON on stdin → <role>.env files")
    env.add_argument("--out", type=Path, required=True)
    for name in ("realms", "prometheus"):
        command = commands.add_parser(name)
        command.add_argument("--env", choices=ENVIRONMENTS, required=True)
        command.add_argument("--domain", required=True)
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "env":
        render_env(json.load(sys.stdin), args.out)
    elif args.command == "realms":
        render_realms(args.env, args.domain, args.out)
    else:
        render_prometheus(args.env, args.domain, args.out)


if __name__ == "__main__":
    main(sys.argv[1:])
