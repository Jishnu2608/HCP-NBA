"""The authentication flow: register (patients), verify, sign in, sign out.

Depends only on the interfaces in this package (UserRepository, OTPService, SessionService,
AssignmentService, InvitationService), so each can be replaced independently.

Every function returns an `AuthResult`: the JSON body for the browser plus, separately, any
token that belongs in an HttpOnly cookie. Tokens never appear in a response body.
"""

import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.auth import invitations
from app.auth.errors import AuthError, invalid_credentials
from app.auth.otp import Issued, get_sender, otp_service
from app.auth.provisioning import assignments
from app.auth.repository import SqlUserRepository, normalize_email
from app.auth.sessions import Decoy, sessions
from app.clinical import activity
from app.core import age, jurisdiction, ratelimit
from app.core.config import get_settings
from app.core.permissions import (
    PUBLIC_SIGNUP_ROLE,
    ROLE_DOMAIN,
    ROLE_HOME,
    Permission,
    can,
    effective_permissions,
)
from app.core.security import fingerprint, hash_password, needs_rehash, verify_password
from app.legal import consents
from app.mail.templates import account_exists_email, password_changed_email
from app.mail.transport import get_mailer
from app.maintenance import purge_expired
from app.models import User
from app.models.enums import AccountSource, AccountStatus, Role
from app.models.tables import utcnow

log = logging.getLogger("nba.auth")

# One plain mailbox: no character that means something in a mail header (a comma or semicolon
# adds a second recipient; angle brackets, quotes, brackets and colons change what is parsed).
_MAILBOX_CHAR = r'[^@\s,;:<>()\[\]"\\\x00-\x1f\x7f]'
EMAIL = re.compile(rf"^{_MAILBOX_CHAR}+@{_MAILBOX_CHAR}+\.{_MAILBOX_CHAR}+$")
PASSWORD_MIN = 10
# Compared against when the email is unknown, so both failure paths cost the same.
_DUMMY_HASH = hash_password("not-a-real-password")
ANONYMOUS = "anonymous"


@dataclass
class AuthResult:
    body: dict
    session_token: str | None = None
    verify_token: str | None = None
    # True when the verification cookie should be removed (verification finished).
    clear_verify: bool = False
    extra: dict = field(default_factory=dict)


def account_out(user: User, db: Session | None = None) -> dict:
    """What the client may know about the signed-in account. Permissions come from the
    server-side role map; the client never supplies or decides them. The date of birth is
    never included. With a database session, `pending_consents` lists what the account
    must accept before the API serves anything else."""
    extra = {"pending_consents": consents.pending(db, user)} if db is not None else {}
    if db is not None:
        from app.core import institution

        # The institution's enabled domains narrow the permissions (BIZ-03); the client hides
        # what is switched off, and the API refuses it regardless.
        settings = institution.current(db)
        user.disabled_domains = frozenset(d for d, on in settings["domains"].items() if not on)
        domain = ROLE_DOMAIN.get(user.role)
        extra |= {
            "institution": settings,
            "domain_disabled": domain if domain in user.disabled_domains else None,
        }
    return extra | {
        "id": user.id,
        "name": user.display_name,
        "email": user.email,
        "role": user.role,
        "permissions": sorted(effective_permissions(user)),
        "home": ROLE_HOME.get(user.role, "/"),
        "hcp_id": user.hcp_id,
        "patient_id": user.patient_id,
        "email_verified": user.verified,
        "professionally_verified": user.professionally_verified,
        "verification_source": user.verification_source,
    }


def _signed_in(db: Session, user: User, user_agent: str | None) -> AuthResult:
    return AuthResult(
        body={"user": account_out(user, db)},
        session_token=sessions.issue(db, user, user_agent),
        clear_verify=True,
    )


CHECK_EMAIL = "Check your email to continue."


def _challenge_body(email: str, issued: Issued) -> dict:
    body = {
        "message": CHECK_EMAIL,
        "email": email,
        "delivery": issued.delivery,
        "expires_in": issued.expires_in,
        "resend_in": issued.resend_in,
    }
    if issued.dev_code is not None:
        body["dev_otp"] = issued.dev_code
    return body


