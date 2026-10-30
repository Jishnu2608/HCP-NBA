"""Dates written by the server in messages read like the UI's: "Feb 28, 2028", or "Feb 28"
when the year is plain from context (never "28 Feb 2028" or a zero-padded "Feb 05")."""

import re
from datetime import date
from pathlib import Path

from app.commercial.tasks import _contact_gap
from app.core.clock import day_label

APP = Path(__file__).resolve().parents[1] / "app"


def test_day_label_matches_the_ui_format():
    assert day_label(date(2028, 2, 28)) == "Feb 28, 2028"
    assert day_label(date(2026, 3, 5)) == "Mar 5, 2026"
    assert day_label(date(2026, 3, 5), year=False) == "Mar 5"


def test_server_messages_use_the_ui_format():
    message = _contact_gap(date(2028, 2, 28)).detail["message"]
    assert "Feb 28, 2028" in message and "28 Feb" not in message


def test_no_day_month_or_zero_padded_dates_in_server_text():
    """Date formats in f-strings go through `day_label` (file names and ISO stamps aside)."""
    offenders = []
    for path in APP.rglob("*.py"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if re.search(r":%d %b|:%b %d|%d %B", line):
                offenders.append(f"{path.relative_to(APP)}:{n}: {line.strip()}")
    assert not offenders, "\n".join(offenders)
