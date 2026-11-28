from collections.abc import Iterator

import pytest

from tests.deploy import stack


@pytest.fixture(scope="session")
def local_stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[stack.LocalStack]:
    """The local staging-like stack; started once per session, only when a test needs it."""
    yield from stack.start(tmp_path_factory.mktemp("staging-stack"))
