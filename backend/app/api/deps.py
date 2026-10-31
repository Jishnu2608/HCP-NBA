from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.sessions import resolve_request
from app.core import institution
from app.core.db import get_db
from app.core.permissions import ROLE_DOMAIN, Permission, can_any
from app.legal import consents
from app.models import User


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """The identity seam. The session comes from the HttpOnly cookie (a native client: the
    bearer token) and is checked against the server-side session table; everything downstream
    depends only on the returned account, so an enterprise identity provider replaces
    `sessions.resolve` and nothing else changes."""
    user = resolve_request(db, request)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            {"code": "not_authenticated", "message": "Sign in to continue."},
        )
    # Until the current Terms / Privacy Policy (and, for patients, consent to process health
    # information) are accepted, only reading them, accepting, privacy requests, export and
    # sign-out are possible. Enforced here, so no client can skip it.
    path = request.url.path
    # The institution's switched-off domains (BIZ-03) narrow this account's permissions for the
    # request; an account whose role works only in such a domain has nothing to do here.
    user.disabled_domains = institution.disabled_domains(db)
    domain = ROLE_DOMAIN.get(user.role)
    if domain in user.disabled_domains and not path.startswith(ALLOWED_WHILE_PENDING):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "domain_disabled",
                "message": f"The {institution.DOMAIN_LABEL[domain].lower()} part of the platform "
                "is not enabled for this institution.",
            },
        )
    if not path.startswith(ALLOWED_WHILE_PENDING) and consents.pending(db, user):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "acceptance_required",
                "message": "Review and accept the updated terms to continue.",
            },
        )
    return user


ALLOWED_WHILE_PENDING = ("/api/auth/me", "/api/auth/logout", "/api/legal/", "/api/privacy/")


def require_permission(*permissions: Permission):
    """Endpoint guard: the account must hold at least one of the given permissions.

    The role is looked up on the account loaded from the database and mapped through
    core/permissions.py. Nothing sent by the client takes part in the decision.
    """

    def dependency(user: User = Depends(get_current_user)) -> User:
        if not can_any(user, *permissions):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "forbidden", "message": "Your account is not permitted to do this."},
            )
        return user

    return dependency


def not_found(what: str = "Not found") -> HTTPException:
    """Out-of-scope rows look exactly like missing rows, so ids cannot be probed."""
    return HTTPException(status.HTTP_404_NOT_FOUND, what)


def read_errors(app) -> None:
    """Domain errors from the read services (app/services) in the API's existing shapes: a
    record out of scope is a plain 404, exactly like a missing one."""
    from fastapi.responses import JSONResponse

    from app.services.errors import Forbidden, NoRecord, NotFound

    @app.exception_handler(NotFound)
    async def _missing(_, exc: NotFound):
        return JSONResponse({"detail": exc.message}, status_code=status.HTTP_404_NOT_FOUND)

    @app.exception_handler(Forbidden)
    async def _forbidden(_, exc: Forbidden):
        return JSONResponse(
            {
                "detail": {
                    "code": "forbidden",
                    "message": "Your account is not permitted to do this.",
                }
            },
            status_code=status.HTTP_403_FORBIDDEN,
        )

    @app.exception_handler(NoRecord)
    async def _no_record(_, exc: NoRecord):
        return JSONResponse(
            {"detail": {"code": "no_assignment", "message": exc.message}},
            status_code=status.HTTP_409_CONFLICT,
        )
