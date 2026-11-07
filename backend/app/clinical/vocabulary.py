"""The single source of the conditions, medications and specialties the product knows about.

Conditions map to the three adherence measures the engine supports, plus "other" with the
person's own words. Each condition lists the specialties a care manager may route the
patient to: the specialist first, then primary care. Nothing here diagnoses anyone; a
condition exists only because the patient or their care team recorded it.
"""

from app.models.enums import Measure

PRIMARY_CARE = ("Family Medicine", "Internal Medicine")

# HCP specialties (code -> display label). The administrator-managed `specialty` table is
# the source of truth (F5); these four seed it (migration c8d4e6a2f1b7, synthetic data) and
# stand in only while a database has no catalogue yet. Codes are the NUCC specialty names the
# synthetic data uses; an HCP may hold several. No default exists.
BUILTIN_SPECIALTIES: dict[str, str] = {
    "Cardiovascular Disease": "Cardiology",
    "Endocrinology": "Endocrinology",
    "Family Medicine": "Family Medicine",
    "Internal Medicine": "Internal Medicine (general medicine)",
}
# Every known specialty, active or not, so history keeps its labels; refreshed from the table.
SPECIALTIES: dict[str, str] = dict(BUILTIN_SPECIALTIES)
_ACTIVE: list[str] = list(BUILTIN_SPECIALTIES)
_loaded_at = 0.0
CACHE_SECONDS = 30


def load_specialties(db, *, force: bool = False) -> None:
    """Refreshes the in-process catalogue from the `specialty` table (at most every 30 s
    unless forced; other server processes catch up within that time)."""
    global _loaded_at
    import time

    from sqlalchemy import select

    if not force and time.monotonic() - _loaded_at < CACHE_SECONDS:
        return
    from app.core.db import has_table
    from app.models import Specialty

    # Through the session's own connection: a separate inspector connection could roll back
    # the caller's open transaction where the pool shares one connection (SQLite in memory).
    if not has_table(db, "specialty"):
        return
    rows = db.scalars(select(Specialty).order_by(Specialty.created_at, Specialty.code)).all()
    known = {r.code: r.label for r in rows} or dict(BUILTIN_SPECIALTIES)
    SPECIALTIES.clear()
    SPECIALTIES.update(known)
    _ACTIVE[:] = [r.code for r in rows if r.active] if rows else list(BUILTIN_SPECIALTIES)
    _loaded_at = time.monotonic()


def seed_specialties(db) -> None:
    """Writes the built-in specialties into an empty catalogue (new or rebuilt databases)."""
    from sqlalchemy import func, select

    from app.models import Specialty

    if not db.scalar(select(func.count()).select_from(Specialty)):
        db.add_all(Specialty(code=c, label=lb) for c, lb in BUILTIN_SPECIALTIES.items())
        db.flush()
    load_specialties(db, force=True)


def active_specialties() -> list[str]:
    return list(_ACTIVE)


def specialty_label(code: str) -> str:
    return SPECIALTIES.get(code, code)


def specialty_options() -> list[dict]:
    """The active specialties to choose from (deactivated ones keep their label in history)."""
    return [{"code": code, "label": SPECIALTIES.get(code, code)} for code in _ACTIVE]


# Specialist per adherence measure (also used by the synthetic data generator).
SPECIALIST_FOR: dict[str, str] = {
    Measure.DIABETES: "Endocrinology",
    Measure.HYPERTENSION: "Cardiovascular Disease",
    Measure.CHOLESTEROL: "Cardiovascular Disease",
}

OTHER = "other"

# code -> (label, adherence measure or None)
CONDITIONS: dict[str, tuple[str, str | None]] = {
    "type2_diabetes": ("Type 2 diabetes", Measure.DIABETES),
    "hypertension": ("High blood pressure (hypertension)", Measure.HYPERTENSION),
    "high_cholesterol": ("High cholesterol", Measure.CHOLESTEROL),
    OTHER: ("Other condition", None),
}

# measure -> [(generic name, RxNorm ingredient code, is_brand_tier)]
DRUGS: dict[str, list[tuple[str, str, bool]]] = {
    Measure.DIABETES: [
        ("metformin", "6809", False),
        ("glipizide", "4821", False),
        ("sitagliptin", "593411", True),
        ("empagliflozin", "1545653", True),
    ],
    Measure.HYPERTENSION: [
        ("lisinopril", "29046", False),
        ("losartan", "52175", False),
        ("valsartan", "69749", False),
        ("ramipril", "35296", False),
    ],
    Measure.CHOLESTEROL: [
        ("atorvastatin", "83367", False),
        ("rosuvastatin", "301542", False),
        ("simvastatin", "36567", False),
        ("pravastatin", "42463", False),
    ],
}

DAYS_SUPPLY_CHOICES = (30, 60, 90)


def condition_label(code: str, other_text: str | None = None) -> str:
    label = CONDITIONS.get(code, (code, None))[0]
    return other_text or label if code == OTHER else label


def measure_of_condition(code: str) -> str | None:
    return CONDITIONS.get(code, (None, None))[1]


def specialties_for(code: str) -> list[str]:
    """Specialties suited to a condition, specialist first. Primary care for anything else."""
    measure = measure_of_condition(code)
    specialist = SPECIALIST_FOR.get(measure) if measure else None
    return ([specialist] if specialist else []) + list(PRIMARY_CARE)


def drug_info(name: str) -> tuple[str | None, str | None]:
    """(measure, RxNorm code) for a known generic name; (None, None) otherwise."""
    key = name.strip().lower()
    for measure, drugs in DRUGS.items():
        for drug, rxnorm, _ in drugs:
            if drug == key:
                return measure, rxnorm
    return None, None


def drug_label(name: str | None) -> str | None:
    """How a medication is shown to people (care audit F-12): a vocabulary medicine by its
    canonical display name ("Metformin"); anything else exactly as it was entered. The stored
    value never changes."""
    if not name:
        return name
    key = name.strip().lower()
    for drugs in DRUGS.values():
        for drug, _, _ in drugs:
            if drug == key:
                return drug[:1].upper() + drug[1:]
    return name


def medication_options() -> list[dict]:
    return [
        {"name": drug, "measure": str(measure)}
        for measure, drugs in DRUGS.items()
        for drug, _, _ in drugs
    ]


def condition_options() -> list[dict]:
    return [
        {"code": code, "label": label, "specialties": specialties_for(code)}
        for code, (label, _) in CONDITIONS.items()
    ]