def issue_or_report(db: Session, user: User) -> AuthResult:
    """Issues a code for a pending account. If the email cannot be sent, the account stays
    pending and the caller is told so (delivery "failed"), so the verify screen can explain
    and offer to send again; nothing about the failure beyond that reaches the client."""
    token = sessions.issue_verification(user)
    try:
        issued = otp_service.issue(db, user, respect_cooldown=False)
    except AuthError as exc:
        if exc.code != "otp_delivery_failed":
            raise
        body = {
            "message": CHECK_EMAIL, "email": user.email, "delivery": "failed",
            "expires_in": 0, "resend_in": 0,
        }  # fmt: skip
        return AuthResult(body=body, verify_token=token)
    return AuthResult(body=_challenge_body(user.email, issued), verify_token=token)


def validate_password(password: str, confirm: str) -> None:
    if password != confirm:
        raise AuthError(422, "password_mismatch", "The two passwords do not match.")
    if (
        len(password) < PASSWORD_MIN
        or not re.search(r"[A-Za-z]", password)
        or not re.search(r"\d", password)
    ):
        raise AuthError(
            422,
            "weak_password",
            f"Use at least {PASSWORD_MIN} characters with at least one letter and one number.",
        )


def validate_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise AuthError(422, "invalid_name", "Enter your name.")
    return name


def validate_email(email: str) -> str:
    email = normalize_email(email)
    if not EMAIL.match(email):
        raise AuthError(422, "invalid_email", "Enter a valid email address.")
    return email


# --- Patient sign-up -----------------------------------------------------------------


def _decoy(db: Session, email: str) -> AuthResult:
    """Sign-up with an email that already has an account. The response has the same shape
    as a real sign-up, so the form cannot be used to find out which emails are registered.
    The owner is told by email; no code is issued and nothing can be verified."""
    mailer = get_mailer()
    if mailer is not None:
        try:
            mailer.deliver(account_exists_email(email))
        except Exception as exc:  # noqa: BLE001 - the response must not differ on failure
            log.error("Could not send sign-up notice: %s", type(exc).__name__)
    settings = get_settings()
    issued = Issued(
        delivery=get_sender().channel,
        expires_in=settings.otp_ttl_minutes * 60,
        resend_in=settings.otp_resend_seconds,
        # Local development only: a code is shown for real sign-ups, so one is shown here
        # too. It will never verify.
        dev_code=_random_code() if settings.show_development_codes else None,
    )
    audit.record(
        db, "signup_existing_email", "auth", fingerprint(email),
        actor=ANONYMOUS, actor_role=ANONYMOUS,
    )  # fmt: skip
    return AuthResult(body=_challenge_body(email, issued), verify_token=sessions.issue_decoy(email))


def _random_code() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def require_agreements(accept_terms: bool, health_data: bool | None = None) -> None:
    """The mandatory acknowledgement, and (for patients) the separate explicit consent to
    process health information. Neither is ever assumed: both must be actively given."""
    if accept_terms is not True:
        raise AuthError(
            422,
            "terms_required",
            "Read and agree to the Terms & Conditions and acknowledge the Privacy Policy.",
        )
    if health_data is not None and health_data is not True:
        raise AuthError(
            422,
            "health_consent_required",
            "A patient account needs your consent to process your health information.",
        )


def record_agreements(db: Session, user: User, source: str) -> None:
    consents.accept(db, user, consents.required_kinds(user), source)


