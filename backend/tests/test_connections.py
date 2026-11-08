"""Patient-HCP connections, referrals, per-HCP sharing and anti-abuse controls (Master_Build
rule 88, clinical/connections.py)."""

import threading
from datetime import timedelta

import pytest
from conftest import (
    ADULT_DOB,
    PASSWORD,
    PATIENT_AGREEMENTS,
    ApiClient,
    accept,
    as_user,
    auth,
    challenge_of,
    new_session,
    onboard,
    signed_in,
    verify,
)
from sqlalchemy import func, select

from app import cycle
from app.core.config import get_settings
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import (
    AuditLog,
    CareManagerPatient,
    Consent,
    HcpConnection,
    Invitation,
    Patient,
    PatientCondition,
    PatientHcp,
    PatientTherapy,
    User,
)
from app.models.tables import Hcp, utcnow


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=97, n_patients=80, n_hcps=24, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = ApiClient(app)
    hcps = {}
    for key, name in (("a", "Asha Rao"), ("b", "Bruno Diaz"), ("c", "Chen Wu"),
                      ("d", "Dina Kaur"), ("e", "Eli Moss"), ("f", "Femi Ade"),
                      ("g", "Gita Bose")):  # fmt: skip
        s = onboard(client, f"conn.hcp.{key}@example.org", "hcp", name=name)
        hcps[key] = {"h": as_user(s), "hcp_id": s["user"]["hcp_id"], "name": name}
    yield client, db, hcps
    app.dependency_overrides.clear()
    db.close()


def code_of(r) -> str:
    return r.json()["detail"]["code"]


def join(client, email, name="Pat Connect") -> dict:
    body = {
        "name": name, "email": email, "date_of_birth": ADULT_DOB, "password": PASSWORD,
        "confirm_password": PASSWORD, **PATIENT_AGREEMENTS,
    }  # fmt: skip
    s = signed_in(verify(client, challenge_of(client.post("/api/auth/signup", json=body))))
    return {"s": s, "h": as_user(s), "pid": s["user"]["patient_id"]}


def mine(client, p) -> dict:
    r = client.get("/api/connections/mine", headers=p["h"])
    assert r.status_code == 200, r.text
    return r.json()


def ask(client, p, hcp):
    return client.post("/api/connections/requests", json={"hcp_id": hcp["hcp_id"]}, headers=p["h"])


def item_for(view, hcp_id):
    return next(i for i in view["items"] if i["hcp"]["hcp_id"] == hcp_id and i["status"] in (
        "pending", "accepted"))  # fmt: skip


def answer(client, who_h, cid, response, reason=None):
    body = {"response": response} | ({"reason": reason} if reason else {})
    return client.post(f"/api/connections/{cid}/respond", json=body, headers=who_h)


def shared_ids(client, hcp) -> set:
    return {p["patient_id"] for p in client.get("/api/me/patients", headers=hcp["h"]).json()}


def reset_requests(db, pid):
    db.query(HcpConnection).filter(HcpConnection.patient_id == pid).delete()
    db.commit()


# --- Discovery ------------------------------------------------------------------------------


def test_directory_finds_active_hcps_by_name_and_shows_nothing_private(env):
    client, db, hcps = env
    p = join(client, "dir.patient@example.org")
    short = client.get("/api/connections/directory?q=as", headers=p["h"])
    assert short.status_code == 422 and code_of(short) == "query_too_short"
    r = client.get("/api/connections/directory?q=Asha", headers=p["h"])
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["hcp_id"] for i in items] == [hcps["a"]["hcp_id"]]
    assert set(items[0]) == {
        "hcp_id", "name", "specialties", "organization", "location", "country",
        "country_label", "accepts_requests", "relation",
    }  # fmt: skip
    # Synthetic HCPs (no account) are not offered; at most ten results.
    with_account = select(User.hcp_id).where(User.hcp_id.is_not(None))
    synthetic = db.scalar(select(Hcp).where(Hcp.hcp_id.not_in(with_account)).order_by(Hcp.hcp_id))
    by_name = client.get(f"/api/connections/directory?q={synthetic.last_name}", headers=p["h"])
    assert synthetic.hcp_id not in {i["hcp_id"] for i in by_name.json()["items"]}
    assert len(client.get("/api/connections/directory?q=Dr ", headers=p["h"]).json()
               .get("items", [])) <= 10  # fmt: skip


