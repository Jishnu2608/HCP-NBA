"""Demo reset never loses protected history and never runs outside a demo (audit P1-02)."""

import os

import pytest
from conftest import ApiClient, auth, new_session
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select, text

from app import cycle, history, jobs
from app.core.config import get_settings
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AiGeneration, AuditLog, HistoryArchive, Job, Patient
from app.models.tables import utcnow

CONFIRM = {"confirm": "RESET DEMO DATA", "patients": 60, "hcps": 12}
SMALL = GenConfig(seed=41, n_patients=80, n_hcps=16, n_reps=2, n_care_managers=2)


@pytest.fixture
def env():
    db = new_session()
    generate(db, SMALL)
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = ApiClient(app)
    yield client, db
    app.dependency_overrides.clear()
    db.close()


def _snapshot(db, model) -> dict[int, dict]:
    return {
        r.id: jsonable_encoder({c.name: getattr(r, c.name) for c in model.__table__.columns})
        for r in db.scalars(select(model))
    }


def _seed_history(db) -> None:
    """Audit rows of every kind (NBA decision, patient, send), an AI generation and a job."""
    patient = db.scalar(select(Patient.patient_id).limit(1))
    for action, entity, eid in (
        ("nba_approved", "nba", "1"),
        ("patient_viewed", "patient", patient),
        ("message_sent", "interaction", "7"),
    ):
        db.add(
            AuditLog(ts=utcnow(), entity_type=entity, entity_id=eid, action=action,
                     actor="cm01@nba.demo", actor_role="care_manager", reason="history")
        )  # fmt: skip
    db.add(
        AiGeneration(operation="case_brief", operation_version="1", prompt_version="1",
                     mode="shadow", subject_type="patient", subject_id=patient,
                     status="succeeded", requested_at=utcnow())
    )  # fmt: skip
    db.add(Job(kind="cycle", status="succeeded", params={}, requested_at=utcnow()))
    db.commit()


def test_reset_archives_every_protected_row_unchanged(env):
    client, db = env
    _seed_history(db)
    token = auth(client, "admin")  # signing in is itself audited: before the snapshot
    before = {m.__tablename__: _snapshot(db, m) for m in history.PROTECTED}
    assert all(before.values())

    reset = client.post("/api/admin/reset", json=CONFIRM, headers=token)
    assert reset.status_code == 200, reset.text
    body = reset.json()
    # Everything that existed, plus the reset's own engine-lock job row.
    expected = {name: len(rows) for name, rows in before.items()}
    expected["job"] += 1
    assert body["archived"] == expected
    archived = {
        (a.table_name, a.original_id): a.row
        for a in db.scalars(
            select(HistoryArchive).where(HistoryArchive.reset_id == body["reset_id"])
        )
    }
    for name, rows in before.items():
        for original_id, row in rows.items():
            assert archived[(name, original_id)] == row, (name, original_id)
    # The reset itself is audited, after the archive.
    assert db.scalar(select(func.count()).where(AuditLog.action == "demo_reset")) == 1


def test_history_from_several_resets_accumulates(env):
    client, db = env
    _seed_history(db)
    first = client.post("/api/admin/reset", json=CONFIRM, headers=auth(client, "admin")).json()
    client.__dict__["_tokens"].clear()
    second = client.post("/api/admin/reset", json=CONFIRM, headers=auth(client, "admin")).json()
    assert first["reset_id"] != second["reset_id"]
    ids = set(db.scalars(select(HistoryArchive.reset_id).distinct()))
    assert {first["reset_id"], second["reset_id"]} <= ids
    # The first reset's archive is still complete after the second one.
    count = db.scalar(select(func.count()).where(HistoryArchive.reset_id == first["reset_id"]))
    assert count == sum(first["archived"].values())


def test_archiving_twice_with_one_reset_id_is_idempotent(env):
    _, db = env
    _seed_history(db)
    first = history.archive_history(db, "r1")
    assert history.archive_history(db, "r1") == {}
    assert db.scalar(select(func.count()).select_from(HistoryArchive)) == sum(first.values())


@pytest.mark.parametrize(
    ("environment", "enabled", "reason"),
    [
        ("production", True, "outside a local demo"),
        ("container", True, "outside a local demo"),
        ("local", False, "switched off"),
    ],
)
def test_reset_is_refused_outside_an_enabled_local_demo(
    env, monkeypatch, environment, enabled, reason
):
    client, db = env
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", environment)
    monkeypatch.setattr(settings, "demo_reset_enabled", enabled)
    patients = db.scalar(select(func.count()).select_from(Patient))
    token = auth(client, "admin")
    # A flag in the request cannot unlock it.
    response = client.post(
        "/api/admin/reset?force=true", json=CONFIRM | {"patients": 50}, headers=token
    )
    assert response.status_code == 403
    assert reason in response.json()["detail"]["message"]
    assert db.scalar(select(func.count()).select_from(Patient)) == patients
    assert db.scalar(select(func.count()).where(AuditLog.action == "demo_reset_refused")) == 1
    status = client.get("/api/admin/reset", headers=token).json()
    assert status["allowed"] is False and reason in status["reason"]


