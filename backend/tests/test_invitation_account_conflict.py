"""A professional invitation to an email that already has a patient account stays refused
(owner decision 2026-11-08): the inviter gets the same answer as for any invitation, no email
is sent, no account is created, converted or overwritten, and administrators are told
through an audited, acknowledgeable notice. The HCP-to-patient referral and its in-app
pending path are unchanged."""

import pytest
from conftest import ApiClient, accept, as_user, auth, invite, new_session, onboard
from sqlalchemy import func, select

from app import cycle
from app.auth import invitations as invitation_module
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, HcpConnection, Invitation, User


class Mailbox:
    def __init__(self):
        self.sent = []

    def deliver(self, message):
        self.sent.append(message)


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=83, n_patients=60, n_hcps=24, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = ApiClient(app)
    hcp = onboard(client, "conflict.hcp@example.org", "hcp", name="Iris Inviter")
    yield client, db, {"h": as_user(hcp), "hcp_id": hcp["user"]["hcp_id"]}
    app.dependency_overrides.clear()
    db.close()


@pytest.fixture()
def box(monkeypatch):
    mailbox = Mailbox()
    monkeypatch.setattr(invitation_module, "get_mailer", lambda: mailbox)
    return mailbox


def code_of(r) -> str:
    return r.json()["detail"]["code"]


def patient_email(db, n: int) -> str:
    return db.scalars(
        select(User.email).where(User.role == "patient", User.verified).order_by(User.id)
    ).all()[n]


def conflicts(client) -> int:
    return client.get("/api/me/attention", headers=auth(client, "admin")).json()[
        "invitation_conflicts"
    ]


def strip(body: dict) -> dict:
    inv = body["invitation"]
    return {k: v for k, v in inv.items() if k not in ("id", "email", "created_at", "expires_at")}


def test_inviter_gets_the_ordinary_answer_and_no_email_is_sent(env, box):
    client, db, hcp = env
    email = patient_email(db, 0)
    account = db.scalar(select(User).where(User.email == email))
    before = (account.role, account.password_hash, account.patient_id, account.hcp_id)
    users = db.scalar(select(func.count()).select_from(User))
    open_before = conflicts(client)

    taken = invite(client, hcp["h"], email, "care_manager")
    fresh = invite(client, hcp["h"], "fresh.cm.conflict@example.org", "care_manager")
    assert taken.status_code == fresh.status_code == 201, taken.text
    assert strip(taken.json()) == strip(fresh.json())  # same answer, same delivery value
    assert set(taken.json()) == set(fresh.json())
    assert "account" not in taken.text.lower() and "conflict" not in taken.text.lower()
    # Only the fresh address was emailed.
    assert [m["To"] for m in box.sent] == ["fresh.cm.conflict@example.org"]

    # Nothing about the patient account changed and nothing was created.
    db.refresh(account)
    assert (account.role, account.password_hash, account.patient_id, account.hcp_id) == before
    assert db.scalar(select(func.count()).select_from(User)) == users
    inv = db.get(Invitation, taken.json()["invitation"]["id"])
    assert inv.account_conflict_at is not None and inv.conflict_acknowledged_at is None
    assert db.get(Invitation, fresh.json()["invitation"]["id"]).account_conflict_at is None

    # The inviter's own list never shows the conflict.
    listing = client.get("/api/invitations", headers=hcp["h"]).json()
    mine = next(i for i in listing["items"] if i["id"] == inv.id)
    assert "account_conflict" not in mine and mine["status"] == "pending"

    # The administrators' notice: audited with roles only, counted on the menu.
    row = db.scalar(select(AuditLog).where(AuditLog.action == "invitation_account_conflict",
                                           AuditLog.entity_id == str(inv.id)))  # fmt: skip
    assert row is not None and email not in str(row.detail)
    assert row.detail == {"role": "care_manager", "existing_role": "patient",
                          "inviter_role": "hcp"}  # fmt: skip
    assert conflicts(client) == open_before + 1


def test_the_withheld_link_never_converts_the_patient_account(env, box):
    client, db, hcp = env
    email = patient_email(db, 1)
    sent = invite(client, hcp["h"], email, "medical_rep")
    assert sent.status_code == 201 and box.sent == []
    inv = db.get(Invitation, sent.json()["invitation"]["id"])
    # Even with the link (never emailed), acceptance refuses and changes nothing.
    token = invitation_module.new_token()
    inv.token_hash = invitation_module.token_hash(token)
    db.commit()
    claim = accept(client, token)
    assert claim.status_code == 409 and code_of(claim) == "account_exists"
    assert db.scalar(select(User.role).where(User.email == email)) == "patient"
    assert db.scalar(select(func.count()).select_from(User).where(User.email == email)) == 1


