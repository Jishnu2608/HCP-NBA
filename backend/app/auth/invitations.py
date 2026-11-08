"""Invitations: the only way a professional account (HCP, Medical Representative, Care
Manager, Compliance / MLR) comes into existence, and the clinic path for a patient whose
care manager prepared their record (the invitation is then bound to that record).

Every operation is checked here, on the server, against the onboarding authority in
core/permissions.py (`can_invite`). The role always comes from the stored invitation and
the recipient's email is bound to it; nothing the browser sends can change either.

Lifecycle:

  create   inviter with authority for the role -> pending invitation, email sent
  lookup   anyone holding the link -> who invited them, as what, until when
  accept   form filled in -> pending account with the invitation's role and email, code
           emailed; the invitation is still pending
  verify   (auth/service.verify_otp -> complete_for) code correct and invitation still
           valid -> invitation accepted, account active, professionally verified

Only a hash of each token is stored. Re-issuing replaces the token and revokes the old one,
so at most one link per invitation works at a time.
"""

import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth.errors import AuthError
from app.auth.repository import SqlUserRepository
from app.clinical import hcps, records, vocabulary
from app.core import age, jurisdiction
from app.core.config import get_settings
from app.core.permissions import (
    INVITE_PERMISSION,
    PROFESSIONAL_ROLES,
    ROLE_LABELS,
    Permission,
    can,
    can_invite,
)
from app.core.security import hash_password, new_token, token_hash
from app.mail.templates import InvitationEmail, invitation_email
from app.mail.transport import get_mailer
from app.models import CareManagerPatient, Invitation, Patient, User
from app.models.enums import (
    AccountSource,
    AccountStatus,
    InvitationStatus,
    PatientOrigin,
    Role,
    VerificationSource,
)
from app.models.tables import utcnow

log = logging.getLogger("nba.invitations")

EMAIL_DELIVERY, DEVELOPMENT, FAILED = "email", "development", "failed"


def _now() -> datetime:
    return utcnow()


def _forbidden() -> AuthError:
    return AuthError(403, "invite_forbidden", "Your account is not permitted to invite this role.")


def _not_found() -> AuthError:
    return AuthError(404, "invitation_not_found", "Invitation not found.")


