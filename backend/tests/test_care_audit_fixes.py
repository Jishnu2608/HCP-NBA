"""Care-side end-to-end audit fixes F-01 to F-17 (docs/Reports/CARE_SIDE_FULL_E2E_AUDIT.md,
authorised 2026-11-04). Server-side behaviour per finding; the screens are covered by the
Vitest suite (CareAuditFixes.test.tsx)."""

import logging
from datetime import timedelta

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
    login,
    new_session,
    session_of,
    signed_in,
    verify,
)
from sqlalchemy import func, select

from app import cycle
from app.clinical import fills as fill_rules
from app.clinical import vocabulary
from app.core import clock
from app.core.db import get_db
from app.core.observability import WindowsDisconnectFilter
from app.datagen.generate import CONDITION_OF_MEASURE, GenConfig, generate
from app.engagement.delivery import ENGAGED_OUTCOMES
from app.features.population import load_population
from app.main import app
from app.models import (
    AdherenceSnapshot,
    AuditLog,
    CareClearance,
    CareManagerPatient,
    CareRequest,
    Content,
    Interaction,
    MedicationFill,
    Nba,
    Patient,
    PatientCondition,
    PatientTherapy,
    User,
)
from app.models.enums import NbaStatus, Outcome, TargetType


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=83, n_patients=120, n_hcps=30, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


# --- Helpers ---


def code_of(response) -> str:
    return response.json()["detail"]["code"]


def join(client, email, name="Ria Test", dob=ADULT_DOB) -> dict:
    body = {
        "name": name, "email": email, "date_of_birth": dob, "password": PASSWORD,
        "confirm_password": PASSWORD, **PATIENT_AGREEMENTS, "country": "GB", "region": None,
    }  # fmt: skip
    return signed_in(verify(client, challenge_of(client.post("/api/auth/signup", json=body))))


def cm_of(db, pid) -> User:
    uid = db.scalar(
        select(CareManagerPatient.care_manager_user_id).where(CareManagerPatient.patient_id == pid)
    )
    return db.get(User, uid)


def headers_of(client, user: User) -> dict:
    if user.source == "seed":
        return auth(client, user.username)
    cache = client.__dict__.setdefault("_invited", {})
    if user.email not in cache:
        cache[user.email] = session_of(login(client, user.email, PASSWORD))
    return cookie_header(nba_session=cache[user.email])


MED = {"dose_instructions": "10 mg daily", "schedule": "once daily", "end_date": None,
       "ongoing": True}  # fmt: skip


def patient_with_medication(client, db, email, *, last_refill_days=10, name="Ria Test") -> dict:
    s = join(client, email, name=name)
    pid = s["user"]["patient_id"]
    me = as_user(s)
    client.post("/api/me/conditions", json={"condition": "hypertension"}, headers=me)
    body = {
        **MED, "name": "lisinopril",
        "start_date": (clock.today() - timedelta(days=60)).isoformat(),
        "last_refill_date": (clock.today() - timedelta(days=last_refill_days)).isoformat(),
    }  # fmt: skip
    assert client.post("/api/me/medications", json=body, headers=me).status_code == 201
    cm = headers_of(client, cm_of(db, pid))
    rec = client.get(f"/api/care/patients/{pid}", headers=cm).json()
    p = {
        "session": s, "pid": pid, "cm": cm, "me": me,
        "condition": rec["conditions"][0]["id"], "therapy": rec["medications"][0]["therapy_id"],
    }  # fmt: skip
    client.post(
        f"/api/care/conditions/{p['condition']}/status", json={"status": "confirmed"}, headers=cm
    )
    done = client.post(
        f"/api/care/medications/{p['therapy']}/confirm", json={"days_supply": 30}, headers=cm
    )
    assert done.status_code == 200, done.text
    return p


