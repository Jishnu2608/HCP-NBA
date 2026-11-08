"""The sandbox of a forward simulation (F10): a copy of the synthetic world only.

Every table is classified exactly once (`COPY_FULL`, `BY_PATIENT`, `BY_HCP`, `BY_TARGET`,
`BY_BOTH`, `BY_NBA` or `EXCLUDED`); a test fails if a new table is left unclassified, so
nothing enters a sandbox by default.

- **Synthetic only:** patient rows are copied only for `patient.origin == "synthetic"` and HCP
  rows only for `hcp.origin == "synthetic"`, filtered in the source query itself. Registered
  and clinic patients, invited HCPs and everything that belongs to them never leave the
  application database.
- **No accounts:** no user, session, credential, invitation, OTP or consent-record row is
  copied. Rows that name a staff member keep only the numeric id, which points to nothing in
  the sandbox (foreign keys are not enforced there for that reason).
- **No history or free text:** audit, history archive, AI telemetry, jobs, privacy requests,
  messages, notes, tasks and care requests stay out.

**People in the sandbox (phase 3):** the only identities are stand-ins the existing code needs.
Reviewer slots (`cm_1..n`, `rep_1..n` style, one per eligible active member of staff of each
reviewing role: active, verified, holding the review permission) carry today's ownership of
patients and HCPs, mapped by slot; ownership by anyone not eligible is dropped, so that work is
unowned. Synthetic patients who have an active account get a stub account so the real reminder
policy can reach them. Only counts and the synthetic patient ids already in the sandbox are
read from the application's accounts; no name, email, credential or real id enters a sandbox.

The sandbox is an in-memory SQLite database with its own engine, built from the models'
metadata. `Snapshot.clone()` gives each seed an identical fresh copy (SQLite backup), so the
application database is read once per run.
"""

import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy import and_, create_engine, delete, event, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.core.db import Base
from app.dbcopy import table_digest
from app.models import CareManagerPatient, RepHcp, User
from app.models.enums import AccountStatus, PatientOrigin, Role, TargetType

SYNTHETIC = PatientOrigin.SYNTHETIC.value
BATCH = 2000
# Sandbox stand-in accounts get ids far from any real one, so nothing reads as a real account.
SLOT_BASE = 9_000_000
OWNERSHIP = {Role.CARE_MANAGER.value: (CareManagerPatient, "care_manager_user_id"),
             Role.MEDICAL_REP.value: (RepHcp, "rep_user_id")}  # fmt: skip

# Reference data, catalogues, approved content and engine state: no person in them.
COPY_FULL = {
    "engine_config", "engine_cycle", "model_version", "measure_type", "specialty", "territory",
    "product", "product_approval", "institution_setting", "content", "care_clearance",
}  # fmt: skip
# Rows of synthetic patients only.
BY_PATIENT = {
    "patient", "patient_therapy", "medication_fill", "adherence_snapshot", "patient_condition",
    "care_plan", "care_plan_measure", "health_reading", "checkin", "checkin_reminder",
    "processing_restriction", "care_manager_patient",
}  # fmt: skip
# Rows of synthetic HCPs only.
BY_HCP = {"hcp", "hcp_specialty", "hcp_contact_preference", "rep_hcp"}
# Rows about a synthetic patient or HCP (target_type, target_id).
BY_TARGET = {"sim_latent", "feature_snapshot", "nba", "nba_candidate", "interaction"}
# Rows linking a patient and an HCP: every named side must be synthetic.
BY_BOTH = {"consent", "patient_hcp"}
# Drafts of copied recommendations.
BY_NBA = {"message_draft"}
EXCLUDED = {
    # Accounts, credentials and sessions.
    "user", "user_session", "otp_challenge", "password_reset", "idempotency_record",
    "consent_record", "mlr_qualification", "invitation", "rate_limit_hit",
    # History, telemetry, operations.
    "audit_log", "history_archive", "ai_generation", "job", "summary_snapshot", "trend_point",
    # Data steward decisions on upstream records (identity resolution, not engine input).
    "match_decision",
    # Personal requests, messages, notes, tasks and free text.
    "privacy_request", "care_request", "care_note", "content_message", "content_message_read",
    "hcp_task", "hcp_connection", "cross_territory_request", "specialty_change_request",
    "leaderboard_profile", "coin_ledger",
    # Content review trail and files (approval state is on the content row itself).
    "content_review", "content_signoff", "content_attachment", "attachment_blob",
    # Number issuers for real people's ids.
    "patient_number", "hcp_number",
    # Staff territory assignments (staffing is modelled separately, phase 3).
    "rep_territory",
    # Projection results themselves.
    "simulation_run", "simulation_scenario", "simulation_metric", "simulation_summary",
}  # fmt: skip

