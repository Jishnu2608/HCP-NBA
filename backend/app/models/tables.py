from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core import simtime
from app.core.db import Base


def utcnow() -> datetime:
    """Now as a naive UTC instant; inside a forward simulation (this thread only), the
    simulated instant (app/core/simtime.py)."""
    return simtime.now() or datetime.now(UTC).replace(tzinfo=None)


# --- Targets -----------------------------------------------------------------


class Hcp(Base):
    """A healthcare professional. Synthetic HCPs are generated with a practice, prescribing
    volume and history, and are the HCP engine's population. An invited HCP gets a new,
    blank record: nothing is invented for a real person. Specialties for every HCP live in
    `hcp_specialty` (an invited HCP's are set by an administrator)."""

    __tablename__ = "hcp"

    hcp_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    npi: Mapped[str | None] = mapped_column(String(10), unique=True)
    first_name: Mapped[str] = mapped_column(String(64))
    last_name: Mapped[str] = mapped_column(String(64))
    # The generator's single specialty for a synthetic HCP (used by the engine). Matching
    # and display use `hcp_specialty`.
    specialty: Mapped[str | None] = mapped_column(String(64), index=True)
    taxonomy_code: Mapped[str | None] = mapped_column(String(16))
    organization: Mapped[str | None] = mapped_column(String(128))
    city: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str | None] = mapped_column(String(2))
    zip: Mapped[str | None] = mapped_column(String(10))
    # Country of practice: "US" for the synthetic population; for an invited HCP the
    # country of residence they gave when accepting the invitation.
    country: Mapped[str | None] = mapped_column(String(8))
    # Remote care (F1): an HCP serves patients outside their country only when they say so and
    # name the countries (ISO 3166-1 alpha-2); their practice country is not their service area.
    remote_care: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    remote_countries: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    # Where the practice location came from: synthetic, missing (none recorded), confirmed (the
    # HCP entered it) or verified (an administrator checked it).
    location_status: Mapped[str | None] = mapped_column(String(16))
    rx_volume_annual: Mapped[int] = mapped_column(Integer, default=0)
    origin: Mapped[str] = mapped_column(
        String(16), default="synthetic", server_default="synthetic", index=True
    )
    # Derived by the feature layer.
    segment: Mapped[str | None] = mapped_column(String(32), index=True)
    value_score: Mapped[float | None] = mapped_column(Float)
    # How the behaviour-based score was derived (F4): version, window, evidence, category.
    value_basis: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    channel_affinity: Mapped[str | None] = mapped_column(String(16))
    # Whether patients may send this HCP connection requests (the HCP pauses it; existing
    # connections and the HCP's own referrals are unaffected).
    accepts_patient_requests: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true()
    )


class HcpSpecialty(Base):
    """An HCP's specialties, from the controlled list (clinical/vocabulary.SPECIALTIES).
    The only source used for routing patients to an HCP."""

    __tablename__ = "hcp_specialty"

    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), primary_key=True)
    specialty: Mapped[str] = mapped_column(String(64), primary_key=True)


class HcpContactPreference(Base):
    """One recorded change to an HCP's contact preferences; never edited or deleted. The latest
    row per (HCP, channel) is in force; channel None is the HCP's promotional contact as a
    whole (an opt-out there stops every channel). With nothing recorded the jurisdiction
    decides (nba/gates.py). An opt-in recorded by anyone but the HCP carries the HCP's own
    statement or the reference of their written request."""

    __tablename__ = "hcp_contact_preference"
    __table_args__ = (
        Index("ix_hcp_contact_preference_hcp", "hcp_id", "recorded_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"))
    channel: Mapped[str | None] = mapped_column(String(16))
    granted: Mapped[bool] = mapped_column(Boolean)
    previous_granted: Mapped[bool | None] = mapped_column(Boolean)
    # hcp_self, rep_recorded or admin_documented.
    source: Mapped[str] = mapped_column(String(24))
    recorded_by_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    statement: Mapped[str | None] = mapped_column(String(500))


class HcpNumber(Base):
    """Issues the number in an invited HCP's id (HCP_R000001). Never reused."""

    __tablename__ = "hcp_number"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SpecialtyChangeRequest(Base):
    """An HCP asking an administrator to change their specialties. Nothing changes until an
    administrator approves; approval applies `requested` only if the list still equals
    `previous` (otherwise the request is stale)."""

    __tablename__ = "specialty_change_request"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), index=True)
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    action: Mapped[str] = mapped_column(String(16))  # add / remove / replace
    requested: Mapped[list[str]] = mapped_column(JSON)
    previous: Mapped[list[str]] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    reviewer_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    decision_notes: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When the HCP saw the decision (until then it counts in their menu).
    seen_at: Mapped[datetime | None] = mapped_column(DateTime)


class Patient(Base):
    """A patient record. Synthetic records are generated demo people with history; a real
    person's record (self-registered or clinic) is created for them and starts empty:
    clinical data enters only through the patient's own entries or their care team."""

    __tablename__ = "patient"

    patient_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    first_name: Mapped[str] = mapped_column(String(64))
    last_name: Mapped[str] = mapped_column(String(64))
    birth_date: Mapped[date] = mapped_column(Date)
    # Known for synthetic records only; never invented for a real person.
    sex: Mapped[str | None] = mapped_column(String(1))
    city: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str | None] = mapped_column(String(2))
    zip: Mapped[str | None] = mapped_column(String(10))
    plan_type: Mapped[str | None] = mapped_column(String(32))
    preferred_channel: Mapped[str | None] = mapped_column(String(16))
    # Derived by the feature layer: worst risk across the patient's therapies.
    risk_segment: Mapped[str | None] = mapped_column(String(16), index=True)
    origin: Mapped[str] = mapped_column(
        String(16), default="synthetic", server_default="synthetic", index=True
    )
    # Country of residence (ISO 3166-1 alpha-2) and US state, as the person gave them.
    country: Mapped[str | None] = mapped_column(String(2))
    region: Mapped[str | None] = mapped_column(String(3))
    # The care manager who created a clinic patient. A plain id, not a foreign key: `user`
    # already points at `patient`, and a cycle would break table ordering.
    created_by_user_id: Mapped[int | None] = mapped_column(Integer)
    # When the record was created and last changed, and the latest activity for the patient
    # (any change, entry, refill, message, consent or sign-in). Patient lists everywhere are
    # ordered by activity, newest first (clinical/records.patient_order).
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, index=True)


class PatientNumber(Base):
    """Issues the number in a real patient's id (PAT_R000001). Never reused, also after an
    account is deleted or the demo data is rebuilt, so a new person never inherits an id."""

    __tablename__ = "patient_number"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PatientHcp(Base):
    """Attribution of a patient to the HCPs who treat them."""

    __tablename__ = "patient_hcp"

    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), primary_key=True)
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), primary_key=True, index=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)


# --- Users and assignments ---------------------------------------------------


