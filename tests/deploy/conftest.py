import os
from collections.abc import Iterator

import pytest

from tests.deploy import stack
from tests.deploy.staging import StagingTarget, local_target, remote_target


@pytest.fixture(scope="session")
def local_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[stack.LocalStack]:
    """The local staging-like stack; started once per session, only when a test needs it."""
    yield from stack.start(tmp_path_factory.mktemp("staging-stack"))


@pytest.fixture(scope="session")
def staging(request: pytest.FixtureRequest) -> StagingTarget:
    """Real staging when STAGING_API_URL is set, else the local staging-like stack."""
    if os.environ.get("STAGING_API_URL"):
        return remote_target()
    return local_target(request.getfixturevalue("local_stack"))