def test_reissue_and_bulk_invitations_are_withheld_the_same_way(env, box):
    client, db, hcp = env
    email = patient_email(db, 2)
    first = invite(client, hcp["h"], email, "care_manager")
    again = client.post(f"/api/invitations/{first.json()['invitation']['id']}/reissue",
                        headers=hcp["h"])  # fmt: skip
    assert again.status_code in (200, 201), again.text
    new_id = again.json()["invitation"]["id"]
    assert db.get(Invitation, new_id).account_conflict_at is not None
    bulk = client.post(
        "/api/invitations/bulk",
        json={"emails": [patient_email(db, 3), "bulk.fresh.conflict@example.org"],
              "role": "medical_rep", "key": "conflict-bulk-1"},
        headers=hcp["h"],
    )  # fmt: skip
    assert bulk.status_code in (200, 201), bulk.text
    results = bulk.json()["results"]
    assert [r["status"] for r in results] == ["invited", "invited"]
    assert results[0]["delivery"] == results[1]["delivery"] == "email"
    assert [m["To"] for m in box.sent] == ["bulk.fresh.conflict@example.org"]


def test_only_administrators_see_and_acknowledge_conflicts(env, box):
    client, db, hcp = env
    inv = db.scalar(
        select(Invitation)
        .where(Invitation.account_conflict_at.is_not(None),
               Invitation.conflict_acknowledged_at.is_(None))
        .order_by(Invitation.id)
    )  # fmt: skip
    url = f"/api/invitations/{inv.id}/conflict/acknowledge"
    assert "invitation_conflicts" not in client.get("/api/me/attention", headers=hcp["h"]).json()
    assert client.post(url, headers=hcp["h"]).status_code == 403
    admin = auth(client, "admin")
    listed = client.get("/api/invitations", headers=admin).json()["items"]
    assert next(i for i in listed if i["id"] == inv.id)["account_conflict"] is True
    before = conflicts(client)
    ok = client.post(url, headers=admin)
    assert ok.status_code == 200, ok.text
    assert ok.json()["invitation"]["conflict_acknowledged_at"] is not None
    assert conflicts(client) == before - 1
    assert db.scalar(select(AuditLog).where(AuditLog.action == "invitation_conflict_acknowledged",
                                            AuditLog.entity_id == str(inv.id)))  # fmt: skip
    # Acknowledging twice is harmless; an invitation without a conflict is not found.
    assert client.post(url, headers=admin).status_code == 200
    plain = db.scalar(select(Invitation.id).where(Invitation.account_conflict_at.is_(None)))
    assert client.post(f"/api/invitations/{plain}/conflict/acknowledge",
                       headers=admin).status_code == 404  # fmt: skip
    # The administrator, who sees every account anyway, still gets the plain refusal.
    direct = invite(client, admin, patient_email(db, 0), "medical_rep")
    assert direct.status_code == 409 and code_of(direct) == "account_exists"


def test_hcp_referral_to_an_existing_patient_still_waits_in_the_portal(env, box):
    client, db, hcp = env
    email = patient_email(db, 4)
    pid = db.scalar(select(User.patient_id).where(User.email == email))
    r = client.post("/api/connections/referrals", json={"email": email}, headers=hcp["h"])
    assert r.status_code == 201, r.text
    pending = db.scalar(
        select(HcpConnection).where(HcpConnection.patient_id == pid,
                                    HcpConnection.hcp_id == hcp["hcp_id"])
    )  # fmt: skip
    assert pending is not None and pending.status == "pending"
    assert pending.source == "hcp_referral"
    referral = db.scalar(
        select(Invitation).where(Invitation.email == email,
                                 Invitation.referring_hcp_id == hcp["hcp_id"])
    )  # fmt: skip
    assert referral is None or referral.account_conflict_at is None
    assert db.scalar(select(User.role).where(User.email == email)) == "patient"


def test_professional_invitations_to_new_people_are_unchanged(env, box):
    client, db, hcp = env
    sent = invite(client, hcp["h"], "plain.new.rep@example.org", "medical_rep")
    assert sent.status_code == 201 and [m["To"] for m in box.sent] == ["plain.new.rep@example.org"]
    accepted = accept(client, token_of_from(box.sent[0]))
    assert accepted.status_code == 201, accepted.text


def token_of_from(message) -> str:
    text = message.get_body(("plain",)).get_content()
    return text.split("/invite/")[1].split()[0].strip()


def test_a_demo_reset_keeps_conflicts_and_who_acknowledged_them(env):
    """Regression (Playwright J9): the reset rebuilds accounts with new ids, so the
    acknowledging administrator is re-linked by email like the inviter."""
    client, db, _ = env
    before = {
        i.email: (i.account_conflict_at is not None, i.conflict_acknowledged_at is not None)
        for i in db.scalars(select(Invitation).where(Invitation.account_conflict_at.is_not(None)))
    }
    assert any(acked for _, acked in before.values())
    reset = client.post(
        "/api/admin/reset",
        json={"confirm": "RESET DEMO DATA", "patients": 60, "hcps": 24},
        headers=auth(client, "admin"),
    )
    assert reset.status_code == 200, reset.text
    db.expire_all()
    rows = db.scalars(select(Invitation).where(Invitation.account_conflict_at.is_not(None))).all()
    after = {i.email: (True, i.conflict_acknowledged_at is not None) for i in rows}
    assert after == before
    admin_id = db.scalar(select(User.id).where(User.username == "admin"))
    acked = [i for i in rows if i.conflict_acknowledged_at is not None]
    assert acked and all(i.conflict_acknowledged_by_user_id == admin_id for i in acked)
