"""Missed check-in reminders (product enhancement F3; owner decisions 2026-11-07).

A check-in is missed when a patient's own day (their residence's time zone) ended without the
plan's daily quota met. Then, conservatively:

- one reminder per missed check-in, for the most recent missed day only (an older pending one
  is cancelled as superseded, so a long absence never piles up reminders);
- in-app always (the patient's portal), email only with a granted outreach consent for email
  in effect that day, an account address and a configured mail server;
- at most `max_attempts` attempts (default 2): a second attempt only retries an email that
  failed, at least `cooldown_hours` (24) after the first;
- never during quiet hours (21:00 to 08:00 patient local): it waits for the morning;
- any check-in cancels pending reminders; a restricted record (privacy) gets none.

Every state is recorded as it really is: `pending`, `sent` (in-app shown), `failed`,
`cancelled`; the email's own status is separate (`sent`, `failed`, `not_consented`,
`no_address`, `not_configured`). A queued email is never reported as delivered.
"""

import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.core import jurisdiction
from app.core.engine_config import get_config
from app.models import CarePlan, CheckIn, CheckinReminder, Consent, Patient, User
from app.models.tables import utcnow

log = logging.getLogger("nba.reminders")
PENDING, SENT, FAILED, CANCELLED = "pending", "sent", "failed", "cancelled"


def _zone(p: Patient) -> ZoneInfo:
    name = jurisdiction.time_zone(p.country, p.region) or "UTC"
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - an unknown zone falls back to UTC
        return ZoneInfo("UTC")


def _local(now_utc: datetime, zone: ZoneInfo) -> datetime:
    return now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(zone).replace(tzinfo=None)


def _quiet(local: datetime, cfg: dict) -> bool:
    start, end = cfg["quiet_start_hour"], cfg["quiet_end_hour"]
    h = local.hour
    return h >= start or h < end if start > end else start <= h < end


def _morning_utc(local: datetime, zone: ZoneInfo, cfg: dict) -> datetime:
    """The next local time outside quiet hours, in UTC (naive)."""
    day = local.date() if local.hour < cfg["quiet_end_hour"] else local.date() + timedelta(days=1)
    at = datetime.combine(day, time(cfg["quiet_end_hour"])).replace(tzinfo=zone)
    return at.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def _missed(db: Session, plan: CarePlan, day: date) -> bool:
    done = db.scalar(
        select(func.count())
        .select_from(CheckIn)
        .where(CheckIn.patient_id == plan.patient_id, CheckIn.day == day)
    )
    return done < plan.checkin_quota and plan.created_at.date() <= day


def cancel_pending(db: Session, patient_id: str, reason: str) -> int:
    rows = db.scalars(
        select(CheckinReminder).where(
            CheckinReminder.patient_id == patient_id, CheckinReminder.status == PENDING
        )
    ).all()
    for r in rows:
        r.status, r.reason = CANCELLED, reason
    return len(rows)


def _email_consented(db: Session, patient_id: str, day: date) -> bool:
    from app.nba.gates import has_consent

    consents = db.scalars(select(Consent).where(Consent.patient_id == patient_id)).all()
    return has_consent(consents, "email", day)


def _deliver(db: Session, r: CheckinReminder, user: User, local_day: date) -> None:
    """In-app is shown by recording it; the email goes only where allowed and configured."""
    from app.mail.templates import checkin_reminder_email
    from app.mail.transport import get_mailer

    if r.attempt == 1:
        r.status, r.sent_at = SENT, utcnow()
    if not _email_consented(db, r.patient_id, local_day):
        r.email_status = "not_consented"
    elif not user.email:
        r.email_status = "no_address"
    else:
        mailer = get_mailer()
        if mailer is None:
            r.email_status = "not_configured"
        else:
            try:
                mailer.deliver(checkin_reminder_email(user.email, user.display_name, r.missed_day))
                r.email_status = "sent"
            except Exception as exc:  # noqa: BLE001 - recorded as failed, never as sent
                r.email_status = "failed"
                log.error("Reminder %s email failed: %s", r.id, type(exc).__name__)
    if r.attempt > 1:
        r.status = SENT if r.email_status == "sent" else FAILED
        r.sent_at = utcnow()
    audit.record(
        db, "checkin_reminder_sent", "patient", r.patient_id, actor="system",
        actor_role="system", detail={"attempt": r.attempt, "missed_day": r.missed_day.isoformat(),
                                     "email": r.email_status},
    )  # fmt: skip


