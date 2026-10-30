"""A patient's own health report (POST /api/me/report): a PDF of what the patient already sees,
for the signed-in patient only, never anyone else's record, never care-team-only notes or risk
figures; audited, rate limited, and the account holder is emailed a notice."""

import base64
import re
import zlib
from datetime import timedelta

import pytest
from conftest import as_user, auth
from sqlalchemy import select
from test_care_manager_journey import (
    confirm_all,
    join,
    patient_with_medication,
)

from app import cycle
from app.core import clock, ratelimit
from app.core.config import get_settings
from app.core.db import get_db
from app.core.permissions import Permission, permissions_for
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, CarePlan, CarePlanMeasure, HealthReading
from app.models.enums import Role
from app.models.tables import utcnow
from app.services import health_report

URL = "/api/me/report"
SECRET_NOTE = "Internal: care team only canary 7731"


@pytest.fixture(scope="module")
def env():
    from conftest import ApiClient, new_session

    db = new_session()
    generate(db, GenConfig(seed=83, n_patients=60, n_hcps=20, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


class Mailbox:
    def __init__(self):
        self.messages = []

    def deliver(self, message):
        self.messages.append(message)


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox()
    monkeypatch.setattr(health_report, "get_mailer", lambda settings=None: box)
    return box


def pdf_text(pdf: bytes) -> str:
    """The text drawn on the pages (page streams are compressed)."""
    parts = []
    for raw in re.findall(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        data = raw.strip()
        if data.endswith(b"~>"):  # ASCII85 over Flate, as reportlab writes page streams
            data = base64.a85decode(data[:-2])
        try:
            parts.append(zlib.decompress(data).decode("latin-1"))
        except zlib.error:
            continue
    # PDF string literals escape parentheses and backslashes.
    shown = re.findall(r"\(((?:\\.|[^\\)])*)\)\s*Tj", "".join(parts))
    return " ".join(re.sub(r"\\(.)", r"\1", t) for t in shown)


@pytest.fixture(scope="module")
def patient(env):
    """A patient with a confirmed condition and medication, refills, a visible instruction, a
    care-team-only note and a health plan with readings."""
    client, db = env
    p = patient_with_medication(client, db, "report.patient@example.org")
    confirm_all(client, p)
    cm, pid = p["cm"], p["pid"]
    note = {"kind": "hcp_instruction", "text": "Take it with breakfast every day."}
    assert client.post(f"/api/care/patients/{pid}/notes", json=note, headers=cm).status_code < 300
    hidden = {"kind": "hcp_instruction", "text": SECRET_NOTE, "visible_to_patient": False}
    assert client.post(f"/api/care/patients/{pid}/notes", json=hidden, headers=cm).status_code < 300
    db.add(CarePlan(patient_id=pid, checkin_quota=1, medication_check=True))
    db.add(
        CarePlanMeasure(
            patient_id=pid,
            measure="blood_pressure",
            targets={"systolic": {"low": 90, "high": 130}},
        )
    )
    for n, (sys, dia) in enumerate([(128, 82), (135, 88), (122, 79)]):
        db.add(
            HealthReading(
                patient_id=pid,
                measure="blood_pressure",
                values={"systolic": sys, "diastolic": dia},
                taken_at=utcnow() - timedelta(days=n + 1),
            )
        )
    db.commit()
    return p


def download(client, session):
    return client.post(URL, headers=as_user(session))


def test_only_patients_may_download_a_report():
    assert Permission.SELF_REPORT_DOWNLOAD in permissions_for(Role.PATIENT)
    for role in Role:
        if role != Role.PATIENT:
            assert Permission.SELF_REPORT_DOWNLOAD not in permissions_for(role)


@pytest.mark.parametrize("username", ["admin", "cm01", "rep01", "hcp0001"])
def test_staff_are_refused(env, username):
    client, _ = env
    assert client.post(URL, headers=auth(client, username)).status_code == 403


def test_signed_out_is_refused(env):
    client, _ = env
    assert client.post(URL).status_code == 401


def test_report_is_a_pdf_of_the_patients_own_record(env, patient, mailbox):
    client, db = env
    response = download(client, patient["session"])
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    day = clock.get_today(db)
    assert (
        f'filename="my-health-report-{day:%Y-%m-%d}.pdf"' in response.headers["content-disposition"]
    )
    assert response.content.startswith(b"%PDF")
    text = pdf_text(response.content)
    for expected in (
        "Health report",
        "Ria Test",
        "High blood pressure (hypertension)",
        "lisinopril",
        "Take it with breakfast every day.",
        "Blood pressure",
        "Care team",
        "Consultations",
    ):
        assert expected in text, expected
    # Never what only the care team sees, nor risk figures.
    assert SECRET_NOTE not in text
    assert "Risk" not in text and "risk" not in text


def test_report_data_leaves_out_hidden_notes_and_risk(env, patient):
    _, db = env
    from app.models import User

    user = db.scalar(select(User).where(User.patient_id == patient["pid"]))
    data = health_report.build(db, user)
    flat = repr(data)
    assert SECRET_NOTE not in flat
    assert "risk_score" not in flat
    [group] = [g for g in data["condition_groups"] if g["condition"]["condition"] == "hypertension"]
    [med] = group["medications"]
    assert med["drug_name"] == "lisinopril" and len(med["coverage"]) == 12
    # Months before the first refill carry no figure (not 0%); since then, fully covered.
    assert [m["days"] for m in med["coverage"][:-2]] == [0] * 10
    assert med["coverage"][-1]["covered"] == med["coverage"][-1]["days"] > 0
    [bp] = data["readings"]
    [systolic, _] = bp["components"]
    assert systolic["count"] == 3 and systolic["within_target"] == 2


def test_download_is_audited_and_the_owner_is_told(env, patient, mailbox):
    client, db = env
    before = db.scalar(
        select(AuditLog.id)
        .where(AuditLog.action == "health_report_downloaded")
        .order_by(AuditLog.id.desc())
    )
    assert download(client, patient["session"]).status_code == 200
    row = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "health_report_downloaded")
        .order_by(AuditLog.id.desc())
    )
    assert row is not None and row.id != before
    assert row.entity_id == patient["pid"] and row.detail == {"period_days": 365}
    [notice] = [m for m in mailbox.messages if m["To"] == "report.patient@example.org"]
    body = notice.get_body(("plain",)).get_content()
    assert "health report was downloaded" in body and "Change password" in body
    # The notice names no condition or medicine.
    assert "lisinopril" not in body and "hypertension" not in body.lower()


def test_an_empty_record_still_gives_a_report(env, mailbox):
    client, db = env
    s = join(client, "report.empty@example.org", name="Nia Empty")
    response = download(client, s)
    assert response.status_code == 200
    assert "No conditions or medicines are on record." in pdf_text(response.content)


def test_downloads_are_limited_per_account(env, patient, monkeypatch, mailbox):
    client, db = env
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    ratelimit.reset(db)
    db.commit()
    try:
        allowed, _ = ratelimit.LIMITS["health_report_account"]
        for _ in range(allowed):
            assert download(client, patient["session"]).status_code == 200
        assert download(client, patient["session"]).status_code == 429
    finally:
        ratelimit.reset(db)
        db.commit()


def test_csrf_header_is_required(env, patient):
    from fastapi.testclient import TestClient

    plain = TestClient(app)  # sends the session cookie but no CSRF header
    response = plain.post(URL, headers=as_user(patient["session"]))
    assert response.status_code == 403


def test_names_outside_latin_1_print_in_the_report(env, mailbox):
    """The report embeds a Unicode TrueType font, so a name the sign-up accepts prints as
    written instead of question marks; only a character the font lacks becomes "?"."""
    from app.services.health_report import _text, report_font

    # Letters every candidate font has (DejaVu Sans, Arial and the bundled Vera alike).
    name = "Łucja Čech-Ğül"  # Łucja Čech-Ğül
    assert _text(name) == name
    # An unassigned code point: no font maps it (DejaVu Sans on CI even has some emoji).
    assert _text("͸") == "?"
    assert report_font()["regular"] != "Helvetica"
    client, _ = env
    response = download(client, join(client, "report.unicode@example.org", name=name))
    assert response.status_code == 200
    assert b"/FontFile2" in response.content  # an embedded TrueType font, not a base-14 one
    assert "?ucja" not in pdf_text(response.content)
