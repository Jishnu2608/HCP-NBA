"""Background jobs: long-running engine work, executed by the worker, never inside a request.

Lifecycle: queued -> running -> succeeded | failed | interrupted.

- **Submission** (`submit`) writes a `job` row and returns at once. Every engine operation
  takes the single "engine" lock (`job.lock_key`, unique): a second submission while one is
  queued or running is refused with the active job, so two cycles never interleave.
- **Claiming** (`claim_next`) is one conditional UPDATE (status queued -> running for that
  id), so any number of workers can poll the same database and each job runs once.
- **Execution** (`execute`) runs the handler in shorter transactions (catch-up, features,
  engine, drafts, summaries), heartbeating while it works. On an exception the open
  transaction is rolled back, the job is marked failed with a sanitised one-line summary
  (exception type and our own message only) and the lock is released. Nothing is retried
  automatically: the handlers are not blindly repeatable (a play-out resolves responses).
- **Recovery** (`recover_stale`): a running job whose heartbeat stopped (the worker died) is
  marked interrupted and its lock released, so it is visible and can be resubmitted.

Bulk send is a job like the others. Reset stays synchronous (it must hand the caller a new
session cookie, and it is a local-demo-only operation behind a typed confirmation) but takes the
same engine lock (`acquire`), so it can never run alongside a queued or running job.
"""

import logging
import os
import socket
import threading
from collections import Counter
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit
from app.models import Job, User
from app.models.tables import utcnow

log = logging.getLogger("nba.jobs")

ENGINE_LOCK = "engine"
QUEUED, RUNNING, SUCCEEDED, FAILED, INTERRUPTED = (
    "queued", "running", "succeeded", "failed", "interrupted",
)  # fmt: skip
ACTIVE = (QUEUED, RUNNING)
HEARTBEAT_SECONDS = 15
# A running job whose heartbeat is older than this is treated as abandoned.
STALE_AFTER = timedelta(minutes=5)
# A synchronous operation (reset, bulk send) holding the lock longer than this was abandoned.
REQUEST_LOCK_LIMIT = timedelta(minutes=30)


class JobConflict(Exception):
    """Another engine operation is already queued or running."""

    def __init__(self, job: Job):
        super().__init__(f"Job {job.id} ({job.kind}) is already {job.status}")
        self.job = job


def worker_identity() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def active(db: Session) -> Job | None:
    return db.scalar(select(Job).where(Job.lock_key == ENGINE_LOCK))


def job_out(job: Job) -> dict:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "params": job.params,
        "requested_at": job.requested_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "progress": job.progress,
        "result": job.result,
        "error": job.error,
    }


def submit(
    db: Session,
    kind: str,
    user: User | None,
    params: dict | None = None,
    *,
    lock_key: str = ENGINE_LOCK,
) -> Job:
    """Queues a job and commits. Raises JobConflict if one holding the same lock is already
    active. Engine work takes the engine lock; an AI generation takes its own per-subject lock
    (`ai:<hash>`), so it neither waits for nor blocks an engine operation."""
    if kind not in HANDLERS:
        raise ValueError(f"unknown job kind {kind}")
    job = Job(
        kind=kind,
        status=QUEUED,
        params=params or {},
        lock_key=lock_key,
        requested_by_user_id=user.id if user else None,
        requested_at=utcnow(),
    )
    db.add(job)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise JobConflict(db.scalar(select(Job).where(Job.lock_key == lock_key))) from None
    audit.record(
        db, "job_queued", "job", job.id,
        actor=user.username if user else audit.log.SYSTEM_ACTOR,
        actor_role=user.role if user else audit.log.SYSTEM_ROLE,
        detail={"kind": kind, "params": params or {}},
    )  # fmt: skip
    db.commit()
    return job


def acquire(db: Session, kind: str, user: User) -> int:
    """For the synchronous engine operations (reset, bulk send): take the engine lock for
    their duration, recorded as a running job, so no queued job starts alongside them.
    Raises JobConflict if a job holds it. Release with `release`."""
    job = Job(
        kind=kind, status=RUNNING, params={}, lock_key=ENGINE_LOCK,
        requested_by_user_id=user.id, requested_at=utcnow(), started_at=utcnow(),
        heartbeat_at=utcnow(), worker_id="request",
    )  # fmt: skip
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise JobConflict(active(db)) from None
    return job.id


def release(db: Session, job_id: int, *, ok: bool, result: dict | None = None) -> None:
    if ok:
        _finish(db, job_id, SUCCEEDED, result=result)
    else:
        _finish(db, job_id, FAILED, error="The operation failed and was rolled back.")


def _finish(db: Session, job_id: int, status: str, *, result=None, error=None) -> None:
    job = db.get(Job, job_id)
    if job is None:
        # A demo reset rebuilds every table, this one included: nothing left to close.
        return
    job.status, job.lock_key, job.finished_at = status, None, utcnow()
    job.result, job.error = result, error
    db.commit()