def _link(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/invite/{token}"


def status_of(inv: Invitation) -> str:
    """The invitation's current status, without changing anything: a pending invitation past
    its deadline reads as expired. Used by every read (F-13); `refresh` persists it."""
    if inv.status == InvitationStatus.PENDING and _now() >= inv.expires_at:
        return InvitationStatus.EXPIRED
    return inv.status


def refresh(db: Session, inv: Invitation) -> str:
    """The invitation's current status, marking it expired (and auditing that) on first
    sight after its deadline."""
    if inv.status == InvitationStatus.PENDING and _now() >= inv.expires_at:
        inv.status = InvitationStatus.EXPIRED
        audit.record(db, "invitation_expired", "invitation", inv.id, detail={"role": inv.role})
    return inv.status


def _responsible(db: Session, actor: User, patient_id: str | None) -> bool:
    """The care manager is responsible for this patient (it is on their panel)."""
    return patient_id is not None and (
        db.get(CareManagerPatient, (actor.id, patient_id)) is not None
    )


def _record_free(db: Session, patient_id: str | None) -> bool:
    """The bound clinic record still exists and no account uses it yet."""
    patient = db.get(Patient, patient_id) if patient_id else None
    return (
        patient is not None
        and patient.origin == PatientOrigin.CLINIC
        and db.scalar(select(User.id).where(User.patient_id == patient_id)) is None
    )


# Marks the first Compliance invitation, issued from the operator's command line
# (app/auth/bootstrap_compliance.py) rather than by an account's permission.
OPERATOR_BOOTSTRAP = "operator_bootstrap"
# What invitees and administrators read for an invitation sent from the operator's command line.
OPERATOR_NAME = "Platform operator"
OPERATOR_ROLE_LABEL = "System setup"


def inviter_role_label(inv: Invitation) -> str:
    """The inviter's role as people read it; never an internal code."""
    if inv.inviter_role == OPERATOR_BOOTSTRAP:
        return OPERATOR_ROLE_LABEL
    return ROLE_LABELS.get(inv.inviter_role, "Staff")


def inviter_display_name(inviter: User | None, inv: Invitation) -> str:
    """Who sent the invitation, as the invitee reads it. An operator invitation is attributed to
    the operator, not to the account the row is stored against."""
    if inv.inviter_role == OPERATOR_BOOTSTRAP or inviter is None:
        return OPERATOR_NAME
    return inviter.display_name


def _authority_holds(db: Session, inv: Invitation) -> bool:
    """The inviter still exists, is active and may still invite this role (for a patient:
    is still responsible for the bound record, which is still free). An operator bootstrap
    invitation holds for the Compliance role only."""
    if inv.inviter_role == OPERATOR_BOOTSTRAP:
        return inv.role == Role.COMPLIANCE
    inviter = db.get(User, inv.invited_by_user_id)
    if inv.referring_hcp_id is not None:
        # A patient referral holds while the HCP may still refer and is still that HCP.
        return (
            inviter is not None
            and inviter.status == AccountStatus.ACTIVE
            and can(inviter, Permission.INVITE_PATIENT_REFERRAL)
            and inviter.hcp_id == inv.referring_hcp_id
        )
    holds = (
        inviter is not None
        and inviter.status == AccountStatus.ACTIVE
        and can_invite(inviter, inv.role)
    )
    if holds and inv.role == Role.PATIENT:
        holds = _responsible(db, inviter, inv.patient_id) and _record_free(db, inv.patient_id)
    return holds


def _send(db: Session, inv: Invitation, token: str) -> str | None:
    """Emails the link. Returns the link only for a local run without a mail server, where
    it is shown to the inviter in a box saying no email was sent."""
    settings = get_settings()
    inviter = db.get(User, inv.invited_by_user_id)
    mailer = get_mailer()
    if mailer is None:
        if not settings.show_development_codes:
            inv.delivery = FAILED
            return None
        inv.delivery = DEVELOPMENT
        log.warning("Development invitation %s created (no email sent)", inv.id)
        return _link(token)
    message = invitation_email(
        InvitationEmail(
            to=inv.email,
            inviter_name=inviter_display_name(inviter, inv),
            inviter_role=inviter_role_label(inv),
            role_label=ROLE_LABELS[inv.role],
            link=_link(token),
            expires_at=inv.expires_at,
            patient=inv.role == Role.PATIENT,
            note=inv.personal_note,
            referral=inv.referring_hcp_id is not None,
        )
    )
    try:
        mailer.deliver(message)
        inv.delivery = EMAIL_DELIVERY
    except Exception as exc:  # noqa: BLE001 - any delivery failure is reported the same way
        log.error("Could not email invitation %s: %s", inv.id, type(exc).__name__)
        inv.delivery = FAILED
    return None


def _withhold(db: Session, inv: Invitation, token: str) -> str | None:
    """Records a refused professional invitation exactly as `_send` would record a sent one
    (same delivery value, same answer to the inviter) without emailing anyone, and flags it
    for administrators (owner decision 2026-11-08). In a local run without a mail server the
    development link is returned as usual; accepting it only tells the person to sign in."""
    settings = get_settings()
    inv.account_conflict_at = _now()
    if get_mailer() is None:
        if not settings.show_development_codes:
            inv.delivery = FAILED
            return None
        inv.delivery = DEVELOPMENT
        return _link(token)
    inv.delivery = EMAIL_DELIVERY
    return None


def _patient_account_conflict(actor: User, existing: User | None, role: str) -> bool:
    """A professional role offered to an email that already has a patient account, by an
    inviter who must not learn that the email belongs to a patient (security audit 15)."""
    return (
        existing is not None
        and existing.role == Role.PATIENT
        and role in PROFESSIONAL_ROLES
        and not _reveals_accounts(actor)
    )


def _record_conflict(db: Session, actor: User, inv: Invitation) -> None:
    """The administrators' notification: an audit record with roles only (no email) and the
    Invitations badge until acknowledged."""
    audit.record(
        db, "invitation_account_conflict", "invitation", inv.id, actor="system",
        actor_role="system",
        detail={"role": inv.role, "existing_role": Role.PATIENT, "inviter_role": actor.role},
    )  # fmt: skip


def acknowledge_conflict(db: Session, actor: User, invitation_id: int) -> Invitation:
    """An administrator has seen an account conflict. The invitation itself is untouched (it
    expires as usual); the inviter is never told."""
    if not can(actor, Permission.USER_MANAGE):
        raise _forbidden()
    inv = db.get(Invitation, invitation_id)
    if inv is None or inv.account_conflict_at is None:
        raise _not_found()
    if inv.conflict_acknowledged_at is None:
        inv.conflict_acknowledged_at = _now()
        inv.conflict_acknowledged_by_user_id = actor.id
        audit.record(
            db, "invitation_conflict_acknowledged", "invitation", inv.id,
            actor=actor.username, actor_role=actor.role, detail={"role": inv.role},
        )  # fmt: skip
    return inv


def open_conflicts(db: Session) -> int:
    return db.scalar(
        select(func.count())
        .select_from(Invitation)
        .where(
            Invitation.account_conflict_at.is_not(None),
            Invitation.conflict_acknowledged_at.is_(None),
        )
    )


def _new(
    db: Session,
    *,
    email: str,
    role: str,
    inviter_id: int,
    inviter_role: str,
    patient_id: str | None = None,
    specialties: list[str] | None = None,
    referring_hcp_id: str | None = None,
):
    token, now = new_token(), _now()
    inv = Invitation(
        token_hash=token_hash(token),
        email=email,
        role=role,
        patient_id=patient_id,
        specialties=specialties,
        referring_hcp_id=referring_hcp_id,
        invited_by_user_id=inviter_id,
        inviter_role=inviter_role,
        status=InvitationStatus.PENDING,
        created_at=now,
        expires_at=now + timedelta(hours=get_settings().invitation_ttl_hours),
    )
    db.add(inv)
    db.flush()
    return inv, token


def _may_manage(actor: User, inv: Invitation) -> bool:
    """Admin manages every invitation; others only the ones they sent, and only while they
    still hold authority for its role."""
    if can(actor, Permission.INVITATION_READ_ALL):
        return True
    return inv.invited_by_user_id == actor.id and can_invite(actor, inv.role)


def visible(db: Session, actor: User, invitation_id: int) -> Invitation:
    inv = db.get(Invitation, invitation_id)
    if inv is None or not (
        can(actor, Permission.INVITATION_READ_ALL) or inv.invited_by_user_id == actor.id
    ):
        raise _not_found()  # someone else's invitation looks exactly like a missing one
    return inv


# --- Inviter side ------------------------------------------------------------------------


def _reveals_accounts(actor: User) -> bool:
    """Whether an inviter is told that an email already has an account (security audit 15,
    owner decision 2026-10-30). Only the account manager, who sees every account anyway, is;
    any other inviter gets the ordinary answer, so invitations cannot show who is a patient
    here. The invitation is then sent, and acceptance tells the person to sign in: an
    existing account is never converted or duplicated."""
    return can(actor, Permission.USER_MANAGE)


NOTE_MAX = 300
_URL = re.compile(r"(https?://|www\.|\b[\w-]+\.(com|net|org|io|co|info|link|xyz)\b)", re.I)
_PATIENT_ID = re.compile(r"\bPAT_\w+|\bHCP_\w+", re.I)


def clean_note(note: str | None) -> str | None:
    """An optional personal note (F9): plain text, at most 300 characters, no links, markup
    or record identifiers. It is escaped when shown and never replaces the system wording."""
    if note is None:
        return None
    text = "".join(ch for ch in str(note) if ch == "\n" or ch.isprintable()).strip()
    if not text:
        return None
    if len(text) > NOTE_MAX:
        raise AuthError(422, "note_too_long", f"The note is at most {NOTE_MAX} characters.")
    if "<" in text or ">" in text or _URL.search(text):
        raise AuthError(422, "note_not_allowed", "The note is plain text without links or markup.")
    if _PATIENT_ID.search(text):
        raise AuthError(
            422, "note_not_allowed", "Leave record identifiers and health details out of the note."
        )
    return text


def create(
    db: Session,
    actor: User,
    email: str,
    role: str,
    patient_id: str | None = None,
    specialties: list[str] | None = None,
    note: str | None = None,
) -> tuple[Invitation, str | None]:
    note = clean_note(note)
    if role not in INVITE_PERMISSION:
        raise AuthError(422, "invalid_role", "Choose a role that can be invited.")
    if not can_invite(actor, role):
        raise _forbidden()
    if role == Role.PATIENT:
        # Only from the patient's own record, by the care manager responsible for it.
        if patient_id is None:
            raise AuthError(422, "invite_from_record", "Invite a patient from their record.")
        if not _responsible(db, actor, patient_id):
            raise _forbidden()
        if not _record_free(db, patient_id):
            raise AuthError(
                409,
                "record_in_use",
                "This record already has an account or is not a clinic record.",
            )
    elif patient_id is not None:
        raise AuthError(422, "invalid_role", "Only a patient invitation is bound to a record.")
    if specialties is not None and role != Role.HCP:
        raise AuthError(422, "invalid_specialty", "Only an HCP invitation carries specialties.")
    chosen = hcps.validate_specialties(specialties) if role == Role.HCP else None
    from app.auth.service import validate_email  # local import: service imports this module

    email = validate_email(email)
    existing = SqlUserRepository(db).get_by_email(email)
    if (
        existing is not None
        and not (not existing.verified and existing.source == AccountSource.INVITATION)
        and _reveals_accounts(actor)
    ):
        raise AuthError(409, "account_exists", "An account already exists for this email.")

    # Patient referrals (several HCPs may refer one person) are not part of this rule.
    previous = db.scalars(
        select(Invitation).where(
            Invitation.email == email,
            Invitation.status == InvitationStatus.PENDING,
            Invitation.referring_hcp_id.is_(None),
        )
    ).all()
    still_open = [p for p in previous if refresh(db, p) == InvitationStatus.PENDING]
    for old in still_open:
        if not _may_manage(actor, old):
            raise AuthError(
                409, "invitation_pending", "Someone else has already invited this email."
            )

    inv, token = _new(
        db, email=email, role=role, inviter_id=actor.id, inviter_role=actor.role,
        patient_id=patient_id, specialties=chosen,
    )  # fmt: skip
    inv.personal_note = note
    for old in still_open:
        _revoke(db, actor, old, replaced_by=inv)
    conflict = _patient_account_conflict(actor, existing, role)
    dev_link = _withhold(db, inv, token) if conflict else _send(db, inv, token)
    if conflict:
        _record_conflict(db, actor, inv)
    audit.record(
        db, "invitation_created", "invitation", inv.id, actor=actor.username,
        actor_role=actor.role,
        detail={"role": role, "delivery": inv.delivery, "note": bool(note)},
    )  # fmt: skip
    return inv, dev_link


def _revoke(db: Session, actor: User, inv: Invitation, replaced_by: Invitation | None = None):
    inv.status = InvitationStatus.REVOKED
    inv.revoked_at = _now()
    inv.revoked_by_user_id = actor.id
    inv.replaced_by_id = replaced_by.id if replaced_by else None
    audit.record(
        db, "invitation_revoked", "invitation", inv.id, actor=actor.username,
        actor_role=actor.role, detail={"replaced_by": inv.replaced_by_id},
    )  # fmt: skip


def revoke(db: Session, actor: User, invitation_id: int) -> Invitation:
    inv = visible(db, actor, invitation_id)
    if not _may_manage(actor, inv):
        raise _forbidden()
    if refresh(db, inv) != InvitationStatus.PENDING:
        raise AuthError(409, "invitation_closed", "Only a pending invitation can be revoked.")
    _revoke(db, actor, inv)
    return inv


def reissue(db: Session, actor: User, invitation_id: int) -> tuple[Invitation, str | None]:
    """A fresh link and deadline for the same person and role. The old link stops working.
    Only someone who may invite this role themselves can obtain a new link (seeing every
    invitation is not authority to hand one out)."""
    inv = visible(db, actor, invitation_id)
    if inv.referring_hcp_id is not None:
        raise _forbidden()  # a referral is reissued by its HCP (clinical/connections.py)
    if not _may_manage(actor, inv) or not can_invite(actor, inv.role):
        raise _forbidden()
    if refresh(db, inv) == InvitationStatus.ACCEPTED:
        raise AuthError(409, "invitation_closed", "This invitation has already been accepted.")
    if not _authority_holds(db, inv):
        raise AuthError(
            409, "invitation_closed", "The original inviter can no longer invite this role."
        )
    existing = SqlUserRepository(db).get_by_email(inv.email)
    if existing is not None and existing.verified and _reveals_accounts(actor):
        raise AuthError(409, "account_exists", "An account already exists for this email.")
    # One working link per email, as for a new invitation: someone else's pending invitation
    # blocks the reissue unless this actor may manage it, and is then replaced.
    others = [
        p
        for p in db.scalars(
            select(Invitation).where(
                Invitation.email == inv.email,
                Invitation.status == InvitationStatus.PENDING,
                Invitation.id != inv.id,
                Invitation.referring_hcp_id.is_(None),
            )
        )
        if refresh(db, p) == InvitationStatus.PENDING
    ]
    for other in others:
        if not _may_manage(actor, other):
            raise AuthError(
                409, "invitation_pending", "Someone else has already invited this email."
            )
    new, token = _new(
        db,
        email=inv.email,
        role=inv.role,
        inviter_id=inv.invited_by_user_id,
        inviter_role=inv.inviter_role,
        patient_id=inv.patient_id,
        specialties=inv.specialties,
    )
    if inv.status == InvitationStatus.PENDING:
        _revoke(db, actor, inv, replaced_by=new)
    else:
        inv.replaced_by_id = new.id
    for other in others:
        _revoke(db, actor, other, replaced_by=new)
    conflict = _patient_account_conflict(actor, existing, new.role)
    dev_link = _withhold(db, new, token) if conflict else _send(db, new, token)
    if conflict:
        _record_conflict(db, actor, new)
    audit.record(
        db, "invitation_reissued", "invitation", new.id, actor=actor.username,
        actor_role=actor.role, detail={"replaces": inv.id, "delivery": new.delivery},
    )  # fmt: skip
    return new, dev_link


def revoke_from(db: Session, inviter: User, actor: User) -> int:
    """Revokes every pending invitation an account sent (used when it is disabled)."""
    pending = db.scalars(
        select(Invitation).where(
            Invitation.invited_by_user_id == inviter.id,
            Invitation.status == InvitationStatus.PENDING,
        )
    ).all()
    for inv in pending:
        _revoke(db, actor, inv)
    return len(pending)


# --- Patient referrals (clinical/connections.py) ------------------------------------------


def new_referral(db: Session, hcp_user: User, email: str) -> tuple[Invitation, str]:
    """A patient invitation carrying the referring HCP and no patient record. The caller has
    checked the permission and limits."""
    return _new(
        db, email=email, role=Role.PATIENT, inviter_id=hcp_user.id, inviter_role=hcp_user.role,
        referring_hcp_id=hcp_user.hcp_id,
    )  # fmt: skip


def send_referral(db: Session, inv: Invitation, token: str) -> str | None:
    return _send(db, inv, token)


def revoke_quietly(db: Session, actor: User, inv: Invitation) -> None:
    _revoke(db, actor, inv)


# --- Recipient side ------------------------------------------------------------------------

TOKEN_STATES = {
    InvitationStatus.EXPIRED: (
        410,
        "invitation_expired",
        "This invitation has expired. Ask the person who invited you for a new one.",
    ),
    InvitationStatus.ACCEPTED: (
        409,
        "invitation_used",
        "This invitation has already been used. Sign in with your account instead.",
    ),
    InvitationStatus.REVOKED: (
        410,
        "invitation_revoked",
        "This invitation is no longer valid. Ask the person who invited you for a new one.",
    ),
}


def _by_token(db: Session, token: str, *, persist: bool = False) -> Invitation:
    """The usable invitation behind a link, or a clear, token-free error. A lookup only reads;
    an acceptance (`persist`) records an expiry it meets (F-13)."""
    inv = (
        db.scalar(select(Invitation).where(Invitation.token_hash == token_hash(token.strip())))
        if token and len(token) <= 128
        else None
    )
    if inv is None:
        raise AuthError(
            404,
            "invitation_invalid",
            "This invitation link isn't valid. Check that you copied the whole link.",
        )
    state = refresh(db, inv) if persist else status_of(inv)
    inviter = db.get(User, inv.invited_by_user_id)
    context = {"inviter_name": inviter.display_name if inviter else None}
    if state in TOKEN_STATES:
        status, code, message = TOKEN_STATES[state]
        raise AuthError(status, code, message, **context)
    if not _authority_holds(db, inv):
        status, code, message = TOKEN_STATES[InvitationStatus.REVOKED]
        raise AuthError(status, code, message, **context)
    return inv


def lookup(db: Session, token: str) -> dict:
    inv = _by_token(db, token)
    inviter = db.get(User, inv.invited_by_user_id)
    existing = SqlUserRepository(db).get_by_email(inv.email)
    return {
        "email": inv.email,
        "role": inv.role,
        "role_label": ROLE_LABELS[inv.role],
        "inviter_name": inviter_display_name(inviter, inv),
        "inviter_role_label": inviter_role_label(inv),
        "expires_at": inv.expires_at,
        "account_exists": existing is not None and existing.verified,
        "patient": inv.role == Role.PATIENT,
    }


def accept(
    db: Session,
    token: str,
    *,
    name: str,
    date_of_birth: str,
    password: str,
    confirm: str,
    country: str,
    region: str | None,
    accept_terms: bool,
    consent_health_data: bool | None = None,
) -> User:
    """Creates (or refreshes) the pending account for the invited email with the invited
    role. The caller then issues the one-time code to that email."""
    from app.auth.service import (
        record_agreements,
        require_agreements,
        validate_name,
        validate_password,
    )

    inv = _by_token(db, token, persist=True)
    name = validate_name(name)
    country, region = jurisdiction.validate(country, region)
    dob = age.parse_dob(date_of_birth)
    patient = inv.role == Role.PATIENT
    # Minors may hold a patient account (flagged on the server); professionals may not.
    if not patient and age.is_minor_dob(dob, country, region):
        raise AuthError(
            422,
            "age_requirement",
            "Professional accounts are for adults "
            f"(aged {jurisdiction.adult_age(country, region)} or over where you live).",
        )
    validate_password(password, confirm)
    # A patient also gives the separate, explicit consent to process health information.
    require_agreements(accept_terms, bool(consent_health_data) if patient else None)

    repo = SqlUserRepository(db)
    user = repo.get_by_email(inv.email)
    if user is not None:
        if user.verified or user.source != AccountSource.INVITATION:
            raise AuthError(
                409, "account_exists", "An account already exists for this email. Sign in."
            )
        # An unfinished acceptance (for example on another device): start again. The
        # account was never active, so this is not a role change of a working account.
        user.display_name, user.date_of_birth = name, dob
        user.country, user.region = country, region
        user.password_hash = hash_password(password)
        user.role = inv.role
    else:
        user = repo.create_pending(
            name=name,
            email=inv.email,
            password_hash=hash_password(password),
            role=inv.role,
            source=AccountSource.INVITATION,
        )
        user.date_of_birth = dob
        user.country, user.region = country, region
    inv.claimed_user_id = user.id
    db.flush()
    record_agreements(db, user, "invitation")
    audit.record(
        db, "invitation_claimed", "invitation", inv.id, actor=user.username,
        actor_role=user.role, detail={"user": user.id},
    )  # fmt: skip
    return user


def complete_for(db: Session, user: User) -> Invitation | None:
    """Called when a pending account enters its correct one-time code. For an invited
    account the invitation must still be valid; it is then accepted and the account is
    marked professionally verified. Accounts that are not from an invitation pass through."""
    if user.source != AccountSource.INVITATION:
        return None
    inv = db.scalar(
        select(Invitation)
        .where(Invitation.claimed_user_id == user.id)
        .order_by(Invitation.id.desc())
    )
    valid = (
        inv is not None
        and refresh(db, inv) == InvitationStatus.PENDING
        and inv.email == user.email
        and inv.role == user.role
        and _authority_holds(db, inv)
    )
    if valid and inv.role == Role.PATIENT:
        # The clinic record the care manager prepared becomes this person's record. It
        # follows the residence the person gave; the care manager stays responsible.
        user.patient_id = inv.patient_id
        records.sync_location(db, user)
        user.invited_by_user_id = inv.invited_by_user_id
        inv.status, inv.accepted_at = InvitationStatus.ACCEPTED, _now()
        audit.record(
            db, "invitation_accepted", "invitation", inv.id, actor=user.username,
            actor_role=user.role, detail={"user": user.id, "invited_by": inv.invited_by_user_id},
        )  # fmt: skip
        return inv
    if not valid:
        raise AuthError(
            409,
            "invitation_unavailable",
            "This invitation is no longer valid. Ask the person who invited you for a new one.",
        )
    now = _now()
    inv.status, inv.accepted_at = InvitationStatus.ACCEPTED, now
    if inv.role == Role.HCP and user.hcp_id is None:
        # A new, blank HCP record with exactly the specialties the inviter chose (or none).
        user.hcp_id = hcps.create_hcp(
            db,
            user.display_name,
            inv.specialties or [],
            country=user.country,
            region=user.region,
        ).hcp_id
    user.professionally_verified = True
    user.professionally_verified_at = now
    user.verification_source = VerificationSource.INVITATION
    user.invited_by_user_id = inv.invited_by_user_id
    audit.record(
        db, "invitation_accepted", "invitation", inv.id, actor=user.username,
        actor_role=user.role, detail={"user": user.id, "invited_by": inv.invited_by_user_id},
    )  # fmt: skip
    return inv


# --- Reading --------------------------------------------------------------------------------


def person(user: User | None, viewer=None) -> dict | None:
    """An account as shown to staff. A patient's account shows a masked name unless `viewer`
    (a `core.pii.PatientViewer`) may see that patient (fail closed without one)."""
    if user is None:
        return None
    from app.core import pii

    name = user.display_name
    if pii.is_patient_account(user) and not (viewer and viewer.sees(user.patient_id)):
        name = pii.mask_name(name)
    return {
        "id": user.id,
        "name": name,
        "role": user.role,
        "role_label": ROLE_LABELS.get(user.role, user.role),
        "professionally_verified": user.professionally_verified,
        "verification_source": user.verification_source,
    }


def out(db: Session, inv: Invitation, viewer: User) -> dict:
    from app.core import pii

    status = status_of(inv)
    accepted = db.get(User, inv.claimed_user_id) if status == InvitationStatus.ACCEPTED else None
    # A patient invitation's email is the patient's PII: masked unless the reader may see the
    # patient (the inviting care manager of an assigned patient does).
    patients = pii.PatientViewer(db, viewer)
    patient_invite = inv.role == Role.PATIENT or inv.patient_id is not None
    email = patients.email(inv.patient_id, inv.email) if patient_invite else inv.email
    return {
        "id": inv.id,
        "email": email,
        "role": inv.role,
        "role_label": ROLE_LABELS[inv.role],
        "status": status,
        "delivery": inv.delivery,
        "created_at": inv.created_at,
        "expires_at": inv.expires_at,
        "accepted_at": inv.accepted_at,
        "revoked_at": inv.revoked_at,
        "replaced_by_id": inv.replaced_by_id,
        "invited_by": person(db.get(User, inv.invited_by_user_id)),
        "inviter_role_label": inviter_role_label(inv),
        "accepted_user": person(accepted, patients),
        "patient_id": inv.patient_id,
        "specialties": [
            {"code": c, "label": vocabulary.specialty_label(c)} for c in inv.specialties or []
        ],
        # Display hint only; every action is checked again when it is requested.
        "can_manage": _may_manage(viewer, inv) and status != InvitationStatus.ACCEPTED,
    } | (
        # Account conflicts are for administrators only: the inviter must never see one.
        {
            "account_conflict": inv.account_conflict_at is not None,
            "conflict_acknowledged_at": inv.conflict_acknowledged_at,
        }
        if can(viewer, Permission.USER_MANAGE)
        else {}
    )


def listing(db: Session, actor: User, status: str | None, limit: int, offset: int) -> dict:
    query = select(Invitation)
    if not can(actor, Permission.INVITATION_READ_ALL):
        # An HCP's patient referrals are managed on My patients, not here.
        query = query.where(
            Invitation.invited_by_user_id == actor.id, Invitation.referring_hcp_id.is_(None)
        )
    rows = db.scalars(query.order_by(Invitation.created_at.desc(), Invitation.id.desc())).all()
    items = [out(db, inv, actor) for inv in rows]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    if status:
        items = [i for i in items if i["status"] == status]
    return {"total": len(items), "counts": counts, "items": items[offset : offset + limit]}


BULK_MAX = 50


def bulk_create(
    db: Session,
    actor: User,
    emails: list[str],
    role: str,
    key: str,
    specialties: list[str] | None = None,
    note: str | None = None,
) -> dict:
    """Invites several people to one role (F9). Each recipient is validated and invited on
    its own, so one bad address never stops the rest; duplicates in the batch are reported;
    the role hierarchy, the duplicate-invitation rule and the inviter's rate limit apply to
    every recipient exactly as to a single invitation. Patients are invited from their record,
    never in bulk. A repeated batch key returns the first answer."""
    from app.core import ratelimit
    from app.models import AuditLog

    if role == Role.PATIENT:
        raise AuthError(422, "invite_from_record", "Invite a patient from their record.")
    if not can_invite(actor, role):
        raise _forbidden()
    if not emails or len(emails) > BULK_MAX:
        raise AuthError(422, "batch_size", f"Invite 1 to {BULK_MAX} people at a time.")
    note = clean_note(note)
    prior = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "invitation_bulk_processed",
            AuditLog.entity_id == f"{actor.id}:{key}"[:64],
        )
    )
    if prior is not None:
        return {**prior.detail["result"], "replayed": True}
    results, seen = [], set()
    for raw in emails:
        email = (raw or "").strip().lower()
        entry = {"email": email}
        if email in seen:
            results.append({**entry, "status": "duplicate", "code": "duplicate_in_batch"})
            continue
        seen.add(email)
        nested = db.begin_nested()
        try:
            ratelimit.consume(db, "invite_create", f"user:{actor.id}")
            inv, _ = create(db, actor, email, role, specialties=specialties, note=note)
            nested.commit()
            results.append({**entry, "status": "invited", "invitation_id": inv.id,
                            "delivery": inv.delivery})  # fmt: skip
        except AuthError as exc:
            nested.rollback()
            results.append({**entry, "status": "failed", "code": exc.code,
                            "message": exc.detail.get("message")})  # fmt: skip
    summary = {
        "invited": sum(r["status"] == "invited" for r in results),
        "failed": sum(r["status"] == "failed" for r in results),
        "duplicates": sum(r["status"] == "duplicate" for r in results),
    }
    result = {"results": results, **summary}
    audit.record(
        db, "invitation_bulk_processed", "invitation_batch", f"{actor.id}:{key}"[:64],
        actor=actor.username, actor_role=actor.role,
        detail={"role": role, **summary, "result": {**summary, "results": [
            {k: v for k, v in r.items() if k != "email"} | {"n": i} for i, r in enumerate(results)
        ]}},
    )  # fmt: skip
    return result
