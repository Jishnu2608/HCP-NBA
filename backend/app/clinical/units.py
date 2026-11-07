"""Validated unit conversions for Health Plan readings (product enhancement F3).

A measurement type stores its readings in one canonical unit (the unit its recordable range
and targets are written in). Another unit is offered only through a rule listed here: each
rule names exactly the unit it converts from and the canonical unit it converts to, so a rule
can never be applied to an unrelated measurement (a glucose rule depends on glucose's molar
mass and is not a generic mass-concentration rule). Units without a rule are not offered.

to canonical: (value + offset) * factor. Readings keep the value and unit the patient
entered; the canonical value is computed once, from the original, and never re-converted.
"""

RULES: dict[str, dict] = {
    # Glucose: 1 mmol/L = 18.016 mg/dL (molar mass 180.16 g/mol).
    "glucose_mmol_l_to_mg_dl": {
        "from": "mmol/L",
        "to": "mg/dL",
        "factor": 18.016,
        "offset": 0.0,
        "precision": 1,
        "label": "Glucose: mmol/L × 18.016 = mg/dL",
    },
    "mass_lb_to_kg": {
        "from": "lb",
        "to": "kg",
        "factor": 0.45359237,
        "offset": 0.0,
        "precision": 1,
        "label": "Mass: lb × 0.45359237 = kg",
    },
    "temperature_f_to_c": {
        "from": "°F",
        "to": "°C",
        "factor": 5 / 9,
        "offset": -32.0,
        "precision": 1,
        "label": "Temperature: (°F − 32) × 5/9 = °C",
    },
}


def to_canonical(rule_id: str, value: float) -> float:
    r = RULES[rule_id]
    return (value + r["offset"]) * r["factor"]


def from_canonical(rule_id: str, value: float) -> float:
    r = RULES[rule_id]
    return value / r["factor"] - r["offset"]


def rule_for(unit: str, canonical: str) -> str | None:
    """The rule converting `unit` to `canonical`, or None (none exists)."""
    for rule_id, r in RULES.items():
        if r["from"] == unit and r["to"] == canonical:
            return rule_id
    return None
