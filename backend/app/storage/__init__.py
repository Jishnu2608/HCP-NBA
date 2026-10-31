"""Attachment storage behind one interface (BIZ-02).

Business logic (content versions, MLR, delivery, meetings) stores and reads file bytes only
through `AttachmentStore`, and keeps every fact about a file (name, type, size, SHA-256, the
content version, the approval that covered it) in its own tables. The POC keeps the bytes in
PostgreSQL (`DatabaseStore`, table `attachment_blob`, BYTEA): no object storage and no extra
infrastructure until management approves it. A later provider (object storage) is one more
class implementing `AttachmentStore`, chosen by `NBA_ATTACHMENT_STORE`; nothing else changes.

Keys are the SHA-256 of the bytes, so identical files are stored once and a stored file can
never change under its key.
"""

import hashlib
from typing import Protocol

from sqlalchemy.orm import Session

from app.models import AttachmentBlob


class StoredFileMissing(LookupError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class AttachmentStore(Protocol):
    def put(self, data: bytes) -> str:
        """Stores the bytes and returns their storage key."""

    def get(self, key: str) -> bytes:
        """The bytes under `key`; StoredFileMissing if there are none."""

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...


class DatabaseStore:
    """The POC store: bytes in the application database (BYTEA on PostgreSQL)."""

    def __init__(self, db: Session):
        self.db = db

    def put(self, data: bytes) -> str:
        key = sha256(data)
        if self.db.get(AttachmentBlob, key) is None:
            self.db.add(AttachmentBlob(storage_key=key, size=len(data), data=data))
            self.db.flush()
        return key

    def get(self, key: str) -> bytes:
        blob = self.db.get(AttachmentBlob, key)
        if blob is None:
            raise StoredFileMissing(key)
        return blob.data

    def exists(self, key: str) -> bool:
        return self.db.get(AttachmentBlob, key) is not None

    def delete(self, key: str) -> None:
        blob = self.db.get(AttachmentBlob, key)
        if blob is not None:
            self.db.delete(blob)


def store_for(db: Session) -> AttachmentStore:
    """The configured store. Only "database" exists in the POC."""
    from app.core.config import get_settings

    kind = getattr(get_settings(), "attachment_store", "database")
    if kind != "database":
        raise RuntimeError(f"Attachment store {kind!r} is not available in this deployment.")
    return DatabaseStore(db)
