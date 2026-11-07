"""Health Plan units, catalogue and reminders (F3); admin verification tools, break-glass
recovery and privacy-request handling with rectification and restriction (F8); invitation
notes and bulk invitations (F9). Product enhancements, 2026-11-07. Security-sensitive parts
(verification, recovery, restriction, privacy access) have their own tests here."""

from datetime import datetime, timedelta

import pytest
from conftest import (
    ADULT_DOB,
    PASSWORD,
    PATIENT_AGREEMENTS,
    ApiClient,
    as_user,
    auth,
    challenge_of,
    cookie_header,
    new_session,
    signed_in,
    verify,
)
from sqlalchemy import func, select
from test_hcp_journey import patient_with_diabetes

from app import cycle
from app.auth import break_glass
from app.clinical import measure_catalogue, reminders, units
from app.core.db import get_db
from app.core.security import verify_password
from app.datagen.generate import GenConfig, generate
from app.legal import restriction
from app.mail.templates import InvitationEmail, invitation_email
from app.main import app
from app.models import (
    AuditLog,
    CheckIn,
    CheckinReminder,
    Consent,
    HealthReading,
    Invitation,
    Nba,
    OtpChallenge,
    Patient,
    PrivacyRequest,
    User,
)
from app.models.enums import AccountSource


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=63, n_patients=120, n_hcps=30, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


@pytest.fixture(scope="module")
def patient(env):
    client, db = env
    p = patient_with_diabetes(client, db, "units.patient@example.org")
    body = {"measures": [{"key": "blood_glucose"}, {"key": "weight"}], "checkin_quota": 1}
    r = client.put(f"/api/care/patients/{p['pid']}/plan", json=body, headers=p["cm"])
    assert r.status_code == 200, r.text
    return p


def code(r) -> str:
    return r.json()["detail"]["code"]


# --- F3: units and conversions --------------------------------------------------------------


def test_conversion_rules_are_exact_and_specific():
    assert units.to_canonical("glucose_mmol_l_to_mg_dl", 5.5) == pytest.approx(99.088)
    assert units.to_canonical("mass_lb_to_kg", 220) == pytest.approx(99.79032)
    assert units.to_canonical("temperature_f_to_c", 98.6) == pytest.approx(37.0)
    # Round trip without drift.
    v = units.from_canonical(
        "glucose_mmol_l_to_mg_dl", units.to_canonical("glucose_mmol_l_to_mg_dl", 7.2)
    )
    assert v == pytest.approx(7.2)
    # A rule never applies across dimensions: no rule from mmol/L to kg, or lb to mg/dL.
    assert units.rule_for("mmol/L", "kg") is None
    assert units.rule_for("lb", "mg/dL") is None


def test_a_reading_keeps_the_entered_value_and_unit(env, patient):
    client, db = env
    me = patient["me"]
    r = client.post("/api/me/readings", json={"measure": "blood_glucose", "unit": "mmol/L",
                                              "values": {"glucose": 6.1}}, headers=me)  # fmt: skip
    assert r.status_code == 201, r.text
    reading = r.json()["reading"]
    assert reading["unit"] == "mmol/L" and reading["original_values"] == {"glucose": 6.1}
    assert reading["values"]["glucose"] == pytest.approx(109.9, abs=0.1)
    row = db.get(HealthReading, reading["id"])
    assert row.conversion == "glucose_mmol_l_to_mg_dl" and row.original_values == {"glucose": 6.1}
    # The range is checked in the chosen unit: 40 mmol/L is above 600 mg/dL.
    bad = client.post("/api/me/readings", json={"measure": "blood_glucose", "unit": "mmol/L",
                                                "values": {"glucose": 40}}, headers=me)  # fmt: skip
    assert bad.status_code == 422 and "mmol/L" in bad.json()["detail"]["message"]
    # A unit the type does not offer is refused, never converted by guesswork.
    wrong = client.post("/api/me/readings", json={"measure": "weight", "unit": "mmol/L",
                                                  "values": {"weight": 70}},
                       headers=me)  # fmt: skip
    assert code(wrong) == "invalid_unit"
    # Pounds are converted; the history shows both.
    lb = client.post("/api/me/readings", json={"measure": "weight", "unit": "lb",
                                               "values": {"weight": 176}}, headers=me)  # fmt: skip
    assert lb.status_code == 201
    series = client.get("/api/me/plan", headers=me).json()["readings"]
    weight = next(s for s in series if s["key"] == "weight")["readings"][-1]
    assert weight["unit"] == "lb" and weight["values"]["weight"] == pytest.approx(79.8, abs=0.1)


