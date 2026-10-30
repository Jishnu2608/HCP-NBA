"""Two people deciding the same item at the same time: the second decision is refused, it never
silently replaces the first. Each decision re-reads the row under a lock (PostgreSQL:
SELECT ... FOR UPDATE; SQLite has a single writer) before checking the status it acts on.

The interleaving is the race itself: both reviewers opened the item while it was undecided, one
decides and commits, then the other decides from what they opened."""

import pytest
from conftest import new_session
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app import cycle
from app.api import nba as nba_api
from app.content import governance as gov
from app.core import rbac
from app.datagen.generate import GenConfig, generate
from app.models import Content, Nba, User
from app.models.enums import MlrStatus, NbaStatus, Role
from app.nba.revalidate import current_failures


@pytest.fixture(scope="module")
def sessions():
    a = new_session()
    generate(a, GenConfig(seed=29, n_patients=80, n_hcps=16, n_reps=2, n_care_managers=2))
    cycle.run(a)
    a.commit()
    b = sessionmaker(bind=a.get_bind(), autoflush=False, expire_on_commit=False)()
    yield a, b
    b.close()
    a.close()


def test_a_second_mlr_decision_on_the_same_version_is_refused(sessions):
    a, b = sessions
    cid = a.scalar(
        select(Content.content_id).where(Content.mlr_status == MlrStatus.APPROVED).limit(1)
    )
    a.execute(
        update(Content)
        .where(Content.content_id == cid)
        .values(mlr_status=MlrStatus.PENDING, review_owner_user_id=None)
    )
    first, second = (
        User(username=f"mlr{i}@example.test", email=f"mlr{i}@example.test",
             display_name=f"Reviewer {i}", password_hash="x", role=Role.COMPLIANCE,
             verified=True, status="active", source="invitation")
        for i in (1, 2)
    )  # fmt: skip
    a.add_all([first, second])
    a.commit()

    opened = a.get(Content, cid)  # reviewer A opens it: pending
    gov.decide(b, b.get(User, second.id), b.get(Content, cid), decision="reject",
               feedback="The efficacy claim has no reference.")  # fmt: skip
    b.commit()  # reviewer B rejects first

    with pytest.raises(HTTPException) as refused:
        gov.decide(a, first, opened, decision="request_changes", feedback="Shorten the claim.")
    assert refused.value.status_code == 409
    a.rollback()
    b.expire_all()
    assert b.get(Content, cid).mlr_status == MlrStatus.REJECTED


def test_approving_a_recommendation_someone_just_rejected_is_refused(sessions):
    a, b = sessions
    reviewers = a.scalars(select(User)).all()
    nba = reviewer = None
    for n in a.scalars(select(Nba).where(Nba.status == NbaStatus.READY_FOR_REVIEW)):
        who = next((u for u in reviewers if rbac.can_review(u, n)), None)
        if who and not current_failures(a, n, include_frequency=False):
            nba, reviewer = n, who
            break
    assert nba is not None, "the generated world has a reviewable, eligible recommendation"

    nba_api.reject(nba.id, nba_api.RejectBody(reason="Wrong moment for this patient."),
                   user=b.get(User, reviewer.id), db=b)  # fmt: skip
    # Reviewer A opened it while it was waiting for review (`nba` is that stale view in `a`).
    assert nba.status == NbaStatus.READY_FOR_REVIEW
    with pytest.raises(HTTPException) as refused:
        nba_api.approve(nba.id, nba_api.ApproveBody(), user=reviewer, db=a)
    assert refused.value.status_code == 409
    assert refused.value.detail["code"] == "invalid_state"
    a.rollback()
    b.expire_all()
    assert b.get(Nba, nba.id).status == NbaStatus.REJECTED