def claim_next(db: Session, worker_id: str) -> Job | None:
    """The oldest queued job, now running for this worker; None if there is none (or another
    worker took it first)."""
    candidate = db.scalar(
        select(Job.id).where(Job.status == QUEUED).order_by(Job.requested_at, Job.id).limit(1)
    )
    if candidate is None:
        return None
    now = utcnow()
    claimed = db.execute(
        update(Job)
        .where(Job.id == candidate, Job.status == QUEUED)
        .values(status=RUNNING, started_at=now, heartbeat_at=now, worker_id=worker_id)
    ).rowcount
    db.commit()
    return db.get(Job, candidate) if claimed == 1 else None


def recover_stale(db: Session, now=None) -> int:
    """Running jobs abandoned by a worker that stopped: interrupted, lock released."""
    cutoff = (now or utcnow()) - STALE_AFTER
    now = now or utcnow()
    request_cutoff = now - REQUEST_LOCK_LIMIT
    stale = list(
        db.scalars(
            select(Job).where(
                Job.status == RUNNING,
                or_(
                    and_(Job.worker_id != "request", Job.heartbeat_at < cutoff),
                    # A web request that held the lock and never released it (the process
                    # died mid-reset, for example).
                    and_(Job.worker_id == "request", Job.started_at < request_cutoff),
                ),
            )
        )
    )
    for job in stale:
        job.status, job.lock_key, job.finished_at = INTERRUPTED, None, utcnow()
        job.error = "The worker stopped before the job finished. Nothing was retried."
        audit.record(db, "job_interrupted", "job", job.id, detail={"kind": job.kind})
        if job.kind == "forward_simulation":
            from app.simulation import runner

            runner.mark_interrupted(db, job.id)
    db.commit()
    return len(stale)


def sanitize(exc: BaseException) -> str:
    """Exception type and, for our own errors, the message: never a stack trace, SQL, or
    record contents that a driver message might carry."""
    name = type(exc).__name__
    own = type(exc).__module__.startswith("app.") and str(exc)
    return f"{name}: {str(exc)[:200]}" if own else f"{name} (see the worker log)"


class _Heartbeat(threading.Thread):
    def __init__(self, session_factory, job_id: int):
        super().__init__(daemon=True)
        self.session_factory, self.job_id, self.stop = session_factory, job_id, threading.Event()

    def run(self) -> None:
        while not self.stop.wait(HEARTBEAT_SECONDS):
            try:
                with self.session_factory() as db:
                    db.execute(
                        update(Job)
                        .where(Job.id == self.job_id, Job.status == RUNNING)
                        .values(heartbeat_at=utcnow())
                    )
                    db.commit()
            except Exception:  # noqa: BLE001 - a missed beat is not fatal
                log.warning("Heartbeat for job %s failed", self.job_id)


def execute(session_factory, job_id: int) -> str:
    """Runs one claimed job to its end state. Returns the final status."""
    beat = _Heartbeat(session_factory, job_id)
    beat.start()
    try:
        with session_factory() as db:
            job = db.get(Job, job_id)
            handler = HANDLERS[job.kind]

            def progress(text: str) -> None:
                job.progress = text[:120]
                job.heartbeat_at = utcnow()

            try:
                result = handler(db, job, progress)
            except Exception as exc:  # noqa: BLE001 - every failure ends the job the same way
                log.exception("Job %s (%s) failed", job_id, job.kind)
                db.rollback()
                _finish(db, job_id, FAILED, error=sanitize(exc))
                audit.record(db, "job_failed", "job", job_id, detail={"kind": job.kind})
                db.commit()
                return FAILED
            _finish(db, job_id, SUCCEEDED, result=result)
            return SUCCEEDED
    finally:
        beat.stop.set()


def run_pending(session_factory, worker_id: str | None = None) -> int:
    """Claims and runs queued jobs until none is left. Returns how many ran."""
    worker_id = worker_id or worker_identity()
    ran = 0
    while True:
        with session_factory() as db:
            job = claim_next(db, worker_id)
            job_id = job.id if job else None
        if job_id is None:
            return ran
        execute(session_factory, job_id)
        ran += 1


# --- Handlers -------------------------------------------------------------------------------


def _actor(db: Session, job: Job) -> tuple[str, str]:
    user = db.get(User, job.requested_by_user_id) if job.requested_by_user_id else None
    return (user.username, user.role) if user else (audit.log.SYSTEM_ACTOR, audit.log.SYSTEM_ROLE)


def _cycle(db: Session, job: Job, progress: Callable[[str], None]) -> dict:
    from app import cycle
    from app.engagement import simulator

    progress("Catching up the synthetic population")
    simulator.catch_up(db)
    db.commit()
    result = cycle.run_in_steps(
        db, retrain=bool((job.params or {}).get("retrain")), progress=progress
    )
    actor, role = _actor(db, job)
    audit.record(
        db, "cycle_scheduled" if (job.params or {}).get("scheduled") else "cycle_requested",
        "engine_cycle", result.cycle.id, actor=actor, actor_role=role,
        detail={"job": job.id},
    )  # fmt: skip
    # The last line shown is the outcome, not the last step (as for bulk send, ADM-09).
    progress(f"Cycle {result.cycle.id} finished")
    db.commit()
    return {
        "cycle_id": result.cycle.id,
        "as_of_date": result.cycle.as_of_date.isoformat(),
        "stats": result.stats,
    }


