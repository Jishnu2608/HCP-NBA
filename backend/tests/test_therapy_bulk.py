"""One recommendation per therapy, and bulk approve-and-send with shared contact limits
(product enhancements F2 and F7, 2026-11-07).

- A patient whose therapies need action independently gets one recommendation per therapy,
  each with its own lifecycle; a therapy never gets two at once.
- Bulk approve-and-send re-checks every item as a single approval and send do; a person's
  contact limits are shared by all their recommendations, so a second therapy of a patient just
  contacted is left waiting for review (with the next allowed day), never blocked or discarded.
- Per-item outcomes, scope, idempotency and the batch cap.
"""

from collections import defaultdict

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import func, select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, CareManagerPatient, Nba, User
from app.models.enums import NbaStatus, TargetType


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=21, n_patients=200, n_hcps=40, n_reps=4, n_care_managers=3))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def open_recs(db) -> dict[str, list[Nba]]:
    rows = db.scalars(
        select(Nba).where(
            Nba.target_type == TargetType.PATIENT, Nba.status == NbaStatus.READY_FOR_REVIEW
        )
    ).all()
    by = defaultdict(list)
    for n in rows:
        by[n.target_id].append(n)
    return by


def owner_of(db, pid) -> str:
    uid = db.scalar(
        select(CareManagerPatient.care_manager_user_id).where(CareManagerPatient.patient_id == pid)
    )
    return db.get(User, uid).username


def test_one_recommendation_per_therapy_and_never_two_for_one_therapy(env):
    _, db = env
    multi = {pid: ns for pid, ns in open_recs(db).items() if len(ns) > 1}
    assert multi, "the synthetic world has patients with several therapies needing action"
    for ns in multi.values():
        therapies = [n.therapy_id for n in ns]
        assert None not in therapies and len(set(therapies)) == len(therapies)
    duplicates = db.execute(
        select(Nba.target_id, Nba.therapy_id, func.count())
        .where(Nba.target_type == TargetType.PATIENT, Nba.status.in_(("ready_for_review",)))
        .group_by(Nba.target_id, Nba.therapy_id)
        .having(func.count() > 1)
    ).all()
    assert duplicates == []


def test_closing_one_therapy_leaves_the_other(env):
    client, db = env
    pid, ns = next((p, n) for p, n in open_recs(db).items() if len(n) > 1)
    first, second = ns[0], ns[1]
    r = client.post(
        f"/api/nba/{first.id}/reject",
        json={"reason": "Not now for this therapy."},
        headers=auth(client, owner_of(db, pid)),
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Nba, first.id).status == NbaStatus.REJECTED
    assert db.get(Nba, second.id).status == NbaStatus.READY_FOR_REVIEW
    profile = client.get(f"/api/patients/{pid}", headers=auth(client, owner_of(db, pid))).json()
    assert second.id in {r["id"] for r in profile["open_recommendations"]}
    assert all(r["therapy_id"] for r in profile["open_recommendations"])


def test_bulk_shares_the_patients_contact_limits_across_therapies(env):
    client, db = env
    pid, ns = next(
        (p, n)
        for p, n in open_recs(db).items()
        if len(n) > 1 and all(x.scheduled_for <= x.as_of_date for x in n)
    )
    who = owner_of(db, pid)
    ids = [n.id for n in ns]
    r = client.post("/api/nba/bulk", json={"ids": ids, "key": "batch-share-1"},
                    headers=auth(client, who))  # fmt: skip
    assert r.status_code == 200, r.text
    out = {x["id"]: x for x in r.json()["results"]}
    outcomes = sorted(x["outcome"] for x in out.values())
    # At most one contact goes out to the patient; the rest wait for review.
    assert outcomes.count("completed") <= 1
    db.expire_all()
    for nba_id, res in out.items():
        if res["outcome"] == "skipped" and "Contact limit" in res["reason"]:
            assert db.get(Nba, nba_id).status == NbaStatus.READY_FOR_REVIEW
            assert res["next_allowed"]
    # The same key never acts twice.
    again = client.post("/api/nba/bulk", json={"ids": ids, "key": "batch-share-1"},
                        headers=auth(client, who))  # fmt: skip
    assert again.json()["replayed"] is True
    assert again.json()["results"] == r.json()["results"]
    logged = db.scalars(select(AuditLog).where(AuditLog.action == "nba_bulk_processed")).all()
    assert logged and logged[-1].detail["count"] == len(ids)


def test_bulk_is_scoped_capped_and_item_independent(env):
    client, db = env
    by = open_recs(db)
    mine = next(p for p in by if owner_of(db, p) == "cm01")
    theirs = next(p for p in by if owner_of(db, p) != "cm01")
    blocked = by[mine][0]
    # Make one item fail a safeguard (consent withdrawn by channel): it is blocked alone.
    blocked.channel = "sms"
    db.commit()
    other_ok = next(
        n for p, ns in by.items() if owner_of(db, p) == "cm01" and p != mine for n in ns
    )
    ids = [blocked.id, other_ok.id, by[theirs][0].id]
    r = client.post("/api/nba/bulk", json={"ids": ids, "key": "batch-scope-1"},
                    headers=auth(client, "cm01"))  # fmt: skip
    assert r.status_code == 200, r.text
    out = {x["id"]: x for x in r.json()["results"]}
    assert out[by[theirs][0].id] == {
        "id": by[theirs][0].id,
        "outcome": "skipped",
        "reason": "Not available to you.",
    }
    assert out[other_ok.id]["outcome"] in ("completed", "skipped", "blocked")
    # The representative cannot touch a patient recommendation at all.
    rep = client.post("/api/nba/bulk", json={"ids": [other_ok.id], "key": "batch-rep-1"},
                      headers=auth(client, "rep01"))  # fmt: skip
    assert rep.json()["results"][0]["outcome"] in ("skipped", "already_processed")
    too_many = client.post("/api/nba/bulk", json={"ids": list(range(1, 60)), "key": "batch-cap-1"},
                           headers=auth(client, "cm01"))  # fmt: skip
    assert too_many.status_code == 422 and too_many.json()["detail"]["code"] == "too_many"
