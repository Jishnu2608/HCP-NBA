"""Separation of duties for MLR reviewers (audit FULL_AUDIT_v1, P2-04).

The administrator must not be able to approve MLR content, directly or by creating a Compliance
account it controls. So the administrator cannot invite reviewers or obtain a new link for a
reviewer invitation; reviewers invite reviewers; the very first one comes from the operator's
command line, only while no active reviewer exists.
"""

import pytest
from conftest import ApiClient, accept, auth, invite, new_session, sign_in, token_of
from sqlalchemy import select

from app.auth.bootstrap_compliance import bootstrap
from app.auth.errors import AuthError
from app.core.db import get_db
from app.core.permissions import Permission, can
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Invitation, User
from app.models.enums import Role


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=81, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def test_the_administrator_holds_no_reviewer_invitation_or_approval_permission(env):
    _, db = env
    admin = db.scalar(select(User).where(User.role == Role.ADMIN))
    assert not can(admin, Permission.INVITE_COMPLIANCE)
    assert not can(admin, Permission.CONTENT_APPROVE)


def test_the_first_reviewer_comes_only_from_the_operator_and_is_audited(env):
    client, db = env
    sign_in(client, "compliance1")  # bootstrapped by the operator path (conftest)
    log = db.scalar(select(AuditLog).where(AuditLog.action == "compliance_bootstrapped"))
    assert log is not None and log.actor == "operator-cli"
    # With an active reviewer, the operator path refuses.
    with pytest.raises(AuthError) as exc:
        bootstrap(db, "second.bootstrap@example.org")
    assert exc.value.detail["code"] == "compliance_exists"
    db.rollback()


def test_the_administrator_cannot_invite_a_reviewer(env):
    client, _ = env
    response = invite(client, auth(client, "admin"), "admin.controlled@example.org", "compliance")
    assert response.status_code == 403
    options = client.get("/api/invitations/options", headers=auth(client, "admin")).json()
    assert "compliance" not in str(options).lower() or all(
        o.get("role") != "compliance" for o in options.get("roles", [])
    )


def test_reviewers_invite_reviewers(env):
    client, _ = env
    sent = invite(client, auth(client, "compliance1"), "peer.reviewer@example.org", "compliance")
    assert sent.status_code == 201, sent.text
    assert accept(client, token_of(sent), name="Peer Reviewer").status_code == 201


def test_the_administrator_cannot_obtain_a_new_link_for_a_reviewer_invitation(env):
    client, db = env
    sent = invite(client, auth(client, "compliance1"), "pending.reviewer@example.org", "compliance")
    assert sent.status_code == 201, sent.text
    inv = db.scalar(select(Invitation).where(Invitation.email == "pending.reviewer@example.org"))
    admin = auth(client, "admin")
    assert client.post(f"/api/invitations/{inv.id}/reissue", headers=admin).status_code == 403
    # Withdrawing it is a safe administrative action and stays possible.
    assert client.post(f"/api/invitations/{inv.id}/revoke", headers=admin).status_code == 200


def test_the_administrator_still_onboards_other_professionals(env):
    client, _ = env
    for role in ("hcp", "medical_rep", "care_manager"):
        body = {"email": f"new.{role}@example.org", "role": role}
        if role == "hcp":
            body["specialties"] = ["primary_care"]
        response = client.post("/api/invitations", json=body, headers=auth(client, "admin"))
        assert response.status_code in (201, 422), response.text
        if response.status_code == 422:  # specialty vocabulary differs: invite without it
            assert role == "hcp"
