FROM docker.io/library/python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM docker.io/library/python:3.12-slim
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --no-create-home clinical && install -d -o clinical -m 700 /app/uploads
COPY --from=build /app/.venv /app/.venv
COPY clinical ./clinical
COPY scripts ./scripts
COPY migrations ./migrations
COPY alembic.ini .
USER clinical
EXPOSE 8000
CMD ["uvicorn", "clinical.main:app", "--host", "0.0.0.0", "--no-access-log"]
