"""Role-based patient PII masking, decided on the server for every response.

Who sees a patient's PII unmasked (owner decision 2026-10-18), by permission and assignment,
never by role name, and never because a permission grants access to every record:

- the patient themselves (`user.patient_id`);
- a care manager (`patient:read:assigned`) with a care-manager assignment to the patient;
- an HCP (`self:patients:read`) on the patient's care team, or with one of the patient's
  consultations currently routed to them.

Everyone else sees masked values, including the administrator (`patient:read:all` lets a role
open a record, not see who it is), representatives and compliance. No override exists; an
approved access policy would be a reviewed code change here.

Masked forms:
- name: each whitespace-separated part keeps its first character, followed by length - 1
  asterisks (`Gayatri Saikia` -> `G****** S*****`);
- email: the local part and every domain label but the last masked the same way
  (`pat00001@nba.demo` -> `p*******@n**.demo`);
- birth date: withheld (age only); ZIP: withheld;
- free text: the patient's own name and identifiers masked wherever they appear
  (`mask_in_text`): each name part (whitespace, hyphen and apostrophe separate parts) in any
  case; a two-letter part only where written capitalised; a capitalised word of 4+ letters
  that starts a name part of 5+ letters (`Gaya` for Gayatri) or is one edit away from one
  (`Gayatry`); and the patient's birth date in common written forms, ZIP and account emails.
  Nicknames that share no prefix with the name (`Bob` for Robert) are not caught.
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Permission as P
from app.core.permissions import can
from app.models import CareManagerPatient, CareRequest, HcpConnection, Patient, PatientHcp, User
from app.models.enums import OPEN_CONNECTION, AccountStatus, ConnectionSource

MASK = "*"


def mask_word(word: str) -> str:
    return word[:1] + MASK * (len(word) - 1) if word else word


def mask_name(name: str | None) -> str | None:
    """`Gayatri Saikia` -> `G****** S*****`. Whitespace is kept as it is."""
    if name is None:
        return None
    return re.sub(r"\S+", lambda m: mask_word(m.group()), name)


def mask_email(email: str | None) -> str | None:
    """`pat00001@nba.demo` -> `p*******@n**.demo`."""
    if not email or "@" not in email:
        return mask_name(email)
    local, _, domain = email.partition("@")
    labels = domain.split(".")
    masked = [mask_word(x) for x in labels[:-1]] + labels[-1:]
    return f"{mask_word(local)}@{'.'.join(masked)}"


_WORD = re.compile(r"[^\W\d_]+")
_PART_SEPARATORS = re.compile(r"[\s\-'\u2019]+")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")  # fmt: skip


def _one_edit(a: str, b: str) -> bool:
    """True when a and b differ by exactly one substitution, insertion, deletion or swap of
    two neighbouring letters (both lower case)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        i, j = (diff + [0, 0])[:2]
        return len(diff) == 2 and j == i + 1 and a[i] == b[j] and a[j] == b[i]
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))


def _name_word(word: str, parts: list[str]) -> bool:
    """Whether a word of free text is one of the patient's name parts, or close enough to
    one to be the name (see the module docstring)."""
    lower, capital = word.lower(), word[:1].isupper()
    for part in parts:
        if lower == part:
            if len(part) >= 3 or capital:
                return True
        elif capital and len(part) >= 5:
            if len(word) >= 4 and len(word) < len(part) and part.startswith(lower):
                return True
            if len(word) >= 5 and _one_edit(lower, part):
                return True
    return False


def birth_date_forms(born) -> list[str]:
    """How a birth date is commonly written: ISO, day/month/year and month/day/year with
    `/`, `-` or `.`, with or without leading zeros, and with the month written out."""
    if born is None:
        return []
    d, m, y = born.day, born.month, born.year
    forms = {born.isoformat()}
    for sep in "/-.":
        for day in {f"{d:02d}", str(d)}:
            for month in {f"{m:02d}", str(m)}:
                forms |= {f"{day}{sep}{month}{sep}{y}", f"{month}{sep}{day}{sep}{y}"}
    for month in (MONTHS[m - 1], MONTHS[m - 1][:3]):
        forms |= {f"{d} {month} {y}", f"{month} {d}, {y}", f"{month} {d} {y}"}
    return sorted(forms, key=len, reverse=True)


