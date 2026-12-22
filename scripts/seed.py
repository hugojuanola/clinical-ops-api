"""Load synthetic fixtures directly, outside the API audit trail."""

import argparse
import os
from time import perf_counter

from sqlalchemy import create_engine, text

from clinical.db import postgres_url


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenants", default=50, type=int)
    parser.add_argument("--patients", default=2000, type=int, help="per hospital")
    parser.add_argument("--observations", default=10, type=int, help="per patient")
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error("All counts must be positive")
    engine = create_engine(postgres_url(os.environ["ADMIN_DATABASE_URL"]))
    start = perf_counter()
    with engine.begin() as conn:
        # Fixed tenant IDs make tokens reusable across fresh development databases.
        hospitals = conn.execute(
            text("""
            INSERT INTO hospitals
            SELECT lpad(to_hex(h),32,'0')::uuid, format('Demo General Hospital %s',h)
            FROM generate_series(1,:tenants) h
        """),
            vars(args),
        )
        patients = conn.execute(
            text("""
            INSERT INTO patients (tenant_id,id,name,birth_date)
            SELECT lpad(to_hex(h),32,'0')::uuid,gen_random_uuid(),
              format('Synthetic %s %s', (ARRAY['Ari','Sam','Kai','Max','Jo'])[1+p%5],p),
              DATE '1940-01-01' + floor(random()*29000)::int
            FROM generate_series(1,:tenants) h CROSS JOIN generate_series(1,:patients) p
        """),
            vars(args),
        )
        observations = conn.execute(
            text("""
            INSERT INTO observations
            SELECT tenant_id,gen_random_uuid(),id,
              CASE WHEN n%2=0 THEN 'heart-rate' ELSE 'body-temperature' END,
              CASE WHEN n%2=0 THEN floor(55+random()*45) ELSE round((36+random()*2)::numeric,1) END,
              CASE WHEN n%2=0 THEN '/min' ELSE 'Cel' END, now() - n*interval '1 hour'
            FROM patients CROSS JOIN generate_series(1,:observations) n
            WHERE tenant_id BETWEEN lpad('1',32,'0')::uuid AND lpad(to_hex(CAST(:tenants AS integer)),32,'0')::uuid
        """),
            vars(args),
        )
        conn.execute(text("ANALYZE patients; ANALYZE observations"))
    print(
        f"Seeded {hospitals.rowcount} hospitals, {patients.rowcount} patients, "
        f"{observations.rowcount} observations in {perf_counter() - start:.2f}s"
    )


if __name__ == "__main__":
    main()
