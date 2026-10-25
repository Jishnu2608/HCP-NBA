"""A care manager's figures over their own panel: who may need attention (risk against time
since the last contact), dated work by due date, consultations waiting for an HCP, a
patient's risk over time, and the no-overdue streak.

The panel scope is the same filter every care page uses (`rbac.patient_filter`). Risk is
the feature layer's adherence risk score (0 to 100), shown as recorded, never reinterpreted."""

from datetime import date, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app import pipeline
from app.core import rbac
from app.core.pii import PatientViewer
from app.insights import streaks
from app.models import (
    AdherenceSnapshot,
    CareNote,
    CareRequest,
    Hcp,
    Interaction,
    Patient,
    User,
)
from app.models.enums import CareRequestStatus, CareRequestType, TargetType
from app.services import serializers as out


def _latest_risk(db: Session, scope) -> dict[str, float]:
    """Each patient's risk score on their latest snapshot date (worst therapy)."""
    latest = (
        select(AdherenceSnapshot.patient_id, func.max(AdherenceSnapshot.as_of_date).label("d"))
        .where(scope(AdherenceSnapshot.patient_id))
        .group_by(AdherenceSnapshot.patient_id)
        .subquery()
    )
    rows = db.execute(
        select(AdherenceSnapshot.patient_id, func.max(AdherenceSnapshot.risk_score))
        .join(
            latest,
            and_(
                AdherenceSnapshot.patient_id == latest.c.patient_id,
                AdherenceSnapshot.as_of_date == latest.c.d,
            ),
        )
        .group_by(AdherenceSnapshot.patient_id)
    ).all()
    return {pid: score for pid, score in rows if score is not None}


def _last_contact(db: Session, scope) -> dict[str, object]:
    """The latest meaningful contact per patient: an outreach touch (sent or logged) or a
    note the care team recorded for them."""
    touches = dict(
        db.execute(
            select(Interaction.target_id, func.max(Interaction.int_ts))
            .where(Interaction.target_type == TargetType.PATIENT, scope(Interaction.target_id))
            .group_by(Interaction.target_id)
        ).all()
    )
    notes = dict(
        db.execute(
            select(CareNote.patient_id, func.max(CareNote.created_at))
            .where(scope(CareNote.patient_id))
            .group_by(CareNote.patient_id)
        ).all()
    )
    return {
        pid: max(v for v in (touches.get(pid), notes.get(pid)) if v is not None)
        for pid in set(touches) | set(notes)
    }


def attention_points(db: Session, user: User, today: date) -> dict:
    """One point per panel patient with a risk score: risk against days since the last
    contact. Patients with no contact on record are counted separately, not placed."""

    def scope(column):
        return rbac.patient_filter(user, column)

    risk = _latest_risk(db, scope)
    contact = _last_contact(db, scope)
    patients = db.scalars(select(Patient).where(scope(Patient.patient_id))).all()
    viewer = PatientViewer(db, user)
    points, never = [], 0
    for p in patients:
        score = risk.get(p.patient_id)
        if score is None:
            continue
        last = contact.get(p.patient_id)
        if last is None:
            never += 1
            continue
        points.append(
            {
                "patient_id": p.patient_id,
                "name": out.patient_name(p, viewer),
                "risk_score": round(score, 1),
                "risk_segment": p.risk_segment,
                "last_contact": last,
                "days_since_contact": max(0, (today - last.date()).days),
            }
        )
    points.sort(key=lambda r: (-r["risk_score"], -r["days_since_contact"]))
    return {
        "points": points,
        "no_contact_on_record": never,
        "panel_size": len(patients),
        # The score bands the feature layer uses for low / medium / high (0 to 100).
        "cutoffs": pipeline.engine_settings(db)["risk_cutoffs"],
    }


def risk_history(db: Session, patient_id: str) -> list[dict]:
    """The patient's risk score on each snapshot date (worst therapy that day)."""
    rows = db.execute(
        select(AdherenceSnapshot.as_of_date, func.max(AdherenceSnapshot.risk_score))
        .where(AdherenceSnapshot.patient_id == patient_id)
        .group_by(AdherenceSnapshot.as_of_date)
        .order_by(AdherenceSnapshot.as_of_date)
    ).all()
    return [{"date": d, "risk_score": round(s, 1)} for d, s in rows if s is not None]


def _dated(db: Session, user: User):
    return db.scalars(
        select(CareRequest).where(
            rbac.patient_filter(user, CareRequest.patient_id), CareRequest.due_date.is_not(None)
        )
    ).all()