def mask_in_text(text: str | None, names: list[str], values: list[str] = ()) -> str | None:
    """Masks the patient's identifying values (exact, any case: emails, birth date forms,
    ZIP) and name parts (see the module docstring) wherever they appear in text."""
    if not text:
        return text
    for value in sorted({v for v in values if v}, key=len, reverse=True):
        masked = mask_email(value) if "@" in value else mask_name(value)
        text = re.sub(rf"(?<![\w@.]){re.escape(value)}(?![\w@])", masked, text,
                      flags=re.IGNORECASE)  # fmt: skip
    parts = sorted(
        {p.lower() for n in names if n for p in _PART_SEPARATORS.split(n) if len(p) >= 2},
        key=len,
        reverse=True,
    )
    if not parts:
        return text
    return _WORD.sub(
        lambda m: mask_word(m.group()) if _name_word(m.group(), parts) else m.group(), text
    )


def patient_identity(db: Session, p: Patient) -> tuple[list[str], list[str]]:
    """A patient's names and identifying values to mask inside free text: first and last
    name, the display names and emails of the patient's accounts, birth date forms and ZIP."""
    names = [p.first_name, p.last_name]
    values = birth_date_forms(p.birth_date)
    if p.zip:
        values += [p.zip, p.zip[:5]]
    for account in db.scalars(select(User).where(User.patient_id == p.patient_id)):
        names.append(account.display_name)
        values += [account.email, account.username]
    return names, values


# A consultation stops linking the HCP to the patient once it is closed (or withdrawn, which
# clears the routing).
FINISHED_CONSULTATION = ("closed",)


def _patient_roles() -> frozenset[str]:
    from app.core.permissions import permissions_for
    from app.models.enums import Role

    return frozenset(r.value for r in Role if P.SELF_HEALTH_MANAGE in permissions_for(r))


# Roles whose accounts are patients' own (they hold their own health record), derived from the
# permission map rather than named.
PATIENT_ROLES = _patient_roles()


def is_patient_account(user) -> bool:
    """An account that belongs to a patient (its display name and email are patient PII)."""
    return getattr(user, "patient_id", None) is not None or (
        getattr(user, "role", None) in PATIENT_ROLES
    )


def mask_tree(value, fn):
    """Applies a text function to every string inside a JSON-like value (dicts, lists,
    tuples); other values are returned as they are."""
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, dict):
        return {k: mask_tree(v, fn) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_tree(v, fn) for v in value]
    return value


