"""Idempotency keys for create requests, and the versioned API path.

A client that may resend a request (a phone that lost signal before the answer arrived) sends
`Idempotency-Key: <its own unique value>` with a POST. The first request runs normally and its
answer is kept for a day; a repeat with the same key from the same session gets that answer
again (`Idempotent-Replayed: true`) and creates nothing. The same key with a different request
is refused (422); a repeat while the first is still running is refused (409). Answers that set
cookies, are not JSON, failed on the server (5xx), or belong to sign-in and invitation steps
(they carry tokens) are never kept. Without the header nothing changes.

`/api/v1/...` is the same API as `/api/...`: native clients pin the version in the path, and a
future breaking change gets `/api/v2` while v1 keeps working.
"""

import hashlib
import inspect
import re
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.core.db import get_db
from app.core.security import token_hash
from app.models import IdempotencyRecord, UserSession
from app.models.tables import utcnow

HEADER = b"idempotency-key"
KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
KEEP = timedelta(hours=24)
# A first request still marked running after this long died with its process: retry it.
ABANDONED = timedelta(minutes=2)
NEVER_KEPT = ("/api/auth/", "/api/invitations")
VERSION_PREFIX = "/api/v1/"


class ApiVersion:
    """Serves `/api/v1/...` from the `/api/...` routes (outermost, so every layer sees one path)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(VERSION_PREFIX):
            path = "/api/" + scope["path"][len(VERSION_PREFIX) :]
            scope = {**scope, "path": path, "raw_path": path.encode()}
        return await self.app(scope, receive, send)


def _json(status: int, code: str, message: str) -> tuple[int, bytes]:
    import json

    return status, json.dumps({"detail": {"code": code, "message": message}}).encode()


class Idempotency:
    """Inside the CSRF check and the body limit (the body is already read and bounded)."""

    def __init__(self, app, api):
        self.app = app
        self.api = api  # the FastAPI app: its get_db override is the session tests use

    def _session(self):
        made = self.api.dependency_overrides.get(get_db, get_db)()
        if inspect.isgenerator(made):
            return next(made), made
        return made, None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        raw_key = headers.get(HEADER)
        path = scope["path"]
        if raw_key is None or not path.startswith("/api/") or path.startswith(NEVER_KEPT):
            return await self.app(scope, receive, send)
        key = raw_key.decode("latin-1").strip()
        token = _session_token(headers)
        if not KEY.match(key):
            return await _answer(
                send,
                *_json(
                    400,
                    "invalid_idempotency_key",
                    "Idempotency-Key: 1 to 128 letters, digits or ._:-",
                ),
            )
        if token is None:
            return await self.app(scope, receive, send)

        body, more = b"", True
        messages = []
        while more:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            body += message.get("body", b"")
            more = message.get("more_body", False)
        request_hash = hashlib.sha256(path.encode() + b"\n" + body).hexdigest()
        scope_hash = token_hash(token)

        db, closer = self._session()
        try:
            found = db.scalar(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.scope_hash == scope_hash, IdempotencyRecord.key == key
                )
            )
            now = utcnow()
            if found is not None:
                if found.request_hash != request_hash:
                    return await _answer(
                        send,
                        *_json(
                            422,
                            "idempotency_key_reused",
                            "This Idempotency-Key was used for a different request.",
                        ),
                    )
                if found.completed_at is not None:
                    return await _answer(
                        send,
                        found.status_code,
                        (found.response_body or "").encode(),
                        replayed=True,
                    )
                if now - found.created_at < ABANDONED:
                    return await _answer(
                        send,
                        *_json(
                            409,
                            "idempotency_in_progress",
                            "The first request with this key is still running.",
                        ),
                    )
                db.delete(found)
                db.flush()
            db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.created_at < now - KEEP))
            user_id = db.scalar(
                select(UserSession.user_id).where(UserSession.token_hash == scope_hash)
            )
            record = IdempotencyRecord(
                scope_hash=scope_hash,
                key=key,
                user_id=user_id,
                method="POST",
                path=path[:255],
                request_hash=request_hash,
                created_at=now,
            )
            db.add(record)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                return await _answer(
                    send,
                    *_json(
                        409,
                        "idempotency_in_progress",
                        "The first request with this key is still running.",
                    ),
                )
            record_id = record.id
        finally:
            if closer is not None:
                closer.close()

        captured: dict = {"status": 500, "headers": [], "body": b""}

        async def capture(message):
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                captured["headers"] = message.get("headers", [])
            elif message["type"] == "http.response.body":
                captured["body"] += message.get("body", b"")
            await send(message)

        replay = list(messages)

        async def again():
            if replay:
                return replay.pop(0)
            return await receive()

        try:
            await self.app(scope, again, capture)
        finally:
            response_headers = {k.lower(): v for k, v in captured["headers"]}
            keep = (
                captured["status"] < 500
                and b"set-cookie" not in response_headers
                and response_headers.get(b"content-type", b"").startswith(b"application/json")
            )
            db, closer = self._session()
            try:
                record = db.get(IdempotencyRecord, record_id)
                if record is not None:
                    if keep:
                        record.status_code = captured["status"]
                        record.response_body = captured["body"].decode("utf-8")
                        record.completed_at = utcnow()
                    else:
                        db.delete(record)
                    db.commit()
            finally:
                if closer is not None:
                    closer.close()


def _session_token(headers: dict) -> str | None:
    from http.cookies import SimpleCookie

    from app.auth.sessions import SESSION_COOKIE

    cookie = headers.get(b"cookie")
    if cookie:
        jar = SimpleCookie()
        jar.load(cookie.decode("latin-1"))
        if SESSION_COOKIE in jar:
            return jar[SESSION_COOKIE].value
    auth = headers.get(b"authorization", b"").decode("latin-1")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


async def _answer(send, status: int, body: bytes, replayed: bool = False) -> None:
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if replayed:
        headers.append((b"idempotent-replayed", b"true"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
