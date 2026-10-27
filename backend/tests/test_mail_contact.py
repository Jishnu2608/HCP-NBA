"""Emails never show an email address as the contact: not the sending mailbox, not an
administrator's. They tell the reader to contact their administrator."""

import re
from datetime import datetime, timedelta

import pytest

from app.core.config import get_settings
from app.mail import templates

SENDER = "sender.mailbox@example.org"


@pytest.fixture
def sender(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_user", SENDER)
    monkeypatch.setattr(settings, "smtp_from", f"Next Best Action <{SENDER}>")
    return settings


def every_email():
    when = datetime(2026, 10, 27, 9, 30)
    return [
        templates.otp_email("to@example.org", "Ria", "123456", 10),
        templates.account_exists_email("to@example.org"),
        templates.invitation_email(
            templates.InvitationEmail(
                to="to@example.org",
                inviter_name="Arin Das",
                inviter_role="Care manager",
                role_label="patient",
                link="http://localhost:8000/invite/abc",
                expires_at=when + timedelta(days=3),
                patient=True,
            )
        ),
        templates.reset_code_email("to@example.org", "Ria", "654321", 10),
        templates.password_changed_email("to@example.org", "Ria", when),
        templates.password_changed_email("to@example.org", "Ria", when, by_reset_code=False),
        templates.report_downloaded_email("to@example.org", "Ria", when),
    ]


def bodies(message) -> str:
    plain = message.get_body(("plain",)).get_content()
    html = message.get_body(("html",))
    return plain + (html.get_content() if html else "")


def test_no_email_shows_the_sender_or_any_contact_address(sender):
    for message in every_email():
        text = bodies(message)
        assert SENDER not in text
        assert "mailto:" not in text
        # The only address in the body is the recipient's own (invitations name it).
        others = {a.rstrip(".") for a in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", text)}
        assert others <= {"to@example.org"}, others


def test_security_notices_point_to_the_administrator(sender):
    when = datetime(2026, 10, 27, 9, 30)
    for message in (
        templates.password_changed_email("to@example.org", "Ria", when, by_reset_code=False),
        templates.report_downloaded_email("to@example.org", "Ria", when),
    ):
        assert "contact your administrator" in message.get_body(("plain",)).get_content()
