import os
import shutil
import subprocess

import pytest


def docker(
    *args: str, check: bool = True, timeout: float = 600, env: dict[str, str] | None = None
) -> str:
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env=None if env is None else os.environ | env,
    )
    if check and result.returncode != 0:
        output = (result.stderr + result.stdout)[-4000:]
        raise AssertionError(f"docker {' '.join(args)} failed:\n{output}")
    return result.stdout


requires_docker = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed")
