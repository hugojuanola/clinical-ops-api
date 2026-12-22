# Clinical Ops API

A multi-tenant hospital operations API built with FastAPI, SQLAlchemy Core, psycopg 3 and PostgreSQL 17. Register a patient, schedule a visit, record observations and attach documents. Every successful clinical request commits an audit event in the same SQL transaction. Hospital isolation is enforced in PostgreSQL, so even a query that omits its tenant filter sees only the current hospital. **Use synthetic data only.** The resources are FHIR R4-inspired and make no claim of FHIR conformance, GDPR compliance or fitness for clinical use.

```mermaid
flowchart LR
    Client -->|Bearer token| API[FastAPI]
    API --> Auth[JWT and role permissions]
    Auth -->|clinical_app| Tx[Transaction with local tenant context]
    Tx --> RLS[(PostgreSQL 17 with forced RLS)]
    RLS --- Resources[Patients, visits, observations and metadata]
    RLS --- Keys[POST replay cache]
    RLS --- Audit[Per-hospital audit chain]
    Tx -->|document bytes| Storage[Storage protocol]
    Storage --> Disk[Local tenant directories]
    Scraper[Prometheus] -->|GET /metrics| API
```

## Quickstart

Run from the repository root. The examples use Bash and OpenSSL. Keep the same environment for the lifetime of the Compose volumes. The migration service creates the schema and sets the application password. Only that service receives the administrator URL.

```bash
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export APP_PASSWORD="$(openssl rand -hex 24)"
export JWT_SECRET="$(openssl rand -hex 32)"

# Docker with Compose v2
docker compose up -d --build
docker compose run --rm --no-deps migrate python -m scripts.seed --tenants 2 --patients 20 --observations 3
TOKEN=$(docker compose exec -T api python -m scripts.token --role admin)
```

For rootless Podman with the Docker Compose provider, use the same three exports and the following commands. The provider needs the Podman API socket. Skip the first line if the socket is already running.

```bash
systemctl --user start podman.socket
export DOCKER_HOST="unix://$XDG_RUNTIME_DIR/podman/podman.sock"
podman build -t localhost/clinical-ops-api:dev .
docker-compose up -d --no-build --pull never
docker-compose run --rm --no-deps migrate python -m scripts.seed --tenants 2 --patients 20 --observations 3
TOKEN=$(docker-compose exec -T api python -m scripts.token --role admin)
```

Seed once per fresh database. IDs start at `00000000-0000-0000-0000-000000000001`. The token helper defaults to the first hospital and issues a one-hour token. Compose has an unsafe development fallback for JWT signing if the environment variable is omitted. The host process has no fallback.

```bash
BASE=http://127.0.0.1:8000
curl -fsS "$BASE/readyz"
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/patients?limit=2"
curl -i -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: demo-001' \
  -H 'Content-Type: application/json' -d '{"name":"Synthetic Alex","birthDate":"1993-06-17"}' \
  "$BASE/patients"
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/audit/verify"
```

