"""HCP contact preferences (owner decision 2026-10-30).

With nothing recorded the jurisdiction decides: an EU / EEA, UK or Swiss HCP needs an opt-in for
email, text and phone; elsewhere contact is open until they opt out. An opt-out (of a channel or
of all promotional contact) stops contact at once, open recommendations included. The HCP sets
their own; a representative or an administrator records one only with the HCP's statement for
an opt-in, and every change is audited with the previous and new value."""

from datetime import date, datetime
from types import SimpleNamespace

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Hcp, HcpContactPreference, Nba, RepHcp, User
from app.models.enums import NbaStatus, TargetType
from app.nba import gates

DAY = date(2026, 10, 30)


def pref(channel, granted, at=datetime(2026, 10, 1, 9, 0), pid=1):
    return SimpleNamespace(channel=channel, granted=granted, recorded_at=at, id=pid)


# --- The gate ---------------------------------------------------------------------------------


def test_with_nothing_recorded_the_jurisdiction_decides():
    assert gates.hcp_contact_failures([], "email", DAY, "US") == []
    assert gates.hcp_contact_failures([], "email", DAY, "GB") == [gates.HCP_OPT_IN_MISSING]
    assert gates.hcp_contact_failures([], "phone", DAY, "DE") == [gates.HCP_OPT_IN_MISSING]
    # A representative visit and the in-app inbox need no opt-in anywhere.
    assert gates.hcp_contact_failures([], "rep_visit", DAY, "GB") == []
    assert gates.hcp_contact_failures([], "portal", DAY, "FR") == []


def test_an_opt_out_always_wins_and_an_opt_in_opens_the_channel():
    assert gates.hcp_contact_failures([pref("email", False)], "email", DAY, "US") == [
        gates.HCP_OPTED_OUT
    ]
    assert gates.hcp_contact_failures([pref("email", True)], "email", DAY, "GB") == []
    everything_off = [pref("email", True), pref(None, False, pid=2)]
    for channel in ("email", "rep_visit", "portal"):
        assert gates.hcp_contact_failures(everything_off, channel, DAY, "US") == [
            gates.HCP_OPTED_OUT
        ]
    # The latest record per channel is in force.
    later = [pref("email", True), pref("email", False, datetime(2026, 10, 20), 2)]
    assert gates.hcp_contact_failures(later, "email", DAY, "GB") == [gates.HCP_OPTED_OUT]
    assert not gates.consent_ok([gates.HCP_OPTED_OUT])
    assert not gates.consent_ok([gates.HCP_OPT_IN_MISSING])


# --- Recording -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=23, n_patients=60, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def _rep_hcp(db, username="rep01") -> str:
    rep = db.scalar(select(User).where(User.username == username))
    return db.scalar(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id))


def _other_rep_hcp(db) -> str:
    rep = db.scalar(select(User).where(User.username == "rep01"))
    mine = select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id)
    return db.scalar(select(Hcp.hcp_id).where(Hcp.hcp_id.not_in(mine)))


def test_a_representative_needs_the_hcps_statement_to_record_an_opt_in(env):
    client, db = env
    hcp_id = _rep_hcp(db)
    url = f"/api/hcps/{hcp_id}/contact-preferences"
    refused = client.post(
        url, json={"channel": "sms", "granted": True}, headers=auth(client, "rep01")
    )
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "statement_required"
    ok = client.post(
        url,
        json={
            "channel": "sms",
            "granted": True,
            "statement": "Said at the 12 Oct visit: texts are fine.",
        },
        headers=auth(client, "rep01"),
    )
    assert ok.status_code == 200, ok.text
    sms = next(c for c in ok.json()["channels"] if c["channel"] == "sms")
    assert sms["recorded"]["granted"] and sms["recorded"]["source"] == "rep_recorded"
    row = db.scalar(
        select(HcpContactPreference).where(
            HcpContactPreference.hcp_id == hcp_id, HcpContactPreference.channel == "sms"
        )
    )
    assert row.previous_granted is None and row.granted is True
    entry = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "hcp_contact_preference_changed", AuditLog.entity_id == hcp_id)
        .order_by(AuditLog.id.desc())
    )
    assert entry.actor == "rep01"
    assert entry.detail["previous"] is None and entry.detail["new"] is True
    assert entry.detail["source"] == "rep_recorded"