def signup(
    db: Session,
    *,
    name: str,
    email: str,
    date_of_birth: str,
    password: str,
    confirm: str,
    country: str,
    region: str | None,
    accept_terms: bool,
    consent_health_data: bool,
) -> AuthResult:
    """Public registration. Always creates a patient: professional roles exist only through
    an invitation, and no role is accepted from the request."""
    repo = SqlUserRepository(db)
    name = validate_name(name)
    email = validate_email(email)
    country, region = jurisdiction.validate(country, region)
    dob = age.parse_dob(date_of_birth)
    validate_password(password, confirm)
    require_agreements(accept_terms, consent_health_data)
    get_sender()  # no way to deliver a code at all: refuse before anything is stored

    existing = repo.get_by_email(email)
    if existing is not None:
        reusable = (
            not existing.verified
            and existing.source == AccountSource.SIGNUP
            and existing.status == AccountStatus.PENDING
        )
        if not reusable:
            # Same work as a real sign-up (one password hash), so the response time does
            # not give away that the email is registered. The hash is discarded.
            hash_password(password)
            return _decoy(db, email)
        # An unfinished sign-up for this address: start it again with the new details.
        # Nothing is activated until the code sent to the inbox is entered, and only through
        # this request's verification: earlier verification tokens stop working, so whoever
        # started it before cannot activate the account under these new credentials.
        existing.token_version += 1
        existing.display_name = name
        existing.date_of_birth = dob
        existing.country, existing.region = country, region
        existing.password_hash = hash_password(password)
        user = existing
    else:
        user = repo.create_pending(
            name=name,
            email=email,
            password_hash=hash_password(password),
            role=PUBLIC_SIGNUP_ROLE,
            source=AccountSource.SIGNUP,
        )
        user.date_of_birth = dob
        user.country, user.region = country, region
    db.flush()
    record_agreements(db, user, "signup")
    result = issue_or_report(db, user)
    audit.record(
        db,
        "account_created",
        "user",
        user.id,
        actor=user.username,
        actor_role=user.role,
        detail={"delivery": result.body["delivery"], "source": user.source},
    )
    return result


# --- One-time code ---------------------------------------------------------------------


def _pending(db: Session, verify_token: str | None) -> User | Decoy:
    found = sessions.resolve_verification(db, verify_token)
    if found is None:
        raise AuthError(401, "verification_expired", "Verification has expired. Sign in again.")
    if isinstance(found, Decoy):
        return found
    if found.status == AccountStatus.DISABLED:
        raise AuthError(403, "account_disabled", "This account has been disabled.")
    if found.verified:
        raise AuthError(409, "already_verified", "This account is already verified. Sign in.")
    return found


def _decoy_attempt(decoy: Decoy) -> None:
    limit = get_settings().otp_max_attempts
    attempts = decoy.attempts + 1
    left = limit - attempts
    if decoy.attempts >= limit:
        raise AuthError(400, "otp_missing", "No active code. Request a new one.")
    if left <= 0:
        raise AuthError(
            429, "otp_locked", "Too many attempts. Request a new code.",
            verify_token=sessions.issue_decoy(decoy.email, attempts),
        )  # fmt: skip
    raise AuthError(
        400, "otp_incorrect", f"Incorrect code. {left} attempts left.",
        verify_token=sessions.issue_decoy(decoy.email, attempts),
    )  # fmt: skip


def verify_otp(db: Session, verify_token: str | None, code: str, user_agent: str | None):
    pending = _pending(db, verify_token)
    if isinstance(pending, Decoy):
        _decoy_attempt(pending)
    user = pending
    try:
        otp_service.verify(db, user, code)
    except AuthError as exc:
        audit.record(
            db, "otp_failed", "user", user.id, actor=user.username, actor_role=user.role,
            detail={"code": exc.code},
        )  # fmt: skip
        raise
    # A professional account is only completed through its invitation. This re-checks the
    # invitation (still pending, not expired, inviter still authorised) and records lineage.
    invitation = invitations.complete_for(db, user)
    repo = SqlUserRepository(db)
    repo.activate(user)
    assigned = assignments.auto_provision(db, user)
    # Referrals an HCP sent to this email are now this patient's to decide (rule 88).
    from app.clinical import connections

    connections.attach_referrals(db, user)
    repo.record_login(user)
    audit.record(
        db,
        "account_verified",
        "user",
        user.id,
        actor=user.username,
        actor_role=user.role,
        detail={
            "assigned": assigned,
            "invitation": invitation.id if invitation else None,
            "professionally_verified": user.professionally_verified,
        },
    )
    return _signed_in(db, user, user_agent)


def resend_otp(db: Session, verify_token: str | None) -> AuthResult:
    pending = _pending(db, verify_token)
    settings = get_settings()
    if isinstance(pending, Decoy):
        wait = pending.issued + timedelta(seconds=settings.otp_resend_seconds) - utcnow()
        if wait.total_seconds() > 0:
            seconds = int(wait.total_seconds()) + 1
            raise AuthError(
                429, "otp_resend_wait", f"Wait {seconds} seconds before requesting another code."
            )
        issued = Issued(
            delivery=get_sender().channel,
            expires_in=settings.otp_ttl_minutes * 60,
            resend_in=settings.otp_resend_seconds,
            dev_code=_random_code() if settings.show_development_codes else None,
        )
        return AuthResult(
            body=_challenge_body(pending.email, issued),
            verify_token=sessions.issue_decoy(pending.email),
        )
    issued = otp_service.issue(db, pending)
    audit.record(
        db, "otp_resent", "user", pending.id, actor=pending.username, actor_role=pending.role
    )
    return AuthResult(
        body=_challenge_body(pending.email, issued),
        verify_token=sessions.issue_verification(pending),
    )


