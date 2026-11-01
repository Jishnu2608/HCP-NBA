"""MLR review context and claim-level evidence (BIZ-06, owner decisions 2026-10-31).

Submissions state purpose, intended audience, target specialty (or all, deliberately) and
estimated reach, seen by the author and MLR only. Claims name supporting files of the same
version (BIZ-02 attachments, kind "evidence" or "material"); the links follow a new version's
copied files; approval records the files and the claims they support; evidence is never shown
to HCPs or other representatives."""

import json

import pytest
from conftest import REVIEW_CONTEXT, ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.content import attachments as files
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.datagen.products import demo_pdf
from app.main import app
from app.models import Content, ContentReview, RepHcp, User

ALL_OK = {p: {"verdict": "ok", "note": ""} for p in ("medical", "legal", "regulatory")}
PURPOSE = "Synthetic test: help HCPs discuss adherence barriers."


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=71, n_patients=40, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    rep = db.get(User, rep_id).username
    yield ApiClient(app), db, rep, "rep02" if rep == "rep01" else "rep01", hcp_user.hcp_id
    app.dependency_overrides.clear()
    db.close()


def proposal(**over) -> dict:
    return {
        "title": "Adherence conversations", "action_type": "hcp_education",
        "channels": ["portal", "rep_visit"],
        "body": "Three short questions that help patients talk about barriers.",
        "measure": "diabetes", "jurisdictions": ["US"],
        "claims": [
            {"text": "Asking helps disclosure", "reference": "Synthetic study S-1"},
            {"text": "Short questions save time", "reference": "Synthetic study S-2"},
        ],
        "indication": "Adults with type 2 diabetes", "safety_info": "No product claim.",
        **REVIEW_CONTEXT, **over,
    }  # fmt: skip


def upload(client, who, cid, name, kind="evidence"):
    r = client.post(
        f"/api/content/{cid}/attachments",
        files={"file": (name, demo_pdf(name))},
        data={"kind": kind},
        headers=auth(client, who),
    )
    assert r.status_code == 201, r.text
    return next(a for a in r.json()["attachments"] if a["file_name"] == name)


def link(client, who, cid, evidence: list[list[int]]):
    c = client.get(f"/api/content/{cid}", headers=auth(client, who)).json()
    claims = [{**x, "evidence": ev} for x, ev in zip(c["claims"], evidence, strict=True)]
    body = proposal(claims=claims)
    return client.patch(f"/api/content/{cid}", json=body, headers=auth(client, who))


def approve(client, cid):
    return client.post(
        f"/api/content/{cid}/review",
        json={"decision": "approve", "take_over": True, **ALL_OK},
        headers=auth(client, "compliance1"),
    )


def drafted_with_evidence(client, rep) -> tuple[str, dict, dict]:
    cid = client.post("/api/content", json=proposal(), headers=auth(client, rep)).json()[
        "content_id"
    ]
    e1 = upload(client, rep, cid, "study-s1.pdf")
    deck = upload(client, rep, cid, "deck.pdf", kind="material")
    r = link(client, rep, cid, [[e1["id"]], [e1["id"], deck["id"]]])
    assert r.status_code == 200, r.text
    return cid, e1, deck


# --- Context ------------------------------------------------------------------------------------


def test_the_review_context_is_required_and_validated_at_submission(env):
    client, db, rep, _, _ = env
    h = auth(client, rep)
    bare = {k: v for k, v in proposal().items() if k not in REVIEW_CONTEXT}
    cid = client.post("/api/content", json=bare, headers=h).json()["content_id"]
    r = client.post(f"/api/content/{cid}/submit", headers=h)
    assert r.status_code == 422
    missing = r.json()["detail"]["missing"]
    for part in ("purpose", "intended audience", "target specialty", "estimated reach"):
        assert any(part in m for m in missing), part
    both = proposal(specialty="Endocrinology", target_all_specialties=True)
    assert client.post("/api/content", json=both, headers=h).status_code == 422
    assert (
        client.post("/api/content", json=proposal(estimated_reach=0), headers=h).status_code == 422
    )
    one = proposal(specialty="Endocrinology", target_all_specialties=False)
    cid = client.post("/api/content", json=one, headers=h).json()["content_id"]
    assert client.post(f"/api/content/{cid}/submit", headers=h).status_code == 200