class User(Base):
    __tablename__ = "user"
    # Account ids are never reused (SQLite AUTOINCREMENT; PostgreSQL sequences already
    # behave this way), so the audit trail of a deleted account can never be mistaken for
    # a later one. This also holds across a demo reset.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Internal handle, used as the actor name in the audit log. Equals the email for sign-ups.
    username: Mapped[str] = mapped_column(String(254), unique=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(128))
    password_hash: Mapped[str] = mapped_column(String(255))
    # The role decides permissions. It is set at account creation and no endpoint changes it.
    role: Mapped[str] = mapped_column(String(32), index=True)
    # Assignments decide data scope and are independent of the role. For the HCP and
    # patient roles this is the single record the account may see as "self".
    hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"))
    patient_id: Mapped[str | None] = mapped_column(ForeignKey("patient.patient_id"))
    # Email verification: the account holder proved they control the address.
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # system = the fixed admin, seed = demo accounts from the generator, signup = a patient
    # who registered, invitation = a professional onboarded through an invitation.
    source: Mapped[str] = mapped_column(String(16), default="signup")
    # Kept for the account's lifetime; age and minor status are always derived from it on
    # the server (core/age.py) and it is never returned to a browser.
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    # Country of residence (ISO 3166-1 alpha-2) and, for the US, the state. Decides which
    # age-of-adulthood and privacy rules apply (core/jurisdiction.py). Nothing finer.
    country: Mapped[str | None] = mapped_column(String(2))
    region: Mapped[str | None] = mapped_column(String(3))
    # Professional verification: separate from email verification. Set only by a completed
    # invitation (or for platform-provisioned seed staff); no endpoint accepts it.
    professionally_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    professionally_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    verification_source: Mapped[str | None] = mapped_column(String(16))
    invited_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    # Bumped on password rotation. Sessions themselves live in user_session.
    token_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)


class OtpChallenge(Base):
    """A one-time code awaiting entry. Holds only a hash, and is deleted once used."""

    __tablename__ = "otp_challenge"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(16), default="signup")
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    resend_available_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PasswordReset(Base):
    """One forgot-password transaction (auth/recovery.py). The browser holds the transaction
    token and, after the code is verified, a reset authorization, each in an HttpOnly cookie;
    only their hashes are stored here, with the code's keyed hash. A transaction started for
    an address that is not eligible (unknown, an administrator, disabled, unverified) has no
    account and no code, so it can never succeed, but it behaves the same from outside.
    Times are UTC (naive, as everywhere in this schema)."""

    __tablename__ = "password_reset"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Null for a transaction that can never succeed (see above).
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"), index=True)
    transaction_hash: Mapped[str] = mapped_column(String(64), unique=True)
    code_hash: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    resend_available_at: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    authorization_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    authorization_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserSession(Base):
    """A signed-in browser. The cookie carries a random token; only its hash is stored."""

    __tablename__ = "user_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    user_agent: Mapped[str | None] = mapped_column(String(160))
    # "web" (cookie) or "mobile" (bearer token); the same lifetime and revocation either way.
    client: Mapped[str] = mapped_column(String(8), default="web", server_default="web")


class ConsentRecord(Base):
    """Append-only record of agreeing to, acknowledging or withdrawing something: which
    document or consent statement, which version, when, where the person said they live,
    and from which screen. Never updated: the current state is the latest row per kind."""

    __tablename__ = "consent_record"
    __table_args__ = (Index("ix_consent_record_user_kind", "user_id", "kind", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    kind: Mapped[str] = mapped_column(String(32))
    version: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(16))  # accepted / withdrawn
    jurisdiction: Mapped[str | None] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(16))  # signup / invitation / settings / reacceptance
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PrivacyRequest(Base):
    """A data-subject request (access, correction, erasure, ...). Handled by a person with
    privacy:manage; the requester sees its status. Submitting does not perform it."""

    __tablename__ = "privacy_request"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Empty once the requester's account was deleted; `subject_label` then names it.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"), index=True)
    subject_label: Mapped[str | None] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="submitted", index=True)
    details: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    jurisdiction: Mapped[str | None] = mapped_column(String(8))
    handled_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    respond_by: Mapped[date | None] = mapped_column(Date)
    # F8: the decision and its reason, when it was completed, and for a correction what was
    # asked, the identity check made before applying it, and the values before and after
    # (kept on the request, readable only by privacy:manage; the audit names the fields).
    decision: Mapped[str | None] = mapped_column(String(16))
    decision_reason: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    requested_changes: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    identity_method: Mapped[str | None] = mapped_column(String(64))
    identity_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    identity_verified_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    previous_values: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    applied_values: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class IdempotencyRecord(Base):
    """The answer to one create request sent with an `Idempotency-Key`, kept for a day so a
    client that retries (a phone losing signal) gets the same answer instead of a second
    record (core/idempotency.py). Scoped to the session that sent it, stored as a hash."""

    __tablename__ = "idempotency_record"
    __table_args__ = (
        UniqueConstraint("scope_hash", "key", name="uq_idempotency_record_scope_key"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope_hash: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(128))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"), index=True)
    method: Mapped[str] = mapped_column(String(8))
    path: Mapped[str] = mapped_column(String(255))
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


class RateLimitHit(Base):
    """One counted attempt for a rate limit. The key (an address, an email + address pair,
    an account) is stored only as a keyed hash. Rows older than the longest window are
    deleted as new ones arrive."""

    __tablename__ = "rate_limit_hit"
    __table_args__ = (Index("ix_rate_limit_hit_lookup", "bucket", "key_hash", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[str] = mapped_column(String(32))
    key_hash: Mapped[str] = mapped_column(String(32))
    ts: Mapped[datetime] = mapped_column(DateTime, index=True)


class Invitation(Base):
    """An invitation to join in a professional role. The role is fixed by the invitation;
    the token itself is never stored, only its hash."""

    __tablename__ = "invitation"
    # Never reused, like account ids: the audit log refers to invitations by id.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    role: Mapped[str] = mapped_column(String(32))
    invited_by_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    # An optional plain-text note from the inviter (F9), shown below the system wording,
    # escaped, never replacing it. The inviter and time are the invitation's own.
    personal_note: Mapped[str | None] = mapped_column(String(300))
    # A professional invitation to an email that already has a patient account, from an
    # inviter who may not learn that (owner decision 2026-11-08): kept refused. The inviter
    # sees the ordinary answer, no email is sent, and administrators are told until one
    # acknowledges it. The patient account is never converted or duplicated.
    account_conflict_at: Mapped[datetime | None] = mapped_column(DateTime)
    conflict_acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime)
    conflict_acknowledged_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    # The inviter's role when the invitation was sent (lineage survives later changes).
    inviter_role: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    delivery: Mapped[str] = mapped_column(String(16), default="email")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    replaced_by_id: Mapped[int | None] = mapped_column(ForeignKey("invitation.id"))
    # The pending account created when the recipient filled in the form (before the code).
    claimed_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    # Patient invitations only: the clinic record the care manager prepared for this person.
    patient_id: Mapped[str | None] = mapped_column(ForeignKey("patient.patient_id"))
    # HCP invitations only: specialties chosen by the inviter, applied at acceptance.
    specialties: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    # Patient referrals only (Master_Build rule 88): the referring HCP. A referral is never
    # bound to a patient record; it becomes a connection request the patient decides on.
    referring_hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"), index=True)


class HcpConnection(Base):
    """A patient-HCP connection, from an HCP's referral or the patient's own request: the one
    record of that relationship's lifecycle (clinical/connections.py). An accepted connection
    is mirrored in `patient_hcp` (care-team access) in the same transaction; sharing is
    decided separately, per HCP, by `provider_sharing` consent."""

    __tablename__ = "hcp_connection"
    __table_args__ = (
        # At most one open (pending or accepted) connection per patient and HCP.
        Index(
            "uq_hcp_connection_open",
            "patient_id",
            "hcp_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'accepted') AND patient_id IS NOT NULL"),
            postgresql_where=text("status IN ('pending', 'accepted') AND patient_id IS NOT NULL"),
        ),
        Index("ix_hcp_connection_patient_created", "patient_id", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Unknown until the referred person is identified (a new account is verified).
    patient_id: Mapped[str | None] = mapped_column(ForeignKey("patient.patient_id"))
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), index=True)
    source: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # Referrals: the invitation that carries the email (its latest reissue).
    invitation_id: Mapped[int | None] = mapped_column(ForeignKey("invitation.id"))
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When the patient's care manager first opened the patient after the connection was
    # accepted (2026-11-08): until then it counts on their "My patients" menu.
    care_manager_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    # A short code (never free text about the patient): why it was declined or ended.
    reason: Mapped[str | None] = mapped_column(String(32))


class RepHcp(Base):
    __tablename__ = "rep_hcp"

    rep_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), primary_key=True, index=True)


