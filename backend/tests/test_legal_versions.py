"""Legal pages list every published version (2026-11-08), newest first, and each earlier
version still opens exactly as published."""

import json
import shutil

import pytest
from conftest import ApiClient

from app.legal import registry
from app.main import app


@pytest.fixture()
def two_versions(tmp_path, monkeypatch):
    """A second privacy version in a copy of the documents folder (the real files are never
    touched)."""
    docs = tmp_path / "documents"
    shutil.copytree(registry.DOCUMENTS_DIR, docs)
    first = json.loads((docs / "privacy-1.0.json").read_text(encoding="utf-8"))
    second = {**first, "effective_date": "2026-12-01", "last_updated": "2026-11-30",
              "requires_reacceptance": False, "summary": "Second version summary."}  # fmt: skip
    (docs / "privacy-1.1.json").write_text(json.dumps(second), encoding="utf-8")
    monkeypatch.setattr(registry, "DOCUMENTS_DIR", docs)
    monkeypatch.setitem(registry.VERSIONS, "privacy", ["1.0", "1.1"])
    registry._raw.cache_clear()
    yield
    registry._raw.cache_clear()


def test_a_single_version_lists_itself_as_current():
    client = ApiClient(app)
    doc = client.get("/api/legal/documents/cookies").json()
    assert doc["versions"] == [
        {
            "version": "1.0",
            "effective_date": doc["effective_date"],
            "last_updated": doc["last_updated"],
            "requires_reacceptance": doc["versions"][0]["requires_reacceptance"],
            "is_current": True,
        }
    ]


def test_every_version_is_listed_newest_first_and_still_opens(two_versions):
    client = ApiClient(app)
    current = client.get("/api/legal/documents/privacy").json()
    assert current["version"] == "1.1" and current["is_current"] is True
    assert [v["version"] for v in current["versions"]] == ["1.1", "1.0"]
    assert [v["is_current"] for v in current["versions"]] == [True, False]
    assert current["versions"][0]["effective_date"] == "2026-12-01"
    earlier = client.get("/api/legal/documents/privacy?version=1.0").json()
    assert earlier["version"] == "1.0" and earlier["is_current"] is False
    assert earlier["summary"] != "Second version summary."
    assert [v["version"] for v in earlier["versions"]] == ["1.1", "1.0"]
    missing = client.get("/api/legal/documents/privacy?version=0.9")
    assert missing.status_code == 404
