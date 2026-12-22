import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from clinical.db import postgres_url
from clinical.main import app
from tests.helpers import auth


@pytest.fixture(scope="session")
def admin() -> Iterator[Engine]:
    engine = create_engine(postgres_url(os.environ["ADMIN_DATABASE_URL"]))
    yield engine
    engine.dispose()


def hospital(admin: Engine) -> UUID:
    tenant = uuid4()
    with admin.begin() as conn:
        conn.execute(
            text("INSERT INTO hospitals VALUES (:tenant,'Test hospital')"), {"tenant": tenant}
        )
    return tenant


@pytest.fixture
def tenant(admin: Engine) -> UUID:
    return hospital(admin)


@pytest.fixture
def other(admin: Engine) -> UUID:
    return hospital(admin)


@pytest.fixture
def client(tenant: UUID, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    with TestClient(app) as c:
        c.headers.update(auth(tenant))
        yield c