class CareManagerPatient(Base):
    __tablename__ = "care_manager_patient"

    care_manager_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    patient_id: Mapped[str] = mapped_column(
        ForeignKey("patient.patient_id"), primary_key=True, index=True
    )


# --- Patient medication and adherence ----------------------------------------


class PatientTherapy(Base):
    """A medication. Synthetic history arrives confirmed (claims); a patient's own entry
    starts as reported and counts for the engine only once a care manager confirms it."""

    __tablename__ = "patient_therapy"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    # Adherence measure; unknown for a reported medication outside the three measures.
    measure: Mapped[str | None] = mapped_column(String(32), index=True)
    drug_name: Mapped[str] = mapped_column(String(64))
    rxnorm: Mapped[str | None] = mapped_column(String(16))
    prescriber_hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"))
    start_date: Mapped[date] = mapped_column(Date)
    # Set by the care team when confirming; a patient's report may not know it.
    days_supply: Mapped[int | None] = mapped_column(Integer)
    copay: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="active")
    origin: Mapped[str] = mapped_column(String(16), default="claims", server_default="claims")
    review_status: Mapped[str] = mapped_column(
        String(16), default="confirmed", server_default="confirmed", index=True
    )
    dose_instructions: Mapped[str | None] = mapped_column(String(300))
    schedule: Mapped[str | None] = mapped_column(String(64))
    end_date: Mapped[date | None] = mapped_column(Date)
    confirmed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When the patient says they last collected a supply (their own report). The care
    # manager confirms it; it becomes a fill only then.
    reported_last_fill: Mapped[date | None] = mapped_column(Date)
    # Why the care manager did not add a reported medication (the patient reads it).
    dismissed_reason: Mapped[str | None] = mapped_column(String(300))


class MedicationFill(Base):
    __tablename__ = "medication_fill"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    therapy_id: Mapped[int] = mapped_column(ForeignKey("patient_therapy.id"), index=True)
    drug_name: Mapped[str] = mapped_column(String(64))
    fill_date: Mapped[date] = mapped_column(Date)
    days_supply: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    copay: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(16), default="claims", server_default="claims")
    # A refill the patient reported (source "patient") is their account of an event, not a
    # dispensing record: it counts towards verified adherence only once a care manager confirms
    # it, recorded here and in the audit log; the report itself is never rewritten (care audit
    # F-05).
    confirmed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)


class PatientCondition(Base):
    """A condition the patient or their care team recorded. Never inferred."""

    __tablename__ = "patient_condition"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    condition: Mapped[str] = mapped_column(String(32))
    other_text: Mapped[str | None] = mapped_column(String(120))
    origin: Mapped[str] = mapped_column(String(16))  # patient_reported / care_manager
    status: Mapped[str] = mapped_column(String(16), default="reported")
    reported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    confirmed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Why the care manager did not add a reported condition (the patient reads it).
    dismissed_reason: Mapped[str | None] = mapped_column(String(300))
    # The HCP the care manager found for this condition ("Find HCP"); routing it again is
    # refused while that HCP is on the care team.
    routed_hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"))