# --- Sign-in / sign-out -------------------------------------------------------------------


def login_keys(email: str, ip: str) -> tuple[str, str]:
    """Rate-limit keys for sign-in failures: this email from this address, and this address.
    (The email alone is the third key, `email_key`, counted across every address.)"""
    return f"{normalize_email(email)}|{ip}", ip


def email_key(email: str) -> str:
    return normalize_email(email)


def _count_failure(db: Session, email: str, ip: str) -> list:
    """Counts this sign-in as a failure on all three keys; `ratelimit.forget` takes it back
    if it turns out not to be one."""
    account_key, ip_key = login_keys(email, ip)
    return [
        ratelimit.record(db, "login_fail_account", account_key),
        ratelimit.record(db, "login_fail_ip", ip_key),
        ratelimit.record(db, "login_fail_email", email_key(email)),
    ]


def _login_failed(db: Session, email: str, reason: str) -> AuthError:
    """Audits the failure (already counted by `_count_failure`) and returns the one generic
    error used for every failure: unknown email, wrong password and disabled account look
    the same."""
    audit.record(
        db, "login_failed", "auth", fingerprint(email), actor=ANONYMOUS, actor_role=ANONYMOUS,
        detail={"reason": reason},
    )  # fmt: skip
    return invalid_credentials()


def login(
    db: Session, email: str, password: str, user_agent: str | None, ip: str = "unknown"
) -> AuthResult:
    repo = SqlUserRepository(db)
    email = normalize_email(email)
    user = repo.get_by_email(email)
    stored_hash = user.password_hash if user else _DUMMY_HASH
    # The attempt is counted as a failure before the deliberately slow password check, in the
    # transaction that checked the limits (under their locks), and committed: the database
    # connection goes back to the pool while the hash is computed, and a parallel attempt on
    # the same key already counts this one. A successful sign-in takes it back below.
    attempt = _count_failure(db, email, ip)
    db.commit()
    password_ok = verify_password(password, stored_hash)
    upgraded = (
        hash_password(password) if user and password_ok and needs_rehash(stored_hash) else None
    )
    # Read again after the wait: an account disabled or a password changed meanwhile counts.
    user = db.get(User, user.id, populate_existing=True) if user else None
    if user is None:
        raise _login_failed(db, email, "unknown_email")
    if not password_ok or user.password_hash != stored_hash:
        raise _login_failed(db, email, "wrong_password")
    if user.status == AccountStatus.DISABLED:
        # Not "account disabled": the answer must not reveal anything about the account.
        raise _login_failed(db, email, "account_disabled")
    # The right password is not a failed sign-in, verified or not.
    ratelimit.forget(db, attempt)
    if not user.verified:
        # Right password, unverified account: hand back a way to finish verification,
        # never a session. A code is issued only if none is currently active.
        status = otp_service.status(db, user)
        if status["expires_in"] == 0:
            result = issue_or_report(db, user)
            extra = {k: v for k, v in result.body.items() if k != "message"}
            token = result.verify_token
        else:
            # A code is already active. Say how it was delivered, never the code itself.
            extra = {"email": user.email, **status, "delivery": get_sender().channel}
            token = sessions.issue_verification(user)
        raise AuthError(
            403,
            "verification_required",
            "Verify your email to finish creating the account.",
            verify_token=token,
            **extra,
        )
    if upgraded:
        # Stronger parameters than this hash was made with: upgrade it now that the password
        # is known to be right (computed above, before the connection was taken again).
        # Sessions and the token version are unaffected.
        user.password_hash = upgraded
    repo.record_login(user)
    activity.touch(db, user.patient_id)
    audit.record(db, "login_succeeded", "user", user.id, actor=user.username, actor_role=user.role)
    # A successful sign-in clears this email + address's failure count (not the address's).
    ratelimit.clear(db, "login_fail_account", login_keys(email, ip)[0])
    ratelimit.clear(db, "login_fail_email", email_key(email))
    purge_expired(db)
    return _signed_in(db, user, user_agent)


