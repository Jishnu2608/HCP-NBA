"""Product catalogue, content classification, attachments and the meeting pitch (BIZ-02, owner
decisions 2026-10-31)."""

import io
import zipfile
from datetime import timedelta

import pytest
from conftest import REVIEW_CONTEXT, ApiClient, approve_by_signoffs, auth, new_session
from sqlalchemy import select

from app import cycle
from app.content import attachments as files
from app.content import products
from app.core import clock
from app.core.config import get_settings
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.datagen.products import demo_pdf
from app.main import app
from app.models import (
    AttachmentBlob,
    AuditLog,
    Content,
    ContentAttachment,
    ContentReview,
    Product,
    ProductApproval,
    RepHcp,
    User,
)
from app.nba import gates
from app.storage import DatabaseStore, sha256, store_for

ALL_OK = {p: {"verdict": "ok", "note": ""} for p in ("medical", "legal", "regulatory")}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=67, n_patients=40, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    yield ApiClient(app), db, db.get(User, rep_id).username, hcp_user.hcp_id
    app.dependency_overrides.clear()
    db.close()


def pptx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/presentation.xml", "<presentation/>")
    return buf.getvalue()


def proposal(**over) -> dict:
    return {
        "title": "SYN-Gluco 100 outcomes", "action_type": "share_study", "channels": ["portal"],
        "body": "Synthetic outcomes overview for demonstration.", "measure": "diabetes",
        "claims": [{"text": "Synthetic claim", "reference": "Synthetic study S-2"}],
        "indication": "Adults with type 2 diabetes", "safety_info": "Synthetic safety text.",
        "jurisdictions": ["US"], "classification": "promotional", "product_id": "PRD_001",
        **REVIEW_CONTEXT, **over,
    }  # fmt: skip


def upload(client, who, cid, name, data):
    return client.post(
        f"/api/content/{cid}/attachments", files={"file": (name, data)}, headers=auth(client, who)
    )


def decide(client, who, cid, decision, **extra):
    if decision == "approve":
        # A full approval is three sign-offs by different reviewers, `who` first (rule 78).
        return approve_by_signoffs(client, cid, who=who, take_over=True, **extra)
    return client.post(
        f"/api/content/{cid}/review",
        json={"decision": decision, "take_over": True, **extra},
        headers=auth(client, who),
    )


# --- Catalogue ---------------------------------------------------------------------------------


def test_the_seeded_catalogue_is_synthetic_and_approval_is_per_country(env):
    client, db, _, _ = env
    body = client.get("/api/products", headers=auth(client, "rep01")).json()
    assert {p["product_id"] for p in body} >= {"PRD_001", "PRD_002", "PRD_003"}
    assert all(p["synthetic"] and "(synthetic)" in p["name"] for p in body)
    assert products.status_in(db, "PRD_001", "US") == "approved"
    assert products.status_in(db, "PRD_001", "GB") == "pending"
    assert products.status_in(db, "PRD_001", "FR") == "not_approved"  # nothing recorded
    assert products.status_in(db, "PRD_003", "US") == "pending"
    # Every existing library item is educational; the two demo pitches are promotional.
    promo = db.scalars(select(Content).where(Content.classification == "promotional")).all()
    assert len(promo) == 2 and all(c.product_id for c in promo)