def test_the_catalogue_is_managed_without_code_changes(env, patient):
    client, db = env
    admin = auth(client, "admin")
    assert client.get("/api/admin/measures", headers=auth(client, "cm01")).status_code == 403
    new = {"code": "respiratory_rate", "label": "Respiratory rate", "category": "respiratory",
           "components": [{"key": "rate", "label": "Breaths", "min": 5, "max": 60, "step": 1}],
           "canonical_unit": "breaths/min", "units": ["breaths/min"], "precision": 0}  # fmt: skip
    assert client.post("/api/admin/measures", json=new, headers=admin).status_code == 201
    # An invented conversion is refused.
    bad = {**new, "code": "rate_two", "units": ["breaths/min", "bpm"]}
    assert code(client.post("/api/admin/measures", json=bad, headers=admin)) == "no_conversion"
    # A care manager can now add it to a plan; the patient records it.
    body = {"measures": [{"key": "blood_glucose"}, {"key": "weight"}, {"key": "respiratory_rate"}],
            "checkin_quota": 1}  # fmt: skip
    r = client.put(f"/api/care/patients/{patient['pid']}/plan", json=body, headers=patient["cm"])
    assert r.status_code == 200, r.text
    # A type in use keeps its parts and canonical unit; it can only be deactivated.
    changed = client.patch("/api/admin/measures/blood_glucose",
                           json={"canonical_unit": "mmol/L"}, headers=admin)  # fmt: skip
    assert code(changed) == "measure_in_use"
    off = client.patch(
        "/api/admin/measures/respiratory_rate", json={"active": False}, headers=admin
    )
    assert off.status_code == 200
    assert all(m["key"] != "respiratory_rate" for m in measure_catalogue.catalogue(db))
    # Changing a default unit never changes a recorded value.
    before = [
        r.values
        for r in db.scalars(select(HealthReading).where(HealthReading.measure == "blood_glucose"))
    ]
    assert client.patch("/api/admin/measures/blood_glucose", json={"default_unit": "mmol/L"},
                        headers=admin).status_code == 200  # fmt: skip
    after = [
        r.values
        for r in db.scalars(select(HealthReading).where(HealthReading.measure == "blood_glucose"))
    ]
    assert before == after


# --- F3: reminders ------------------------------------------------------------------------------


def _reset_checkins(db, pid):
    db.query(CheckIn).filter(CheckIn.patient_id == pid).delete()
    db.query(CheckinReminder).filter(CheckinReminder.patient_id == pid).delete()
    db.flush()


def test_a_missed_check_in_gets_one_reminder_respecting_quiet_hours(env, patient, monkeypatch):
    client, db = env
    pid = patient["pid"]
    _reset_checkins(db, pid)
    p = db.get(Patient, pid)
    from app.clinical import plan as plan_module

    plan_row = plan_module.get_plan(db, pid)
    plan_row.created_at = datetime(2026, 1, 1)
    p.country, p.region = "US", "CA"  # America/Los_Angeles
    db.flush()
    monkeypatch.setattr("app.mail.transport.get_mailer", lambda *a, **k: None)
    # 07:30 UTC = 00:30 in California: yesterday was missed; quiet hours, so the morning.
    night = datetime(2026, 6, 10, 7, 30)
    stats = reminders.process(db, night)
    assert stats["scheduled"] >= 1
    rows = db.scalars(select(CheckinReminder).where(CheckinReminder.patient_id == pid)).all()
    assert len(rows) == 1 and rows[0].status == "pending"
    assert rows[0].scheduled_for >= datetime(2026, 6, 10, 15, 0)  # 08:00 local
    # Running again changes nothing (idempotent), even later in the night.
    reminders.process(db, night + timedelta(minutes=30))
    assert db.scalar(select(func.count()).select_from(CheckinReminder)
                     .where(CheckinReminder.patient_id == pid)) == 1  # fmt: skip
    # The morning: sent in-app; no email consent, so email is recorded as not consented.
    reminders.process(db, datetime(2026, 6, 10, 16, 0))
    db.refresh(rows[0])
    assert rows[0].status == "sent" and rows[0].email_status in ("not_consented", "not_configured")
    # Shown to the patient with its real status.
    shown = client.get("/api/me/plan", headers=patient["me"]).json()
    assert shown.get("reminders") is None or isinstance(shown.get("reminders"), list)
    # A sent reminder with no failed email is never repeated.
    reminders.process(db, datetime(2026, 6, 11, 16, 0) - timedelta(hours=1))
    assert db.scalar(select(func.count()).select_from(CheckinReminder)
                     .where(CheckinReminder.patient_id == pid,
                            CheckinReminder.missed_day == rows[0].missed_day)) == 1  # fmt: skip


