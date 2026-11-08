"""Patient-HCP connection follow-ups (2026-11-08): the HCP sees a requester's year of birth
(never the full date), the patient's care manager is told about a new connection until they
open the patient, and a referral email has its own wording."""

import pytest
from conftest import ApiClient, as_user, new_session, onboard
from sqlalchemy import select
from test_connections import answer, ask, item_for, join
from test_hcp_journey import cm_headers

from app import cycle
from app.auth import invitations as invitation_module
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import HcpConnection
from app.models.enums import ConnectionStatus


class Mailbox:
    def __init__(self):
        self.sent = []

    def deliver(self, message):
        self.sent.append(message)


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=89, n_patients=60, n_hcps=24, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = ApiClient(app)
    s = onboard(client, "followup.hcp@example.org", "hcp", name="Dr. Follow Up")
    yield client, db, {"h": as_user(s), "hcp_id": s["user"]["hcp_id"], "name": "Dr. Follow Up"}
    app.dependency_overrides.clear()
    db.close()


def test_requests_show_year_of_birth_only(env):
    client, _, hcp = env
    p = join(client, "followup.yob@example.org", name="Sam Same")
    assert ask(client, p, hcp).status_code == 201
    view = client.get("/api/connections/hcp", headers=hcp["h"]).json()
    req = next(r for r in view["requests"] if r["patient"] == "Sam Same")
    assert req["birth_year"] == 1985  # ADULT_DOB 1985-04-12
    assert "1985-04-12" not in str(view) and "04-12" not in str(view)


def test_care_manager_is_told_about_a_new_connection_until_they_open_the_patient(env):
    client, db, hcp = env
    p = join(client, "followup.cm@example.org", name="Cara Connect")
    cm = cm_headers(client, db, p["pid"])
    attention = lambda: client.get("/api/me/attention", headers=cm).json()["new_connections"]  # noqa: E731
    listed = lambda: {  # noqa: E731
        i["patient_id"]: i["new_connection"]
        for i in client.get("/api/patients?limit=200", headers=cm).json()["items"]
    }
    before = attention()
    assert listed()[p["pid"]] is False
    c = item_for(ask(client, p, hcp).json(), hcp["hcp_id"])
    assert attention() == before  # a pending request is not news yet
    assert answer(client, hcp["h"], c["id"], "accept").status_code == 200
    assert attention() == before + 1
    assert listed()[p["pid"]] is True
    # Opening the patient clears it; nothing else about the connection changes.
    assert client.get(f"/api/patients/{p['pid']}", headers=cm).status_code == 200
    assert attention() == before
    assert listed()[p["pid"]] is False
    row = db.scalar(select(HcpConnection).where(HcpConnection.id == c["id"]))
    assert row.status == ConnectionStatus.ACCEPTED and row.care_manager_seen_at is not None
    # Other roles get no such count.
    assert "new_connections" not in client.get("/api/me/attention", headers=hcp["h"]).json()
    assert "new_connections" not in client.get("/api/me/attention", headers=p["h"]).json()


def test_referral_email_has_its_own_wording(env, monkeypatch):
    client, _, hcp = env
    box = Mailbox()
    monkeypatch.setattr(invitation_module, "get_mailer", lambda: box)
    r = client.post("/api/connections/referrals", json={"email": "followup.ref@example.org"},
                    headers=hcp["h"])  # fmt: skip
    assert r.status_code == 201, r.text
    (message,) = box.sent
    assert message["Subject"] == "Dr. Follow Up invited you to connect on Next Best Action" or (
        "invited you to connect on" in message["Subject"]
    )
    text = message.get_body(("plain",)).get_content()
    assert "to connect with them" in text
    assert "a healthcare professional who treats you" in text
    assert "nothing about your health is shared" in text
    assert "your care manager set up your account" not in text


def test_care_manager_patient_invitation_wording_is_unchanged(env):
    from datetime import datetime

    from app.mail.templates import InvitationEmail, invitation_email

    m = invitation_email(InvitationEmail(
        to="x@example.org", inviter_name="Cam", inviter_role="Care Manager", role_label="Patient",
        link="http://x/invite/t", expires_at=datetime(2026, 12, 1), patient=True,
    ))  # fmt: skip
    text = m.get_body(("plain",)).get_content()
    assert "your care manager set up your account" in text
    assert "invited you to the" in m["Subject"]