class PatientViewer:
    """What one reader may see of patients' PII during one request. Assignment sets are read
    once, lazily, so a list of a thousand patients costs three queries, not three thousand."""

    def __init__(self, db: Session, user: User | None):
        self.db = db
        self.user = user
        self._cm: set[str] | None = None
        self._hcp: set[str] | None = None
        self._identity: dict[str, tuple[list[str], list[str]]] = {}

    def _cm_patients(self) -> set[str]:
        if self._cm is None:
            self._cm = set()
            if self.user is not None and can(self.user, P.PATIENT_READ_ASSIGNED):
                self._cm = set(
                    self.db.scalars(
                        select(CareManagerPatient.patient_id).where(
                            CareManagerPatient.care_manager_user_id == self.user.id
                        )
                    )
                )
        return self._cm

    def _hcp_patients(self) -> set[str]:
        if self._hcp is None:
            self._hcp = set()
            hcp_id = getattr(self.user, "hcp_id", None)
            # A disabled HCP account unmasks nobody (owner decision 2026-10-29).
            disabled = getattr(self.user, "status", None) == AccountStatus.DISABLED
            if hcp_id and not disabled and can(self.user, P.SELF_PATIENTS_READ):
                team = self.db.scalars(
                    select(PatientHcp.patient_id).where(PatientHcp.hcp_id == hcp_id)
                )
                routed = self.db.scalars(
                    select(CareRequest.patient_id).where(
                        CareRequest.assigned_hcp_id == hcp_id,
                        CareRequest.status.not_in(FINISHED_CONSULTATION),
                    )
                )
                # A patient who asked this HCP to connect chose to give their name (rule 88).
                asking = self.db.scalars(
                    select(HcpConnection.patient_id).where(
                        HcpConnection.hcp_id == hcp_id,
                        HcpConnection.source == ConnectionSource.PATIENT_INITIATED,
                        HcpConnection.status.in_(OPEN_CONNECTION),
                    )
                )
                self._hcp = set(team) | set(routed) | {p for p in asking if p}
        return self._hcp

    def sees(self, patient_id: str | None) -> bool:
        """True when this reader may see the patient's PII unmasked."""
        if self.user is None or not patient_id:
            return False
        if getattr(self.user, "patient_id", None) == patient_id:
            return True
        return patient_id in self._cm_patients() or patient_id in self._hcp_patients()

    # --- values -------------------------------------------------------------------------------

    def name(self, p: Patient) -> str:
        full = f"{p.first_name} {p.last_name}".strip()
        return full if self.sees(p.patient_id) else mask_name(full)

    def first_name(self, p: Patient) -> str:
        return p.first_name if self.sees(p.patient_id) else mask_name(p.first_name)

    def name_of(self, patient_id: str | None, full: str | None) -> str | None:
        """A patient name already written out elsewhere (a user's display name, a target name)."""
        return full if self.sees(patient_id) else mask_name(full)

    def email(self, patient_id: str | None, email: str | None) -> str | None:
        return email if self.sees(patient_id) else mask_email(email)

    def birth_date(self, p: Patient):
        return p.birth_date if self.sees(p.patient_id) else None

    def zip(self, p: Patient) -> str | None:
        return p.zip if self.sees(p.patient_id) else None

    def text(self, p: Patient | None, text: str | None) -> str | None:
        """Free text about a patient: their own name masked unless this reader sees it."""
        if p is None or text is None or self.sees(p.patient_id):
            return text
        return mask_in_text(text, *self.identity(p))

    def identity(self, p: Patient) -> tuple[list[str], list[str]]:
        """`patient_identity`, read once per patient for this reader."""
        if p.patient_id not in self._identity:
            self._identity[p.patient_id] = patient_identity(self.db, p)
        return self._identity[p.patient_id]

    def text_for(self, patient_id: str | None, text: str | None) -> str | None:
        if not patient_id or text is None or self.sees(patient_id):
            return text
        return self.text(self.db.get(Patient, patient_id), text)

    def scrub(self, p: Patient | None, value):
        """A whole response about one patient: their name masked in every string inside it
        unless this reader sees it. Pydantic models are rebuilt from the masked values."""
        if p is None or self.sees(p.patient_id):
            return value
        names, values = self.identity(p)
        if hasattr(value, "model_dump"):
            data = mask_tree(value.model_dump(), lambda s: mask_in_text(s, names, values))
            return type(value).model_validate(data)
        return mask_tree(value, lambda s: mask_in_text(s, names, values))

    def can_search_names(self) -> bool:
        """Name search runs only over patients this reader sees unmasked (see `name_filter`)."""
        return bool(self._cm_patients() or self._hcp_patients()
                    or getattr(self.user, "patient_id", None))  # fmt: skip

    def visible_ids(self) -> set[str]:
        own = getattr(self.user, "patient_id", None)
        return self._cm_patients() | self._hcp_patients() | ({own} if own else set())
