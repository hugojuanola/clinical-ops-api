import hashlib
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, Response
from fastapi.encoders import jsonable_encoder
from sqlalchemy import RowMapping, select, text

from clinical.audit import record
from clinical.auth import Context
from clinical.db import replays
from clinical.resources import PATIENT, Resource

type Body = dict[str, Any]


def fetch(ctx: Context, r: Resource, id: UUID, *, lock: bool = False) -> RowMapping:
    stmt = select(r.table).where(r.table.c.id == id)
    row = ctx.conn.execute(stmt.with_for_update() if lock else stmt).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Resource not found")
    return row


def headers(response: Response, body: Body) -> Body:
    if "version" in body:
        response.headers["ETag"] = f'"{body["version"]}"'
    return body


def create(
    ctx: Context,
    r: Resource,
    values: Body,
    key: str,
    response: Response,
    store: Callable[[UUID], None] | None = None,
) -> Body:
    key_hash = hashlib.sha256(key.encode()).hexdigest()
    fingerprint = hashlib.sha256(
        json.dumps([r.kind, values], sort_keys=True, default=str).encode()
    ).hexdigest()
    # Competing retries wait for commit, then read the winner under READ COMMITTED.
    ctx.conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,1))"),
        {"key": str(ctx.tenant) + key_hash},
    )
    prior = (
        ctx.conn.execute(select(replays).where(replays.c.key_hash == key_hash)).mappings().first()
    )
    if prior:
        if (
            prior["actor"] != ctx.actor
            or prior["fingerprint"] != fingerprint
            or prior["body"] is None
        ):
            raise HTTPException(409, "Idempotency key already used")
        id = prior["resource_id"]
        body = prior["body"]
        record(ctx, "replay", r.kind, id)
    else:
        if "patient_id" in values:
            fetch(ctx, PATIENT, values["patient_id"])
        id = uuid4()
        row = (
            ctx.conn.execute(
                r.table.insert().values(tenant_id=ctx.tenant, id=id, **values).returning(r.table)
            )
            .mappings()
            .one()
        )
        body = jsonable_encoder(r.render(row))
        if store:
            store(id)
        ctx.conn.execute(
            replays.insert().values(
                tenant_id=ctx.tenant,
                key_hash=key_hash,
                actor=ctx.actor,
                fingerprint=fingerprint,
                resource_id=id,
                body=body,
            )
        )
        record(ctx, "create", r.kind, id)
    response.headers["Location"] = f"/{r.path}/{id}"
    return headers(response, body)


def invalidate(ctx: Context, id: UUID) -> None:
    ctx.conn.execute(
        replays.update().where(replays.c.resource_id == id).values(body=None, fingerprint=None)
    )


def replace(
    ctx: Context,
    r: Resource,
    id: UUID,
    values: Body,
    match: str | None,
    response: Response,
    *,
    redact: bool = False,
) -> Body:
    if match is None:
        raise HTTPException(428, "If-Match required")
    current = fetch(ctx, r, id, lock=True)
    if match != f'"{current["version"]}"':
        raise HTTPException(412, "Version mismatch")
    if r is PATIENT and current["name"] is None:
        raise HTTPException(409, "Patient already pseudonymised")
    row = (
        ctx.conn.execute(
            r.table.update()
            .where(r.table.c.id == id)
            .values(**values, version=current["version"] + 1)
            .returning(r.table)
        )
        .mappings()
        .one()
    )
    if redact:
        invalidate(ctx, id)
    record(ctx, "pseudonymise" if redact else "update", r.kind, id)
    return headers(response, r.render(row))