def change_password(db: Session, user: User, current: str, password: str, confirm: str) -> None:
    """A signed-in account holder changes their own password (the caller has checked
    `self:password:change`). The current password must be right; wrong ones count towards a
    per-account limit, counted before the slow check (as at sign-in) and taken back on
    success. On success every session of the account ends, this one included, and the
    owner is told by email. Passwords are never logged, audited or returned."""
    key = str(user.id)
    ratelimit.check(db, "password_change_account", key)
    validate_password(password, confirm)
    if password == current:
        raise AuthError(
            422, "password_reused", "Choose a password different from your current one."
        )
    stored_hash = user.password_hash
    attempt = ratelimit.record(db, "password_change_account", key)
    db.commit()  # the connection goes back to the pool while the hashes are computed
    current_ok = verify_password(current, stored_hash)
    new_hash = hash_password(password) if current_ok else None
    # Read again after the wait: a password changed or an account disabled meanwhile counts.
    user = db.get(User, user.id, populate_existing=True)
    if user is None or user.status != AccountStatus.ACTIVE:
        raise AuthError(403, "forbidden", "Your account is not permitted to do this.")
    if not current_ok or new_hash is None or user.password_hash != stored_hash:
        audit.record(
            db, "password_change_failed", "user", user.id, actor=user.username,
            actor_role=user.role, detail={"reason": "wrong_current_password"},
        )  # fmt: skip
        raise AuthError(400, "wrong_password", "Your current password is incorrect.")
    ratelimit.forget(db, [attempt])
    user.password_hash = new_hash
    # Outstanding tokens stop working and every session ends, this browser's too.
    user.token_version += 1
    sessions.revoke_all(db, user)
    now = utcnow()
    audit.record(
        db, "password_changed", "user", user.id, actor=user.username, actor_role=user.role,
        detail={"sessions_ended": True},
    )  # fmt: skip
    db.flush()
    mailer = get_mailer()
    if mailer is not None:
        try:
            mailer.deliver(
                password_changed_email(user.email, user.display_name, now, by_reset_code=False)
            )
        except Exception as exc:  # noqa: BLE001 - the password change itself has succeeded
            log.error(
                "Could not send password-changed notice to user %s: %s", user.id, type(exc).__name__
            )


def logout(db: Session, user: User, session_token: str | None) -> None:
    sessions.revoke(db, session_token)
    audit.record(db, "logout", "user", user.id, actor=user.username, actor_role=user.role)


def ensure_system_admin(db: Session) -> User:
    """The fixed administrator account. Created if missing; never created through sign-up."""
    settings = get_settings()
    email = normalize_email(settings.admin_email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(
            username="admin",
            email=email,
            display_name="Administrator",
            password_hash=hash_password(settings.secret("admin_password")),
            role=Role.ADMIN,
            verified=True,
            status=AccountStatus.ACTIVE,
            source=AccountSource.SYSTEM,
        )
        db.add(user)
        db.flush()
    return user


def seeded_reviewer(user: User) -> bool:
    """A seeded demo account that could approve MLR content. Reviewers exist only by
    invitation (Master_Build rule 49); databases seeded before that rule still hold some."""
    return user.source == AccountSource.SEED and can(user, Permission.CONTENT_APPROVE)


def retire_seeded_reviewers(db: Session) -> int:
    """Disables seeded reviewer accounts left from before rule 49 and ends their sessions.
    The rows stay, so audit history and decisions keep their attribution. Idempotent."""
    retired = 0
    for user in db.scalars(
        select(User).where(User.source == AccountSource.SEED, User.status != AccountStatus.DISABLED)
    ):
        if not seeded_reviewer(user):
            continue
        user.status = AccountStatus.DISABLED
        sessions.revoke_all(db, user)
        audit.record(
            db, "seeded_reviewer_retired", "user", user.id, actor="system", actor_role="system",
            detail={"why": "reviewers_by_invitation_only"},
        )  # fmt: skip
        retired += 1
    return retired
