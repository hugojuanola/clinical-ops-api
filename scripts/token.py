"""Issue a short-lived synthetic identity for local testing only."""

import argparse
import os
import time
from uuid import UUID

import jwt

from clinical.auth import PERMISSIONS


def issue(tenant: UUID, role: str, actor: UUID, lifetime: int = 3600) -> str:
    return jwt.encode(
        {
            "tenant_id": str(tenant),
            "role": role,
            "sub": str(actor),
            "exp": int(time.time()) + lifetime,
        },
        os.environ["JWT_SECRET"],
        algorithm="HS256",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, default=UUID(int=1))
    parser.add_argument("--actor", type=UUID, default=UUID(int=100))
    parser.add_argument("--role", choices=PERMISSIONS, default="physician")
    args = parser.parse_args()
    print(issue(args.tenant, args.role, args.actor))