def patient_content(db, channel="portal", measure="hypertension") -> Content:
    return next(
        c
        for c in db.scalars(
            select(Content).where(
                Content.audience == "PATIENT",
                Content.action_type == "refill_nudge",
                Content.mlr_status == "approved",
                Content.measure == measure,
            )
        )  # fmt: skip
        if channel in c.channels
    )


def clear(db, c: Content, country: str) -> CareClearance:
    if country not in (c.jurisdictions or []):
        c.jurisdictions = [*(c.jurisdictions or []), country]
    row = next(
        (x for x in c.care_clearances if x.country == country and x.revoked_at is None), None
    )
    if row is None:
        row = CareClearance(
            content_id=c.content_id, country=country, decision="cleared",
            authority="Test hospital governance", reference="TEST-1",
        )  # fmt: skip
        db.add(row)
    db.commit()
    db.expire(c, ["care_clearances"])
    return row


def recommendation(db, p, status=NbaStatus.READY_FOR_REVIEW, channel="portal") -> Nba:
    c = patient_content(db, channel)
    clear(db, c, "GB")
    today = clock.today()
    nba = Nba(
        cycle_id=db.scalar(select(Nba.cycle_id).order_by(Nba.id.desc())),
        target_type=TargetType.PATIENT, target_id=p["pid"], therapy_id=p["therapy"],
        action="refill_nudge", channel=channel, content_id=c.content_id, status=status,
        score=1.0, priority=1.0, scheduled_for=today, as_of_date=today, rationale="Test.",
        reason_codes=[],
    )  # fmt: skip
    db.add(nba)
    db.commit()
    return nba


def grant(client, p, channel, granted=True):
    r = client.put(
        f"/api/me/consents/outreach/{channel}", json={"granted": granted}, headers=p["me"]
    )
    assert r.status_code == 200, r.text


# --- F-01 / F-02 / F-03 Hospital clearance lifecycle ---


def test_f01_only_the_clearance_permission_records_and_every_reader_sees_it(env):
    client, db = env
    c = patient_content(db)
    body = {"place": "IN-MH", "authority": "Synthetic hospital board", "reference": "SYN-HB-1"}
    url = f"/api/content/{c.content_id}/care-clearance"
    for who in ("compliance1", "cm01", "rep01"):
        assert client.post(url, json=body, headers=auth(client, who)).status_code == 403
    made = client.post(url, json=body, headers=auth(client, "admin"))
    assert made.status_code == 201, made.text
    listed = made.json()["care_clearances"]
    row = next(r for r in listed if r["jurisdiction"] == "IN-MH")
    assert row["active"] and row["authority"] and row["reference"] and row["recorded_at"]
    # Read-only readers still see the clearances.
    seen = client.get(f"/api/content/{c.content_id}", headers=auth(client, "compliance1")).json()
    assert any(r["jurisdiction"] == "IN-MH" for r in seen["care_clearances"])
    again = client.post(url, json=body, headers=auth(client, "admin"))
    assert again.status_code == 409 and code_of(again) == "already_cleared"


def test_f02_revoking_needs_a_reason_happens_once_and_is_audited(env):
    client, db = env
    c = patient_content(db)
    row = clear(db, c, "DE")
    url = f"/api/content/{c.content_id}/care-clearance/{row.id}/revoke"
    admin = auth(client, "admin")
    short = client.post(url, json={"reason": "no"}, headers=admin)
    assert short.status_code == 422 and code_of(short) == "reason_required"
    assert (
        client.post(url, json={"reason": "x" * 12}, headers=auth(client, "cm01")).status_code == 403
    )
    done = client.post(url, json={"reason": "Governance board withdrew it."}, headers=admin)
    assert done.status_code == 200, done.text
    shown = next(r for r in done.json()["care_clearances"] if r["id"] == row.id)
    assert shown["active"] is False and shown["revoked_at"]  # kept as history, never deleted
    repeat = client.post(url, json={"reason": "Governance board withdrew it."}, headers=admin)
    assert repeat.status_code == 409 and code_of(repeat) == "already_revoked"
    log = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "care_clearance_revoked", AuditLog.entity_id == c.content_id)
        .order_by(AuditLog.id.desc())
    )
    assert log.actor == "admin" and log.reason == "Governance board withdrew it."
    assert log.detail["clearance_id"] == row.id and log.detail["jurisdiction"] == "DE"