def test_mlr_sees_the_context_and_nobody_outside_the_review_does(env):
    client, db, rep, other_rep, hcp_id = env
    cid = client.post("/api/content", json=proposal(), headers=auth(client, rep)).json()[
        "content_id"
    ]
    client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    mlr = client.get(f"/api/content/{cid}", headers=auth(client, "compliance1")).json()["context"]
    assert (
        mlr["purpose"] == PURPOSE
        and mlr["intended_audience"] == REVIEW_CONTEXT["intended_audience"]
    )
    assert mlr["target_all_specialties"] is True and mlr["estimated_reach"] == 40
    assert isinstance(mlr["eligible_hcps_now"], int)
    author = client.get(f"/api/content/{cid}", headers=auth(client, rep)).json()["context"]
    assert author["purpose"] == PURPOSE and author["eligible_hcps_now"] is None
    approve(client, cid)
    # Another representative reading the approved material sees no context.
    seen = client.get(f"/api/content/{cid}", headers=auth(client, other_rep))
    if seen.status_code == 200:
        assert seen.json()["context"] is None and PURPOSE not in seen.text
    # HCP-facing answers never carry it.
    me = auth(client, "hcp0001")
    for path in ("/api/me/inbox", "/api/me/meetings"):
        assert PURPOSE not in client.get(path, headers=me).text


# --- Evidence ------------------------------------------------------------------------------------


def test_claims_name_files_of_their_own_version_only(env):
    client, db, rep, _, _ = env
    cid, e1, deck = drafted_with_evidence(client, rep)
    detail = client.get(f"/api/content/{cid}", headers=auth(client, rep)).json()
    keys = [c["key"] for c in detail["claims"]]
    assert keys == ["c1", "c2"]
    by_id = {a["id"]: a for a in detail["attachments"]}
    assert by_id[e1["id"]]["kind"] == "evidence" and by_id[e1["id"]]["claims"] == ["c1", "c2"]
    assert by_id[deck["id"]]["kind"] == "material" and by_id[deck["id"]]["claims"] == ["c2"]
    # A file of another version, or a new draft naming files it cannot have yet: refused.
    other, *_ = drafted_with_evidence(client, rep)
    foreign = files.of(db, other)[0].id
    r = link(client, rep, cid, [[foreign], []])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "evidence_not_in_version"
    claims = [{"text": "X", "reference": "Y", "evidence": [foreign]}]
    r = client.post("/api/content", json=proposal(claims=claims), headers=auth(client, rep))
    assert r.status_code == 422
    # Removing a file removes it from the claims.
    client.delete(f"/api/content/{cid}/attachments/{deck['id']}", headers=auth(client, rep))
    claims = db.get(Content, cid).claims
    assert claims[1]["evidence"] == [e1["id"]]


def test_approval_records_the_files_and_the_claims_they_support(env):
    client, db, rep, _, _ = env
    cid, e1, deck = drafted_with_evidence(client, rep)
    client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    assert approve(client, cid).status_code == 200
    review = db.scalar(
        select(ContentReview).where(
            ContentReview.content_id == cid, ContentReview.decision == "approve"
        )
    )
    covered = {x["id"]: x for x in review.attachments}
    assert covered[e1["id"]]["kind"] == "evidence" and covered[e1["id"]]["claims"] == ["c1", "c2"]
    assert covered[deck["id"]]["sha256"] == files.of(db, cid)[1].sha256


def test_a_claim_naming_a_missing_file_cannot_be_approved(env):
    client, db, rep, _, _ = env
    cid, e1, _ = drafted_with_evidence(client, rep)
    client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    c = db.get(Content, cid)
    c.claims = [{**c.claims[0], "evidence": [999999]}, c.claims[1]]
    db.commit()
    r = approve(client, cid)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "evidence_not_in_version"


