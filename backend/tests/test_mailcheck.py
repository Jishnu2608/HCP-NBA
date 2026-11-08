"""`python -m app.auth.mailcheck`: one line, `ok` or a failure type, never the host, user,
password or server reply. No real mail server is contacted: smtplib is replaced."""

import smtplib
import ssl

import pytest

from app.auth import mailcheck
from app.core.config import get_settings

# Built at run time so no credential-looking literal is committed.
SECRET = "-".join(("canary", "smtp", "value"))
HOST = "smtp.private.example"
USER = "mailer-user@example.org"


class FakeSMTP:
    fail = None  # "connect" | "tls" | "auth" | "send" | "weird"
    sent: list = []

    def __init__(self, host, port, timeout=None):
        if FakeSMTP.fail == "connect":
            raise ConnectionRefusedError(f"refused by {host}")
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        if FakeSMTP.fail == "tls":
            raise ssl.SSLError("bad handshake")
        if FakeSMTP.fail == "weird":
            raise ValueError(f"internal detail {SECRET}")

    def login(self, user, password):
        if FakeSMTP.fail == "auth":
            raise smtplib.SMTPAuthenticationError(535, f"5.7.8 {user} rejected")

    def send_message(self, message):
        if FakeSMTP.fail == "send":
            raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no")})
        FakeSMTP.sent.append(message)


@pytest.fixture()
def smtp(monkeypatch):
    monkeypatch.setattr(mailcheck.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.fail, FakeSMTP.sent = None, []
    s = get_settings()
    monkeypatch.setattr(s, "smtp_host", HOST)
    monkeypatch.setattr(s, "smtp_user", USER)
    monkeypatch.setattr(s, "smtp_password", SECRET)
    return FakeSMTP


@pytest.mark.parametrize(
    "fail, expected, code",
    [(None, "ok", 0), ("connect", "connect_failed", 1), ("tls", "tls_failed", 1),
     ("auth", "auth_failed", 1), ("weird", "unexpected_error:ValueError", 1)],
)  # fmt: skip
def test_each_outcome_prints_one_safe_line(smtp, capsys, fail, expected, code):
    smtp.fail = fail
    assert mailcheck.main([]) == code
    out = capsys.readouterr().out
    assert out.strip() == expected
    for secret in (SECRET, HOST, USER, "535", "refused by"):
        assert secret not in out
    assert smtp.sent == []  # nothing is sent without --send


def test_send_sends_one_plain_test_message(smtp, capsys):
    assert mailcheck.main(["--send", "Someone@Example.org"]) == 0
    assert capsys.readouterr().out.strip() == "ok"
    (message,) = smtp.sent
    assert message["To"] == "someone@example.org" and message["Subject"] == "Mail check"


def test_a_refused_test_message_is_send_failed(smtp, capsys):
    smtp.fail = "send"
    assert mailcheck.main(["--send", "someone@example.org"]) == 1
    assert capsys.readouterr().out.strip() == "send_failed"


def test_an_invalid_address_is_refused_before_connecting(smtp, capsys):
    assert mailcheck.main(["--send", "not an address"]) == 1
    assert capsys.readouterr().out.strip() == "invalid_address"


def test_no_mail_server_configured(monkeypatch, capsys):
    monkeypatch.setattr(get_settings(), "smtp_host", None)
    assert mailcheck.main([]) == 2
    assert capsys.readouterr().out.strip() == "not_configured"
