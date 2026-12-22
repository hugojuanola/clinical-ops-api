import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from clinical.storage import MAX_SIZE
from tests.helpers import KEY, PATIENT, WHEN, auth, patient


def test_concurrent_retries_and_chain(client: TestClient, tenant: UUID, other: UUID) -> None:
    def post(_: int) -> str:
        r = client.post("/patients", headers=KEY, json=PATIENT)
        assert r.status_code == 201
        return str(r.json()["id"])

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = set(pool.map(post, range(16)))
        assert len(ids) == 1
        distinct = set(pool.map(lambda _: patient(client), range(12)))
        assert len(distinct) == 12
    assert client.get("/audit/verify").json()["checked"] == 28
    assert len(client.get("/patients").json()["items"]) == 13
    assert (
        client.post("/patients", headers=KEY, json={**PATIENT, "name": "Other"}).status_code == 409
    )
    assert (
        client.post(
            "/patients", headers=KEY | auth(tenant, actor=uuid4()), json=PATIENT
        ).status_code
        == 409
    )
    client.headers.update(auth(other))
    assert post(0) not in ids


def test_updates_export_and_redaction(client: TestClient) -> None:
    first = client.post("/patients", headers=KEY, json=PATIENT)
    path = first.headers["Location"]
    id = first.json()["id"]
    etag = {"If-Match": first.headers["ETag"]}
    changed = {**PATIENT, "name": "New Synthetic Name"}
    assert client.put(path, json=changed).status_code == 428
    updated = client.put(path, json=changed, headers=etag)
    assert updated.headers["ETag"] == '"2"'
    assert client.put(path, json=PATIENT, headers=etag).status_code == 412
    assert client.post("/patients", headers=KEY, json=PATIENT).json() == first.json()

    visit = {"status": "planned", "start": WHEN}
    result = client.post(
        "/encounters", json={**visit, "subject": id}, headers={"Idempotency-Key": "visit"}
    )
    change = client.put(
        result.headers["Location"], json={**visit, "status": "finished"}, headers=etag
    )
    assert change.json()["version"] == 2
    export = client.get(path + "/export").json()
    assert export["patient"] == updated.json()
    assert export["encounters"] == [change.json()]
    assert export["observations"] == export["documents"] == []
    assert client.delete(path + "/identifiers", headers=etag).status_code == 412
    erased = client.delete(path + "/identifiers", headers={"If-Match": updated.headers["ETag"]})
    assert erased.json()["name"] is None and erased.json()["birthDate"] is None
    assert client.get(path).json() == erased.json()
    assert client.post("/patients", headers=KEY, json=PATIENT).status_code == 409
    assert (
        client.put(path, headers={"If-Match": erased.headers["ETag"]}, json=PATIENT).status_code
        == 409
    )
    audit = client.get("/audit")
    assert PATIENT["name"] not in audit.text and changed["name"] not in audit.text
    assert audit.json()["items"][0]["request_id"] == first.headers["X-Request-ID"]
    assert client.get("/audit/verify").json()["valid"]


def test_observation_lifecycle_and_audit_pagination(client: TestClient) -> None:
    id = patient(client)
    observation = {
        "subject": id,
        "code": "heart-rate",
        "unit": "/min",
        "valueQuantity": 68,
        "effectiveDateTime": WHEN,
    }
    r = client.post("/observations", headers=KEY, json=observation)
    assert r.status_code == 201
    path = r.headers["Location"]
    assert client.get(path).json()["valueQuantity"] == 68
    assert client.get("/observations?subject=" + id).json()["items"][0]["id"] == r.json()["id"]
    assert client.get("/observations?subject=" + str(uuid4())).json()["items"] == []
    assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404
    assert client.post("/observations", headers=KEY, json=observation).status_code == 409
    page = client.get("/audit?limit=3").json()
    following = client.get("/audit?cursor=" + str(page["next"])).json()
    assert [item["action"] for item in page["items"] + following["items"]] == [
        "create",
        "create",
        "read",
        "list",
        "list",
        "delete",
    ]
    assert following["next"] is None
    assert client.get("/audit/verify").json()["valid"]