def test_only_patients_search_and_request(env):
    client, _, hcps = env
    for who in ("cm01", "rep01", "admin", "compliance1"):
        h = auth(client, who)
        assert client.get("/api/connections/directory?q=Asha", headers=h).status_code == 403
        r = client.post("/api/connections/requests", json={"hcp_id": hcps["a"]["hcp_id"]},
                        headers=h)  # fmt: skip
        assert r.status_code == 403
    assert (
        client.get("/api/connections/directory?q=Asha", headers=hcps["b"]["h"]).status_code == 403
    )


def test_directory_search_is_rate_limited(env, monkeypatch):
    client, _, _ = env
    p = join(client, "dir.limit@example.org")
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(get_settings(), "hcp_directory_searches_per_minute", 3)
    codes = [client.get("/api/connections/directory?q=Asha", headers=p["h"]).status_code
             for _ in range(4)]  # fmt: skip
    assert codes == [200, 200, 200, 429]
    last = client.get("/api/connections/directory?q=Asha", headers=p["h"])
    assert "Retry-After" in last.headers and "directory" not in last.text.lower()


# --- Patient-initiated connection -------------------------------------------------------------


def test_request_accept_shares_nothing_until_the_patient_grants_it(env):
    client, db, hcps = env
    p = join(client, "req.accept@example.org", name="Rhea Accept")
    before = {
        "cm": db.scalar(select(CareManagerPatient.care_manager_user_id)
                        .where(CareManagerPatient.patient_id == p["pid"])),
    }  # fmt: skip
    r = ask(client, p, hcps["a"])
    assert r.status_code == 201, r.text
    c = item_for(r.json(), hcps["a"]["hcp_id"])
    assert c["status"] == "pending" and c["source"] == "patient_initiated" and c["can_cancel"]
    # Asking again returns the same request and uses no quota.
    again = ask(client, p, hcps["a"])
    assert again.status_code == 201 and again.json()["quota"]["this_week"] == 1
    # The HCP sees the requester's name, nothing clinical, and no access yet.
    view = client.get("/api/connections/hcp", headers=hcps["a"]["h"]).json()
    req = next(x for x in view["requests"] if x["id"] == c["id"])
    # Name and year of birth only (owner decision 2026-11-08), nothing clinical.
    assert req["patient"] == "Rhea Accept" and set(req) == {"id", "patient", "birth_year",
                                                            "created_at", "expires_at"}  # fmt: skip
    assert isinstance(req["birth_year"], int)
    assert p["pid"] not in shared_ids(client, hcps["a"])
    # The patient cannot accept their own request; another HCP cannot touch it.
    assert answer(client, p["h"], c["id"], "accept").status_code == 403
    assert answer(client, hcps["b"]["h"], c["id"], "accept").status_code == 404
    ok = answer(client, hcps["a"]["h"], c["id"], "accept")
    assert ok.status_code == 200, ok.text
    assert db.get(PatientHcp, (p["pid"], hcps["a"]["hcp_id"])) is not None
    view = mine(client, p)
    acc = item_for(view, hcps["a"]["hcp_id"])
    assert acc["status"] == "accepted" and acc["sharing"] is False
    assert p["pid"] not in shared_ids(client, hcps["a"])  # connected, not sharing
    # Care manager unchanged; the care team shows how the HCP joined.
    assert db.scalar(select(CareManagerPatient.care_manager_user_id)
                     .where(CareManagerPatient.patient_id == p["pid"])) == before["cm"]  # fmt: skip
    cm = db.get(User, before["cm"])
    rec = client.get(f"/api/care/patients/{p['pid']}",
                     headers=auth(client, cm.username)).json()  # fmt: skip
    team = {h["hcp_id"]: h for h in rec["care_team"]["hcps"]}
    assert team[hcps["a"]["hcp_id"]]["connection"]["source"] == "patient_initiated"
    # Sharing is the separate decision; withdrawal is immediate and keeps the connection.
    on = client.put(f"/api/connections/sharing/{hcps['a']['hcp_id']}", json={"granted": True},
                    headers=p["h"])  # fmt: skip
    assert on.status_code == 200 and item_for(on.json(), hcps["a"]["hcp_id"])["sharing"]
    assert p["pid"] in shared_ids(client, hcps["a"])
    off = client.put(f"/api/connections/sharing/{hcps['a']['hcp_id']}", json={"granted": False},
                     headers=p["h"])  # fmt: skip
    assert off.status_code == 200
    assert p["pid"] not in shared_ids(client, hcps["a"])
    assert item_for(off.json(), hcps["a"]["hcp_id"])["status"] == "accepted"
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == str(c["id"]))))
    assert {"hcp_connection_requested", "hcp_connection_accepted"} <= actions