CLASSIFIED = COPY_FULL | BY_PATIENT | BY_HCP | BY_TARGET | BY_BOTH | BY_NBA | EXCLUDED


def unclassified() -> list[str]:
    return sorted(t.name for t in Base.metadata.sorted_tables if t.name not in CLASSIFIED)


def _filter(table, tables):
    """The WHERE clause that keeps only synthetic rows of `table` (None: every row)."""
    patients = select(tables["patient"].c.patient_id).where(tables["patient"].c.origin == SYNTHETIC)
    hcps = select(tables["hcp"].c.hcp_id).where(tables["hcp"].c.origin == SYNTHETIC)
    name, c = table.name, table.c
    if name in COPY_FULL:
        return None
    if name == "patient":
        return c.origin == SYNTHETIC
    if name == "hcp":
        return c.origin == SYNTHETIC
    if name in BY_PATIENT:
        return c.patient_id.in_(patients)
    if name in BY_HCP:
        return c.hcp_id.in_(hcps)
    if name in BY_TARGET:
        return or_(
            and_(c.target_type == TargetType.PATIENT, c.target_id.in_(patients)),
            and_(c.target_type == TargetType.HCP, c.target_id.in_(hcps)),
        )
    if name in BY_BOTH:
        return and_(
            or_(c.patient_id.is_(None), c.patient_id.in_(patients)),
            or_(c.hcp_id.is_(None), c.hcp_id.in_(hcps)),
            or_(c.patient_id.is_not(None), c.hcp_id.is_not(None)),
        )
    if name in BY_NBA:
        return c.nba_id.in_(select(tables["nba"].c.id).where(_filter(tables["nba"], tables)))
    raise ValueError(f"table {name} is not copied into a sandbox")


def _fetch_synchronize(state) -> None:
    """ORM DELETEs in the sandbox find the affected objects with RETURNING ("fetch") instead
    of testing every object the session holds ("evaluate", the default). Same session state,
    but a simulated day holds thousands of objects, and the evaluation was about 10% of the
    day. An explicit choice in the statement is kept."""
    if state.is_delete and "synchronize_session" not in state.execution_options:
        state.update_execution_options(synchronize_session="fetch")


def _sandbox_engine() -> Engine:
    # Its own in-memory database: nothing here is ever the application database.
    return create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )


@dataclass
class Snapshot:
    engine: Engine
    counts: dict[str, int]
    digest: str
    clones: list = field(default_factory=list)
    # Eligible active staff per reviewing role (counts only) and their slot account ids.
    staffing: dict[str, int] = field(default_factory=dict)
    slots: dict[str, list[int]] = field(default_factory=dict)
    patient_accounts: int = 0

    def session(self) -> Session:
        sdb = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)()
        event.listen(sdb, "do_orm_execute", _fetch_synchronize)
        return sdb

    def clone(self) -> "Snapshot":
        """An identical, independent copy (one per seed)."""
        target = _sandbox_engine()
        src, dst = self.engine.raw_connection(), target.raw_connection()
        try:
            src.driver_connection.backup(dst.driver_connection)
        finally:
            src.close()
            dst.close()
        copy = Snapshot(
            engine=target, counts=dict(self.counts), digest=self.digest,
            staffing=dict(self.staffing), slots={k: list(v) for k, v in self.slots.items()},
            patient_accounts=self.patient_accounts,
        )  # fmt: skip
        self.clones.append(copy)
        return copy

    def dispose(self) -> None:
        for c in self.clones:
            c.engine.dispose()
        self.engine.dispose()


def digest(engine: Engine) -> str:
    """SHA-256 over every copied table's row count and content digest."""
    h = hashlib.sha256()
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name in CLASSIFIED - EXCLUDED:
                h.update(json.dumps([table.name, *table_digest(conn, table)]).encode())
    return h.hexdigest()


