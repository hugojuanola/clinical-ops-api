import hashlib
from pathlib import Path
from typing import Protocol
from uuid import UUID

from fastapi import HTTPException, UploadFile

MAX_SIZE = 5 * 1024 * 1024


class Storage(Protocol):
    def put(self, tenant: UUID, document: UUID, data: bytes) -> None: ...
    def get(self, tenant: UUID, document: UUID) -> bytes: ...


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root

    def put(self, tenant: UUID, document: UUID, data: bytes) -> None:
        folder = self.root / str(tenant)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / str(document)
        with path.open("xb") as target:
            target.write(data)

    def get(self, tenant: UUID, document: UUID) -> bytes:
        return (self.root / str(tenant) / str(document)).read_bytes()


def validate(file: UploadFile) -> tuple[bytes, str, str]:
    data = file.file.read(MAX_SIZE + 1)
    if len(data) > MAX_SIZE:
        raise HTTPException(413, "File exceeds 5 MiB")
    mime = file.content_type or ""
    if not data:
        raise HTTPException(422, "Empty file")
    if mime == "text/plain":
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(415, "Expected UTF-8 text") from exc
        if b"\0" in data or data.startswith(b"%PDF-"):
            raise HTTPException(415, "Expected plain text")
    elif mime != "application/pdf" or not data.startswith(b"%PDF-"):
        raise HTTPException(415, "Expected PDF or UTF-8 text")
    return data, mime, hashlib.sha256(data).hexdigest()
