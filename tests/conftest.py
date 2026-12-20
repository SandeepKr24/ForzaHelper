from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from forzahelper.api import app
from forzahelper.db import close_pool, healthcheck


requires_db = pytest.mark.skipif(
    not healthcheck(),
    reason="no database configured; see db/database_architecture.md",
)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session", autouse=True)
def _close_pool_at_end():
    yield
    close_pool()