def test_a_new_version_keeps_its_evidence_and_replacing_it_is_material(env):
    client, db, rep, _, _ = env
    cid, e1, deck = drafted_with_evidence(client, rep)
    client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    approve(client, cid)
    v1_claims = json.dumps(db.get(Content, cid).claims)
    v2 = client.post(f"/api/content/{cid}/revise", headers=auth(client, rep)).json()["content_id"]
    copies = {a.sha256: a.id for a in files.of(db, v2)}
    c2 = db.get(Content, v2)
    assert c2.claims[0]["evidence"] == [copies[e1["sha256"]]]
    assert set(c2.claims[1]["evidence"]) == {copies[e1["sha256"]], copies[deck["sha256"]]}
    assert gov_signature(db, cid) == gov_signature(db, v2)
    # Replace the evidence of claim 1 in v2.
    client.delete(
        f"/api/content/{v2}/attachments/{copies[e1['sha256']]}", headers=auth(client, rep)
    )
    e2 = upload(client, rep, v2, "study-s1-updated.pdf")
    deck2 = copies[deck["sha256"]]
    assert link(client, rep, v2, [[e2["id"]], [e2["id"], deck2]]).status_code == 200
    client.post(f"/api/content/{v2}/submit", headers=auth(client, rep))
    c2 = db.get(Content, v2)
    db.refresh(c2)
    assert c2.revision_kind == "material" and "claims" in c2.changed_fields
    r = client.post(
        f"/api/content/{v2}/review", json={"decision": "confirm_minor", "take_over": True},
        headers=auth(client, "compliance1"),
    )  # fmt: skip
    assert r.status_code == 409
    # The approved v1 and its evidence are untouched and still verify.
    assert json.dumps(db.get(Content, cid).claims) == v1_claims
    got = client.get(
        f"/api/content/{cid}/attachments/{e1['id']}", headers=auth(client, "compliance1")
    )
    assert got.status_code == 200 and got.content.startswith(b"%PDF-")


def gov_signature(db, cid):
    from app.content import governance

    return governance.claims_signature(db, db.get(Content, cid))


def test_evidence_is_for_the_author_and_mlr_only(env):
    client, db, rep, other_rep, hcp_id = env
    cid, e1, deck = drafted_with_evidence(client, rep)
    client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    approve(client, cid)
    url = f"/api/content/{cid}/attachments/{e1['id']}"
    assert client.get(url, headers=auth(client, "compliance1")).status_code == 200
    assert client.get(url, headers=auth(client, rep)).status_code == 200
    assert client.get(url, headers=auth(client, other_rep)).status_code in (403, 404)
    detail = client.get(f"/api/content/{cid}", headers=auth(client, other_rep))
    if detail.status_code == 200:
        assert all(a["kind"] == "material" for a in detail.json()["attachments"])
    # An HCP never opens evidence, even of material pitched to them; material stays open.
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss", "mode": "video",
            "scheduled_at": "2099-08-01T10:00", "timezone": "UTC", "pitch_content_id": cid,
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 201, r.text
    me = auth(client, "hcp0001")
    pitch = next(
        m
        for m in client.get("/api/me/meetings", headers=me).json()["items"]
        if m["id"] == r.json()["id"]
    )["pitch"]
    assert [f["file_name"] for f in pitch["files"]] == ["deck.pdf"]
    assert client.get(f"/api/me/materials/{e1['id']}", headers=me).status_code == 404
    assert client.get(f"/api/me/materials/{deck['id']}", headers=me).status_code == 200


def test_the_biz02_product_gate_still_holds(env):
    client, db, rep, _, _ = env
    # Promotional material is never HCP education (F-07): a study summary.
    promo = proposal(
        classification="promotional", product_id="PRD_001", jurisdictions=["US", "GB"],
        action_type="share_study",
    )  # fmt: skip
    cid = client.post("/api/content", json=promo, headers=auth(client, rep)).json()["content_id"]
    client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    r = approve(client, cid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "product_not_approved"
