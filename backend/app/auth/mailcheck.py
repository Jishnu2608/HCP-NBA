"""Check the configured mail server without sending invitations or codes.

    python -m app.auth.mailcheck                 connect, STARTTLS and log in only
    python -m app.auth.mailcheck --send ADDRESS  also send one plain test message to ADDRESS

Uses the same NBA_SMTP_* settings and the same STARTTLS path as the application
(`mail/transport.py`). It prints one line: `ok` or the failure type, never the host, the
user name, the password or the server's reply, so the output is safe to paste into a ticket.
Exit status 0 on success, 1 on failure, 2 when no mail server is configured.

Failure types:
  not_configured   NBA_SMTP_HOST is empty
  connect_failed   the server could not be reached (DNS, refused, timeout)
  tls_failed       the server refused or broke STARTTLS
  auth_failed      the user name or password was refused
  send_failed      logged in, but the test message was refused
  unexpected_error anything else (only the exception type is printed)
"""

import argparse
import smtplib
import ssl
import sys
from email.message import EmailMessage

from app.core.config import Settings, get_settings

OK = "ok"


def check(settings: Settings, send_to: str | None = None, timeout: float = 15) -> str:
    """Runs the check and returns `ok` or a failure type. Never raises."""
    if not settings.smtp_host:
        return "not_configured"
    try:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=timeout)
    except (OSError, smtplib.SMTPException):
        return "connect_failed"
    try:
        with server:
            try:
                server.starttls()
            except (smtplib.SMTPException, ssl.SSLError, OSError):
                return "tls_failed"
            if settings.smtp_user:
                try:
                    server.login(settings.smtp_user, settings.smtp_password or "")
                except smtplib.SMTPAuthenticationError:
                    return "auth_failed"
                except (smtplib.SMTPException, OSError):
                    return "auth_failed"
            if send_to:
                message = EmailMessage()
                message["From"] = settings.smtp_from or settings.smtp_user or ""
                message["To"] = send_to
                message["Subject"] = "Mail check"
                message.set_content(
                    "This is a test message from the mail check command. No action is needed."
                )
                try:
                    server.send_message(message)
                except (smtplib.SMTPException, OSError):
                    return "send_failed"
    except Exception as exc:  # noqa: BLE001 - reported as a type only, never its text
        return f"unexpected_error:{type(exc).__name__}"
    return OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.auth.mailcheck", add_help=True)
    parser.add_argument("--send", metavar="ADDRESS", help="also send one test message here")
    args = parser.parse_args(argv)
    if args.send:
        from app.auth.service import validate_email

        try:
            args.send = validate_email(args.send)
        except Exception:  # noqa: BLE001
            print("invalid_address")
            return 1
    result = check(get_settings(), args.send)
    print(result)
    if result == OK:
        return 0
    return 2 if result == "not_configured" else 1


if __name__ == "__main__":
    sys.exit(main())