Open [Swagger UI](http://127.0.0.1:8000/docs) and paste the token into **Authorize**. To remove the demo containers and their data, run `docker compose down -v` or `docker-compose down -v` with the same environment.

## API guide

All clinical routes require a bearer token. Errors use RFC 9457 `application/problem+json`. The `instance` UUID matches `X-Request-ID`. Validation failures omit rejected input.

| Endpoint | Operations |
| --- | --- |
| `/patients`, `/patients/{id}` | POST, list, get and PUT name and birthDate |
| `/encounters`, `/encounters/{id}` | POST with subject, status and start. List, get and PUT status and start |
| `/observations`, `/observations/{id}` | POST with subject, code, valueQuantity, unit and effectiveDateTime. List, get and DELETE |
| `/documents`, `/documents/{id}` | Multipart POST with subject and file. List and get DocumentReference metadata |
| `/documents/{id}/content` | GET bytes with checksum verification |
| `/patients/{id}/export` | GET patient and related rows as JSON, including document metadata |
| `/patients/{id}/identifiers` | DELETE direct patient identifiers |
| `/audit`, `/audit/verify` | GET ordered events or stream through the chain server-side and report its validity |
| `/healthz`, `/readyz`, `/metrics` | Public liveness, database readiness and Prometheus counters and latency histograms |

`subject` is a patient UUID. Timestamps require an offset. Encounter status accepts `planned`, `in-progress` or `finished`. Observation quantities use a numeric value and separate unit. These shapes intentionally simplify FHIR references, terminology and cardinality.

- **Pagination.** Pass the previous page's `next` as `cursor` until it is null. Limits default to 25 and cap at 100. Resource pages advance by UUID in ascending order, independent of creation time. Child resources accept `?subject=<uuid>`. Composite indexes cover `(tenant_id, id)`, `(tenant_id, patient_id, id)` and `(tenant_id, seq)`. Pages do not share a snapshot.
- **Retries.** Every POST requires `Idempotency-Key` with 1–128 printable non-space ASCII characters. A transaction-scoped advisory lock serializes matching keys. The same hospital, actor, key and normalized input replay the original 201 JSON, Location and applicable ETag. Other uses return 409. Each attempt gets its own request ID. Replay rows have no automatic expiry.
- **Updates.** Patient and encounter responses carry a quoted integer ETag. Supply that exact tag in `If-Match` on PUT and identifier removal. Missing tags return 428 and stale tags return 412. A row lock keeps the check and version increment atomic. Observations can be deleted and recreated. Documents are immutable through the API.

## Trust boundaries

### Tenant isolation

Alembic runs as a privileged database administrator on a dedicated development cluster. The runtime login, `clinical_app`, has explicit table grants. Startup rejects the wrong role, superusers, roles with BYPASSRLS and public table owners. All seven tables have `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`. Both reads and writes check `tenant_id = current_setting('app.tenant_id')::uuid`. Foreign keys include the hospital ID, preventing cross-hospital patient references.

After validating the JWT and permission, a FastAPI dependency opens one transaction, calls parameterized `set_config('app.tenant_id', ..., true)` (equivalent to `SET LOCAL`) and checks that the hospital exists. Function-scoped cleanup commits before the response is sent. Rollback and commit both discard the setting. RLS protects against omitted SQL predicates. A compromised runtime able to set arbitrary tenant context, a database administrator or a stolen signing key can cross this boundary.

### Permissions

The [permission matrix](clinical/auth.py) is enforced on individual routes. JWTs require `sub`, `tenant_id`, `role` and `exp`. The two IDs are UUIDs. This demo trusts the signer for hospital membership and roles. Use an OIDC provider with issuer and audience validation, key rotation and managed user lifecycles in production.

| Role | Patients | Encounters | Observations | Documents | Audit | Export and pseudonymise |
| --- | --- | --- | --- | --- | --- | --- |
| Receptionist | Read, write | Read, write | — | — | — | — |
| Nurse | Read | Read, write | Read, add | Read, upload | — | — |
| Physician | Read, write | Read, write | Read, add, delete | Read, upload | — | — |
| Auditor | — | — | — | — | Read, verify | — |
| Admin | Read, write | Read, write | Read, add, delete | Read, upload | Read, verify | Yes |

### Audit integrity

Each successful clinical operation appends one event. Lists and exports record one event per request. A filtered list records its patient filter in `resource_id`. Replays, document downloads and pseudonymisation have distinct actions. Failed requests, reads of the audit log and direct administrative seed inserts are outside this ledger.

A transaction-scoped advisory lock per hospital serializes appends. Under PostgreSQL READ COMMITTED, a subsequent query reads the latest committed digest and sequence. The first predecessor is 32 zero bytes. Each SHA-256 digest covers the raw previous digest followed by compact, sorted UTF-8 JSON containing the hospital, sequence, actor, action, resource, resource ID, request ID and UTC timestamp. Clinical payloads stay out of the chain. Event edits, deletes and truncation are denied by grants and a statement trigger.

Verification checks numbering, links and digests. Tests simulate a privileged edit by disabling the trigger in an isolated database. An administrator could still rewrite the entire chain or remove its tail. External signed checkpoints would make such changes detectable. The per-hospital lock also limits throughput for very busy hospitals.

### Documents and privacy

- The [storage protocol](clinical/storage.py) takes tenant and document UUIDs. Local storage uses `STORAGE_ROOT/<tenant>/<document>` (default root `uploads`) and ignores client filenames. An S3 adapter remains future work. Uploads accept 1 byte through 5 MiB. Checks cover MIME type, a PDF header or basic UTF-8 text validation. They do not scan for malware. Enforce body limits upstream too, since multipart parsing precedes validation. Filesystem writes and SQL commits lack a common transaction, so a failed commit can leave an orphan.
- The admin export collects structured records and document metadata in memory. Fetch file contents separately. The export uses multiple READ COMMITTED statements and can reflect concurrent changes. Identifier removal clears the patient name, birth date, original replay body and fingerprint, blocks restoring the identifiers via PUT and keeps related records and audit links. Deleting an observation also invalidates its replay. Invalidated keys return 409.
- Pseudonymised records remain linkable. Clinical values, free text, document bytes, backups and logs outside the application may still identify people. No retention schedules, consent workflow, backup erasure, encryption management or legal compliance assessment are included.
- JSON access logs use route templates, generated request IDs, method, status and elapsed time. The documented launches disable Uvicorn access logs to avoid logging raw URLs. Configure proxy and database logs separately. Protect metrics and docs at the network boundary. Metrics are process-local. Use a single worker or configure Prometheus multiprocess collection.

## Local development and verification

Install uv, Bash, OpenSSL and Podman or Docker. The helper starts a disposable PostgreSQL 17 container on loopback port 55432, generates credentials, exports `DATABASE_URL`, `ADMIN_DATABASE_URL`, `APP_PASSWORD` and `JWT_SECRET`, then applies migrations. Source the helper in Bash. Set `CONTAINER_RUNTIME=docker` or `PG_TEST_PORT` before sourcing to override defaults.

```bash
uv sync --locked
source scripts/test-db.sh
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest
scripts/test-db.sh down
```

With a dedicated existing test cluster, provide those four variables yourself and run `uv run python -m scripts.migrate` before pytest. Use a fresh cluster with a privileged migration login and a separate `clinical_app` URL. The bootstrap sets the cluster-wide role password. For subsequent schema upgrades use `uv run alembic upgrade head`. The SQL migrations define the schema. SQLAlchemy Core tables describe query columns only.

**Never run the tests against a shared or production database.** They create random hospitals, test privileged trigger controls and leave their synthetic rows in the disposable database. GitHub Actions uses a separate PostgreSQL 17 service for each run.

## Local benchmark

One measured run on a 16-core host with 31 GiB RAM. Python 3.12.16 and one Uvicorn worker ran on the host alongside the async httpx driver. PostgreSQL 17 ran in rootless Podman. The default seed inserted **50 hospitals, 100,000 patients and 1,000,000 observations in 27.29 seconds**. The direct SQL seed uses fixed hospital IDs, random patient IDs and synthetic values.

| Measured requests | Time | Requests/s | p50 | p95 | p99 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 3,000 successful | 7.678 s | 390.72 | 29.16 ms | 43.06 ms | 55.01 ms |

Reproduce from a fresh database with port 8000 free, in one Bash shell.

```bash
uv sync --locked
source scripts/test-db.sh
uv run python -m scripts.seed
.venv/bin/uvicorn clinical.main:app --no-access-log --port 8000 > /tmp/clinical-ops-benchmark.log 2>&1 &
server=$!
sleep 1
uv run python -m scripts.benchmark --clients 12 --warmup 300 --requests 3000
kill "$server"
wait "$server" || true
scripts/test-db.sh down
```

Twelve closed-loop clients reuse HTTP connections. After 300 excluded warmups, requests alternate in groups of 50 between the first 25 patients and first 25 observations, covering all 50 hospitals equally with physician JWTs. Each read includes an audit insert and commit. After the run, all 50 hospital chains verified with 66 events each, including warmups. The driver fails on HTTP errors or short pages. Latencies are nearest-rank percentiles from client request start to complete response receipt. Throughput includes response validation. This is a warm, local, read-heavy sample without TLS or network distance. It does not measure write-heavy workloads, document transfers, deep pagination, sustained saturation or production capacity.

## License

[MIT](LICENSE) © Hugo Juanola
