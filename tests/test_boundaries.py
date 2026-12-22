from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from clinical.db import check_role, transaction
from clinical.main import app
from scripts.token import issue
from tests.helpers import KEY, PATIENT, WHEN, auth, patient


def test_database_isolates_even_unfiltered_sql(
    client: TestClient, tenant: UUID, other: UUID, admin: Engine
) -> None:
    own = patient(client)
    client.headers.update(auth(other))
    foreign = patient(client)
    assert client.get("/patients/" + own).status_code == 404
    assert client.get("/audit").json()["items"][0]["resource_id"] == foreign
    with admin.connect() as conn, pytest.raises(RuntimeError):
        check_role(conn)
    engine = app.state.engine
    with transaction(engine, tenant) as conn:
        check_role(conn)
        rows = conn.execute(text("SELECT * FROM patients")).mappings().all()
        assert [str(row["id"]) for row in rows] == [own]
        assert (
            conn.execute(
                text("UPDATE patients SET name='Edited' WHERE id=:id"), {"id": foreign}
            ).rowcount
            == 0
        )
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM pg_class WHERE relrowsecurity AND relforcerowsecurity AND relnamespace='public'::regnamespace"
                )
            )
            == 7
        )
    with (
        pytest.raises(ProgrammingError, match="row-level security"),
        transaction(engine, tenant) as conn,
    ):
        conn.execute(
            text("INSERT INTO patients (tenant_id,id) VALUES (:other,gen_random_uuid())"),
            {"other": other},
        )
    with pytest.raises(IntegrityError), transaction(engine, tenant) as conn:
        conn.execute(
            text("INSERT INTO encounters VALUES (:t,gen_random_uuid(),:p,'planned',now())"),
            {"t": tenant, "p": foreign},
        )
    with engine.connect() as conn:
        assert not conn.scalar(text("SELECT current_setting('app.tenant_id',true)"))
        with pytest.raises(DBAPIError):
            conn.execute(text("SELECT * FROM patients"))


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("admin", [200, 201, 201, 200, 200, 200, 200, 404]),
        ("physician", [200, 201, 201, 200, 200, 403, 403, 404]),
        ("nurse", [200, 403, 201, 200, 200, 403, 403, 403]),
        ("receptionist", [200, 201, 201, 403, 403, 403, 403, 403]),
        ("auditor", [403, 403, 403, 403, 403, 200, 403, 403]),
        ("unknown", [403] * 8),
    ],
)
def test_role_matrix(client: TestClient, tenant: UUID, role: str, expected: list[int]) -> None:
    subject = patient(client)
    client.headers.update(auth(tenant, role))
    encounter = {"subject": subject, "status": "planned", "start": WHEN}
    responses = [
        client.get("/patients"),
        client.post("/patients", json=PATIENT, headers=KEY),
        client.post("/encounters", json=encounter, headers={"Idempotency-Key": "visit"}),
        client.get("/observations"),
        client.get("/documents"),
        client.get("/audit"),
        client.get(f"/patients/{subject}/export"),
        client.delete(f"/observations/{uuid4()}"),
    ]
    assert [r.status_code for r in responses] == expected


def test_invalid_authentication(client: TestClient, tenant: UUID) -> None:
    client.headers.pop("Authorization")
    for value in ("", "Bearer invalid", "Bearer " + issue(tenant, "admin", uuid4(), -1)):
        r = client.get("/patients", headers={"Authorization": value})
        assert r.status_code == 401
        assert r.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "operation",
    [
        "UPDATE audit_events SET action='forged'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ],
)
def test_audit_immutable(client: TestClient, tenant: UUID, admin: Engine, operation: str) -> None:
    patient(client)
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        transaction(app.state.engine, tenant) as conn,
    ):
        conn.execute(text(operation))
    # Never commit the privileged mutation, even if the trigger is missing.
    with admin.connect() as conn, pytest.raises(DBAPIError, match="immutable ledger"):
        conn.execute(text(operation))


def test_privileged_tampering_detected(client: TestClient, tenant: UUID, admin: Engine) -> None:
    id = patient(client)
    client.get(f"/patients/{id}")
    assert client.get("/audit/verify").json()["checked"] == 2
    with admin.begin() as conn:
        conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER immutable_events"))
        conn.execute(
            text("UPDATE audit_events SET action='forged' WHERE tenant_id=:t AND action='read'"),
            {"t": tenant},
        )
        conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER immutable_events"))
    result = client.get("/audit/verify").json()
    assert result["valid"] is False and result["checked"] == 1


def test_separate_audit_counters_and_unprovisioned_tenant(client: TestClient, other: UUID) -> None:
    patient(client)
    assert client.get("/audit").json()["items"][0]["seq"] == 1
    assert client.get("/patients", headers=auth(uuid4())).status_code == 403
    client.headers.update(auth(other))
    patient(client)
    assert client.get("/audit").json()["items"][0]["seq"] == 1
