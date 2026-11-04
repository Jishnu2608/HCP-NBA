"""Final inspection of what is about to reach a model (defence in depth behind the field policy).

The field policy decides what a context item may say, and the orchestrator already refuses
withheld free text, the subject's identifiers and items outside the model view. This last check
reads the assembled messages themselves for values that no item ever legitimately carries:
contact details, personal identifiers, credentials, the application's own secrets and raw
evidence of a record outside the context. It runs on every generation, whatever the operation
or its prompt builder does, and on a hit the request is refused before the provider is called:
the template stands and the trace records a fixed code, never the value.
"""

import re

from app.ai.grounding import PERSONAL, SECRET
from app.ai.safety import EMAIL, ISO, PHONE, URL

CHECKS: tuple[tuple[str, re.Pattern], ...] = (
    ("email", EMAIL),
    ("link", URL),
    ("personal", PERSONAL),
    ("secret", SECRET),
)
# Settings whose values are secrets: they must never appear in a prompt.
SECRET_SETTINGS = ("jwt_secret", "smtp_password", "admin_password", "demo_password")


class SensitiveContent(ValueError):
    """A sensitive value was about to reach a model. `code` names the kind, never the value."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def inspect(messages: list, settings=None) -> None:
    """Raises `SensitiveContent` when a message carries a value no context item may carry."""
    blob = "\n".join(m.content for m in messages)
    for code, pattern in CHECKS:
        if pattern.search(blob):
            raise SensitiveContent(code)
    # Dates are not phone numbers ("2026-09-30").
    if PHONE.search(ISO.sub(" ", blob)):
        raise SensitiveContent("phone")
    for name in SECRET_SETTINGS:
        value = str(getattr(settings, name, "") or "") if settings is not None else ""
        if len(value) >= 8 and value in blob:
            raise SensitiveContent("app_secret")