def test_decline_sets_a_cooldown_for_that_hcp_only(env):
    client, db, hcps = env
    p = join(client, "req.decline@example.org")
    c = item_for(ask(client, p, hcps["b"]).json(), hcps["b"]["hcp_id"])
    bad = answer(client, hcps["b"]["h"], c["id"], "decline", reason="free text")
    assert bad.status_code == 422
    assert answer(client, hcps["b"]["h"], c["id"], "decline", "not_my_patient").status_code == 200
    assert db.get(PatientHcp, (p["pid"], hcps["b"]["hcp_id"])) is None
    again = ask(client, p, hcps["b"])
    assert again.status_code == 409 and code_of(again) == "cooldown"
    assert "available_from" in again.json()["detail"]
    assert ask(client, p, hcps["c"]).status_code == 201  # another HCP is fine
    # After the cooldown the patient may ask again.
    row = db.get(HcpConnection, c["id"])
    row.decided_at = utcnow() - timedelta(days=get_settings().connection_decline_cooldown_days + 1)
    db.commit()
    assert ask(client, p, hcps["b"]).status_code == 201


def test_pending_and_weekly_quotas_and_cancel_does_not_give_quota_back(env):
    client, db, hcps = env
    p = join(client, "quota@example.org")
    for k in ("a", "b", "c"):
        assert ask(client, p, hcps[k]).status_code == 201
    over = ask(client, p, hcps["d"])
    assert over.status_code == 409 and code_of(over) == "pending_limit"
    assert db.scalar(select(func.count()).select_from(HcpConnection)
                     .where(HcpConnection.patient_id == p["pid"])) == 3  # fmt: skip
    view = mine(client, p)
    assert view["quota"] == view["quota"] | {"pending": 3, "pending_max": 3, "this_week": 3}
    # Cancelling frees a pending slot but not weekly quota.
    first = item_for(view, hcps["a"]["hcp_id"])
    assert client.post(f"/api/connections/{first['id']}/cancel", headers=p["h"]).status_code == 200
    assert ask(client, p, hcps["d"]).status_code == 201  # 4th this week
    second = item_for(mine(client, p), hcps["b"]["hcp_id"])
    client.post(f"/api/connections/{second['id']}/cancel", headers=p["h"])
    assert ask(client, p, hcps["e"]).status_code == 201  # 5th this week
    third = item_for(mine(client, p), hcps["c"]["hcp_id"])
    client.post(f"/api/connections/{third['id']}/cancel", headers=p["h"])
    weekly = ask(client, p, hcps["f"])
    assert weekly.status_code in (409, 429)
    assert code_of(weekly) in ("weekly_limit", "paused")
    limited = db.scalars(select(AuditLog).where(AuditLog.action == "hcp_connection_limited",
                                                AuditLog.entity_id == p["pid"])).all()  # fmt: skip
    assert limited


def test_create_cancel_churn_pauses_new_requests(env):
    client, db, hcps = env
    p = join(client, "churn@example.org")
    for k in ("a", "b", "c"):
        c = item_for(ask(client, p, hcps[k]).json(), hcps[k]["hcp_id"])
        assert client.post(f"/api/connections/{c['id']}/cancel", headers=p["h"]).status_code == 200
    paused = ask(client, p, hcps["d"])
    assert paused.status_code == 429 and code_of(paused) == "paused"
    assert "Retry-After" in paused.headers
    assert "churn" not in paused.text.lower() and "threshold" not in paused.text.lower()
    assert mine(client, p)["paused_until"]
    assert db.get(User, p["s"]["user"]["id"]).status == "active"  # never suspended


