"""The frontend's permission names (frontend/src/permissions.ts) match the backend's
(app/core/permissions.py) exactly: same keys, same values. The server enforces permissions;
the frontend only chooses what to show, so a drift would show or hide the wrong menus.
Technical debt item, closed 2026-11-10."""

import re
from pathlib import Path

from app.core.permissions import Permission

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src" / "permissions.ts"
ENTRY = re.compile(r'^\s+([A-Z][A-Z0-9_]*):\s*"([^"]+)",?\s*$')


def frontend_permissions() -> dict[str, str]:
    text = FRONTEND.read_text(encoding="utf-8")
    block = text.split("export const P = {", 1)[1].split("} as const;", 1)[0]
    found = {}
    for line in block.splitlines():
        match = ENTRY.match(line)
        if match:
            found[match.group(1)] = match.group(2)
    return found


def test_frontend_permissions_file_is_parsed():
    found = frontend_permissions()
    assert len(found) > 50, "the parser found too few entries; check the file layout"


def test_frontend_and_backend_permission_names_match():
    frontend = frontend_permissions()
    backend = {p.name: p.value for p in Permission}
    missing_in_frontend = sorted(set(backend) - set(frontend))
    unknown_in_frontend = sorted(set(frontend) - set(backend))
    different_values = sorted(
        f"{k}: frontend {frontend[k]!r}, backend {backend[k]!r}"
        for k in set(frontend) & set(backend)
        if frontend[k] != backend[k]
    )
    assert not missing_in_frontend, f"add to permissions.ts: {missing_in_frontend}"
    assert not unknown_in_frontend, f"not a backend permission: {unknown_in_frontend}"
    assert not different_values, f"values differ: {different_values}"