class CareRequest(Base):
    """Something the care manager must act on: a condition or medication to review, or a
    patient asking to consult an HCP. The care manager routes it; the patient sees its status."""

    __tablename__ = "care_request"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    type: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    reason: Mapped[str | None] = mapped_column(String(500))
    condition_id: Mapped[int | None] = mapped_column(ForeignKey("patient_condition.id"))
    therapy_id: Mapped[int | None] = mapped_column(ForeignKey("patient_therapy.id"))
    assigned_hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"))
    handled_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    resolution: Mapped[str | None] = mapped_column(String(500))
    # A follow-up is work the care team owes the patient: who owns it and by when.
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    due_date: Mapped[date | None] = mapped_column(Date)
    visible_to_patient: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # Set only through `clinical.care.set_status`: the latest routing to an HCP, that HCP's
    # answer, and the closing. They time the consultation for the patient, the HCP and the
    # care manager's insights.
    routed_at: Mapped[datetime | None] = mapped_column(DateTime)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CareNote(Base):
    """An HCP's instruction or a follow-up, recorded by the care team."""

    __tablename__ = "care_note"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"))
    kind: Mapped[str] = mapped_column(String(24))
    text: Mapped[str] = mapped_column(String(1000))
    visible_to_patient: Mapped[bool] = mapped_column(Boolean, default=True)
    # The request this instruction answers (a consultation, a follow-up), if any.
    request_id: Mapped[int | None] = mapped_column(ForeignKey("care_request.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AdherenceSnapshot(Base):
    """Per patient-therapy adherence summary as of a date. Always derived from fills."""

    __tablename__ = "adherence_snapshot"
    __table_args__ = (Index("ix_adherence_snapshot_therapy_asof", "therapy_id", "as_of_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    therapy_id: Mapped[int] = mapped_column(ForeignKey("patient_therapy.id"))
    as_of_date: Mapped[date] = mapped_column(Date)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    pdc: Mapped[float] = mapped_column(Float)
    mpr: Mapped[float] = mapped_column(Float)
    last_fill_date: Mapped[date | None] = mapped_column(Date)
    gap_days: Mapped[int] = mapped_column(Integer)
    risk_score: Mapped[float | None] = mapped_column(Float)
    risk_segment: Mapped[str | None] = mapped_column(String(16))


class Consent(Base):
    """Patient permission per channel and purpose. A hard gate, never randomized at decision."""

    __tablename__ = "consent"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    purpose: Mapped[str] = mapped_column(String(32))
    # Null channel applies to purposes that are not channel-specific (provider sharing).
    channel: Mapped[str | None] = mapped_column(String(16))
    # Provider sharing is decided per HCP (Master_Build rule 88): the HCP it applies to. A row
    # without one is the earlier "all my doctors" switch, kept as history only.
    hcp_id: Mapped[str | None] = mapped_column(ForeignKey("hcp.hcp_id"), index=True)
    granted: Mapped[bool] = mapped_column(Boolean)
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(32), default="enrollment")


# --- Content and MLR ----------------------------------------------------------


class Product(Base):
    """A product in the catalogue (BIZ-02). Promotional content names one; whether it may be
    promoted is decided per country by `product_approval` (no row: not approved). Maintained
    by Compliance. `synthetic` marks invented demo products."""

    __tablename__ = "product"

    product_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    therapy_area: Mapped[str] = mapped_column(String(64))
    indication: Mapped[str] = mapped_column(Text)
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Days an MLR approval of this product's material lasts; null: the global default (F6).
    approval_valid_days: Mapped[int | None] = mapped_column(Integer)
    # Read with the product, so the delivery gates need no query of their own.
    approvals: Mapped[list["ProductApproval"]] = relationship(lazy="selectin", viewonly=True)


class ProductApproval(Base):
    """A product's regulatory status in one country (and, later, region): approved, pending or
    not approved, with the reference it rests on. Approval in one country never implies
    another."""

    __tablename__ = "product_approval"
    __table_args__ = (
        UniqueConstraint("product_id", "country", "region", name="uq_product_approval"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("product.product_id"), index=True)
    country: Mapped[str] = mapped_column(String(8))
    region: Mapped[str | None] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    reference: Mapped[str | None] = mapped_column(String(200))
    recorded_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AttachmentBlob(Base):
    """File bytes for the POC's database attachment store (app/storage), addressed by their
    SHA-256. Business logic never reads this table: it goes through the store interface, so an
    object-storage adapter can replace it."""

    __tablename__ = "attachment_blob"

    storage_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentAttachment(Base):
    """A file attached to one content version (BIZ-02). A version's attachments change only
    while it is a draft; a new version copies the references. `sha256` is checked against the
    stored bytes on every read, so approved material can be shown to be unchanged."""

    __tablename__ = "content_attachment"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    content_id: Mapped[str] = mapped_column(ForeignKey("content.content_id"), index=True)
    file_name: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(64))
    # "material" (what HCPs may open with approved content) or "evidence" (supports claims;
    # internal to the author and MLR). Claims name the files supporting them (BIZ-06).
    kind: Mapped[str] = mapped_column(String(16), default="material", server_default="material")
    uploaded_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CareClearance(Base):
    """The hospital's clinical, legal and governance clearance of a patient-content version for
    one place (BIZ-11). Separate from MLR approval: patient content is distributed only where a
    clearance covers the patient's country or region. Recorded on the hospital's behalf, with
    the approving body and its reference; a clearance is revoked, never edited."""

    __tablename__ = "care_clearance"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    content_id: Mapped[str] = mapped_column(ForeignKey("content.content_id"), index=True)
    country: Mapped[str] = mapped_column(String(8))
    region: Mapped[str | None] = mapped_column(String(8))
    decision: Mapped[str] = mapped_column(String(16))
    authority: Mapped[str] = mapped_column(String(200))
    reference: Mapped[str | None] = mapped_column(String(200))
    recorded_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))


class Territory(Base):
    """A sales territory: a country, or a region of one (BIZ-11). `territory_id` is the place's
    code ("US-CA", "IN-MH", or "US" for a whole country)."""

    __tablename__ = "territory"

    territory_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    country: Mapped[str] = mapped_column(String(8))
    region: Mapped[str | None] = mapped_column(String(8))
    name: Mapped[str | None] = mapped_column(String(120))


class RepTerritory(Base):
    """A representative covers a territory. HCP ownership stays in `rep_hcp`."""

    __tablename__ = "rep_territory"

    rep_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    territory_id: Mapped[str] = mapped_column(
        ForeignKey("territory.territory_id"), primary_key=True
    )


class CrossTerritoryRequest(Base):
    """A request for a representative from outside an HCP's territory to engage them (BIZ-11):
    raised by the HCP (naming a territory) or by the representative (with a reason), decided
    by an administrator. Approval lets that one representative propose approved content and
    book meetings for that HCP until `expires_at`; it never changes who owns the HCP, and every
    content, product, jurisdiction and contact gate still applies."""

    __tablename__ = "cross_territory_request"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), index=True)
    territory_id: Mapped[str] = mapped_column(ForeignKey("territory.territory_id"))
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    rep_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"), index=True)
    reason: Mapped[str] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(String(1000))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    owner_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Content(Base):
    __tablename__ = "content"

    content_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    audience: Mapped[str] = mapped_column(String(16), index=True)
    action_type: Mapped[str] = mapped_column(String(32))
    topic: Mapped[str] = mapped_column(String(64))
    measure: Mapped[str | None] = mapped_column(String(32))
    specialty: Mapped[str | None] = mapped_column(String(64))
    channels: Mapped[list[str]] = mapped_column(JSON)
    mlr_status: Mapped[str] = mapped_column(String(20), index=True)
    effective_date: Mapped[date | None] = mapped_column(Date)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    # Days this version's approval lasts, set by MLR before deciding; null: the product's
    # or the global default (F6). `approval_policy` records what was applied at approval:
    # {"days": n, "source": "content" | "product" | "default"}.
    approval_valid_days: Mapped[int | None] = mapped_column(Integer)
    approval_policy: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    # One row per version: `content_id` names a version everywhere (recommendations,
    # interactions, reviews). Versions of the same material share `lineage_id`.
    lineage_id: Mapped[str | None] = mapped_column(String(16), index=True)
    previous_id: Mapped[str | None] = mapped_column(String(16))
    # "library" = the built-in synthetic library, "submitted" = proposed by a representative.
    origin: Mapped[str] = mapped_column(String(16), default="library", server_default="library")
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    # What the reviewer assesses: claims with their support, indication, safety, labelling
    # and where the material may be used (country codes; null = not restricted).
    claims: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON(none_as_null=True))
    indication: Mapped[str | None] = mapped_column(Text)
    safety_info: Mapped[str | None] = mapped_column(Text)
    labelling_note: Mapped[str | None] = mapped_column(Text)
    jurisdictions: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    review_owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    approved_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    withdrawn_reason: Mapped[str | None] = mapped_column(Text)
    # The product or medicine the material is about (free text in the POC).
    product: Mapped[str | None] = mapped_column(String(120))
    # Content governance (BIZ-12): the accounts that wrote this version (four-eyes: none of
    # them approves it), and, for a new version, how it differs from the one it revises:
    # "possibly_minor" (wording or formatting only, flagged for a light MLR confirmation) or
    # "material" (full review), with the fields that changed.
    editor_user_ids: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True))
    # BIZ-02: promotional (names a catalogue product, promotable only where that product is
    # approved) or educational (never names a product).
    classification: Mapped[str] = mapped_column(
        String(16), default="educational", server_default="educational"
    )
    product_id: Mapped[str | None] = mapped_column(ForeignKey("product.product_id"), index=True)
    product_ref: Mapped["Product | None"] = relationship(lazy="selectin", viewonly=True)
    care_clearances: Mapped[list["CareClearance"]] = relationship(lazy="selectin", viewonly=True)
    # MLR review context (BIZ-06): internal to the author and MLR, never shown to an HCP or to
    # other representatives. Target specialty is `specialty`, or every specialty when
    # `target_all_specialties` (a deliberate choice).
    purpose: Mapped[str | None] = mapped_column(Text)
    intended_audience: Mapped[str | None] = mapped_column(String(500))
    estimated_reach: Mapped[int | None] = mapped_column(Integer)
    target_all_specialties: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    revision_kind: Mapped[str | None] = mapped_column(String(16))
    changed_fields: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))


