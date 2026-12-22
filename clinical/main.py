import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

from clinical import audit, routes
from clinical.db import check_role, runtime_engine, transaction
from clinical.storage import LocalStorage

log = logging.getLogger("clinical.access")
log.setLevel(logging.INFO)
log.addHandler(logging.StreamHandler())
requests = Counter("clinical_requests", "Completed HTTP requests", ["method", "route", "status"])
latency = Histogram("clinical_request_seconds", "Time until response headers", ["method", "route"])


def problem(
    code: int, request: Request, detail: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        {
            "type": "about:blank",
            "status": code,
            "title": HTTPStatus(code).phrase,
            "detail": detail,
            "instance": f"urn:uuid:{request.state.request_id}",
        },
        status_code=code,
        media_type="application/problem+json",
        headers=headers,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    secret = os.environ["JWT_SECRET"]
    if len(secret.encode()) < 32:
        raise RuntimeError("JWT_SECRET requires at least 32 bytes")
    app.state.secret = secret
    app.state.storage = LocalStorage(Path(os.environ.get("STORAGE_ROOT", "uploads")))
    engine = runtime_engine(os.environ["DATABASE_URL"])
    app.state.engine = engine
    try:
        with engine.connect() as conn:
            check_role(conn)
        yield
    finally:
        engine.dispose()


app = FastAPI(
    title="Clinical Ops",
    description="Synthetic hospital data. FHIR-inspired shapes.",
    lifespan=lifespan,
)
app.include_router(routes.router)
app.include_router(audit.router)


@app.exception_handler(HTTPException)
async def http_problem(request: Request, exc: HTTPException) -> JSONResponse:
    return problem(exc.status_code, request, exc.detail, dict(exc.headers or {}))


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Never echo Pydantic's rejected values or arbitrary user-supplied field names.
    return problem(
        422, request, "Invalid request. Check the field and header constraints in /docs."
    )


@app.middleware("http")
async def observe(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request.state.request_id = uuid4()
    started = perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        response = problem(500, request, "Unexpected server error")
    elapsed = perf_counter() - started
    route = getattr(request.scope.get("route"), "path", "unmatched")
    method = (
        request.method
        if request.method in {"GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS"}
        else "OTHER"
    )
    status = response.status_code
    requests.labels(method, route, status).inc()
    latency.labels(method, route).observe(elapsed)
    request_id = str(request.state.request_id)
    response.headers["X-Request-ID"] = request_id
    response.headers["Cache-Control"] = "no-store"
    log.info(
        json.dumps(
            dict(
                request_id=request_id,
                method=method,
                route=route,
                status=status,
                duration_ms=round(elapsed * 1000, 2),
            )
        )
    )
    return response


@app.get("/healthz", tags=["Operations"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", tags=["Operations"])
def ready(request: Request) -> dict[str, str]:
    try:
        with transaction(request.app.state.engine, UUID(int=0)) as conn:
            conn.execute(text("SELECT 1 FROM patients LIMIT 0"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Database unavailable") from exc
    return {"status": "ready"}


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
