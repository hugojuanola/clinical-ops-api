import os

from alembic import context
from sqlalchemy import create_engine

from clinical.db import postgres_url

engine = create_engine(postgres_url(os.environ["ADMIN_DATABASE_URL"]))
with engine.begin() as connection:
    context.configure(connection=connection)
    context.run_migrations()
