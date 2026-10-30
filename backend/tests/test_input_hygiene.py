"""Small hardening fixes (audit notes, 2026-10-30): an email address is one plain mailbox, and a
text log line cannot be split by characters from a request."""

import logging

import pytest

from app.auth.service import AuthError, validate_email
from app.core.observability import TextFormatter


@pytest.mark.parametrize(
    "address",
    [
        "victim@corp.com,x",  # the mail would also go to a bare "x"
        "a@corp.com;b",
        "a@corp.com>",
        "<a@corp.com",
        '"x"@corp.com',
        "a(b)@corp.com",
        "a@[10.0.0.1].com",
        "a:b@corp.com",
        "a\\b@corp.com",
        "a\x00b@corp.com",
    ],
)
def test_an_email_with_header_special_characters_is_refused(address):
    with pytest.raises(AuthError):
        validate_email(address)


@pytest.mark.parametrize(
    "address", ["jordan.lee@example.org", "j+tag@sub.example.co.uk", "o'brien@example.ie"]
)
def test_ordinary_addresses_are_still_accepted(address):
    assert validate_email(address) == address


def test_a_text_log_line_cannot_be_split_by_request_text():
    record = logging.LogRecord(
        "nba", logging.ERROR, "", 0, "Unhandled error on %s %s", ("GET", "/a\r\nFAKE x"), None
    )
    line = TextFormatter().format(record)
    assert "\n" not in line and "\r" not in line
    assert "/a\\r\\nFAKE x" in line


def test_a_traceback_still_prints_on_its_own_lines():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("nba", logging.ERROR, "", 0, "failed", (), sys.exc_info())
    line = TextFormatter().format(record)
    assert line.count("\n") >= 2 and "ValueError: boom" in line
