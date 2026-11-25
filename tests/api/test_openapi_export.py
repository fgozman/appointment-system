import json
import subprocess
import sys
from pathlib import Path

from openapi_spec_validator import validate

ROOT = Path(__file__).resolve().parents[2]


def test_T_P0_05_export_script_writes_valid_document(tmp_path: Path) -> None:
    target = tmp_path / "openapi.json"
    subprocess.run(
        [sys.executable, "scripts/export_openapi.py", str(target)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        env={"PATH": ""},
    )
    document = json.loads(target.read_text())
    validate(document)
    assert "/ready" in document["paths"]