def test_only_compliance_maintains_products_and_an_approval_needs_its_reference(env):
    client, db, _, _ = env
    body = {"name": "SYN-Test 5 (synthetic)", "therapy_area": "Diabetes", "indication": "Test"}
    for who in ("admin", "rep01", "hcp0001"):
        assert client.post("/api/products", json=body, headers=auth(client, who)).status_code == 403
    r = client.post(
        "/api/products", json={**body, "synthetic": True}, headers=auth(client, "compliance1")
    )
    assert r.status_code == 201, r.text
    pid = r.json()["product_id"]
    url = f"/api/products/{pid}/approvals"
    r = client.put(
        url, json={"country": "US", "status": "approved"}, headers=auth(client, "compliance1")
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "reference_required"
    r = client.put(
        url, json={"country": "XX", "status": "pending"}, headers=auth(client, "compliance1")
    )
    assert r.status_code == 422
    r = client.put(
        url, json={"country": "GB", "status": "approved", "reference": "SYN-UK-9"},
        headers=auth(client, "compliance1"),
    )  # fmt: skip
    assert r.status_code == 200
    assert (
        products.status_in(db, pid, "GB") == "approved"
        and products.status_in(db, pid, "US") == "not_approved"
    )
    assert db.scalar(select(AuditLog).where(AuditLog.action == "product_approval_recorded"))


# --- Classification -----------------------------------------------------------------------------


def test_promotional_needs_a_product_and_educational_names_none(env):
    client, _, rep, _ = env
    h = auth(client, rep)
    r = client.post("/api/content", json=proposal(product_id=None), headers=h)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "product_required"
    r = client.post("/api/content", json=proposal(classification="educational"), headers=h)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "educational_with_product"
    r = client.post("/api/content", json=proposal(product_id="PRD_999"), headers=h)
    assert r.status_code == 422
    r = client.post("/api/content", json=proposal(), headers=h)
    assert r.status_code == 201 and r.json()["product"] == "SYN-Gluco 100 (synthetic)"


def test_promotional_material_is_approved_only_where_its_product_is(env):
    client, _, rep, _ = env
    h = auth(client, rep)
    draft = client.post("/api/content", json=proposal(jurisdictions=["US", "GB"]), headers=h).json()
    client.post(f"/api/content/{draft['content_id']}/submit", headers=h)
    r = decide(client, "compliance1", draft["content_id"], "approve", **ALL_OK)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "product_not_approved"
    draft = client.post("/api/content", json=proposal(jurisdictions=["US"]), headers=h).json()
    client.post(f"/api/content/{draft['content_id']}/submit", headers=h)
    assert (
        decide(client, "compliance1", draft["content_id"], "approve", **ALL_OK).status_code == 200
    )


def test_the_delivery_gate_checks_the_product_in_the_recipients_country(env):
    _, db, _, _ = env
    promo = db.scalar(select(Content).where(Content.product_id == "PRD_001"))
    day = clock.get_today(db)
    assert gates.PRODUCT_NOT_APPROVED not in gates.content_failures(
        promo, "HCP", "portal", day, "US"
    )
    assert gates.PRODUCT_NOT_APPROVED in gates.content_failures(promo, "HCP", "portal", day, "FR")


# --- Files ---------------------------------------------------------------------------------------


def test_upload_validates_type_size_and_count_and_only_in_a_draft(env):
    client, db, rep, _ = env
    h = auth(client, rep)
    cid = client.post("/api/content", json=proposal(), headers=h).json()["content_id"]
    assert upload(client, rep, cid, "overview.pdf", demo_pdf("Test")).status_code == 201
    assert upload(client, rep, cid, "deck.pptx", pptx()).status_code == 201
    for name, data in (
        ("fake.pdf", b"just text pretending to be a PDF"),
        ("swap.pptx", demo_pdf("Wrong extension")),
        ("archive.pptx", zipfile.ZipFile and b"PK\x03\x04broken"),
        ("note.txt", b"%PDF-1.4 but named txt"),
    ):
        r = upload(client, rep, cid, name, data)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_file", name
    r = upload(client, rep, cid, "big.pdf", b"%PDF-" + b"0" * files.MAX_BYTES)
    assert r.status_code == 413
    for k in range(3):
        upload(client, rep, cid, f"more{k}.pdf", demo_pdf(f"More {k}"))
    r = upload(client, rep, cid, "sixth.pdf", demo_pdf("Sixth"))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "too_many_files"
    # Another representative cannot touch it; after submission nobody changes the files.
    other = "rep02" if rep == "rep01" else "rep01"
    assert upload(client, other, cid, "x.pdf", demo_pdf("X")).status_code == 404
    client.post(f"/api/content/{cid}/submit", headers=h)
    r = upload(client, rep, cid, "late.pdf", demo_pdf("Late"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_editable"


def test_download_returns_the_exact_bytes_as_an_attachment(env):
    client, db, rep, _ = env
    h = auth(client, rep)
    cid = client.post("/api/content", json=proposal(), headers=h).json()["content_id"]
    data = demo_pdf("Exact")
    detail = upload(client, rep, cid, "exact.pdf", data).json()
    a = detail["attachments"][0]
    assert a["sha256"] == sha256(data) and a["media_type"] == "application/pdf"
    r = client.get(f"/api/content/{cid}/attachments/{a['id']}", headers=h)
    assert r.status_code == 200 and r.content == data
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"].startswith("attachment;")
    # An HCP never reads a draft's files through the staff route.
    assert (
        client.get(
            f"/api/content/{cid}/attachments/{a['id']}", headers=auth(client, "hcp0001")
        ).status_code
        == 403
    )


def test_approval_covers_the_exact_file_set_and_a_changed_set_is_a_material_revision(env):
    client, db, rep, _ = env
    h = auth(client, rep)
    cid = client.post("/api/content", json=proposal(), headers=h).json()["content_id"]
    upload(client, rep, cid, "one.pdf", demo_pdf("One"))
    upload(client, rep, cid, "two.pdf", demo_pdf("Two"))
    client.post(f"/api/content/{cid}/submit", headers=h)
    assert decide(client, "compliance1", cid, "approve", **ALL_OK).status_code == 200
    review = db.scalar(
        select(ContentReview).where(
            ContentReview.content_id == cid, ContentReview.decision == "approve"
        )
    )
    assert [x["sha256"] for x in review.attachments] == [a.sha256 for a in files.of(db, cid)]
    # A new version starts with the same files (references, not copies of the bytes).
    v2 = client.post(f"/api/content/{cid}/revise", headers=h).json()["content_id"]
    assert files.signature(db, v2) == files.signature(db, cid)
    blobs = db.scalar(
        select(AttachmentBlob).where(AttachmentBlob.storage_key == files.of(db, cid)[0].storage_key)
    )
    assert blobs is not None
    first = files.of(db, v2)[0]
    assert client.delete(f"/api/content/{v2}/attachments/{first.id}", headers=h).status_code == 200
    client.post(f"/api/content/{v2}/submit", headers=h)
    c2 = db.get(Content, v2)
    assert c2.revision_kind == "material" and "attachments" in c2.changed_fields
    r = decide(client, "compliance1", v2, "confirm_minor")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "full_review_required"
    # The approved version's file is still there and still verifies (the removal touched v2 only).
    kept = files.of(db, cid)[0]
    assert client.get(f"/api/content/{cid}/attachments/{kept.id}", headers=h).status_code == 200


def test_changed_bytes_or_an_unapproved_file_are_refused_and_audited(env):
    client, db, rep, _ = env
    h = auth(client, rep)
    cid = client.post("/api/content", json=proposal(), headers=h).json()["content_id"]
    upload(client, rep, cid, "tamper.pdf", demo_pdf("Tamper me"))
    client.post(f"/api/content/{cid}/submit", headers=h)
    decide(client, "compliance1", cid, "approve", **ALL_OK)
    a = files.of(db, cid)[0]
    blob = db.get(AttachmentBlob, a.storage_key)
    original, blob.data = blob.data, blob.data + b"tampered"
    db.commit()
    r = client.get(f"/api/content/{cid}/attachments/{a.id}", headers=h)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "file_integrity"
    assert db.scalar(
        select(AuditLog).where(AuditLog.action == "content_attachment_integrity_failed")
    )
    blob.data = original
    # A file slipped onto an approved version outside the workflow is not in the approved set.
    extra = ContentAttachment(
        content_id=cid, file_name="slipped.pdf", media_type="application/pdf",
        size=a.size, sha256=a.sha256, storage_key=a.storage_key,
    )  # fmt: skip
    db.add(extra)
    db.commit()
    r = client.get(f"/api/content/{cid}/attachments/{extra.id}", headers=h)
    assert r.status_code == 409


# --- Meeting pitch and HCP access ------------------------------------------------------------


def test_an_approved_pitch_is_shown_to_the_hcp_only_while_it_stays_open(env):
    client, db, rep, hcp_id = env
    promo = db.scalar(
        select(Content).where(Content.product_id == "PRD_001", Content.origin == "library")
    )
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": "Internal: quarter push",
            "mode": "video", "scheduled_at": "2099-06-01T10:00", "timezone": "UTC",
            "pitch_content_id": promo.content_id,
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 201, r.text
    meeting_id = r.json()["id"]
    me = auth(client, "hcp0001")
    seen = next(
        m
        for m in client.get("/api/me/meetings", headers=me).json()["items"]
        if m["id"] == meeting_id
    )
    assert seen["pitch"]["available"] and seen["pitch"]["title"] == promo.title
    assert set(seen["pitch"]) == {
        "available",
        "title",
        "files",
    }  # no purpose, audience or targeting
    file_id = seen["pitch"]["files"][0]["id"]
    got = client.get(f"/api/me/materials/{file_id}", headers=me)
    assert got.status_code == 200 and got.content.startswith(b"%PDF-")
    # Another HCP, or a representative through the HCP route, gets nothing.
    other = db.scalar(
        select(User).where(User.role == "hcp", User.hcp_id.is_not(None), User.hcp_id != hcp_id)
    )
    if other is not None:
        assert (
            client.get(
                f"/api/me/materials/{file_id}", headers=auth(client, other.username)
            ).status_code
            == 404
        )
    assert client.get(f"/api/me/materials/{file_id}", headers=auth(client, rep)).status_code == 403
    # The product's US approval lapses: the material closes at once.
    approval = db.scalar(
        select(ProductApproval).where(
            ProductApproval.product_id == "PRD_001", ProductApproval.country == "US"
        )
    )
    approval.status = "pending"
    db.commit()
    assert client.get(f"/api/me/materials/{file_id}", headers=me).status_code == 404
    seen = next(
        m
        for m in client.get("/api/me/meetings", headers=me).json()["items"]
        if m["id"] == meeting_id
    )
    assert seen["pitch"] == {"available": False, "title": None, "files": []}
    approval.status = "approved"
    db.commit()
    # Expired approval: closed too.
    promo.expiry_date = clock.get_today(db) - timedelta(days=1)
    db.commit()
    assert client.get(f"/api/me/materials/{file_id}", headers=me).status_code == 404
    promo.expiry_date = clock.get_today(db) + timedelta(days=300)
    db.commit()
    assert client.get(f"/api/me/materials/{file_id}", headers=me).status_code == 200
    # Withdrawn by MLR: closed.
    decide(client, "compliance1", promo.content_id, "withdraw", feedback="Withdrawn for the test.")
    assert client.get(f"/api/me/materials/{file_id}", headers=me).status_code == 404


def test_a_pitch_must_be_presentable_to_that_hcp(env):
    client, db, rep, hcp_id = env
    # PRD_002's pitch is approved for the US; its product's US approval is pending here.
    pitch = db.scalar(
        select(Content).where(Content.product_id == "PRD_002", Content.origin == "library")
    )
    approval = db.scalar(
        select(ProductApproval).where(
            ProductApproval.product_id == "PRD_002", ProductApproval.country == "US"
        )
    )
    approval.status = "pending"
    db.commit()
    r = client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss", "mode": "in_person",
            "scheduled_at": "2097-06-01T10:00", "timezone": "UTC",
            "pitch_content_id": pitch.content_id,
        },
        headers=auth(client, rep),
    )  # fmt: skip
    assert r.status_code == 409 and r.json()["detail"]["code"] == "pitch_not_allowed"
    approval.status = "approved"
    db.commit()


# --- Storage interface ----------------------------------------------------------------------


def test_the_database_store_is_content_addressed_and_the_only_store(env, monkeypatch):
    _, db, _, _ = env
    store = DatabaseStore(db)
    key = store.put(b"%PDF-same bytes")
    assert key == sha256(b"%PDF-same bytes") and store.put(b"%PDF-same bytes") == key
    assert store.get(key) == b"%PDF-same bytes" and store.exists(key)
    monkeypatch.setattr(get_settings(), "attachment_store", "object")
    with pytest.raises(RuntimeError):
        store_for(db)
    assert db.scalar(select(Product).limit(1)) is not None
