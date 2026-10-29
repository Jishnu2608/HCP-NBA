"""MLR reviewer onboarding and separation of duties.

Owner decision 2026-10-25: the administrator invites MLR reviewers (as do reviewers themselves,
and the operator's command line for the first one). What stays separate is the decision on
content: only Compliance holds `content:approve`, and every reviewer invitation is audited with the
account that sent it.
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


def test_the_administrator_invites_reviewers_but_never_approves(env):
    _, db = env
    admin = db.scalar(select(User).where(User.role == Role.ADMIN))
    assert can(admin, Permission.INVITE_COMPLIANCE)
    assert not can(admin, Permission.CONTENT_APPROVE)


def test_the_administrator_invites_a_reviewer_who_can_then_sign_in(env):
    client, db = env
    sent = invite(client, auth(client, "admin"), "admin.invited.mlr@example.org", "compliance")
    assert sent.status_code == 201, sent.text
    accepted = accept(client, token_of(sent), name="Admin Invited Reviewer")
    assert accepted.status_code == 201, accepted.text
    log = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "invitation_created", AuditLog.actor_role == Role.ADMIN)
        .order_by(AuditLog.id.desc())
    )
    assert log is not None and log.detail["role"] == "compliance"
    options = client.get("/api/invitations/options", headers=auth(client, "admin")).json()
    assert "compliance" in [o["role"] for o in options]


def test_reviewers_invite_reviewers(env):
    client, _ = env
    sent = invite(client, auth(client, "compliance1"), "peer.reviewer@example.org", "compliance")
    assert sent.status_code == 201, sent.text
    assert accept(client, token_of(sent), name="Peer Reviewer").status_code == 201


def test_the_administrator_can_reissue_and_revoke_a_reviewer_invitation(env):
    client, db = env
    sent = invite(client, auth(client, "admin"), "pending.reviewer@example.org", "compliance")
    assert sent.status_code == 201, sent.text
    inv = db.scalar(select(Invitation).where(Invitation.email == "pending.reviewer@example.org"))
    admin = auth(client, "admin")
    reissued = client.post(f"/api/invitations/{inv.id}/reissue", headers=admin)
    assert reissued.status_code == 200, reissued.text
    new_id = reissued.json()["invitation"]["id"]
    assert client.post(f"/api/invitations/{new_id}/revoke", headers=admin).status_code == 200


def test_the_operator_bootstrap_refuses_while_a_reviewer_is_active(env):
    client, db = env
    sign_in(client, "compliance1")
    with pytest.raises(AuthError) as exc:
        bootstrap(db, "second.bootstrap@example.org")
    assert exc.value.detail["code"] == "compliance_exists"
    db.rollback()


def test_an_admin_invited_reviewer_still_cannot_be_admin_and_the_admin_still_cannot_approve(env):
    client, db = env
    content = client.get("/api/content", headers=auth(client, "admin")).json()
    cid = (content[0] if isinstance(content, list) else content["items"][0])["content_id"]
    response = client.post(
        f"/api/content/{cid}/review",
        json={"decision": "approve", "medical": "ok", "legal": "ok", "regulatory": "ok"},
        headers=auth(client, "admin"),
    )
    assert response.status_code == 403


def test_an_operator_invitation_reads_in_plain_words_never_an_internal_code(env):
    """Playwright finding B5: the invitee saw "(operator_bootstrap)"."""
    client, db = env
    sign_in(client, "compliance1")  # onboarded through the operator path (conftest)
    from app.auth import invitations
    from app.models import Invitation as Inv

    inv = Inv(email="labels.check@example.org", role=Role.COMPLIANCE,
              inviter_role=invitations.OPERATOR_BOOTSTRAP)  # fmt: skip
    assert invitations.inviter_role_label(inv) == "System setup"
    assert invitations.inviter_display_name(None, inv) == "Platform operator"
    other = Inv(email="x@example.org", role=Role.HCP, inviter_role="retired_role_code")
    assert invitations.inviter_role_label(other) == "Staff"  # unknown codes never leak
    listing = client.get("/api/invitations", headers=auth(client, "admin"))
    assert "operator_bootstrap" not in listing.text
    assert "System setup" in listing.text  # the conftest reviewer came from the operator path


# --- Security audit 1: reviewers seeded before Compliance became invitation-only ----------


def test_seeded_reviewer_accounts_are_retired_and_never_get_the_demo_password(env):
    """Databases seeded before rule 49 hold `source=seed` Compliance accounts on the shared
    demo password. Start-up retires them (disabled, sessions ended, history kept), password
    rotation skips them, and they cannot be switched back on: reviewers exist only by
    invitation."""
    from conftest import DEMO_PASSWORD, login

    from app import startup
    from app.auth.rotate import apply_passwords
    from app.core.security import hash_password
    from app.models.enums import AccountSource, AccountStatus

    client, db = env
    legacy = User(
        username="compliance9@nba.demo", email="compliance9@nba.demo",
        display_name="Legacy Reviewer", password_hash=hash_password(DEMO_PASSWORD),
        role=Role.COMPLIANCE, source=AccountSource.SEED, status=AccountStatus.ACTIVE,
        verified=True, professionally_verified=True,
    )  # fmt: skip
    db.add(legacy)
    db.commit()
    assert startup.run(db)
    apply_passwords(db)
    db.commit()
    db.refresh(legacy)
    assert legacy.status == AccountStatus.DISABLED
    assert login(client, "compliance9@nba.demo", DEMO_PASSWORD).status_code != 200
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.action == "seeded_reviewer_retired", AuditLog.entity_id == str(legacy.id)
        )
    )
    client.__dict__.get("_tokens", {}).pop("admin", None)  # rotation ended admin's sessions
    turned_on = client.patch(
        f"/api/admin/users/{legacy.id}/status",
        json={"status": "active"},
        headers=auth(client, "admin"),
    )
    assert turned_on.status_code == 409
    assert turned_on.json()["detail"]["code"] == "reviewer_by_invitation_only"
    # Invited reviewers are untouched by start-up and rotation.
    invited = db.scalars(
        select(User).where(User.role == Role.COMPLIANCE, User.source == AccountSource.INVITATION)
    ).all()
    assert all(u.status != AccountStatus.DISABLED for u in invited)