def _play_out(db: Session, job: Job, progress: Callable[[str], None]) -> dict:
    from app.engagement import simulator

    progress("Resolving simulated responses and running the engine")
    result = simulator.play_out(db)
    actor, role = _actor(db, job)
    audit.record(
        db, "responses_played_out", "engine_cycle", result["cycle_id"], actor=actor,
        actor_role=role, detail={"responses": result["responses"], "job": job.id},
    )  # fmt: skip
    db.commit()
    progress("Publishing summaries")
    from app.analytics import snapshots

    snapshots.publish_safely(db, result["cycle_id"])
    progress(f"Played out {result['responses']} responses; cycle {result['cycle_id']} finished")
    return {**result, "as_of_date": result["as_of_date"].isoformat()}


def _ai_generation(db: Session, job: Job, progress: Callable[[str], None]) -> dict:
    """One AI generation (app/ai/orchestrator.py). Its outcome, fallback included, is recorded
    on the generation row; the job only carries the id and the final status. Not retried
    automatically: the person asks again, which is a new generation."""
    from app.ai import orchestrator

    progress("Generating with the local model")
    generation_id = int((job.params or {})["generation_id"])
    status = orchestrator.run(db, generation_id)
    return {"generation_id": generation_id, "status": str(status)}


def bulk_send_query(db: Session, limit: int):
    """The recommendations a bulk send takes: ready for review, due today or earlier, highest
    priority first. Shared by the job and its preview, so the count shown before confirming is
    the count the job would send."""
    from app.core import clock
    from app.models import Nba
    from app.models.enums import NbaStatus, TargetType

    return (
        select(Nba)
        .where(
            Nba.status == NbaStatus.READY_FOR_REVIEW,
            # Scheduled for a later day: left for that day.
            Nba.scheduled_for <= clock.get_today(db),
            # HCP outreach is sent only by the HCP's own representative, never in bulk by an
            # administrator (F-02, owner decision 2026-11-01).
            Nba.target_type == TargetType.PATIENT,
        )
        .order_by(Nba.priority.desc(), Nba.id)
        .limit(limit)
    )


def bulk_send_preview(db: Session, limit: int) -> dict:
    """What a bulk send would do now, without doing it: how many recommendations, by audience."""
    rows = db.scalars(bulk_send_query(db, limit)).all()
    by_type = Counter(n.target_type for n in rows)
    return {
        "limit": limit,
        "count": len(rows),
        "patients": by_type.get("PATIENT", 0),
        "hcps": by_type.get("HCP", 0),
    }


def _bulk_send(db: Session, job: Job, progress: Callable[[str], None]) -> dict:
    """Demo shortcut: approve and send the top ready recommendations, each through the same gate
    re-check and audit trail as a manual approval, as the account that asked for it."""
    from app.engagement import delivery
    from app.models.enums import NbaStatus

    user = db.get(User, job.requested_by_user_id) if job.requested_by_user_id else None
    if user is None:
        raise RuntimeError("the account that asked for the bulk send no longer exists")
    limit = int((job.params or {}).get("limit", 300))
    rows = db.scalars(bulk_send_query(db, limit)).all()
    sent = blocked = 0
    for n, nba in enumerate(rows, start=1):
        nba.status = NbaStatus.APPROVED
        nba.reviewed_by_user_id, nba.reviewed_ts = user.id, utcnow()
        audit.record(
            db, "nba_approved", "nba", nba.id, nba_id=nba.id, actor=user.username,
            actor_role=user.role, reason="Bulk approval (demo shortcut)",
        )  # fmt: skip
        try:
            delivery.send(db, nba, user)
            sent += 1
        except delivery.SendBlocked:
            blocked += 1
        if n % 50 == 0:
            progress(f"Sent {sent} of {len(rows)}")
            db.commit()
    # The last line shown is the outcome, never a count from part-way (admin audit ADM-09).
    progress(f"Sent {sent} of {len(rows)}" + (f"; {blocked} blocked at send" if blocked else ""))
    db.commit()
    return {"considered": len(rows), "sent": sent, "blocked_at_send": blocked}


def _forward_simulation(db: Session, job: Job, progress: Callable[[str], None]) -> dict:
    """A projection on an isolated synthetic sandbox (F10, app/simulation/runner.py)."""
    from app.simulation import runner

    return runner.run(db, job, progress)


HANDLERS: dict[str, Callable] = {
    "forward_simulation": _forward_simulation,
    "cycle": _cycle,
    "play_out": _play_out,
    "ai_generation": _ai_generation,
    "bulk_send": _bulk_send,
}
