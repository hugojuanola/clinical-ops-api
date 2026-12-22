"""Tenant isolation, clinical resources and append-only event ledger."""

from alembic import op

revision = "001"
down_revision = None

TABLES = (
    "hospitals",
    "patients",
    "encounters",
    "observations",
    "documents",
    "replays",
    "audit_events",
)


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'clinical_app') THEN
            CREATE ROLE clinical_app LOGIN NOSUPERUSER NOBYPASSRLS;
          END IF;
        END $$;
        REVOKE CREATE ON SCHEMA public FROM PUBLIC;
        CREATE TABLE hospitals (tenant_id uuid PRIMARY KEY, name text NOT NULL);
        CREATE TABLE patients (
            tenant_id uuid REFERENCES hospitals NOT NULL, id uuid NOT NULL,
            name text, birth_date date, version integer NOT NULL DEFAULT 1,
            PRIMARY KEY (tenant_id, id),
            CHECK ((name IS NULL) = (birth_date IS NULL))
        );
        CREATE TABLE encounters (
            tenant_id uuid NOT NULL, id uuid NOT NULL, patient_id uuid NOT NULL,
            status text NOT NULL CHECK (status IN ('planned','in-progress','finished')),
            start_time timestamptz NOT NULL, version integer NOT NULL DEFAULT 1,
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id,patient_id) REFERENCES patients
        );
        CREATE TABLE observations (
            tenant_id uuid NOT NULL, id uuid NOT NULL, patient_id uuid NOT NULL,
            code text NOT NULL, value double precision NOT NULL, unit text NOT NULL,
            effective timestamptz NOT NULL, PRIMARY KEY (tenant_id,id),
            FOREIGN KEY (tenant_id,patient_id) REFERENCES patients
        );
        CREATE TABLE documents (
            tenant_id uuid NOT NULL, id uuid NOT NULL, patient_id uuid NOT NULL,
            mime text NOT NULL, size integer NOT NULL, checksum text NOT NULL,
            PRIMARY KEY (tenant_id,id),
            FOREIGN KEY (tenant_id,patient_id) REFERENCES patients
        );
        CREATE TABLE replays (
            tenant_id uuid REFERENCES hospitals NOT NULL, key_hash text NOT NULL,
            actor uuid NOT NULL, fingerprint text NOT NULL, resource_id uuid NOT NULL,
            body jsonb, PRIMARY KEY (tenant_id,key_hash)
        );
        CREATE INDEX replay_resource ON replays (tenant_id,resource_id);
        CREATE TABLE audit_events (
            tenant_id uuid REFERENCES hospitals NOT NULL,
            seq bigint GENERATED ALWAYS AS IDENTITY, actor uuid NOT NULL,
            action text NOT NULL, resource text NOT NULL, resource_id uuid,
            request_id uuid NOT NULL, occurred_at timestamptz NOT NULL,
            previous text NOT NULL, digest text NOT NULL, PRIMARY KEY (tenant_id,seq)
        );
        CREATE FUNCTION reject_edit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'immutable ledger';
        END $$;
        CREATE TRIGGER immutable_events BEFORE UPDATE OR DELETE OR TRUNCATE
            ON audit_events FOR EACH STATEMENT EXECUTE FUNCTION reject_edit();
        GRANT SELECT ON hospitals TO clinical_app;
        GRANT SELECT, INSERT ON patients, encounters, observations, documents,
            audit_events, replays TO clinical_app;
        GRANT UPDATE ON patients, encounters TO clinical_app;
        GRANT UPDATE(body) ON replays TO clinical_app;
        GRANT DELETE ON observations TO clinical_app;
    """)
    for table in ("encounters", "observations", "documents"):
        op.execute(f"CREATE INDEX {table}_subject ON {table} (tenant_id,patient_id,id)")
    for table in TABLES:
        op.execute(f"""
            ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY hospital_scope ON {table}
                USING (tenant_id = current_setting('app.tenant_id')::uuid)
                WITH CHECK (tenant_id = current_setting('app.tenant_id')::uuid);
        """)


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION reject_edit()")
