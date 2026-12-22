from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from scripts.token import issue

PATIENT = {"name": "Synthetic Example", "birthDate": "1992-06-17"}
WHEN = "2025-03-04T15:00:00Z"
KEY = {"Idempotency-Key": "test-key"}


def auth(tenant: UUID, role: str = "admin", actor: UUID = UUID(int=7)) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue(tenant, role, actor)}"}


def patient(c: TestClient) -> str:
    response = c.post("/patients", json=PATIENT, headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])
