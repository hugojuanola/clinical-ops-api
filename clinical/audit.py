"""Serialize only the chain append, separately for each hospital."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, text

from clinical.auth import Context, require
from clinical.db import events

router = APIRouter(prefix="/audit", tags=["Audit"])
GENESIS = "0" * 64


def digest(previous: str, payload: dict[str, Any]) -> str:
    canonical = {**payload, "occurred_at": payload["occurred_at"].astimezone(UTC).isoformat()}
    data = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(bytes.fromhex(previous) + data).hexdigest()


def record(ctx: Context, action: str, resource: str, resource_id: UUID | None = None) -> None:
    ctx.conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:tenant,0))"),
        {"tenant": str(ctx.tenant)},
    )
    head = ctx.conn.execute(
        select(events.c.seq, events.c.digest).order_by(events.c.seq.desc()).limit(1)
    ).first()
    seq, previous = (head[0] + 1, head[1]) if head else (1, GENESIS)
    payload = dict(
        seq=seq,
        tenant_id=ctx.tenant,
        actor=ctx.actor,
        action=action,
        resource=resource,
        resource_id=resource_id,
        request_id=ctx.request_id,
        occurred_at=datetime.now(UTC),
    )
    ctx.conn.execute(
        events.insert().values(**payload, previous=previous, digest=digest(previous, payload))
    )


@router.get("")
def history(
    ctx: Context = Depends(require("audit.read"), scope="function"),
    cursor: int = Query(0, ge=0, le=2**63 - 1),
    limit: int = Query(25, ge=1, le=100),
) -> dict[str, Any]:
    rows = (
        ctx.conn.execute(
            select(events).where(events.c.seq > cursor).order_by(events.c.seq).limit(limit + 1)
        )
        .mappings()
        .all()
    )
    return {
        "items": [dict(row) for row in rows[:limit]],
        "next": rows[limit - 1]["seq"] if len(rows) > limit else None,
    }


@router.get("/verify")
def verify(ctx: Context = Depends(require("audit.read"), scope="function")) -> dict[str, Any]:
    previous = GENESIS
    count = 0
    with ctx.conn.execute(
        select(events).order_by(events.c.seq).execution_options(yield_per=500)
    ) as result:
        for row in result.mappings():
            payload = dict(row)
            seq = payload["seq"]
            saved = payload.pop("digest")
            if (
                seq != count + 1
                or payload.pop("previous") != previous
                or digest(previous, payload) != saved
            ):
                return {"valid": False, "brokenAt": seq, "checked": count}
            previous = saved
            count += 1
    return {"valid": True, "checked": count, "head": previous}