class Specialty(Base):
    """The HCP specialty catalogue, managed by an administrator (F5). Codes are stable (the
    synthetic data uses NUCC names); a specialty is deactivated, never deleted, so history keeps
    its meaning."""

    __tablename__ = "specialty"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Plain account ids, no foreign key: the catalogue outlives a demo rebuild of accounts.
    created_by_user_id: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_by_user_id: Mapped[int | None] = mapped_column(Integer)


class MlrQualification(Base):
    """A Compliance reviewer's qualification to sign off one MLR discipline (medical, legal or
    regulatory). An assignment recorded by an administrator (`mlr:qualification:manage`); it
    never changes the account's role. Revoked rows are kept as history."""

    __tablename__ = "mlr_qualification"
    __table_args__ = (UniqueConstraint("user_id", "discipline"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), index=True)
    discipline: Mapped[str] = mapped_column(String(16))
    granted_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    granted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))


class ContentSignoff(Base):
    """One discipline's sign-off on one submitted version (Master_Build rule 78). Three different
    qualified reviewers, none of them an editor of the version, sign medical, legal and
    regulatory; the third approves the version. A decision on the version (changes requested,
    rejected) voids the open sign-offs; a resubmission starts again."""

    __tablename__ = "content_signoff"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    content_id: Mapped[str] = mapped_column(ForeignKey("content.content_id"), index=True)
    content_version: Mapped[int] = mapped_column(Integer)
    discipline: Mapped[str] = mapped_column(String(16))
    reviewer_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    note: Mapped[str | None] = mapped_column(Text)
    signed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime)


class ContentReview(Base):
    """One MLR decision on one content version."""

    __tablename__ = "content_review"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    content_id: Mapped[str] = mapped_column(ForeignKey("content.content_id"), index=True)
    content_version: Mapped[int | None] = mapped_column(Integer)
    reviewer_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    decision: Mapped[str] = mapped_column(String(20))
    previous_status: Mapped[str | None] = mapped_column(String(20))
    resulting_status: Mapped[str | None] = mapped_column(String(20))
    # Medical, legal and regulatory perspectives: {"verdict": "ok" | "concern", "note": str}.
    medical: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    legal: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    regulatory: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    # `feedback` is what the representative reads; `comment` stays internal to Compliance.
    feedback: Mapped[str | None] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    # The attachment set the decision covered: [{id, file_name, sha256}] (BIZ-02).
    attachments: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON(none_as_null=True))
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # When the content's author first saw this decision (drives their menu count).
    seen_by_author_at: Mapped[datetime | None] = mapped_column(DateTime)


