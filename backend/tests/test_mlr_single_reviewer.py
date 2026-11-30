"""Single-reviewer MLR approval (owner decision 2026-11-30, temporary; NBA_MLR_SINGLE_REVIEWER).

With the setting on, one qualified reviewer signs off medical, legal and regulatory, and the
third sign-off approves the version. Four-eyes still holds: whoever wrote a version signs none.
With the setting off (the default), rule 78 is unchanged (see test_mlr_signoff.py)."""

import pytest
from conftest import auth
from test_mlr_signoff import code, env, proposal, sign, uid  # noqa: F401 - shared fixture

from app.core.config import get_settings
from app.models import Content


@pytest.fixture()
def single(monkeypatch):
    monkeypatch.setattr(get_settings(), "mlr_single_reviewer", True)


def test_default_is_three_reviewers():
    assert type(get_settings()).model_fields["mlr_single_reviewer"].default is False


def test_one_reviewer_signs_all_three_and_approves(env, single):  # noqa: F811
    client, _ = env
    cid = proposal(client)
    assert sign(client, "compliance1", cid, "medical").status_code == 200
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance1")).json()
    assert detail["signoff"]["single_reviewer"] is True
    assert detail["signoff"]["can_sign"] == ["legal", "regulatory"]
    assert sign(client, "compliance1", cid, "legal").status_code == 200
    assert sign(client, "compliance1", cid, "regulatory").status_code == 200
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance1")).json()
    assert detail["mlr_status"] == "approved"
    again = sign(client, "compliance1", cid, "medical")
    assert again.status_code == 409


def test_the_author_still_signs_nothing(env, single):  # noqa: F811
    client, db = env
    cid = proposal(client)
    db.get(Content, cid).editor_user_ids = [uid(db, "compliance2")]
    db.commit()
    wrote = sign(client, "compliance2", cid, "medical")
    assert wrote.status_code == 403 and code(wrote) == "four_eyes"
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance2")).json()
    assert detail["signoff"]["can_sign"] == []