def build(app_db: Session) -> Snapshot:
    """Reads the synthetic world from the application database (read only) into a new
    sandbox. Raises if any table is unclassified."""
    missing = unclassified()
    if missing:
        raise ValueError(f"tables not classified for the sandbox: {', '.join(missing)}")
    tables = Base.metadata.tables
    engine = _sandbox_engine()
    Base.metadata.create_all(engine)
    counts: dict[str, int] = {}
    source = app_db.connection()
    with engine.begin() as dst:
        for table in Base.metadata.sorted_tables:
            if table.name in EXCLUDED:
                continue
            query = select(table)
            where = _filter(table, tables)
            if where is not None:
                query = query.where(where)
            result = source.execute(query)
            total = 0
            while rows := result.mappings().fetchmany(BATCH):
                dst.execute(table.insert(), [dict(r) for r in rows])
                total += len(rows)
            counts[table.name] = total
    staffing, slots, accounts = _people(app_db, engine)
    return Snapshot(
        engine=engine, counts=counts, digest=digest(engine), staffing=staffing, slots=slots,
        patient_accounts=accounts,
    )  # fmt: skip


def _people(app_db: Session, engine: Engine) -> tuple[dict, dict, int]:
    """Reviewer slots, ownership mapped onto them, and stub accounts for synthetic patients
    who have an active account, and the account state of synthetic HCPs who have one. Reads
    only id, role, status, verified, patient id and HCP id."""
    from app.simulation.scenarios import CAPACITY_ROLES

    rows = app_db.execute(
        select(User.id, User.role, User.status, User.verified, User.patient_id, User.hcp_id)
    ).all()
    eligible = {
        role: sorted(r.id for r in rows
                     if r.role == role and r.status == AccountStatus.ACTIVE and r.verified)
        for role in CAPACITY_ROLES
    }  # fmt: skip
    staffing = {role: len(ids) for role, ids in eligible.items()}
    slots: dict[str, list[int]] = {}
    with engine.begin() as dst:
        synthetic = set(dst.execute(select(app.models.Patient.patient_id)).scalars())
        next_id = SLOT_BASE
        accounts = []
        for role in CAPACITY_ROLES:
            # At least one slot per role, so a policy that approves everything has an actor;
            # the capacity-limited policy uses only the counted ones.
            ids = list(range(next_id + 1, next_id + 1 + max(1, staffing[role])))
            next_id = ids[-1]
            slots[role] = ids
            for n, uid in enumerate(ids, 1):
                accounts.append(_stub(uid, f"{role}_{n}", role))
            mapping = dict(zip(eligible[role], ids, strict=False))
            if role in OWNERSHIP:
                model, column = OWNERSHIP[role]
                col = getattr(model, column)
                dst.execute(delete(model).where(col.not_in(list(mapping) or [-1])))
                for real, slot in mapping.items():
                    dst.execute(update(model).where(col == real).values({column: slot}))
        patients = sorted(
            r.patient_id for r in rows
            if r.role == Role.PATIENT and r.status == AccountStatus.ACTIVE
            and r.patient_id in synthetic
        )  # fmt: skip
        for n, pid in enumerate(patients, 1):
            next_id += 1
            accounts.append(
                {**_stub(next_id, f"patient_{n}", Role.PATIENT.value), "patient_id": pid}
            )
        # Synthetic HCPs who have an account keep its state (routing leaves out disabled ones).
        hcps = set(dst.execute(select(app.models.Hcp.hcp_id)).scalars())
        hcp_rows = sorted(
            (r.hcp_id, r.status)
            for r in rows
            if r.role == Role.HCP
            and r.hcp_id in hcps
            and r.status in (AccountStatus.ACTIVE, AccountStatus.DISABLED)
        )
        for n, (hid, status) in enumerate(hcp_rows, 1):
            next_id += 1
            accounts.append(
                {**_stub(next_id, f"hcp_{n}", Role.HCP.value), "hcp_id": hid, "status": str(status)}
            )
        if accounts:
            dst.execute(User.__table__.insert(), accounts)
    return staffing, slots, len(patients)


def _stub(uid: int, handle: str, role: str) -> dict:
    return {
        "id": uid, "username": f"{handle}@sandbox.invalid", "email": f"{handle}@sandbox.invalid",
        "display_name": f"Sandbox {handle}", "password_hash": "!", "role": role,
        "verified": True, "status": AccountStatus.ACTIVE.value, "source": "system",
        "token_version": 0, "patient_id": None, "hcp_id": None,
    }  # fmt: skip
