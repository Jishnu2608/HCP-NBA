"""Every instant the API sends states its zone (UTC, "Z"), so a client that is not the web app
(a mobile app, an integration) never reads a stored UTC time as local time. Calendar days stay
plain dates."""

import re

import pytest
from conftest import ApiClient, auth, new_session

from app import cycle
from app.core.db import get_db
from app.core.responses import mark_utc
from app.datagen.generate import GenConfig, generate
from app.main import app

NAIVE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$")
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


@pytest.fixture(scope="module")
def client():
    db = new_session()
    generate(db, GenConfig(seed=17, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app)
    app.dependency_overrides.clear()
    db.close()


def _strings(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, str):
        yield value


@pytest.mark.parametrize(
    ("who", "path"),
    [
        ("admin", "/api/audit?limit=20"),
        ("admin", "/api/nba?limit=20"),
        ("cm01", "/api/patients"),
        ("cm01", "/api/care/requests"),
        ("rep01", "/api/content"),
        ("admin", "/api/auth/me"),
    ],
)
def test_every_timestamp_in_a_response_is_marked_utc(client, who, path):
    response = client.get(path, headers=auth(client, who))
    assert response.status_code == 200, response.text
    values = list(_strings(response.json()))
    assert not [v for v in values if NAIVE.match(v)]
    if path.startswith("/api/audit"):
        assert [v for v in values if INSTANT.match(v)], "the audit log has timestamps to check"


def test_dates_text_and_zoned_values_are_left_alone():
    body = (
        b'{"day":"2026-10-30","at":"2026-10-30T09:15:00.123456","zoned":"2026-10-30T09:15:00Z",'
        b'"offset":"2026-10-30T09:15:00+01:00","note":"seen \\"2026-10-30T09:15:00\\" here"}'
    )
    assert mark_utc(body) == body.replace(b'09:15:00.123456"', b'09:15:00.123456Z"')
