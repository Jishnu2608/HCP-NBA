"""The single path by which the application sends email.

`SmtpTransport` uses the NBA_SMTP_* settings (STARTTLS). Without a mail server there is no
transport (`get_mailer` returns None) and callers fall back to their development behaviour,
which always says plainly that nothing was sent.

Failures raise; callers log only the exception type, never the server's reply or any
credential.
"""

import smtplib
from email.message import EmailMessage
from typing import Protocol

from app.core.config import Settings, get_settings


class Mailer(Protocol):
    def deliver(self, message: EmailMessage) -> None:
        """Send the message. Raise on failure."""


class SmtpTransport:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def sender(self) -> str:
        return self.settings.smtp_from or self.settings.smtp_user or ""

    def deliver(self, message: EmailMessage) -> None:
        s = self.settings
        if "From" not in message:
            message["From"] = self.sender
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as server:
            server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_password or "")
            server.send_message(message)


class SandboxMailer:
    """Inside a forward simulation: counts what would have been sent, sends nothing."""

    sent = 0

    def deliver(self, message: EmailMessage) -> None:
        SandboxMailer.sent += 1


def get_mailer(settings: Settings | None = None) -> Mailer | None:
    from app.core import simtime

    settings = settings or get_settings()
    if simtime.current() is not None:
        # A projection never reaches a mail server (F10). It mirrors whether one is configured,
        # so a projection reports email the way the application would, and sends none.
        return SandboxMailer() if settings.smtp_host else None
    return SmtpTransport(settings) if settings.smtp_host else None
