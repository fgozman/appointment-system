"""Write the generated OpenAPI document and validate it (CI artefact, SPEC.md 10.1).

Usage: uv run python scripts/export_openapi.py [openapi.json]
"""

import json
import sys
from pathlib import Path

from openapi_spec_validator import validate

from appointments.config import Settings
from appointments.main import create_app

# Generating the document never touches the database; the engine is lazy.
PLACEHOLDER_DATABASE_URL = "postgresql+asyncpg://unused@localhost/unused"


def main(target: Path) -> None:
    app = create_app(Settings(database_url=PLACEHOLDER_DATABASE_URL, log_level="WARNING"))
    document = app.openapi()
    validate(document)
    target.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "openapi.json"))
