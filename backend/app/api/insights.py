"""Figures behind the role-specific charts (`app.insights`). One endpoint per working area,
each behind the permission of the page it serves and limited to the caller's own scope:

  /api/insights/patient     the patient's own medicines            self:health:manage
  /api/insights/hcp         consultations routed to the HCP        self:consultations:manage
  /api/insights/care        the care manager's panel               patient:care:manage
  /api/insights/content     MLR review                             content:approve
  /api/insights/rep         the representative's assigned HCPs     nba:review:hcp
  /api/insights/operations  platform counts, no health data        user:manage
  /api/insights/simulation  the simulation loop (synthetic world)    engine:operate
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.analytics import domain_scope
from app.api.deps import require_permission
from app.api.me import own_hcp_id, own_patient_id
from app.core import clock
from app.core.db import get_db
from app.core.permissions import Permission, can
from app.insights import care, commercial, hcp, mlr, ops, patient, rep, simulation
from app.models import User
from app.models.tables import utcnow

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("/patient")
def patient_insights(
    user: User = Depends(require_permission(Permission.SELF_HEALTH_MANAGE)),
    db: Session = Depends(get_db),
) -> dict:
    return patient.medicine_on_hand(db, own_patient_id(user), clock.get_today(db))


@router.get("/hcp")
def hcp_insights(
    user: User = Depends(
        require_permission(Permission.SELF_CONSULTATIONS_MANAGE, Permission.SELF_COMMERCIAL_INBOX)
    ),
    db: Session = Depends(get_db),
) -> dict:
    """An HCP's own figures: consultations (care) and what representatives delivered (pharma),
    each only while its domain is enabled (BIZ-03)."""
    hcp_id = own_hcp_id(user)
    care = can(user, Permission.SELF_CONSULTATIONS_MANAGE)
    pharma = can(user, Permission.SELF_COMMERCIAL_INBOX)
    return {
        "workload": hcp.consultation_workload(db, hcp_id) if care else None,
        "response_times": hcp.response_times(db, hcp_id) if care else None,
        "streak": hcp.answered_streak(db, hcp_id) if care else None,
        "by_product": hcp.deliveries_by_product(db, hcp_id) if pharma else None,
        "per_week": hcp.consults_per_week(db, hcp_id, clock.get_today(db)) if care else None,
    }


@router.get("/care")
def care_insights(
    user: User = Depends(require_permission(Permission.PATIENT_CARE_MANAGE)),
    db: Session = Depends(get_db),
) -> dict:
    today = clock.get_today(db)
    return {
        "attention": care.attention_points(db, user, today),
        "follow_ups": care.follow_up_load(db, user, today),
        "waiting_with_hcp": care.waiting_with_hcp(db, user, today),
        "streak": care.no_overdue_streak(db, user, today),
        "risk_caseload": care.risk_caseload(db, user, today),
        "burn_down": care.burn_down(db, user, today),
    }


@router.get("/content")
def content_insights(
    user: User = Depends(require_permission(Permission.CONTENT_APPROVE)),
    db: Session = Depends(get_db),
) -> dict:
    now = utcnow()
    return {
        "waiting": mlr.waiting(db, now),
        "turnaround": mlr.turnaround(db, now),
        "concerns": mlr.concerns(db, now),
        "expiring": mlr.expiring(db, clock.get_today(db)),
        "expiry_window_days": mlr.EXPIRY_WINDOW_DAYS,
        "pipeline": mlr.pipeline(db, clock.get_today(db)),
    }


@router.get("/rep")
def rep_insights(
    user: User = Depends(require_permission(Permission.NBA_REVIEW_HCP)),
    db: Session = Depends(get_db),
) -> dict:
    today = clock.get_today(db)
    return {
        "contact_windows": rep.contact_windows(db, user),
        "upcoming": rep.upcoming(db, user, today),
        "engagement": rep.engagement_states(db, user, today),
        "activity": rep.activity(db, user, today),
        "streak": rep.on_time_streak(db, user),
        "week_outcomes": rep.week_outcomes(db, user, today),
        "today": today,
    }


@router.get("/operations")
def operations_insights(
    user: User = Depends(require_permission(Permission.USER_MANAGE)),
    db: Session = Depends(get_db),
) -> dict:
    today = clock.get_today(db)
    return {
        "workload": domain_scope.workload(ops.role_workload(db), domain_scope.off(db)),
        "failures": ops.failures(db, today),
        "active_users": ops.active_users(db, today),
        "audit_heatmap": ops.audit_heatmap(db, today),
    }


@router.get("/commercial")
def commercial_insights(
    since: date | None = None,
    until: date | None = None,
    user: User = Depends(require_permission(Permission.NBA_REVIEW_HCP, Permission.HCP_READ_ALL)),
    db: Session = Depends(get_db),
) -> dict:
    """Engagement measures and the MR time-saved estimate (insights/commercial.py): a
    representative's own work, or every representative's for an administrator."""
    try:
        return commercial.overview(db, user, since, until)
    except commercial.RangeError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "invalid_range", "message": str(exc)}
        ) from exc


@router.get("/simulation")
def simulation_insights(
    _: User = Depends(require_permission(Permission.ENGINE_OPERATE)),
    db: Session = Depends(get_db),
) -> dict:
    """Engine cycles, play-outs and engine-message outcomes of the simulated world (Engine page).
    A switched-off domain's figures are left out (BIZ-03)."""
    return domain_scope.simulation(simulation.overview(db), domain_scope.off(db))
