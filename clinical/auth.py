from collections.abc import Callable, Iterator
from dataclasses import dataclass
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Connection, text

from clinical.db import transaction

REGISTRATION = {"patient.read", "patient.write", "encounter.read", "encounter.write"}
CLINICAL = {"observation.read", "observation.write", "document.read", "document.write"}
PERMISSIONS = {
    "receptionist": REGISTRATION,
    "nurse": (REGISTRATION - {"patient.write"}) | CLINICAL,
    "physician": REGISTRATION | CLINICAL | {"observation.delete"},
    "auditor": {"audit.read"},
    "admin": REGISTRATION | CLINICAL | {"observation.delete", "audit.read", "patient.privacy"},
}


@dataclass(frozen=True)
class Context:
    conn: Connection
    tenant: UUID
    actor: UUID
    request_id: UUID


def require(permission: str) -> Callable[..., Iterator[Context]]:
    def authorized(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False)),
    ) -> Iterator[Context]:
        try:
            if not credentials:
                raise ValueError
            claims = jwt.decode(
                credentials.credentials,
                request.app.state.secret,
                algorithms=["HS256"],
                options={"require": ["exp", "tenant_id", "sub", "role"]},
            )
            tenant, actor = UUID(str(claims["tenant_id"])), UUID(str(claims["sub"]))
            role = str(claims["role"])
        except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
            raise HTTPException(
                401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"}
            ) from exc
        if permission not in PERMISSIONS.get(role, set()):
            raise HTTPException(403, "Permission denied")
        with transaction(request.app.state.engine, tenant) as conn:
            if not conn.scalar(text("SELECT 1 FROM hospitals")):
                raise HTTPException(403, "Permission denied")
            yield Context(conn, tenant, actor, request.state.request_id)

    return authorized