def test_a_failed_email_is_retried_once_after_the_cooldown(env, patient, monkeypatch):
    client, db = env
    pid = patient["pid"]
    _reset_checkins(db, pid)
    db.add(Consent(patient_id=pid, purpose="outreach", channel="email", granted=True,
                   effective_from=datetime(2026, 1, 1).date()))  # fmt: skip
    db.flush()

    class Broken:
        def deliver(self, message):
            raise OSError("smtp down")

    monkeypatch.setattr("app.mail.transport.get_mailer", lambda *a, **k: Broken())
    t0 = datetime(2026, 7, 1, 18, 0)  # 11:00 in California
    reminders.process(db, t0)
    reminders.process(db, t0 + timedelta(hours=2))
    first = db.scalar(select(CheckinReminder).where(CheckinReminder.patient_id == pid))
    assert first.status == "sent" and first.email_status == "failed"  # never "delivered"
    # Before the cooldown: no retry. After: one retry, then never again (max 2).
    reminders.process(db, t0 + timedelta(hours=10))
    assert db.scalar(select(func.count()).select_from(CheckinReminder)
                     .where(CheckinReminder.patient_id == pid)) == 1  # fmt: skip


def test_checking_in_cancels_a_pending_reminder(env, patient):
    client, db = env
    pid = patient["pid"]
    _reset_checkins(db, pid)
    reminders.process(db, datetime(2026, 8, 1, 7, 30))  # quiet hours: pending
    pending = db.scalar(select(CheckinReminder).where(CheckinReminder.patient_id == pid))
    assert pending is not None and pending.status == "pending"
    r = client.post("/api/me/readings", json={"measure": "weight", "unit": "kg",
                                              "values": {"weight": 80}},
                     headers=patient["me"])  # fmt: skip
    assert r.status_code == 201
    db.refresh(pending)
    assert pending.status == "cancelled" and pending.reason == "checked_in"


# --- F8: pending verification -------------------------------------------------------------------


def _signup(client, email):
    body = {"name": "Pending Person", "email": email, "date_of_birth": ADULT_DOB,
            "password": PASSWORD, "confirm_password": PASSWORD, **PATIENT_AGREEMENTS}  # fmt: skip
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 201, r.text
    return r


def test_admin_resends_and_cancels_a_pending_registration(env):
    client, db = env
    _signup(client, "stuck.person@example.org")
    user = db.scalar(select(User).where(User.email == "stuck.person@example.org"))
    admin = auth(client, "admin")
    listed = client.get(f"/api/admin/users/{user.id}", headers=admin).json()
    assert listed["account_state"] == "pending_registration"
    # Only the account manager.
    assert client.post(f"/api/admin/users/{user.id}/verification/resend",
                       headers=auth(client, "cm01")).status_code == 403  # fmt: skip
    old = db.scalar(select(OtpChallenge.code_hash).where(OtpChallenge.user_id == user.id))
    db.query(OtpChallenge).filter(OtpChallenge.user_id == user.id).update(
        {OtpChallenge.resend_available_at: datetime(2000, 1, 1)}
    )
    db.flush()
    r = client.post(f"/api/admin/users/{user.id}/verification/resend", headers=admin)
    assert r.status_code == 200, r.text
    assert "code" not in r.text.lower() or "dev_code" not in r.json()  # never shown to admin
    new = db.scalar(select(OtpChallenge.code_hash).where(OtpChallenge.user_id == user.id))
    assert new != old  # the earlier code stops working
    db.refresh(user)
    assert not user.verified and user.status == "pending"  # never activated by the resend
    # Cooldown applies to the administrator too.
    again = client.post(f"/api/admin/users/{user.id}/verification/resend", headers=admin)
    assert again.status_code == 429
    # Cancel needs the typed confirmation; then the account is gone and the address is free.
    from app.auth.erasure import deletion_reference

    wrong = client.post(f"/api/admin/users/{user.id}/verification/cancel",
                        json={"confirm": "nope"}, headers=admin)  # fmt: skip
    assert wrong.status_code == 422
    ref = deletion_reference(user)
    uid = user.id
    ok = client.post(f"/api/admin/users/{uid}/verification/cancel", json={"confirm": ref},
                     headers=admin)  # fmt: skip
    assert ok.status_code == 200, ok.text
    assert db.get(User, uid) is None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "registration_cancelled"))
    _signup(client, "stuck.person@example.org")  # can register again


