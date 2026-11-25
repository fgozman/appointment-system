import shutil
import subprocess

import pytest


def docker(*args: str, check: bool = True, timeout: float = 600) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=False, timeout=timeout
    )
    if check and result.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)} failed:\n{result.stderr[-4000:]}")
    return result.stdout


requires_docker = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed")
