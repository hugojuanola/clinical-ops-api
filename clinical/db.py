"""Core table definitions and runtime database boundary."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    Connection,
    Date,
    DateTime,
    Engine,
    Float,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
    create_engine,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import URL, make_url

metadata = MetaData()


def resource(name: str, *fields: Column[Any]) -> Table:
    return Table(
        name,
        metadata,
        Column("tenant_id", Uuid, primary_key=True),
        Column("id", Uuid, primary_key=True),
        *fields,
    )


patients = resource(
    "patients", Column("name", Text), Column("birth_date", Date), Column("version", Integer)
)
encounters = resource(
    "encounters",
    Column("patient_id", Uuid),
    Column("status", Text),
    Column("start_time", DateTime(timezone=True)),
    Column("version", Integer),
)
observations = resource(
    "observations",
    Column("patient_id", Uuid),
    Column("code", Text),
    Column("value", Float),
    Column("unit", Text),
    Column("effective", DateTime(timezone=True)),
)
documents = resource(
    "documents",
    Column("patient_id", Uuid),
    Column("mime", Text),
    Column("size", Integer),
    Column("checksum", Text),
)
events = Table(
    "audit_events",
    metadata,
    Column("tenant_id", Uuid),
    Column("seq", BigInteger),
    Column("actor", Uuid),
    Column("action", Text),
    Column("resource", Text),
    Column("resource_id", Uuid),
    Column("request_id", Uuid),
    Column("occurred_at", DateTime(timezone=True)),
    Column("previous", Text),
    Column("digest", Text),
)
replays = Table(
    "replays",
    metadata,
    Column("tenant_id", Uuid),
    Column("key_hash", Text),
    Column("actor", Uuid),
    Column("fingerprint", Text),
    Column("resource_id", Uuid),
    Column("body", JSONB),
)


def postgres_url(url: str) -> URL:
    return make_url(url).set(drivername="postgresql+psycopg")


def runtime_engine(url: str) -> Engine:
    return create_engine(postgres_url(url), pool_pre_ping=True, hide_parameters=True)


def check_role(conn: Connection) -> None:
    safe = conn.scalar(
        text("""
        SELECT current_user = 'clinical_app' AND NOT rolsuper AND NOT rolbypassrls
        AND NOT EXISTS (
            SELECT FROM pg_tables WHERE schemaname='public' AND tableowner=current_user
        ) FROM pg_roles WHERE rolname=current_user
    """)
    )
    if not safe:
        raise RuntimeError("Expected unprivileged clinical_app database login")


@contextmanager
def transaction(engine: Engine, tenant: UUID) -> Iterator[Connection]:
    with engine.begin() as conn:
        # Parameterized equivalent of SET LOCAL. PostgreSQL resets it on commit/rollback.
        conn.execute(
            text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": str(tenant)}
        )
        yield conn