def test_an_opt_out_blocks_waiting_recommendations_at_once(env):
    client, db = env
    nba = db.scalar(
        select(Nba).where(
            Nba.target_type == TargetType.HCP, Nba.status == NbaStatus.READY_FOR_REVIEW
        )
    )
    assert nba is not None, "the cycle left an HCP recommendation to review"
    r = client.post(
        f"/api/hcps/{nba.target_id}/contact-preferences",
        json={"channel": None, "granted": False, "statement": "Letter of 29 Oct, ref. HC-118"},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 200, r.text
    assert r.json()["promotional"]["source"] == "admin_documented"
    assert all(not c["allowed"] for c in r.json()["channels"])
    db.expire_all()
    assert db.get(Nba, nba.id).status == NbaStatus.BLOCKED
    # Lifting it needs a new documented opt-in: an administrator without a reference cannot.
    again = client.post(
        f"/api/hcps/{nba.target_id}/contact-preferences",
        json={"channel": None, "granted": True},
        headers=auth(client, "admin"),
    )
    assert again.status_code == 422


def test_the_next_cycle_respects_an_opt_out(env):
    client, db = env
    hcp_id = _rep_hcp(db)
    client.post(
        f"/api/hcps/{hcp_id}/contact-preferences",
        json={"channel": None, "granted": False},
        headers=auth(client, "rep01"),
    )
    cycle.run(db)
    db.commit()
    open_for_hcp = db.scalars(
        select(Nba).where(
            Nba.target_type == TargetType.HCP,
            Nba.target_id == hcp_id,
            Nba.status.in_((NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED)),
        )
    ).all()
    assert open_for_hcp == []


def test_scope_and_permissions(env):
    client, db = env
    other = _other_rep_hcp(db)
    body = {"channel": "email", "granted": False}
    assert (
        client.post(
            f"/api/hcps/{other}/contact-preferences", json=body, headers=auth(client, "rep01")
        ).status_code
        == 404
    )
    for who in ("cm01", "compliance1", "hcp0001"):
        assert (
            client.post(
                f"/api/hcps/{other}/contact-preferences", json=body, headers=auth(client, who)
            ).status_code
            == 403
        ), who
    # Patients and staff have no own contact preferences to set.
    assert (
        client.get("/api/me/contact-preferences", headers=auth(client, "rep01")).status_code == 403
    )


def test_the_hcp_sets_their_own(env):
    client, db = env
    me = auth(client, "hcp0001")
    before = client.get("/api/me/contact-preferences", headers=me)
    assert before.status_code == 200, before.text
    # An earlier test may have opted this HCP out of everything; only the HCP lifts that freely.
    everything = {"channel": None, "granted": True}
    assert client.put("/api/me/contact-preferences", json=everything, headers=me).status_code == 200
    r = client.put(
        "/api/me/contact-preferences", json={"channel": "email", "granted": False}, headers=me
    )
    assert r.status_code == 200, r.text
    email = next(c for c in r.json()["channels"] if c["channel"] == "email")
    assert email["recorded"]["source"] == "hcp_self" and not email["allowed"]
    # Their own opt-in needs no statement: it is the HCP's decision.
    r = client.put(
        "/api/me/contact-preferences", json={"channel": "email", "granted": True}, headers=me
    )
    assert next(c for c in r.json()["channels"] if c["channel"] == "email")["allowed"]


def test_a_meeting_is_not_booked_with_an_hcp_who_opted_out(env):
    client, db = env
    hcp_id = _rep_hcp(db, "rep02")
    client.post(
        f"/api/hcps/{hcp_id}/contact-preferences",
        json={"channel": "rep_visit", "granted": False},
        headers=auth(client, "rep02"),
    )
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss the outcomes study",
            "scheduled_at": "2099-01-05T10:00", "timezone": "UTC", "mode": "in_person",
        },
        headers=auth(client, "rep02"),
    )  # fmt: skip
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "hcp_opted_out"