def process(db: Session, now: datetime | None = None) -> dict:
    """One pass over patients with a plan and an account: schedules, sends, retries and
    cancels reminders. Idempotent: running it twice in a row changes nothing more."""
    from app.legal import restriction

    cfg = get_config(db, "checkin_reminders")
    stats = {"scheduled": 0, "sent": 0, "retried": 0, "cancelled": 0}
    if not cfg["enabled"]:
        return stats
    now = now or utcnow()
    rows = db.execute(
        select(CarePlan, Patient, User)
        .join(Patient, Patient.patient_id == CarePlan.patient_id)
        .join(User, User.patient_id == Patient.patient_id)
    ).all()
    for plan, patient, user in rows:
        pid = patient.patient_id
        if restriction.is_restricted(db, "patient", pid):
            stats["cancelled"] += cancel_pending(db, pid, "restricted")
            continue
        zone = _zone(patient)
        local = _local(now, zone)
        today, yesterday = local.date(), local.date() - timedelta(days=1)
        checked_today = db.scalar(
            select(func.count())
            .select_from(CheckIn)
            .where(CheckIn.patient_id == pid, CheckIn.day == today)
        )
        if checked_today:
            stats["cancelled"] += cancel_pending(db, pid, "checked_in")
            continue
        chain = db.scalars(
            select(CheckinReminder)
            .where(CheckinReminder.patient_id == pid)
            .order_by(CheckinReminder.missed_day.desc(), CheckinReminder.attempt.desc())
        ).all()
        for old in chain:
            if old.status == PENDING and old.missed_day < yesterday:
                old.status, old.reason = CANCELLED, "superseded"
                stats["cancelled"] += 1
        current = [r for r in chain if r.missed_day == yesterday]
        if not current and _missed(db, plan, yesterday):
            when = now + timedelta(hours=cfg["delay_hours"])
            if _quiet(_local(when, zone), cfg):
                when = _morning_utc(_local(when, zone), zone, cfg)
            r = CheckinReminder(patient_id=pid, missed_day=yesterday, attempt=1, status=PENDING,
                                scheduled_for=when)  # fmt: skip
            db.add(r)
            db.flush()
            current = [r]
            stats["scheduled"] += 1
        if not current:
            continue
        last = current[0]
        if last.status == PENDING and last.scheduled_for <= now and not _quiet(local, cfg):
            _deliver(db, last, user, today)
            stats["sent"] += 1
        elif (
            last.status in (SENT, FAILED)
            and last.email_status == "failed"
            and last.attempt < cfg["max_attempts"]
            and last.sent_at is not None
            and now >= last.sent_at + timedelta(hours=cfg["cooldown_hours"])
            and not _quiet(local, cfg)
        ):
            retry = CheckinReminder(patient_id=pid, missed_day=yesterday, attempt=last.attempt + 1,
                                    status=PENDING, scheduled_for=now)  # fmt: skip
            db.add(retry)
            db.flush()
            _deliver(db, retry, user, today)
            stats["retried"] += 1
    db.flush()
    return stats


def for_patient(db: Session, patient_id: str, limit: int = 10) -> list[dict]:
    rows = db.scalars(
        select(CheckinReminder)
        .where(CheckinReminder.patient_id == patient_id)
        .order_by(CheckinReminder.created_at.desc(), CheckinReminder.id.desc())
        .limit(limit)
    )
    return [
        {
            "id": r.id, "missed_day": r.missed_day, "attempt": r.attempt, "status": r.status,
            "email_status": r.email_status, "scheduled_for": r.scheduled_for,
            "sent_at": r.sent_at, "reason": r.reason,
        }
        for r in rows
    ]  # fmt: skip