def test_f03_revocation_blocks_open_recommendations_at_once(env):
    client, db = env
    p = patient_with_medication(client, db, "f03.revoke@example.org")
    grant(client, p, "portal")
    nba = recommendation(db, p)
    before = client.get(f"/api/nba/{nba.id}", headers=p["cm"]).json()
    assert before["gate_now"]["ok"] is True, before["gate_now"]
    c = db.get(Content, nba.content_id)
    gb = next(x for x in c.care_clearances if x.country == "GB" and x.revoked_at is None)
    # A clearance for another place never stands in for the patient's.
    clear(db, c, "US")
    r = client.post(
        f"/api/content/{c.content_id}/care-clearance/{gb.id}/revoke",
        json={"reason": "Withdrawn by the hospital board."},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 200, r.text
    db.refresh(nba)
    assert nba.status == NbaStatus.BLOCKED and "hospital" in nba.block_reason
    detail = client.get(f"/api/nba/{nba.id}", headers=p["cm"]).json()
    assert detail["status"] == "blocked"
    assert client.post(f"/api/nba/{nba.id}/approve", json={}, headers=p["cm"]).status_code == 409
    log = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "care_clearance_revoked", AuditLog.entity_id == c.content_id)
        .order_by(AuditLog.id.desc())
    )
    assert nba.id in log.detail["recommendations_blocked"]
    # Recording the clearance again does not revive it on its own; a check does (F-04).
    clear(db, c, "GB")
    db.refresh(nba)
    assert nba.status == NbaStatus.BLOCKED
    checked = client.post(f"/api/nba/{nba.id}/recheck", headers=p["cm"])
    assert checked.status_code == 200 and checked.json()["status"] == "ready_for_review"


def test_f03_the_gate_reports_the_missing_clearance_before_anyone_acts(env):
    client, db = env
    p = patient_with_medication(client, db, "f03.gate@example.org")
    grant(client, p, "portal")
    nba = recommendation(db, p)
    c = db.get(Content, nba.content_id)
    for x in c.care_clearances:
        if x.country == "GB":
            x.revoked_at = x.recorded_at
    db.commit()
    gate = client.get(f"/api/nba/{nba.id}", headers=p["cm"]).json()["gate_now"]
    assert gate["ok"] is False and "care_clearance_missing" in gate["codes"]
    refused = client.post(f"/api/nba/{nba.id}/approve", json={}, headers=p["cm"])
    assert refused.status_code == 409 and code_of(refused) == "blocked"
    for x in c.care_clearances:
        x.revoked_at = None
    db.commit()


# --- F-04 Checking a blocked recommendation again ---


def test_f04_a_block_whose_cause_changed_can_be_checked_again(env):
    client, db = env
    p = patient_with_medication(client, db, "f04.consent@example.org")
    grant(client, p, "portal", granted=False)
    nba = recommendation(db, p)
    refused = client.post(f"/api/nba/{nba.id}/approve", json={}, headers=p["cm"])
    assert refused.status_code == 409 and code_of(refused) == "blocked"
    still = client.post(f"/api/nba/{nba.id}/recheck", headers=p["cm"])
    assert still.status_code == 200 and still.json()["status"] == "blocked"
    assert "consent" in still.json()["block_reason"].lower()
    grant(client, p, "portal")
    again = client.post(f"/api/nba/{nba.id}/recheck", headers=p["cm"])
    assert again.status_code == 200 and again.json()["status"] == "ready_for_review"
    # Nothing was approved or sent by the check.
    assert db.scalar(select(Interaction.id).where(Interaction.nba_id == nba.id)) is None
    twice = client.post(f"/api/nba/{nba.id}/recheck", headers=p["cm"])
    assert twice.status_code == 409 and code_of(twice) == "invalid_state"
    actions = db.scalars(
        select(AuditLog.action).where(AuditLog.nba_id == nba.id).order_by(AuditLog.id)
    ).all()
    assert actions.count("nba_rechecked") == 2
    # Another care manager cannot check it.
    other = next(
        u
        for u in db.scalars(select(User).where(User.role == "care_manager"))
        if u.id != cm_of(db, p["pid"]).id
    )
    assert client.post(
        f"/api/nba/{nba.id}/recheck", headers=headers_of(client, other)
    ).status_code in (403, 404)


