import hashlib
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy import select

from clinical.audit import record
from clinical.auth import Context, require
from clinical.resources import (
    DOCUMENT,
    ENCOUNTER,
    OBSERVATION,
    PATIENT,
    RELATED,
    Encounter,
    EncounterChange,
    Observation,
    Patient,
    Resource,
)
from clinical.service import Body, create, fetch, headers, invalidate, replace
from clinical.storage import Storage, validate

router = APIRouter()
Key = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")]
Match = Annotated[str | None, Header(alias="If-Match")]


def register_reads(r: Resource, permission: str) -> None:
    """All resource collections use UUID keysets, including filtered pages."""
    auth = Depends(require(permission), scope="function")

    @router.get(f"/{r.path}", name=f"List {r.kind}", tags=[r.kind])
    def collection(
        ctx: Context = auth,
        cursor: UUID | None = None,
        limit: int = Query(25, ge=1, le=100),
        subject: UUID | None = Query(None, include_in_schema=r is not PATIENT),
    ) -> Body:
        stmt = select(r.table)
        if cursor:
            stmt = stmt.where(r.table.c.id > cursor)
        if subject:
            if r is PATIENT:
                raise HTTPException(422, "Unsupported filter")
            stmt = stmt.where(r.table.c.patient_id == subject)
        rows = ctx.conn.execute(stmt.order_by(r.table.c.id).limit(limit + 1)).mappings().all()
        record(ctx, "list", r.kind, subject)
        return {
            "items": [r.render(row) for row in rows[:limit]],
            "next": rows[limit - 1]["id"] if len(rows) > limit else None,
        }

    @router.get(f"/{r.path}/{{id}}", name=f"Get {r.kind}", tags=[r.kind])
    def detail(id: UUID, response: Response, ctx: Context = auth) -> Body:
        row = fetch(ctx, r, id)
        record(ctx, "read", r.kind, id)
        return headers(response, r.render(row))


register_reads(PATIENT, "patient.read")
register_reads(ENCOUNTER, "encounter.read")
register_reads(OBSERVATION, "observation.read")
register_reads(DOCUMENT, "document.read")


@router.post("/patients", status_code=201, tags=["Patient"])
def add_patient(
    data: Patient,
    key: Key,
    response: Response,
    ctx: Context = Depends(require("patient.write"), scope="function"),
) -> Body:
    return create(ctx, PATIENT, data.model_dump(), key, response)


@router.put("/patients/{id}", tags=["Patient"])
def change_patient(
    id: UUID,
    data: Patient,
    response: Response,
    if_match: Match = None,
    ctx: Context = Depends(require("patient.write"), scope="function"),
) -> Body:
    return replace(ctx, PATIENT, id, data.model_dump(), if_match, response)


@router.post("/encounters", status_code=201, tags=["Encounter"])
def add_encounter(
    data: Encounter,
    key: Key,
    response: Response,
    ctx: Context = Depends(require("encounter.write"), scope="function"),
) -> Body:
    return create(ctx, ENCOUNTER, data.model_dump(), key, response)


@router.put("/encounters/{id}", tags=["Encounter"])
def change_encounter(
    id: UUID,
    data: EncounterChange,
    response: Response,
    if_match: Match = None,
    ctx: Context = Depends(require("encounter.write"), scope="function"),
) -> Body:
    return replace(ctx, ENCOUNTER, id, data.model_dump(), if_match, response)


@router.post("/observations", status_code=201, tags=["Observation"])
def add_observation(
    data: Observation,
    key: Key,
    response: Response,
    ctx: Context = Depends(require("observation.write"), scope="function"),
) -> Body:
    return create(ctx, OBSERVATION, data.model_dump(), key, response)


@router.delete("/observations/{id}", status_code=204, tags=["Observation"])
def delete_observation(
    id: UUID, ctx: Context = Depends(require("observation.delete"), scope="function")
) -> None:
    table = OBSERVATION.table
    if not ctx.conn.execute(table.delete().where(table.c.id == id)).rowcount:
        raise HTTPException(404, "Resource not found")
    invalidate(ctx, id)
    record(ctx, "delete", OBSERVATION.kind, id)


def storage(request: Request) -> Storage:
    backend: Storage = request.app.state.storage
    return backend


@router.post("/documents", status_code=201, tags=["DocumentReference"])
def upload(
    subject: Annotated[UUID, Form()],
    file: UploadFile,
    key: Key,
    response: Response,
    backend: Storage = Depends(storage),
    ctx: Context = Depends(require("document.write"), scope="function"),
) -> Body:
    data, mime, checksum = validate(file)
    return create(
        ctx,
        DOCUMENT,
        dict(patient_id=subject, mime=mime, size=len(data), checksum=checksum),
        key,
        response,
        store=lambda id: backend.put(ctx.tenant, id, data),
    )


@router.get("/documents/{id}/content", tags=["DocumentReference"])
def download(
    id: UUID,
    backend: Storage = Depends(storage),
    ctx: Context = Depends(require("document.read"), scope="function"),
) -> Response:
    row = fetch(ctx, DOCUMENT, id)
    data = backend.get(ctx.tenant, id)
    if hashlib.sha256(data).hexdigest() != row["checksum"]:
        raise HTTPException(500, "Document integrity failure")
    record(ctx, "download", DOCUMENT.kind, id)
    return Response(
        data,
        media_type=row["mime"],
        headers={"Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/patients/{id}/export", tags=["Privacy"])
def export_patient(
    id: UUID, ctx: Context = Depends(require("patient.privacy"), scope="function")
) -> Body:
    result: Body = {"patient": PATIENT.render(fetch(ctx, PATIENT, id))}
    for r in RELATED:
        rows = ctx.conn.execute(
            select(r.table).where(r.table.c.patient_id == id).order_by(r.table.c.id)
        )
        result[r.path] = [r.render(row) for row in rows.mappings()]
    record(ctx, "export", PATIENT.kind, id)
    return result


@router.delete("/patients/{id}/identifiers", tags=["Privacy"])
def pseudonymise(
    id: UUID,
    response: Response,
    if_match: Match = None,
    ctx: Context = Depends(require("patient.privacy"), scope="function"),
) -> Body:
    return replace(
        ctx, PATIENT, id, {"name": None, "birth_date": None}, if_match, response, redact=True
    )