@pytest.mark.parametrize("phrase", ["", "reset", "RESET DEMO", "reset demo data"])
def test_reset_needs_the_exact_confirmation_phrase(env, phrase):
    client, db = env
    patients = db.scalar(select(func.count()).select_from(Patient))
    response = client.post(
        "/api/admin/reset", json=CONFIRM | {"confirm": phrase}, headers=auth(client, "admin")
    )
    assert response.status_code == 422
    assert db.scalar(select(func.count()).select_from(Patient)) == patients
    missing = client.post("/api/admin/reset", json={}, headers=auth(client, "admin"))
    assert missing.status_code == 422


def test_only_engine_operators_may_reset(env):
    client, _ = env
    for user in ("cm01", "rep01", "compliance1"):
        assert (
            client.post("/api/admin/reset", json=CONFIRM, headers=auth(client, user)).status_code
            == 403
        )


def test_a_database_with_history_but_no_archive_table_is_never_rebuilt(env):
    _, db = env
    _seed_history(db)
    HistoryArchive.__table__.drop(db.connection())
    with pytest.raises(history.HistoryNotProtected):
        history.archive_history(db, "r2")
    db.rollback()


def test_a_failed_backup_changes_nothing(env, monkeypatch):
    client, db = env
    from app import backup

    def broken(_db):
        raise OSError("disk full")

    monkeypatch.setattr(backup, "before_reset", broken)
    patients = db.scalar(select(func.count()).select_from(Patient))
    response = client.post("/api/admin/reset", json=CONFIRM, headers=auth(client, "admin"))
    assert response.status_code == 503 and response.json()["detail"]["code"] == "backup_failed"
    assert db.scalar(select(func.count()).select_from(Patient)) == patients
    assert jobs.active(db) is None  # the engine lock was released


def test_archive_is_readable_by_auditors_with_patient_rows_withheld(env):
    client, db = env
    _seed_history(db)
    client.post("/api/admin/reset", json=CONFIRM, headers=auth(client, "admin"))
    client.__dict__["_tokens"].clear()
    page = client.get("/api/audit/archive", headers=auth(client, "admin"))
    assert page.status_code == 200 and page.json()["available"] is True
    items = {i["action"]: i for i in page.json()["items"]}
    assert (
        items["patient_viewed"].get("withheld") is True and "reason" not in items["patient_viewed"]
    )
    assert items["nba_approved"]["reason"] == "history"
    compliance = client.get("/api/audit/archive", headers=auth(client, "compliance1")).json()
    assert all(i["entity_id"] is None for i in compliance["items"])  # not identified
    jobs_page = client.get("/api/audit/archive?table=job", headers=auth(client, "admin")).json()
    assert jobs_page["total"] >= 1 and "params" not in jobs_page["items"][0]
    for user in ("cm01", "rep01"):
        assert client.get("/api/audit/archive", headers=auth(client, user)).status_code == 403
    assert (
        client.get("/api/audit/archive?table=user", headers=auth(client, "admin")).status_code
        == 422
    )


# --- PostgreSQL: the database itself refuses to lose history -------------------------------

pg = pytest.mark.skipif(
    not os.environ.get("NBA_TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="database triggers exist on PostgreSQL only (NBA_TEST_DATABASE_URL)",
)


@pg
def test_postgres_refuses_to_change_or_delete_archived_history():
    db = new_session()
    db.add(HistoryArchive(reset_id="r", table_name="audit_log", original_id=1, row={"a": 1}))
    db.commit()
    for statement in (
        "UPDATE history_archive SET row = '{}'",
        "DELETE FROM history_archive",
        "TRUNCATE history_archive",
    ):
        with pytest.raises(Exception, match="append-only"):
            db.execute(text(statement))
        db.rollback()
    assert db.scalar(select(func.count()).select_from(HistoryArchive)) == 1
    db.close()


@pg
def test_postgres_lets_only_erasure_anonymise_archived_rows():
    from app.core import history_guard

    db = new_session()
    db.add(HistoryArchive(reset_id="r", table_name="audit_log", original_id=1, row={"a": 1}))
    db.commit()
    history_guard.allow_erasure(db)
    db.execute(text("""UPDATE history_archive SET row = '{"a": 2}'"""))
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("DELETE FROM history_archive"))
    db.rollback()
    # The flag is transaction-local: the next transaction is strict again.
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("UPDATE history_archive SET row = '{}'"))
    db.rollback()
    db.close()