def test_keyset(client: TestClient) -> None:
    ids = [patient(client) for _ in range(7)]
    url = "/patients?limit=3"
    found: list[str] = []
    for _ in range(3):
        page = client.get(url).json()
        found.extend(row["id"] for row in page["items"])
        url = f"/patients?limit=3&cursor={page['next']}"
    assert page["next"] is None
    assert found == sorted(ids)
    assert client.get("/patients?limit=101").status_code == 422


def test_upload_download_and_integrity(
    client: TestClient, tenant: UUID, other: UUID, tmp_path: Path
) -> None:
    subject = patient(client)
    data = b"%PDF-1.7\nSynthetic fixture"
    files = {"file": ("../../ignored.pdf", data, "application/pdf")}
    form = {"subject": subject}
    result = client.post("/documents", headers=KEY, data=form, files=files)
    assert result.status_code == 201
    assert result.json()["sha256"] == hashlib.sha256(data).hexdigest()
    assert client.post("/documents", headers=KEY, data=form, files=files).json() == result.json()
    path = result.headers["Location"] + "/content"
    assert client.get(path).content == data
    assert client.get(path, headers=auth(other)).status_code == 404
    assert client.get(path, headers=auth(tenant, "receptionist")).status_code == 403
    assert client.get(f"/patients/{subject}/export").json()["documents"] == [result.json()]
    folder = tmp_path / str(tenant)
    assert len(list(folder.iterdir())) == 1
    (folder / result.json()["id"]).write_bytes(b"corrupt")
    assert client.get(path).status_code == 500


@pytest.mark.parametrize(
    ("mime", "content", "expected"),
    [
        ("text/plain", b"Example", 201),
        ("image/jpeg", b"jpg", 415),
        ("application/pdf", b"bad", 415),
        ("text/plain", b"\x00", 415),
        ("text/plain", b"", 422),
        ("text/plain", None, 413),
    ],
)
def test_file_validation(
    client: TestClient, mime: str, content: bytes | None, expected: int
) -> None:
    files = {"file": ("test", content if content is not None else b"a" * (MAX_SIZE + 1), mime)}
    r = client.post("/documents", headers=KEY, data={"subject": patient(client)}, files=files)
    assert r.status_code == expected


def test_private_access_logs_and_problem_details(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "ConfidentialSyntheticName"
    created = client.post("/patients", json={**PATIENT, "name": marker}, headers=KEY)
    assert created.status_code == 201
    invalid = client.post("/patients", json={"name": marker}, headers=KEY)
    assert invalid.status_code == 422
    assert invalid.headers["content-type"] == "application/problem+json"
    assert invalid.json()["instance"] == "urn:uuid:" + invalid.headers["X-Request-ID"]
    assert marker not in invalid.text
    assert client.get("/patients/" + marker).status_code == 422
    logs = [r.getMessage() for r in caplog.records if r.name == "clinical.access"]
    assert len(logs) == 3
    assert marker not in "".join(logs)
    assert json.loads(logs[0])["request_id"] == created.headers["X-Request-ID"]
    assert json.loads(logs[-1])["route"] == "/patients/{id}"
    assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200
    metrics = client.get("/metrics").text
    assert marker not in metrics
    assert "clinical_requests_total" in metrics and "clinical_request_seconds_bucket" in metrics


def test_concurrent_conditional_writes(client: TestClient) -> None:
    id = patient(client)

    def write(n: int) -> int:
        response = client.put(
            f"/patients/{id}",
            headers={"If-Match": '"1"'},
            json={**PATIENT, "name": f"Synthetic {n}"},
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, [1, 2])) == [200, 412]
    assert client.get("/audit/verify").json()["checked"] == 2


def test_audit_failure_rolls_back_create_and_replay(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*args: object) -> None:
        raise RuntimeError("Simulated audit failure")

    with monkeypatch.context() as patch:
        patch.setattr("clinical.service.record", unavailable)
        failure = client.post("/patients", headers=KEY, json=PATIENT)
        assert failure.status_code == 500
        assert "Simulated" not in failure.text
    assert client.get("/patients").json()["items"] == []
    assert client.post("/patients", headers=KEY, json=PATIENT).status_code == 201
    assert client.get("/audit").json()["items"][-1]["action"] == "create"
