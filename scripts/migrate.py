"""Bootstrap the application login on a dedicated PostgreSQL cluster."""

import os

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql

from clinical.db import postgres_url


def main() -> None:
    admin = postgres_url(os.environ["ADMIN_DATABASE_URL"])
    password = os.environ["APP_PASSWORD"]
    if not password:
        raise ValueError("APP_PASSWORD must be set")
    command.upgrade(Config("alembic.ini"), "head")
    with psycopg.connect(
        admin.set(drivername="postgresql").render_as_string(hide_password=False)
    ) as conn:
        conn.execute(sql.SQL("ALTER ROLE clinical_app PASSWORD {}").format(sql.Literal(password)))


if __name__ == "__main__":
    main()