def test_paused_hcp_takes_no_new_requests_but_keeps_connections(env):
    client, db, hcps = env
    p = join(client, "pause.keep@example.org")
    c = item_for(ask(client, p, hcps["g"]).json(), hcps["g"]["hcp_id"])
    answer(client, hcps["g"]["h"], c["id"], "accept")
    r = client.put("/api/connections/hcp/settings", json={"accepts_patient_requests": False},
                   headers=hcps["g"]["h"])  # fmt: skip
    assert r.status_code == 200 and r.json()["accepts_patient_requests"] is False
    q = join(client, "pause.new@example.org")
    refused = ask(client, q, hcps["g"])
    assert refused.status_code == 409 and code_of(refused) == "not_accepting"
    assert item_for(mine(client, p), hcps["g"]["hcp_id"])["status"] == "accepted"
    client.put("/api/connections/hcp/settings", json={"accepts_patient_requests": True},
               headers=hcps["g"]["h"])  # fmt: skip


def test_request_burst_limit(env, monkeypatch):
    client, _, hcps = env
    p = join(client, "burst@example.org")
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(get_settings(), "connection_request_burst", 2)
    codes = [ask(client, p, hcps[k]).status_code for k in ("a", "b", "c")]
    assert codes == [201, 201, 429]


def test_concurrent_requests_cannot_pass_the_pending_quota(tmp_path):
    """Several requests at once from separate sessions (like separate server threads): each is
    written before it is counted, so no more than the quota survive. A file database, so the
    sessions really are separate connections."""
    from datetime import date

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.clinical import connections, records
    from app.clinical import hcps as hcp_records
    from app.core.db import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as s:
        hcp_ids = []
        for n in range(6):
            h = hcp_records.create_hcp(s, f"Race Doctor{n}", [], country="GB")
            s.add(
                User(
                    username=f"race.hcp{n}@example.org",
                    email=f"race.hcp{n}@example.org",
                    display_name=f"Race Doctor{n}",
                    password_hash="x",
                    role="hcp",
                    hcp_id=h.hcp_id,
                    verified=True,
                    status="active",
                    source="invitation",
                )
            )
            hcp_ids.append(h.hcp_id)
        patient = records.create_patient(
            s,
            name="Race Patient",
            birth_date=date(1980, 1, 1),
            country="GB",
            region=None,
            origin="self_registered",
        )
        u = User(username="race.p@example.org", email="race.p@example.org", display_name="Race P",
                 password_hash="x", role="patient", patient_id=patient.patient_id, verified=True,
                 status="active", source="signup")  # fmt: skip
        s.add(u)
        s.commit()
        user_id, pid = u.id, patient.patient_id
    results = []
    barrier = threading.Barrier(len(hcp_ids))

    def go(hcp_id):
        s = factory()
        try:
            barrier.wait()
            connections.request(s, s.get(User, user_id), hcp_id)
            s.commit()
            results.append("ok")
        except Exception as exc:  # noqa: BLE001 - any refusal counts as refused
            s.rollback()
            results.append(type(exc).__name__)
        finally:
            s.close()

    threads = [threading.Thread(target=go, args=(h,)) for h in hcp_ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with factory() as s:
        pending = s.scalar(select(func.count()).select_from(HcpConnection).where(
            HcpConnection.patient_id == pid, HcpConnection.status == "pending"))  # fmt: skip
    assert pending <= get_settings().connection_max_pending
    assert results.count("ok") == pending >= 1, results
    engine.dispose()


def test_patients_cannot_touch_each_others_connections(env):
    client, _, hcps = env
    p = join(client, "iso.one@example.org")
    q = join(client, "iso.two@example.org")
    c = item_for(ask(client, p, hcps["c"]).json(), hcps["c"]["hcp_id"])
    for path in (f"/api/connections/{c['id']}/cancel", f"/api/connections/{c['id']}/end"):
        assert client.post(path, headers=q["h"]).status_code == 404
    assert answer(client, q["h"], c["id"], "accept").status_code == 404
    assert all(i["id"] != c["id"] for i in mine(client, q)["items"])


# --- HCP referral -----------------------------------------------------------------------------


def refer(client, hcp, email):
    return client.post("/api/connections/referrals", json={"email": email}, headers=hcp["h"])


def test_referral_to_a_new_person_signs_them_up_with_the_default_care_manager(env):
    client, db, hcps = env
    r = refer(client, hcps["a"], "new.referred@example.org")
    assert r.status_code == 201, r.text
    ref = next(x for x in r.json()["referrals"] if x["email"] == "new.referred@example.org")
    assert ref["status"] == "pending" and ref["can_revoke"]
    inv = db.scalar(select(Invitation).where(Invitation.email == "new.referred@example.org"))
    assert inv.referring_hcp_id == hcps["a"]["hcp_id"] and inv.patient_id is None
    # Asking again does not send a second referral.
    refer(client, hcps["a"], "new.referred@example.org")
    assert db.scalar(select(func.count()).select_from(Invitation)
                     .where(Invitation.email == "new.referred@example.org")) == 1  # fmt: skip
    token = r.json()["dev_link"].rsplit("/", 1)[1]
    accepted = accept(client, token, name="Nina Referred", consent_health_data=True)
    assert accepted.status_code == 201, accepted.text
    s = signed_in(verify(client, challenge_of(accepted)))
    pid = s["user"]["patient_id"]
    p = {"s": s, "h": as_user(s), "pid": pid}
    patient = db.get(Patient, pid)
    assert patient.origin == "self_registered"
    assert db.scalar(select(CareManagerPatient.care_manager_user_id)
                     .where(CareManagerPatient.patient_id == pid)) is not None  # fmt: skip
    # The HCP created no clinical record; the referral waits for the patient.
    assert not db.scalars(select(PatientCondition).where(PatientCondition.patient_id == pid)).all()
    assert not db.scalars(select(PatientTherapy).where(PatientTherapy.patient_id == pid)).all()
    assert db.get(PatientHcp, (pid, hcps["a"]["hcp_id"])) is None
    view = mine(client, p)
    pending = item_for(view, hcps["a"]["hcp_id"])
    assert pending["source"] == "hcp_referral" and pending["can_accept"]
    attention = client.get("/api/me/attention", headers=p["h"]).json()
    assert attention.get("connection_invites") == 1
    # The HCP cannot answer their own referral.
    assert answer(client, hcps["a"]["h"], pending["id"], "accept").status_code == 403
    ok = answer(client, p["h"], pending["id"], "accept")
    assert ok.status_code == 200
    assert db.get(PatientHcp, (pid, hcps["a"]["hcp_id"])) is not None
    assert item_for(ok.json(), hcps["a"]["hcp_id"])["sharing"] is False
    status = next(x for x in client.get("/api/connections/hcp", headers=hcps["a"]["h"]).json()
                  ["referrals"] if x["id"] == pending["id"])["status"]  # fmt: skip
    assert status == "accepted"


def test_referral_to_an_existing_patient_gives_the_same_answer_and_waits_in_the_portal(env):
    client, db, hcps = env
    p = join(client, "existing.ref@example.org", name="Esme Existing")
    db.add(PatientCondition(patient_id=p["pid"], condition="hypertension", status="confirmed",
                            origin="patient"))  # fmt: skip
    db.commit()
    before_cm = db.scalar(select(CareManagerPatient.care_manager_user_id)
                          .where(CareManagerPatient.patient_id == p["pid"]))  # fmt: skip
    users_before = db.scalar(select(func.count()).select_from(User))
    r_existing = refer(client, hcps["b"], "existing.ref@example.org")
    r_new = refer(client, hcps["b"], "nobody.here@example.org")
    assert r_existing.status_code == r_new.status_code == 201
    shape = lambda r, e: {k: v for k, v in next(  # noqa: E731
        x for x in r.json()["referrals"] if x["email"] == e).items() if k not in ("id", "email",
        "created_at", "expires_at")}  # fmt: skip
    assert shape(r_existing, "existing.ref@example.org") == shape(r_new, "nobody.here@example.org")
    assert db.scalar(select(func.count()).select_from(User)) == users_before
    view = mine(client, p)
    pending = item_for(view, hcps["b"]["hcp_id"])
    assert pending["source"] == "hcp_referral"
    # The HCP learns nothing about the person before they decide.
    hcp_view = client.get("/api/connections/hcp", headers=hcps["b"]["h"]).json()
    assert "Esme" not in str(hcp_view) and p["pid"] not in str(hcp_view)
    dec = answer(client, p["h"], pending["id"], "decline")
    assert dec.status_code == 200
    closed = next(x for x in client.get("/api/connections/hcp", headers=hcps["b"]["h"]).json()
                  ["referrals"] if x["id"] == pending["id"])  # fmt: skip
    assert closed["status"] == "closed"  # declined and expired look alike
    # Nothing else changed for the patient.
    assert db.scalar(select(CareManagerPatient.care_manager_user_id)
                     .where(CareManagerPatient.patient_id == p["pid"])) == before_cm  # fmt: skip
    assert db.scalars(select(PatientCondition).where(PatientCondition.patient_id == p["pid"])).all()


def test_referral_does_not_use_the_patient_quota_and_dedupes_with_requests(env):
    client, db, hcps = env
    p = join(client, "ref.quota@example.org")
    for k in ("c", "d", "e"):
        assert ask(client, p, hcps[k]).status_code == 201
    refer(client, hcps["f"], "ref.quota@example.org")
    ref = item_for(mine(client, p), hcps["f"]["hcp_id"])
    assert answer(client, p["h"], ref["id"], "accept").status_code == 200  # despite 3 pending
    assert mine(client, p)["quota"]["pending"] == 3
    # A pending request to an HCP who then refers is not duplicated.
    refer(client, hcps["c"], "ref.quota@example.org")
    open_c = db.scalars(select(HcpConnection).where(
        HcpConnection.patient_id == p["pid"], HcpConnection.hcp_id == hcps["c"]["hcp_id"],
        HcpConnection.status.in_(("pending", "accepted")))).all()  # fmt: skip
    assert len(open_c) == 1
    # Asking an HCP whose referral is pending points to the referral.
    refer(client, hcps["g"], "ref.quota@example.org")
    r = ask(client, p, hcps["g"])
    assert r.status_code == 409 and code_of(r) in ("referral_pending", "pending_limit")


def test_referral_revoke_expiry_and_reissue(env):
    client, db, hcps = env
    r = refer(client, hcps["d"], "revoke.me@example.org")
    cid = next(x for x in r.json()["referrals"] if x["email"] == "revoke.me@example.org")["id"]
    # Another HCP cannot revoke or reissue it.
    assert client.post(f"/api/connections/referrals/{cid}/revoke",
                       headers=hcps["e"]["h"]).status_code == 404  # fmt: skip
    ok = client.post(f"/api/connections/referrals/{cid}/revoke", headers=hcps["d"]["h"])
    assert ok.status_code == 200
    inv = db.scalar(select(Invitation).where(Invitation.email == "revoke.me@example.org"))
    assert inv.status == "revoked"
    token = r.json()["dev_link"].rsplit("/", 1)[1]
    assert accept(client, token, consent_health_data=True).status_code == 410
    # An expired referral can be sent again (counted like a new one); a pending one cannot.
    r2 = refer(client, hcps["d"], "expire.me@example.org")
    cid2 = next(x for x in r2.json()["referrals"] if x["email"] == "expire.me@example.org")["id"]
    assert client.post(f"/api/connections/referrals/{cid2}/reissue",
                       headers=hcps["d"]["h"]).status_code == 409  # fmt: skip
    row = db.get(HcpConnection, cid2)
    old = db.get(Invitation, row.invitation_id)
    row.expires_at = old.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    old_token = r2.json()["dev_link"].rsplit("/", 1)[1]
    assert accept(client, old_token, consent_health_data=True).status_code == 410
    again = client.post(f"/api/connections/referrals/{cid2}/reissue", headers=hcps["d"]["h"])
    assert again.status_code == 200, again.text
    assert next(x for x in again.json()["referrals"] if x["id"] == cid2)["status"] == "pending"
    assert again.json()["dev_link"] and again.json()["dev_link"] != r2.json()["dev_link"]


def test_referral_limits_are_the_hcps_own(env, monkeypatch):
    client, _, hcps = env
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(get_settings(), "referrals_per_day", 2)
    codes = [refer(client, hcps["e"], f"limit.{n}@example.org").status_code for n in range(3)]
    assert codes == [201, 201, 429]


def test_only_hcps_refer_and_the_general_invitation_routes_cannot_reach_referrals(env):
    client, db, hcps = env
    for who in ("cm01", "rep01", "admin", "compliance1", "pat00001"):
        assert refer(client, {"h": auth(client, who)}, "x.y@example.org").status_code == 403
    r = refer(client, hcps["f"], "general.route@example.org")
    inv = db.scalar(select(Invitation).where(Invitation.email == "general.route@example.org"))
    listing = client.get("/api/invitations", headers=hcps["f"]["h"]).json()
    assert all(i["id"] != inv.id for i in listing["items"])
    assert client.post(f"/api/invitations/{inv.id}/reissue",
                       headers=auth(client, "admin")).status_code == 403  # fmt: skip
    assert r.status_code == 201


# --- Multiple HCPs, ending, deactivation -------------------------------------------------------


def test_second_hcp_does_not_replace_the_first_and_sharing_is_independent(env):
    client, db, hcps = env
    p = join(client, "multi@example.org")
    a = item_for(ask(client, p, hcps["a"]).json(), hcps["a"]["hcp_id"])
    answer(client, hcps["a"]["h"], a["id"], "accept")
    client.put(f"/api/connections/sharing/{hcps['a']['hcp_id']}", json={"granted": True},
               headers=p["h"])  # fmt: skip
    refer(client, hcps["b"], "multi@example.org")
    b = item_for(mine(client, p), hcps["b"]["hcp_id"])
    answer(client, p["h"], b["id"], "accept")
    view = mine(client, p)
    assert item_for(view, hcps["a"]["hcp_id"])["sharing"] is True
    assert item_for(view, hcps["b"]["hcp_id"])["sharing"] is False
    assert p["pid"] in shared_ids(client, hcps["a"]) and p["pid"] not in shared_ids(
        client, hcps["b"]
    )
    primary = db.get(PatientHcp, (p["pid"], hcps["a"]["hcp_id"])).is_primary
    assert (
        primary is True and db.get(PatientHcp, (p["pid"], hcps["b"]["hcp_id"])).is_primary is False
    )
    ended = client.post(f"/api/connections/{b['id']}/end", headers=p["h"])
    assert ended.status_code == 200
    assert db.get(PatientHcp, (p["pid"], hcps["b"]["hcp_id"])) is None
    assert db.get(PatientHcp, (p["pid"], hcps["a"]["hcp_id"])) is not None
    assert p["pid"] in shared_ids(client, hcps["a"])


def test_ending_withdraws_sharing_and_a_declined_consultation_never_drops_a_connection(env):
    client, db, hcps = env
    from app.clinical import care

    p = join(client, "end.share@example.org")
    c = item_for(ask(client, p, hcps["c"]).json(), hcps["c"]["hcp_id"])
    answer(client, hcps["c"]["h"], c["id"], "accept")
    care.release_care_team_link(db, p["pid"], hcps["c"]["hcp_id"])  # e.g. a declined consult
    assert db.get(PatientHcp, (p["pid"], hcps["c"]["hcp_id"])) is not None
    client.put(f"/api/connections/sharing/{hcps['c']['hcp_id']}", json={"granted": True},
               headers=p["h"])  # fmt: skip
    client.post(f"/api/connections/{c['id']}/end", headers=p["h"])
    current = db.scalars(select(Consent).where(
        Consent.patient_id == p["pid"], Consent.hcp_id == hcps["c"]["hcp_id"],
        Consent.effective_to.is_(None))).all()  # fmt: skip
    assert [x.granted for x in current] == [False]
    grant = client.put(f"/api/connections/sharing/{hcps['c']['hcp_id']}", json={"granted": True},
                       headers=p["h"])  # fmt: skip
    assert grant.status_code == 409 and code_of(grant) == "not_on_care_team"


def test_disabling_an_hcp_ends_connections_and_reactivation_restores_nothing(env):
    client, db, _ = env
    s = onboard(client, "conn.hcp.z@example.org", "hcp", name="Zara Quit")
    z = {"h": as_user(s), "hcp_id": s["user"]["hcp_id"]}
    p = join(client, "disable@example.org")
    c = item_for(ask(client, p, z).json(), z["hcp_id"])
    answer(client, z["h"], c["id"], "accept")
    q = join(client, "disable.pending@example.org")
    pend = item_for(ask(client, q, z).json(), z["hcp_id"])
    admin = auth(client, "admin")
    uid = s["user"]["id"]
    off = client.patch(f"/api/admin/users/{uid}/status", json={"status": "disabled"}, headers=admin)
    assert off.status_code == 200, off.text
    assert db.get(HcpConnection, c["id"]).status == "ended"
    assert db.get(HcpConnection, pend["id"]).status == "cancelled"
    assert db.get(PatientHcp, (p["pid"], z["hcp_id"])) is None
    client.patch(f"/api/admin/users/{uid}/status", json={"status": "active"}, headers=admin)
    assert db.get(HcpConnection, c["id"]).status == "ended"
    assert db.get(PatientHcp, (p["pid"], z["hcp_id"])) is None


def test_stop_sharing_with_all_and_no_blanket_grant(env):
    client, _, hcps = env
    p = join(client, "all.off@example.org")
    c = item_for(ask(client, p, hcps["d"]).json(), hcps["d"]["hcp_id"])
    answer(client, hcps["d"]["h"], c["id"], "accept")
    client.put(f"/api/connections/sharing/{hcps['d']['hcp_id']}", json={"granted": True},
               headers=p["h"])  # fmt: skip
    blanket = client.put("/api/me/consents/provider-sharing", json={"granted": True},
                         headers=p["h"])  # fmt: skip
    assert blanket.status_code == 409
    off = client.put("/api/me/consents/provider-sharing", json={"granted": False},
                     headers=p["h"])  # fmt: skip
    assert off.status_code == 200 and off.json()["stopped"] == 1
    assert p["pid"] not in shared_ids(client, hcps["d"])


def test_existing_patient_record_is_untouched_by_the_feature(env):
    client, db, hcps = env
    p = join(client, "untouched@example.org")
    db.add(PatientCondition(patient_id=p["pid"], condition="type2_diabetes", status="confirmed",
                            origin="patient"))  # fmt: skip
    db.commit()
    snapshot = lambda: (  # noqa: E731
        sorted(c.condition for c in db.scalars(select(PatientCondition)
                                                .where(PatientCondition.patient_id == p["pid"]))),
        db.scalar(select(CareManagerPatient.care_manager_user_id)
                  .where(CareManagerPatient.patient_id == p["pid"])),
        sorted((c.purpose, c.channel, c.granted) for c in db.scalars(
            select(Consent).where(Consent.patient_id == p["pid"], Consent.hcp_id.is_(None)))),
    )  # fmt: skip
    before = snapshot()
    c = item_for(ask(client, p, hcps["e"]).json(), hcps["e"]["hcp_id"])
    answer(client, hcps["e"]["h"], c["id"], "accept")
    client.post(f"/api/connections/{c['id']}/end", headers=p["h"])
    assert snapshot() == before


def test_hcp_connection_permissions_are_care_domain_only():
    from app.core.permissions import CARE_PERMISSIONS, PHARMA_PERMISSIONS, Permission

    for perm in (Permission.SELF_HCP_CONNECT, Permission.SELF_PATIENT_CONNECTIONS,
                 Permission.INVITE_PATIENT_REFERRAL):  # fmt: skip
        assert perm in CARE_PERMISSIONS and perm not in PHARMA_PERMISSIONS


def test_a_referred_person_who_signs_up_alone_still_finds_the_referral(env):
    client, _, hcps = env
    assert refer(client, hcps["g"], "alone.signup@example.org").status_code == 201
    p = join(client, "alone.signup@example.org", name="Ada Alone")
    pending = item_for(mine(client, p), hcps["g"]["hcp_id"])
    assert pending["source"] == "hcp_referral" and pending["can_accept"]