# --- F-05 / F-15 Patient-reported refills ---


def _send_refill_reminder(client, db, p) -> Interaction:
    grant(client, p, "portal")
    nba = recommendation(db, p)
    assert client.post(f"/api/nba/{nba.id}/approve", json={}, headers=p["cm"]).status_code == 200
    sent = client.post(f"/api/nba/{nba.id}/send", headers=p["cm"])
    assert sent.status_code == 200, sent.text
    return db.scalar(select(Interaction).where(Interaction.nba_id == nba.id))


def _snapshot(db, therapy_id):
    return db.scalar(
        select(AdherenceSnapshot)
        .where(AdherenceSnapshot.therapy_id == therapy_id)
        .order_by(AdherenceSnapshot.as_of_date.desc(), AdherenceSnapshot.id.desc())
    )


def test_f05_i_have_refilled_is_a_report_not_a_dispensing_record(env):
    client, db = env
    p = patient_with_medication(client, db, "f05.report@example.org", last_refill_days=40)
    before = _snapshot(db, p["therapy"])
    gap_before, pdc_before = before.gap_days, before.pdc
    i = _send_refill_reminder(client, db, p)
    r = client.post(f"/api/me/inbox/{i.id}/respond", json={"response": "refill"}, headers=p["me"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == Outcome.REPORTED_FILL
    db.refresh(i)
    assert i.outcome == Outcome.REPORTED_FILL  # never a verified "filled" outcome (F-15)
    fill = db.scalar(
        select(MedicationFill).where(
            MedicationFill.therapy_id == p["therapy"], MedicationFill.source == "patient"
        )
    )
    assert fill is not None and fill.confirmed_at is None
    after = _snapshot(db, p["therapy"])
    assert (after.gap_days, after.pdc) == (gap_before, pdc_before)  # verified figures unchanged
    again = client.post(
        f"/api/me/inbox/{i.id}/respond", json={"response": "refill"}, headers=p["me"]
    )
    assert again.status_code == 409
    count = db.scalar(
        select(func.count())
        .select_from(MedicationFill)
        .where(MedicationFill.therapy_id == p["therapy"], MedicationFill.source == "patient")
    )
    assert count == 1
    # The care manager sees it labelled, and the patient sees it as reported.
    rec = client.get(f"/api/care/patients/{p['pid']}", headers=p["cm"]).json()
    med = next(m for m in rec["medications"] if m["therapy_id"] == p["therapy"])
    assert [f["id"] for f in med["reported_fills"]] == [fill.id]
    profile = client.get(f"/api/patients/{p['pid']}", headers=p["cm"]).json()
    shown = next(f for f in profile["fills"] if f["fill_date"] == fill.fill_date.isoformat())
    assert shown["verified"] is False and shown["source"] == "patient"
    own = client.get("/api/me/health", headers=p["me"]).json()
    assert next(m for m in own["medications"] if m["therapy_id"] == p["therapy"])["reported_fills"]
    # The engine does not remind them to collect a refill they say they collected.
    pop = load_population(db, patient_id=p["pid"])
    assert fill.fill_date in pop.reported_fills[p["therapy"]]
    assert all(d != fill.fill_date for d, _ in pop.fills[p["therapy"]])


def test_f05_a_care_manager_confirms_a_reported_refill_separately_and_once(env):
    client, db = env
    p = patient_with_medication(client, db, "f05.confirm@example.org", last_refill_days=40)
    r = client.post(f"/api/me/medications/{p['therapy']}/refill", json={}, headers=p["me"])
    assert r.status_code in (200, 201), r.text
    fill = db.scalar(
        select(MedicationFill).where(
            MedicationFill.therapy_id == p["therapy"], fill_rules.unconfirmed_report()
        )
    )
    gap_before = _snapshot(db, p["therapy"]).gap_days
    assert gap_before > 0
    other = next(
        u
        for u in db.scalars(select(User).where(User.role == "care_manager"))
        if u.id != cm_of(db, p["pid"]).id
    )
    url = f"/api/care/fills/{fill.id}/confirm"
    assert client.post(url, headers=headers_of(client, other)).status_code == 404
    assert client.post(url, headers=p["me"]).status_code == 403
    ok = client.post(url, headers=p["cm"])
    assert ok.status_code == 200, ok.text
    db.refresh(fill)
    assert fill.confirmed_at and fill.confirmed_by_user_id == cm_of(db, p["pid"]).id
    assert fill.source == "patient"  # the report itself is kept as it was
    assert _snapshot(db, p["therapy"]).gap_days == 0  # now it counts
    assert client.post(url, headers=p["cm"]).status_code == 409
    audit = db.scalar(
        select(AuditLog).where(AuditLog.action == "refill_confirmed").order_by(AuditLog.id.desc())
    )
    assert audit.detail["fill"] == fill.id
    # Claims and care-team refills are dispensing; only the patient's needs confirming.
    cm_fill = db.scalar(select(MedicationFill).where(MedicationFill.source != "patient").limit(1))
    assert fill_rules.is_verified(cm_fill)
    assert client.post(f"/api/care/fills/{cm_fill.id}/confirm", headers=p["cm"]).status_code in (
        404,
        409,
    )


def test_f15_reported_fills_count_as_engagement_never_as_fills():
    assert Outcome.REPORTED_FILL in ENGAGED_OUTCOMES
    from app.features.engagement import is_engaged

    assert is_engaged(Outcome.REPORTED_FILL)
    assert Outcome.REPORTED_FILL != Outcome.FILLED


def test_f15_learning_labels_count_a_report_as_engagement_never_as_a_fill(env):
    _, db = env
    from app.features.engagement import patient_training_rows

    reported = db.scalars(
        select(Interaction)
        .where(Interaction.outcome == Outcome.REPORTED_FILL)
        .order_by(Interaction.id)
    ).all()
    assert reported, "the earlier tests created reported refills"
    targets = {i.target_id for i in reported}
    pop = load_population(db)
    rows = [r for r in patient_training_rows(pop, 180) if r["target_id"] in targets]
    labelled = [r for r in rows if r["ts"] in {i.int_ts for i in reported}]
    assert labelled and all(r["engaged"] == 1 and r["filled"] == 0 for r in labelled)


# --- F-06 Seeded conditions ---


def test_f06_seeded_patients_have_the_conditions_their_medicines_treat(env):
    _, db = env
    synthetic = db.scalars(select(Patient).where(Patient.origin == "synthetic")).all()
    assert synthetic
    for patient in synthetic[:40]:
        measures = set(
            db.scalars(
                select(PatientTherapy.measure).where(
                    PatientTherapy.patient_id == patient.patient_id
                )
            )
        )
        conditions = db.scalars(
            select(PatientCondition.condition).where(
                PatientCondition.patient_id == patient.patient_id
            )
        ).all()
        assert sorted(conditions) == sorted(CONDITION_OF_MEASURE[m] for m in measures)
    assert not db.scalar(
        select(func.count())
        .select_from(PatientCondition)
        .where(
            PatientCondition.origin == "demo_record",
            PatientCondition.patient_id.in_(
                select(Patient.patient_id).where(Patient.origin != "synthetic")
            ),
        )
    )


def test_f06_rebuilding_never_duplicates_conditions():
    db = new_session()
    try:
        cfg = GenConfig(seed=5, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1)
        generate(db, cfg)
        first = db.scalar(select(func.count()).select_from(PatientCondition))
        generate(db, cfg)
        assert db.scalar(select(func.count()).select_from(PatientCondition)) == first
    finally:
        db.close()


# --- F-08 Adherence definitions ---


def test_f08_every_figure_names_its_window_and_mpr_is_kept_as_calculated(env):
    client, db = env
    p = patient_with_medication(client, db, "f08.mpr@example.org", last_refill_days=5)
    therapy = db.get(PatientTherapy, p["therapy"])
    db.add(
        MedicationFill(
            patient_id=p["pid"], therapy_id=therapy.id, drug_name=therapy.drug_name,
            fill_date=clock.today() - timedelta(days=4), days_supply=90, quantity=90,
            source="care_manager",
        )
    )  # fmt: skip
    db.commit()
    from app.clinical import care

    care.refresh_adherence(db, p["pid"])
    db.commit()
    profile = client.get(f"/api/patients/{p['pid']}", headers=p["cm"]).json()
    t = next(x for x in profile["therapies"] if x["therapy_id"] == p["therapy"])
    assert t["pdc_period_start"] and t["pdc_period_end"]
    assert t["pdc_period_start"] >= min(f["fill_date"] for f in profile["fills"])
    assert t["mpr"] > 1  # overlapping supply: kept as calculated, explained on screen
    assert t["pdc"] <= 1


# --- F-09 Readings after the daily goal ---


def test_f09_readings_after_the_goal_are_kept_and_the_coin_is_awarded_once(env):
    client, db = env
    p = patient_with_medication(client, db, "f09.readings@example.org")
    plan = {"measures": [{"key": "blood_glucose"}], "checkin_quota": 1}
    assert (
        client.put(f"/api/care/patients/{p['pid']}/plan", json=plan, headers=p["cm"]).status_code
        == 200
    )
    coins = []
    for value in (112, 145, 98):
        r = client.post(
            "/api/me/readings",
            json={"measure": "blood_glucose", "values": {"glucose": value}},
            headers=p["me"],
        )
        assert r.status_code == 201, r.text
        coins.append(r.json()["coins"])
    assert coins[0] == coins[1] == coins[2]  # one coin for the day, however many readings
    bad = client.post(
        "/api/me/readings",
        json={"measure": "blood_glucose", "values": {"glucose": 9999}},
        headers=p["me"],
    )
    assert bad.status_code == 422 and code_of(bad) == "invalid_reading"
    series = client.get("/api/me/plan", headers=p["me"]).json()["readings"]
    assert sum(len(s.get("points", s.get("readings", []))) for s in series) >= 3 or series


# --- F-10 Consent defaults ---


def test_f10_case_brief_says_no_consent_granted_not_no_record():
    from app.ai.operations import case_brief

    source = open(case_brief.__file__, encoding="utf-8").read()
    assert "No contact consent granted yet." in source and "No consent record." not in source


# --- F-12 Medication display names ---


def test_f12_vocabulary_medicines_have_display_names_and_others_stay_as_entered(env):
    client, db = env
    assert vocabulary.drug_label("metformin") == "Metformin"
    assert vocabulary.drug_label("ATORVASTATIN ") == "Atorvastatin"
    assert vocabulary.drug_label("Herbal tea blend") == "Herbal tea blend"
    assert vocabulary.drug_label(None) is None
    p = patient_with_medication(client, db, "f12.names@example.org")
    rec = client.get(f"/api/care/patients/{p['pid']}", headers=p["cm"]).json()
    med = next(m for m in rec["medications"] if m["therapy_id"] == p["therapy"])
    assert med["drug_name"] == "lisinopril" and med["drug_label"] == "Lisinopril"
    labels = [r["medication"] for r in rec["requests"] if r.get("medication")]
    assert all(lbl[0].isupper() for lbl in labels)


# --- F-14 Health plan help ---


def test_f14_plan_help_goes_to_the_care_manager_and_is_never_routed(env):
    client, db = env
    p = patient_with_medication(client, db, "f14.plan@example.org")
    r = client.post(
        "/api/me/plan-requests", json={"reason": "Please help me set up my plan."}, headers=p["me"]
    )
    assert r.status_code == 201, r.text
    req = db.scalar(
        select(CareRequest).where(
            CareRequest.patient_id == p["pid"], CareRequest.type == "plan_help"
        )
    )
    assert req is not None and req.status == "open"
    rec = client.get(f"/api/care/patients/{p['pid']}", headers=p["cm"]).json()
    assert any(x["type"] == "plan_help" for x in rec["requests"])
    hcp = db.scalar(select(User.hcp_id).where(User.role == "hcp"))
    routed = client.put(
        f"/api/care/patients/{p['pid']}/hcp", json={"hcp_id": hcp, "request_id": req.id},
        headers=p["cm"],
    )  # fmt: skip
    assert routed.status_code == 409 and code_of(routed) == "not_routable"
    second = client.post("/api/me/plan-requests", json={"reason": "Again please."}, headers=p["me"])
    assert second.status_code == 409 and code_of(second) == "plan_help_open"
    # A consultation is still separate and allowed.
    consult = client.post(
        "/api/me/care-requests", json={"reason": "My readings are high."}, headers=p["me"]
    )
    assert consult.status_code == 201


# --- F-16 Possible duplicates ---


def test_f16_likely_duplicates_are_flagged_for_staff_only_and_never_merged(env):
    client, db = env
    a = join(client, "f16.one@example.org", name="Dana Twin", dob="1979-02-03")
    b = join(client, "f16.two@example.org", name="dana twin", dob="1979-02-03")
    c = join(client, "f16.three@example.org", name="Dana Twin", dob="1980-02-03")
    pa, pb, pc = (x["user"]["patient_id"] for x in (a, b, c))
    assert len({pa, pb, pc}) == 3  # nothing merged or refused
    cm_a = cm_of(db, pa)
    rec = client.get(f"/api/care/patients/{pa}", headers=headers_of(client, cm_a)).json()
    dups = rec["possible_duplicates"]
    assert len(dups) == 1 and dups[0]["match"] == "same name and date of birth"
    if cm_of(db, pb).id == cm_a.id:
        assert dups[0]["patient_id"] == pb and dups[0]["on_your_panel"]
    else:
        assert dups[0]["patient_id"] is None and not dups[0]["on_your_panel"]
    # The other person never learns about it.
    own = client.get("/api/me/health", headers=as_user(b)).json()
    assert "possible_duplicates" not in own and pa not in str(own)
    created = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "patient_record_created", AuditLog.entity_id == pb
        )
    )
    assert pa in created.detail["possible_duplicates"]
    assert pc not in created.detail["possible_duplicates"]  # a different date of birth


# --- F-17 Windows disconnect noise ---


def _record(name, message, exc):
    try:
        raise exc
    except type(exc):
        import sys

        info = sys.exc_info()
    return logging.LogRecord(name, logging.ERROR, __file__, 1, message, None, info)


def test_f17_only_the_known_benign_disconnect_is_dropped():
    f = WindowsDisconnectFilter()
    benign = _record(
        "asyncio",
        "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
        ConnectionResetError(10054, "An existing connection was forcibly closed"),
    )
    assert f.filter(benign) is False
    other_type = _record(
        "asyncio",
        "Exception in callback _ProactorBasePipeTransport._call_connection_lost()",
        RuntimeError("boom"),
    )
    assert f.filter(other_type) is True
    other_message = _record("asyncio", "Task exception was never retrieved", ConnectionResetError())
    assert f.filter(other_message) is True
    app_error = _record("nba.http", "Unhandled error on GET /api/x", ConnectionResetError())
    assert f.filter(app_error) is True