class ContentMessage(Base):
    """The conversation attached to a piece of content: representative and reviewers about a
    version, or an HCP's question about material delivered to them (then `hcp_id` is set
    and only that HCP, the reviewers and the sending representative take part)."""

    __tablename__ = "content_message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lineage_id: Mapped[str] = mapped_column(String(16), index=True)
    content_id: Mapped[str] = mapped_column(ForeignKey("content.content_id"), index=True)
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    author_role: Mapped[str] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(Text)
    hcp_id: Mapped[str | None] = mapped_column(String(16), index=True)
    interaction_id: Mapped[int | None] = mapped_column(ForeignKey("interaction.id"))
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentMessageRead(Base):
    __tablename__ = "content_message_read"

    message_id: Mapped[int] = mapped_column(ForeignKey("content_message.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --- Recommendations ----------------------------------------------------------


class EngineCycle(Base):
    __tablename__ = "engine_cycle"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of_date: Mapped[date] = mapped_column(Date)
    started_ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_ts: Mapped[datetime | None] = mapped_column(DateTime)
    stats: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class Nba(Base):
    __tablename__ = "nba"
    __table_args__ = (Index("ix_nba_target", "target_type", "target_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_id: Mapped[int] = mapped_column(ForeignKey("engine_cycle.id"), index=True)
    target_type: Mapped[str] = mapped_column(String(8))
    target_id: Mapped[str] = mapped_column(String(16))
    therapy_id: Mapped[int | None] = mapped_column(ForeignKey("patient_therapy.id"))
    action: Mapped[str] = mapped_column(String(32))
    channel: Mapped[str] = mapped_column(String(16))
    scheduled_for: Mapped[date] = mapped_column(Date)
    timing_note: Mapped[str | None] = mapped_column(String(200))
    rationale: Mapped[str] = mapped_column(Text)
    # Short reviewer-facing version from the drafting layer; rationale stays authoritative.
    rationale_summary: Mapped[str | None] = mapped_column(Text)
    reason_codes: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    content_id: Mapped[str | None] = mapped_column(ForeignKey("content.content_id"))
    # score ranks options for one target; priority ranks targets in the work queue.
    score: Mapped[float] = mapped_column(Float)
    priority: Mapped[float] = mapped_column(Float, default=0.0)
    predicted: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    # A higher-scoring option that a compliance or consent gate held back, if any.
    withheld: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    status: Mapped[str] = mapped_column(String(24), index=True)
    block_reason: Mapped[str | None] = mapped_column(Text)
    as_of_date: Mapped[date] = mapped_column(Date)
    created_ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reviewed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    reviewed_ts: Mapped[datetime | None] = mapped_column(DateTime)
    # When the care team looked at a real patient's response to what was sent; until then
    # the response counts as work in the care manager's menu.
    response_reviewed_ts: Mapped[datetime | None] = mapped_column(DateTime)
    # "engine" = a cycle chose it; "rep" = a representative proposed it from HCP 360 (same gates).
    origin: Mapped[str] = mapped_column(String(12), default="engine", server_default="engine")


class NbaCandidate(Base):
    """Every action considered for a target in a cycle, including losers and gated ones."""

    __tablename__ = "nba_candidate"
    __table_args__ = (Index("ix_nba_candidate_target", "cycle_id", "target_type", "target_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_id: Mapped[int] = mapped_column(ForeignKey("engine_cycle.id"))
    nba_id: Mapped[int | None] = mapped_column(ForeignKey("nba.id"), index=True)
    target_type: Mapped[str] = mapped_column(String(8))
    target_id: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(32))
    channel: Mapped[str] = mapped_column(String(16))
    content_id: Mapped[str | None] = mapped_column(ForeignKey("content.content_id"))
    eligible: Mapped[bool] = mapped_column(Boolean)
    gate_failures: Mapped[list[str]] = mapped_column(JSON, default=list)
    score: Mapped[float | None] = mapped_column(Float)
    rank: Mapped[int | None] = mapped_column(Integer)


class MessageDraft(Base):
    __tablename__ = "message_draft"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nba_id: Mapped[int] = mapped_column(ForeignKey("nba.id"), index=True)
    variant_no: Mapped[int] = mapped_column(Integer)
    subject: Mapped[str | None] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(64))
    is_selected: Mapped[bool] = mapped_column(Boolean, default=False)
    edited_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))


# --- Engagement ---------------------------------------------------------------


class Interaction(Base):
    """Every touch and how it landed. Stands in for CRM activity history."""

    __tablename__ = "interaction"
    __table_args__ = (Index("ix_interaction_target", "target_type", "target_id", "int_ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_type: Mapped[str] = mapped_column(String(8))
    target_id: Mapped[str] = mapped_column(String(16))
    channel: Mapped[str] = mapped_column(String(16))
    int_ts: Mapped[datetime] = mapped_column(DateTime)
    type: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(16))
    outcome_ts: Mapped[datetime | None] = mapped_column(DateTime)
    content_id: Mapped[str | None] = mapped_column(ForeignKey("content.content_id"), index=True)
    # Patient outreach only: the therapy the touch was about.
    therapy_id: Mapped[int | None] = mapped_column(ForeignKey("patient_therapy.id"))
    nba_id: Mapped[int | None] = mapped_column(ForeignKey("nba.id"), index=True)
    # "history" = seeded baseline outreach, "nba" = sent through the engine.
    source: Mapped[str] = mapped_column(String(16), default="history")
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    # The exact wording delivered (engine sends): ties the delivery to the approved version.
    draft_id: Mapped[int | None] = mapped_column(ForeignKey("message_draft.id"))
    # What the HCP said about it (interested, request a meeting, need evidence, ...), and the
    # representative's richer reading of a visit or call, with a short note.
    intent: Mapped[str | None] = mapped_column(String(24))
    outcome_reason: Mapped[str | None] = mapped_column(String(24))
    note: Mapped[str | None] = mapped_column(String(500))


class HcpTask(Base):
    """Commercial work a representative owes an HCP: the HCP's own request, a follow-up or a
    meeting. Visible to every representative currently assigned to the HCP; `owner_user_id`
    is the one responsible and follows the assignment."""

    __tablename__ = "hcp_task"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hcp_id: Mapped[str] = mapped_column(ForeignKey("hcp.hcp_id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    intent: Mapped[str | None] = mapped_column(String(24))
    reason: Mapped[str | None] = mapped_column(String(500))
    note: Mapped[str | None] = mapped_column(String(500))
    content_id: Mapped[str | None] = mapped_column(ForeignKey("content.content_id"))
    interaction_id: Mapped[int | None] = mapped_column(ForeignKey("interaction.id"))
    nba_id: Mapped[int | None] = mapped_column(ForeignKey("nba.id"))
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"), index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    created_by_role: Mapped[str | None] = mapped_column(String(32))
    due_date: Mapped[date | None] = mapped_column(Date)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime)
    timezone: Mapped[str | None] = mapped_column(String(64))
    mode: Mapped[str | None] = mapped_column(String(16))
    # A meeting's length in minutes (BIZ-01, 2026-11-08); null on meetings booked before it
    # (read as the default, 30).
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    # The HCP request this meeting or follow-up answered (BIZ-09, 2026-11-08): the measures read
    # this link instead of matching by recommendation.
    answers_task_id: Mapped[int | None] = mapped_column(ForeignKey("hcp_task.id"))
    requested_by_hcp: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # A meeting: the HCP's answer ("accepted", "declined"; None while waiting), reset when the
    # representative moves it, and the HCP's optional note (BIZ-01).
    hcp_response: Mapped[str | None] = mapped_column(String(16))
    hcp_responded_at: Mapped[datetime | None] = mapped_column(DateTime)
    hcp_response_note: Mapped[str | None] = mapped_column(String(500))
    # A meeting's approved pitch: the content version the representative will present, whose
    # materials the HCP can open while it stays usable for them (BIZ-02).
    pitch_content_id: Mapped[str | None] = mapped_column(ForeignKey("content.content_id"))
    outcome: Mapped[str | None] = mapped_column(String(16))
    outcome_reason: Mapped[str | None] = mapped_column(String(24))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CarePlan(Base):
    """A patient's health goal plan, set by their care manager: the daily check-in quota and
    whether the daily "took my medicines" confirmation is part of it. The measurements it
    tracks are `care_plan_measure` rows. Clinical targets are the care team's, never the
    patient's own."""

    __tablename__ = "care_plan"

    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), primary_key=True)
    checkin_quota: Mapped[int] = mapped_column(Integer, default=1)
    medication_check: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CarePlanMeasure(Base):
    """One measurement a patient's plan tracks (a key of the catalogue in
    `clinical.measures`), with optional target ranges per component, for example
    {"systolic": {"low": 90, "high": 130}}. No target means readings are shown without a band."""

    __tablename__ = "care_plan_measure"
    __table_args__ = (UniqueConstraint("patient_id", "measure", name="uq_care_plan_measure"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    measure: Mapped[str] = mapped_column(String(32))
    targets: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class HealthReading(Base):
    """A measurement the patient recorded: one value per component of the measure (a blood
    pressure has systolic and diastolic), in the catalogue's unit."""

    __tablename__ = "health_reading"
    __table_args__ = (Index("ix_health_reading_patient_taken", "patient_id", "taken_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"))
    measure: Mapped[str] = mapped_column(String(32))
    # In the type's canonical unit, computed once from what was entered (F3).
    values: Mapped[dict[str, Any]] = mapped_column(JSON)
    taken_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # What the patient entered and in which unit, and the validated rule used (F3). Readings
    # from before units existed were entered in the canonical unit.
    unit: Mapped[str | None] = mapped_column(String(16))
    original_values: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    conversion: Mapped[str | None] = mapped_column(String(48))


class MeasureType(Base):
    """A Health Plan measurement type (F3), managed by an administrator. The code is stable
    and never deleted; `components` hold the recordable range in `canonical_unit`; `units`
    are the units a reading may be entered in (others than canonical only through a
    validated rule in `clinical.units`)."""

    __tablename__ = "measure_type"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(String(500))
    category: Mapped[str] = mapped_column(String(32), default="general")
    components: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    canonical_unit: Mapped[str] = mapped_column(String(16))
    units: Mapped[list[str]] = mapped_column(JSON)
    default_unit: Mapped[str] = mapped_column(String(16))
    input_type: Mapped[str] = mapped_column(String(16), default="numeric")
    precision: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Plain ids (no foreign key), so a demo rebuild can keep the catalogue.
    updated_by_user_id: Mapped[int | None] = mapped_column(Integer)


class CheckinReminder(Base):
    """A reminder about a missed check-in (F3): one attempt per row. `status` is the in-app
    reminder's (pending, sent, failed, cancelled); `email_status` the email's, as it really
    went (sent, failed, not_consented, no_address, not_configured)."""

    __tablename__ = "checkin_reminder"
    __table_args__ = (
        UniqueConstraint("patient_id", "missed_day", "attempt", name="uq_checkin_reminder"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    missed_day: Mapped[date] = mapped_column(Date)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    email_status: Mapped[str | None] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32))
    scheduled_for: Mapped[datetime] = mapped_column(DateTime)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ProcessingRestriction(Base):
    """Restriction of processing of a patient's data (F8; owner decision 2026-11-07). While
    active the record is kept and the care team may read it; the engine, outreach,
    reminders, AI, analytics, learning and exports leave it out; audit and retention go on.
    Only an administrator with privacy:manage starts or lifts it."""

    __tablename__ = "processing_restriction"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    request_id: Mapped[int | None] = mapped_column(ForeignKey("privacy_request.id"))
    reason: Mapped[str] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    lifted_at: Mapped[datetime | None] = mapped_column(DateTime)
    lifted_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    lift_reason: Mapped[str | None] = mapped_column(String(500))


class CheckIn(Base):
    """One plan item the patient completed on a day: a tracked measurement or the medicines
    confirmation. At most one per item per day, so logging the same thing twice never
    counts twice toward the quota."""

    __tablename__ = "checkin"
    __table_args__ = (UniqueConstraint("patient_id", "day", "item", name="uq_checkin_item_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    day: Mapped[date] = mapped_column(Date)
    item: Mapped[str] = mapped_column(String(32))
    reading_id: Mapped[int | None] = mapped_column(ForeignKey("health_reading.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CoinLedger(Base):
    """A check-in coin: one per day on which the patient completed the plan's quota. The
    unique day makes a second award for the same day impossible, whatever the caller does."""

    __tablename__ = "coin_ledger"
    __table_args__ = (UniqueConstraint("patient_id", "day", name="uq_coin_patient_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), index=True)
    day: Mapped[date] = mapped_column(Date)
    amount: Mapped[int] = mapped_column(Integer, default=1)
    reason: Mapped[str] = mapped_column(String(32), default="daily_quota")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LeaderboardProfile(Base):
    """A patient's opt-in to the monthly check-in board, under a random healthcare-themed
    alias. Private by default: no row, or opted_in false, means the patient is not listed."""

    __tablename__ = "leaderboard_profile"

    patient_id: Mapped[str] = mapped_column(ForeignKey("patient.patient_id"), primary_key=True)
    alias: Mapped[str] = mapped_column(String(48), unique=True)
    opted_in: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class FeatureSnapshot(Base):
    """Engagement features per target as of a date. Feeds scoring and the 360 profile view."""

    __tablename__ = "feature_snapshot"

    target_type: Mapped[str] = mapped_column(String(8), primary_key=True)
    target_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    as_of_date: Mapped[date] = mapped_column(Date, primary_key=True)
    features: Mapped[dict[str, Any]] = mapped_column(JSON)


# --- Governance ---------------------------------------------------------------


class AuditLog(Base):
    """Append-only. Rows are never updated or deleted by application code."""

    __tablename__ = "audit_log"
    # Audit lookups filter by action and by the record concerned.
    __table_args__ = (Index("ix_audit_log_entity", "entity_type", "entity_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    nba_id: Mapped[int | None] = mapped_column(ForeignKey("nba.id"), index=True)
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(48), index=True)
    actor: Mapped[str] = mapped_column(String(64))
    # The account that acted, when an account did: the durable identity (an email can be
    # registered again after an account is deleted). No foreign key, so history survives.
    actor_user_id: Mapped[int | None] = mapped_column(Integer, index=True)
    actor_role: Mapped[str] = mapped_column(String(32))
    compliance_ok: Mapped[bool | None] = mapped_column(Boolean)
    consent_ok: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class HistoryArchive(Base):
    """Protected history carried across a demo rebuild (audit FULL_AUDIT_v1, P1-02).

    Before synthetic demo data is replaced, every audit, AI generation and job row is copied here
    unchanged (all columns, original id, as JSON) under one reset id. Rows are only ever
    inserted: application code never updates or deletes them, and on PostgreSQL a trigger
    refuses UPDATE, DELETE and TRUNCATE (app/core/history_guard.py). No foreign key, so the
    copy outlives the records it mentions.
    """

    __tablename__ = "history_archive"
    __table_args__ = (Index("ix_history_archive_source", "table_name", "original_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reset_id: Mapped[str] = mapped_column(String(32), index=True)
    archived_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    table_name: Mapped[str] = mapped_column(String(32))
    original_id: Mapped[int] = mapped_column(Integer)
    row: Mapped[dict[str, Any]] = mapped_column(JSON)


class ModelVersion(Base):
    __tablename__ = "model_version"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    algorithm: Mapped[str] = mapped_column(String(64))
    trained_ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    as_of_date: Mapped[date] = mapped_column(Date)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON)
    features: Mapped[list[str]] = mapped_column(JSON)
    artifact_path: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class EngineConfig(Base):
    """Tunable settings (weights, frequency caps, thresholds, demo clock) as key/value JSON."""

    __tablename__ = "engine_config"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class InstitutionSetting(Base):
    """How this deployment's institutional customer uses the platform (BIZ-03, owner decisions
    2026-10-31): which domains are enabled (care, pharma) and whether data may cross between
    them. One institution per deployment for the POC; a future tenant key would join `key`.
    Every change carries the administrator's reason and is audited (core/institution.py)."""

    __tablename__ = "institution_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(String(500))
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    updated_ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Job(Base):
    """Long-running engine work run by the worker (app/jobs.py), never inside a web request.

    `lock_key` is "engine" while the job is queued or running and NULL afterwards; it is
    unique, so at most one engine operation can be waiting or in progress at a time (NULLs do
    not collide in SQLite or PostgreSQL). `result` holds only counts and ids; `error` a short
    sanitised summary, never a stack trace or record contents."""

    __tablename__ = "job"
    __table_args__ = (
        UniqueConstraint("lock_key", name="uq_job_lock_key"),
        Index("ix_job_status_requested", "status", "requested_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    params: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    lock_key: Mapped[str | None] = mapped_column(String(32))
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[str | None] = mapped_column(String(120))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    error: Mapped[str | None] = mapped_column(String(300))


class AiGeneration(Base):
    """One AI generation attempt (app/ai/orchestrator.py), linked to its job and audit rows.

    Holds versions, provider and model, the context fingerprint (to recognise a stale result),
    minimised provenance (context item ids and record pointers, no text), gate outcome codes,
    timings and, only when every check passed, the reader-facing result. Never a prompt, a
    note, or model text that failed a check. Deleted with the patient; older rows beyond
    `ai_keep_generations` per subject are pruned (audit rows stay)."""

    __tablename__ = "ai_generation"
    __table_args__ = (
        Index("ix_ai_generation_subject", "operation", "subject_type", "subject_id", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation: Mapped[str] = mapped_column(String(48))
    operation_version: Mapped[str] = mapped_column(String(16))
    prompt_version: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(16))
    subject_type: Mapped[str] = mapped_column(String(16))
    subject_id: Mapped[str] = mapped_column(String(32))
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("job.id"))
    status: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(64))
    model_digest: Mapped[str | None] = mapped_column(String(16))
    context_fingerprint: Mapped[str | None] = mapped_column(String(64))
    provenance: Mapped[list[Any] | None] = mapped_column(JSON(none_as_null=True))
    gate_reasons: Mapped[list[Any] | None] = mapped_column(JSON(none_as_null=True))
    failure: Mapped[str | None] = mapped_column(String(32))
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)


class SummarySnapshot(Base):
    """A summary computed once after a successful cycle and read many times (HCP panel
    figures, learning tables, the dashboard's like-for-like comparison). Valid only for its
    own cycle and calculation version; readers fall back to computing live otherwise
    (analytics/snapshots.py). Holds aggregates only, never a patient."""

    __tablename__ = "summary_snapshot"
    __table_args__ = (
        UniqueConstraint("kind", "scope_key", "cycle_id", name="uq_summary_snapshot_scope"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    scope_key: Mapped[str] = mapped_column(String(64))
    cycle_id: Mapped[int] = mapped_column(ForeignKey("engine_cycle.id"), index=True)
    calc_version: Mapped[int] = mapped_column(Integer)
    # What the figures depend on besides the cycle (for example the latest aggregate-consent
    # change), so a change since publication sends readers back to live figures.
    source_mark: Mapped[str | None] = mapped_column(String(64))
    as_of: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    payload: Mapped[Any] = mapped_column(JSON)


class SimLatent(Base):
    """Hidden ground-truth traits used only by the data generator and outcome simulator.

    The engine, features and models must never read this table: it stands in for
    real-world behaviour that a production system could only observe through outcomes.
    """

    __tablename__ = "sim_latent"

    target_type: Mapped[str] = mapped_column(String(8), primary_key=True)
    target_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    traits: Mapped[dict[str, Any]] = mapped_column(JSON)


# --- Forward simulation (F10) -------------------------------------------------------------


class SimulationRun(Base):
    """One projection an administrator requested (app/simulation). Holds what is needed to
    reproduce it (seeds, snapshot digest, engine, configuration and assumptions versions) and
    its lifecycle; never a patient, an HCP or any record of one. Kept until an administrator
    deletes it."""

    __tablename__ = "simulation_run"
    __table_args__ = (Index("ix_simulation_run_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("job.id"), index=True)
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # queued, running, succeeded, failed, interrupted, cancelled
    status: Mapped[str] = mapped_column(String(16), default="queued")
    horizon_days: Mapped[int] = mapped_column(Integer)
    seeds: Mapped[list[int]] = mapped_column(JSON)
    start_date: Mapped[date | None] = mapped_column(Date)
    snapshot_digest: Mapped[str | None] = mapped_column(String(64))
    snapshot_rows: Mapped[int | None] = mapped_column(Integer)
    engine_version: Mapped[str] = mapped_column(String(32))
    config_version: Mapped[str | None] = mapped_column(String(64))
    assumptions_version: Mapped[str] = mapped_column(String(16))
    assumptions: Mapped[dict[str, Any]] = mapped_column(JSON)
    scenario_count: Mapped[int] = mapped_column(Integer, default=1)
    estimated_seconds: Mapped[int | None] = mapped_column(Integer)
    runtime_seconds: Mapped[float | None] = mapped_column(Float)
    timings: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    progress: Mapped[str | None] = mapped_column(String(120))
    error: Mapped[str | None] = mapped_column(String(300))
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    retention_reminders: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_retention_reminder_at: Mapped[datetime | None] = mapped_column(DateTime)
    retention_acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime)


class SimulationScenario(Base):
    """One scenario of a run: the baseline (current settings) or an alternative, with every
    override it applies to the sandbox only, and its staffing and capacity assumptions."""

    __tablename__ = "simulation_scenario"
    __table_args__ = (UniqueConstraint("run_id", "position", name="uq_simulation_scenario_pos"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("simulation_run.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(32))
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    overrides: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    staffing: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class SimulationMetric(Base):
    """One aggregate number for one scenario, seed and simulated day. Never a person.
    `classification`: observed (what the software did in the sandbox) or simulated (follows
    from invented behaviour and stated assumptions)."""

    __tablename__ = "simulation_metric"
    __table_args__ = (
        UniqueConstraint("scenario_id", "seed", "day", "metric", name="uq_simulation_metric"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_id: Mapped[int] = mapped_column(ForeignKey("simulation_scenario.id"), index=True)
    seed: Mapped[int] = mapped_column(Integer)
    day: Mapped[int] = mapped_column(Integer)
    metric: Mapped[str] = mapped_column(String(48))
    value: Mapped[float] = mapped_column(Float)
    classification: Mapped[str] = mapped_column(String(12))


class SimulationSummary(Base):
    """End-of-horizon figures for one scenario and metric across seeds: mean, the observed
    minimum and maximum (never a confidence interval), and the difference from the baseline
    with a "no clear difference" flag when it is within the seeds' observed variation."""

    __tablename__ = "simulation_summary"
    __table_args__ = (UniqueConstraint("scenario_id", "metric", name="uq_simulation_summary"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_id: Mapped[int] = mapped_column(ForeignKey("simulation_scenario.id"), index=True)
    metric: Mapped[str] = mapped_column(String(48))
    classification: Mapped[str] = mapped_column(String(12))
    mean: Mapped[float] = mapped_column(Float)
    observed_min: Mapped[float] = mapped_column(Float)
    observed_max: Mapped[float] = mapped_column(Float)
    baseline_delta: Mapped[float | None] = mapped_column(Float)
    no_clear_difference: Mapped[bool | None] = mapped_column(Boolean)


class MatchDecision(Base):
    """A data steward's decision on one upstream record that the matching rules did not merge
    (2026-11-08): accepted onto one candidate profile, or rejected. Laid over the computed
    matches; profiles themselves are never edited, created or merged. One decision per record;
    reopening removes it. Audited."""

    __tablename__ = "match_decision"
    __table_args__ = (
        UniqueConstraint("domain", "source", "source_key", name="uq_match_decision_record"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    domain: Mapped[str] = mapped_column(String(8))  # hcp | patient
    source: Mapped[str] = mapped_column(String(16))
    source_key: Mapped[str] = mapped_column(String(32))
    decision: Mapped[str] = mapped_column(String(16))  # accepted | rejected
    target_id: Mapped[str | None] = mapped_column(String(16))
    decided_by_user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrendPoint(Base):
    """One stored figure per day for the long-term trend (2026-11-08): a quality measure's
    rate, or the overall response or refill rate by audience and source. Written after each
    successful cycle (the day's last cycle wins); aggregates only, never a patient. Kept 24
    months (worker `_trend_retention`)."""

    __tablename__ = "trend_point"
    __table_args__ = (UniqueConstraint("kind", "key", "as_of", name="uq_trend_point_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # measure | learning
    key: Mapped[str] = mapped_column(String(64))
    as_of: Mapped[date] = mapped_column(Date, index=True)
    cycle_id: Mapped[int | None] = mapped_column(ForeignKey("engine_cycle.id", ondelete="SET NULL"))
    rate: Mapped[float | None] = mapped_column(Float)
    n: Mapped[int] = mapped_column(Integer)
    suppressed: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