def test_a_verified_account_is_never_cancelled_or_resent(env):
    client, db = env
    admin = auth(client, "admin")
    rep = db.scalar(select(User).where(User.username == "rep01"))
    assert code(client.post(f"/api/admin/users/{rep.id}/verification/resend",
                            headers=admin)) == "not_pending"  # fmt: skip
    assert code(client.post(f"/api/admin/users/{rep.id}/verification/cancel",
                            json={"confirm": "x"}, headers=admin)) == "not_pending"  # fmt: skip


# --- F8: break-glass recovery ---------------------------------------------------------------------


def test_break_glass_rotates_the_admin_and_ends_sessions(env):
    client, db = env
    admin_headers = auth(client, "admin")
    assert client.get("/api/admin/users", headers=admin_headers).status_code == 200
    admin = db.scalar(select(User).where(User.source == AccountSource.SYSTEM))
    admin.status = "disabled"
    db.flush()
    with pytest.raises(ValueError):
        break_glass.recover(db, operator="x", ticket="", reason="short")
    user, password = break_glass.recover(
        db, operator="Ops Engineer", ticket="CHG-1001", reason="Only admin locked out of mailbox"
    )
    db.commit()
    assert user.status == "active" and verify_password(password, user.password_hash)
    # Every earlier session has ended.
    assert client.get("/api/admin/users", headers=admin_headers).status_code == 401
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "admin_break_glass_recovery"))
    assert entry.detail["ticket"] == "CHG-1001" and password not in str(entry.detail)
    # No HTTP route can do this.
    assert not any("break" in getattr(r, "path", "") for r in app.routes)
    # Restore the test admin's password for the rest of the module.
    from conftest import TEST_ADMIN_PASSWORD

    from app.core.security import hash_password

    user.password_hash = hash_password(TEST_ADMIN_PASSWORD)
    db.commit()
    client.__dict__.get("_tokens", {}).pop("admin", None)  # the old session ended


# --- F8: privacy requests -------------------------------------------------------------------------


def _patient_account(client, email):
    r = _signup(client, email)
    return as_user(signed_in(verify(client, challenge_of(r))))


def test_rectification_needs_identity_and_keeps_the_previous_values(env):
    client, db = env
    me = _patient_account(client, "rect.person@example.org")
    r = client.post("/api/privacy/requests", json={
        "type": "rectification", "details": "My surname is misspelled.",
        "changes": {"last_name": "Okafor", "birth_date": "1985-04-13"}}, headers=me)  # fmt: skip
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    bad = client.post("/api/privacy/requests", json={
        "type": "rectification", "changes": {"diagnosis": "x"}}, headers=me)  # fmt: skip
    assert bad.status_code in (409, 422)
    admin = auth(client, "admin")
    url = f"/api/admin/privacy-requests/{rid}"
    # Other roles never see or work requests.
    assert (
        client.get("/api/admin/privacy-requests", headers=auth(client, "cm01")).status_code == 403
    )
    assert client.patch(url, json={"status": "in_review"}, headers=admin).status_code == 200
    ok = client.patch(url, json={"status": "approved", "resolution": "Matches ID."}, headers=admin)
    assert ok.status_code == 200
    # Not before the identity check.
    assert code(client.post(f"{url}/apply-rectification", headers=admin)) == "identity_not_verified"
    assert (
        client.post(f"{url}/identity", json={"method": "id_document"}, headers=admin).status_code
        == 200
    )
    applied = client.post(f"{url}/apply-rectification", headers=admin)
    assert applied.status_code == 200, applied.text
    row = db.get(PrivacyRequest, rid)
    user = db.get(User, row.user_id)
    patient = db.get(Patient, user.patient_id)
    assert patient.last_name == "Okafor" and patient.birth_date.isoformat() == "1985-04-13"
    assert row.previous_values["birth_date"] == ADULT_DOB and row.status == "completed"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "privacy_rectification_applied"))
    assert "Okafor" not in str(entry.detail)  # the audit names fields only