def follow_up_load(db: Session, user: User, today: date) -> dict:
    """Open dated work on the panel by when it is due, and dated work closed in the last
    seven days. "Overdue" means open after its due date, as everywhere else."""
    rows = _dated(db, user)
    open_ = [r for r in rows if r.status != CareRequestStatus.CLOSED]
    week = today + timedelta(days=7)
    segments = [
        {
            "key": "overdue",
            "label": "Overdue",
            "tone": "bad",
            "value": sum(1 for r in open_ if r.due_date < today),
        },
        {
            "key": "today",
            "label": "Due today",
            "tone": "warn",
            "value": sum(1 for r in open_ if r.due_date == today),
        },
        {
            "key": "week",
            "label": "Due in the next 7 days",
            "tone": "info",
            "value": sum(1 for r in open_ if today < r.due_date <= week),
        },
        {
            "key": "later",
            "label": "Due later",
            "tone": "neutral",
            "value": sum(1 for r in open_ if r.due_date > week),
        },
    ]
    done = sum(
        1
        for r in rows
        if r.status == CareRequestStatus.CLOSED
        and r.closed_at is not None
        and r.closed_at.date() > today - timedelta(days=7)
    )
    return {"segments": segments, "open": len(open_), "closed_last_7_days": done}


def waiting_with_hcp(db: Session, user: User, today: date) -> list[dict]:
    """Consultations on the panel waiting for an HCP's answer, longest wait first."""
    rows = db.scalars(
        select(CareRequest).where(
            rbac.patient_filter(user, CareRequest.patient_id),
            CareRequest.type == CareRequestType.CONSULTATION,
            CareRequest.status == CareRequestStatus.AWAITING_HCP,
        )
    ).all()
    items = []
    viewer = PatientViewer(db, user)
    # Patients and HCPs in two queries, held so the lookups below find them in the session.
    loaded = [  # noqa: F841 - keeps the rows alive (the session holds weak references)
        db.scalars(select(model).where(column.in_(ids))).all()
        for model, column, ids in (
            (Patient, Patient.patient_id, {r.patient_id for r in rows}),
            (Hcp, Hcp.hcp_id, {r.assigned_hcp_id for r in rows if r.assigned_hcp_id}),
        )
        if ids
    ]
    for r in rows:
        since = (r.routed_at or r.updated_at).date()
        hcp = db.get(Hcp, r.assigned_hcp_id) if r.assigned_hcp_id else None
        items.append(
            {
                "request_id": r.id,
                "patient_id": r.patient_id,
                "patient": out.patient_name(db.get(Patient, r.patient_id), viewer),
                "hcp": out.hcp_name(hcp) if hcp else None,
                "routed_on": since,
                "days_waiting": max(0, (today - since).days),
            }
        )
    items.sort(key=lambda i: -i["days_waiting"])
    return items


def no_overdue_streak(db: Session, user: User, today: date) -> dict | None:
    return streaks.no_overdue_days(
        ((r.due_date, r.created_at, r.closed_at) for r in _dated(db, user)), today
    )


TIERS = (
    ("high", "High risk"),
    ("medium", "Medium risk"),
    ("low", "Low risk"),
    (None, "No risk score"),
)
BURN_DAYS = 30


def risk_caseload(db: Session, user: User, today: date, done_days: int = 30) -> dict:
    """Care requests on the panel by the patient's current risk tier: completed in the last
    `done_days` days, open, and open past their due date (overdue)."""
    rows = db.execute(
        select(CareRequest, Patient.risk_segment)
        .join(Patient, Patient.patient_id == CareRequest.patient_id)
        .where(rbac.patient_filter(user, CareRequest.patient_id))
    ).all()
    since = today - timedelta(days=done_days)
    tiers = []
    for key, label in TIERS:
        mine = [r for r, seg in rows if seg == key]
        open_ = [r for r in mine if r.status != CareRequestStatus.CLOSED]
        overdue = [r for r in open_ if r.due_date and r.due_date < today]
        done = [
            r
            for r in mine
            if r.status == CareRequestStatus.CLOSED and (r.closed_at or r.updated_at).date() > since
        ]
        tiers.append(
            {
                "key": key or "none",
                "label": label,
                "completed": len(done),
                "open": len(open_) - len(overdue),
                "overdue": len(overdue),
            }
        )
    return {
        "tiers": [t for t in tiers if t["completed"] or t["open"] or t["overdue"]],
        "done_days": done_days,
    }


def burn_down(db: Session, user: User, today: date, days: int = BURN_DAYS) -> dict:
    """For each of the last `days` days: requests still open at the end of the day (the
    backlog) and requests that arrived that day. A shrinking backlog with steady arrivals
    means work is being closed faster than it comes in."""
    rows = db.scalars(
        select(CareRequest).where(rbac.patient_filter(user, CareRequest.patient_id))
    ).all()
    out = []
    for k in range(days):
        d = today - timedelta(days=days - 1 - k)
        backlog = sum(
            1
            for r in rows
            if r.created_at.date() <= d
            and not (
                r.status == CareRequestStatus.CLOSED and (r.closed_at or r.updated_at).date() <= d
            )
        )
        new = sum(1 for r in rows if r.created_at.date() == d)
        out.append({"date": d, "open": backlog, "new": new})
    return {"days": out, "total_new": sum(p["new"] for p in out)}
