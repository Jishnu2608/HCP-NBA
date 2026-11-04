"""Case Brief compatibility: the refactored context layer reproduces the frozen snapshot.

`tests/data/case_brief_context_snapshot.json` was written by `tests/snapshot_case_brief.py`
from the code at commit 51abf0a, before the shared context layer was generalised. For every
patient of both synthetic care managers the new engine must give the same items (ids, kinds,
text, provenance, dates), the same model items, reader notes, fingerprint, vocabulary, prompt
messages and template, and identifier and withheld lists that start with, or contain, exactly
the historical entries.
"""

import json
import os
from pathlib import Path

import pytest
from snapshot_case_brief import build_world, capture

SNAPSHOT = Path(__file__).parent / "data" / "case_brief_context_snapshot.json"


@pytest.fixture(scope="module")
def frozen():
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def current(frozen):
    # The snapshot was taken on one day; the world is rebuilt as of that same day, so the
    # comparison does not depend on the date the suite runs (every context carries `as_of`).
    from datetime import date

    from app.core import clock

    (taken,) = {entry["as_of"] for entry in frozen.values()}
    with clock.override(date.fromisoformat(taken)):
        db = build_world()
        try:
            captured = capture(db)
        finally:
            db.close()
    return captured


def test_the_snapshot_covers_both_care_managers(frozen):
    assert len(frozen) == 60
    assert {k.split(":")[0] for k in frozen} == {"cm01", "cm02"}


# The snapshot was taken on SQLite. PostgreSQL sequences are not transactional, so a database
# can hand out different row ids for the same rows (a rolled-back insert leaves a gap). There,
# row ids (`source_id`) and the fingerprint derived from them are compared as "present", and
# everything else exactly; on SQLite everything is compared exactly.
POSTGRES = os.environ.get("NBA_TEST_DATABASE_URL", "").startswith("postgresql")


def _without_row_ids(items):
    return [
        {k: v for k, v in i.items() if k != "source_id"} if isinstance(i, dict) else i
        for i in items
    ]


def test_every_case_brief_context_is_reproduced_exactly(current, frozen):
    assert set(current) == set(frozen)
    for key, old in frozen.items():
        new = current[key]
        for field in (
            "as_of", "fingerprint", "items", "model_items", "notes", "vocabulary", "messages",
            "template",
        ):  # fmt: skip
            if POSTGRES and field == "fingerprint":
                assert new[field], f"{key}: no fingerprint"
                continue
            if POSTGRES and field in ("items", "model_items"):
                assert _without_row_ids(new[field]) == _without_row_ids(old[field]), key
                assert all(i.get("source_id") for i in new[field] if isinstance(i, dict)), key
                continue
            if field == "messages":
                # Prompts v11 and v12 (AI remediation 2026-11-04) changed the system instructions
                # and added a reminder after the items; the items the model reads must be exactly
                # the frozen ones, in the same order.
                assert len(new[field]) == len(old[field]), f"{key}: messages changed"
                for new_msg, old_msg in zip(new[field][1:], old[field][1:], strict=True):
                    assert new_msg.startswith(old_msg), f"{key}: context message changed"
                continue
            assert new[field] == old[field], f"{key}: {field} changed"


def test_identifiers_and_withheld_text_only_grow(current, frozen):
    for key, old in frozen.items():
        new = current[key]
        assert set(old["identifiers"]) <= set(new["identifiers"]), key
        # Seeded demo conditions (care audit F-06) add reader-only labels ahead of the
        # historical entries; every historical one must still be withheld.
        assert set(old["withheld"]) <= set(new["withheld"]), key
