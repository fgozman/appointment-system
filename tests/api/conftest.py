from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from appointments.config import Settings
from appointments.main import create_app

# Nothing listens on port 1: any database access fails fast.
UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="local", database_url=UNREACHABLE_DB)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), raise_server_exceptions=False) as test_client:
        yield test_client