@pg
def test_postgres_refuses_to_delete_audit_rows_that_were_not_archived():
    db = new_session()
    db.add(AuditLog(ts=utcnow(), entity_type="user", entity_id="1", action="x", actor="a",
                    actor_role="admin"))  # fmt: skip
    db.commit()
    for statement, match in (
        ("DELETE FROM audit_log", "only after they are archived"),
        ("TRUNCATE audit_log", "cannot be truncated"),
    ):
        with pytest.raises(Exception, match=match):
            db.execute(text(statement))
        db.rollback()
    # Erasure may still anonymise rows in place.
    db.execute(text("UPDATE audit_log SET actor = 'deleted'"))
    db.commit()
    # Inside a transaction that archived them first, deletion is allowed.
    history.archive_history(db, "r3")
    db.execute(text("DELETE FROM audit_log"))
    db.commit()
    assert db.scalar(select(func.count()).select_from(AuditLog)) == 0
    assert db.scalar(select(func.count()).select_from(HistoryArchive)) == 1
    db.close()


# --- Archived audit rows: masking for non-identified readers, and erasure -------------------

SYNTHETIC_EMAIL = "erin.archive@example.org"


def _identifying_row(db, email=SYNTHETIC_EMAIL, patient_id="PAT_R009901", user_id="9901"):
    """Shaped like an administrator's `assignments_changed` row on a patient account."""
    db.add(
        AuditLog(ts=utcnow(), entity_type="user", entity_id=user_id, action="assignments_changed",
                 actor="admin@admin.com", actor_role="admin", reason=f"Reassigned {email}",
                 detail={"account": email, "before": {"id": patient_id}, "hcp_id": "HCP_000001"})
    )  # fmt: skip
    db.commit()


def test_archived_audit_is_masked_like_the_live_audit_for_non_identified_readers(env):
    client, db = env
    _identifying_row(db)
    live = client.get("/api/audit", headers=auth(client, "compliance1")).text
    assert SYNTHETIC_EMAIL not in live and "PAT_R009901" not in live  # the live audit masks
    history.archive_history(db, "masking")
    db.commit()
    archived = client.get("/api/audit/archive", headers=auth(client, "compliance1"))
    assert archived.status_code == 200
    for value in (SYNTHETIC_EMAIL, "PAT_R009901", "HCP_000001"):
        assert value not in archived.text
    row = next(i for i in archived.json()["items"] if i["action"] == "assignments_changed")
    assert row["detail"]["account"] == "[email]" and "[email]" in row["reason"]
    # Readers allowed to identify still see the archived row as it was.
    admin = client.get("/api/audit/archive", headers=auth(client, "admin")).text
    assert SYNTHETIC_EMAIL in admin


def test_erasure_also_anonymises_the_archived_copies_of_audit_rows(env):
    from conftest import ADULT_DOB, PASSWORD, PATIENT_AGREEMENTS, challenge_of, signed_in, verify

    client, db = env
    email = "archived.erase@example.org"
    body = {
        "name": "Archie Erased", "email": email, "date_of_birth": ADULT_DOB, "password": PASSWORD,
        "confirm_password": PASSWORD, **PATIENT_AGREEMENTS,
    }  # fmt: skip
    session = signed_in(verify(client, challenge_of(client.post("/api/auth/signup", json=body))))
    uid, pid = session["user"]["id"], session["user"]["patient_id"]
    _identifying_row(db, email=email, patient_id=pid, user_id=str(uid))
    history.archive_history(db, "before-erasure")
    db.commit()
    deleted = client.request(
        "DELETE", f"/api/admin/users/{uid}", json={"confirm_email": email},
        headers=auth(client, "admin"),
    )  # fmt: skip
    assert deleted.status_code == 200, deleted.text
    archived = client.get("/api/audit/archive", headers=auth(client, "admin")).text
    assert email not in archived and pid not in archived
    stored = [r.row for r in db.scalars(select(HistoryArchive))]
    assert not any(email in str(r) or pid in str(r) for r in stored)
    row = next(r for r in stored if r.get("action") == "assignments_changed" and
               r.get("actor") == "admin@admin.com" and "deleted patient" in str(r))  # fmt: skip
    assert row["entity_id"] == f"deleted patient #{uid}"