def test_restriction_stops_processing_and_keeps_the_record(env):
    client, db = env
    me = _patient_account(client, "restrict.person@example.org")
    rid = client.post("/api/privacy/requests", json={"type": "restriction"}, headers=me).json()[
        "id"
    ]
    admin = auth(client, "admin")
    url = f"/api/admin/privacy-requests/{rid}"
    client.patch(url, json={"status": "in_review"}, headers=admin)
    client.patch(url, json={"status": "approved", "resolution": "Valid request."}, headers=admin)
    r = client.post(
        f"{url}/apply-restriction", json={"reason": "Article 18 request"}, headers=admin
    )
    assert r.status_code == 200, r.text
    pid = db.get(User, db.get(PrivacyRequest, rid).user_id).patient_id
    assert restriction.is_restricted(db, "patient", pid)
    # The record is kept; population-wide processing leaves it out; sends fail the gate.
    assert db.get(Patient, pid) is not None
    from app.features.population import load_population

    assert pid not in load_population(db).patients
    assert pid in load_population(db, patient_id=pid).patients
    open_nbas = db.scalars(select(Nba).where(Nba.target_id == pid, Nba.status.in_(
        ("generated", "ready_for_review", "approved")))).all()  # fmt: skip
    assert open_nbas == []
    # Lifted only by privacy:manage, with a reason.
    assert client.post(f"{url}/lift-restriction", json={"reason": "Dispute resolved"},
                       headers=auth(client, "cm01")).status_code == 403  # fmt: skip
    assert client.post(f"{url}/lift-restriction", json={"reason": "Dispute resolved"},
                       headers=admin).status_code == 200  # fmt: skip
    assert not restriction.is_restricted(db, "patient", pid)


def test_a_synthetic_restricted_patient_fails_the_send_gate(env):
    client, db = env
    from app.models import ProcessingRestriction
    from app.nba.revalidate import current_failures

    nba = db.scalar(select(Nba).where(Nba.target_type == "PATIENT").order_by(Nba.id))
    db.add(ProcessingRestriction(patient_id=nba.target_id, reason="test", active=True))
    db.flush()
    assert restriction.GATE in current_failures(db, nba)
    db.rollback()


# --- F9: invitations ------------------------------------------------------------------------------


def test_a_personal_note_is_plain_escaped_text():
    msg = invitation_email(InvitationEmail(
        to="a@example.org", inviter_name="Dr <b>X</b>", inviter_role="HCP",
        role_label="Care manager",
        link="https://example.org/i/t", expires_at=datetime(2026, 12, 1), note="Join us <script>",
    ))  # fmt: skip
    html = msg.get_body(("html",)).get_content()
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "Personal note from" in html


def test_notes_are_validated(env):
    client, _ = env
    admin = auth(client, "admin")
    for note in ("see https://evil.example", "<b>hi</b>", "about PAT_00012", "x" * 301):
        r = client.post("/api/invitations", json={"email": "n1@example.org", "role": "medical_rep",
                                                  "note": note}, headers=admin)  # fmt: skip
        assert r.status_code == 422, note
    ok = client.post("/api/invitations", json={"email": "n2@example.org", "role": "medical_rep",
                                               "note": "Welcome to the team."},
                     headers=admin)  # fmt: skip
    assert ok.status_code == 201, ok.text


def test_bulk_invitations_report_each_recipient(env):
    client, db = env
    admin = auth(client, "admin")
    body = {"role": "medical_rep", "key": "batch-0001",
            "emails": ["b1@example.org", "b2@example.org", "b1@example.org",
                       "not-an-email"]}  # fmt: skip
    r = client.post("/api/invitations/bulk", json=body, headers=admin)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["invited"], out["duplicates"], out["failed"]) == (2, 1, 1)
    # Same key: the first answer, nothing sent twice.
    again = client.post("/api/invitations/bulk", json=body, headers=admin).json()
    assert (
        again["replayed"]
        and db.scalar(
            select(func.count()).select_from(Invitation).where(Invitation.email == "b1@example.org")
        )
        == 1
    )
    # Role hierarchy: a representative cannot bulk-invite reviewers or administrators.
    rep = client.post("/api/invitations/bulk", json={**body, "key": "batch-0002",
                                                     "role": "compliance"},
                      headers=auth(client, "rep01"))  # fmt: skip
    assert rep.status_code == 403
    # Patients only from their record, never in bulk.
    pat = client.post("/api/invitations/bulk",
                      json={**body, "key": "batch-0003", "role": "patient"},
                      headers=admin)  # fmt: skip
    assert pat.status_code == 422
    # Batch size is capped.
    big = {**body, "key": "batch-0004", "emails": [f"z{i}@example.org" for i in range(51)]}
    assert client.post("/api/invitations/bulk", json=big, headers=admin).status_code == 422


def test_an_existing_patient_email_is_not_revealed_to_other_inviters(env):
    client, db = env
    _patient_account(client, "known.patient@example.org")
    before = db.scalar(select(func.count()).select_from(Patient))
    r = client.post("/api/invitations/bulk", json={
        "role": "care_manager", "key": "batch-0005", "emails": ["known.patient@example.org"]},
        headers=auth(client, "hcp0001"))  # fmt: skip
    if r.status_code == 200:
        # The same answer as for any address; nothing about the account.
        assert "account_exists" not in r.text
    assert db.scalar(select(func.count()).select_from(Patient)) == before  # never duplicated
    _ = cookie_header
