"""Scenario settings of a forward simulation (F10, phase 3): validated, allowlisted, bounded.

A run has one baseline (the current configuration: `approve_all_eligible`, behaviour as
generated, check-in mean 0.70, no reminder uplift) and up to four alternatives. An
alternative may change only the settings below; anything else is refused. There is no free
expression, no SQL and no raw configuration edit.

- `review_policy`: `approve_all_eligible`, `capacity_limited` or `none`. Sandbox-only: the
  sandbox approves eligible NBA recommendations through the real re-check and send path; it
  never approves or rejects MLR content.
- `capacity`: reviews per eligible active person per simulated day, per reviewing role, 1 to
  500 (`capacity_limited` only).
- `behaviour`: population-level multipliers on responses and refills (0.5 to 1.5), the
  check-in probability mean (0.30 to 0.95; patient-level Beta with kappa fixed at 10), and a
  hypothetical reminder uplift (0 to 0.30, default 0; always labelled as an assumption).
- `engine` (phase 4): new values for an allowlisted set of engine settings (`ENGINE_KEYS`:
  contact limits, prioritisation, the reminder policy). A partial value is merged into the
  application's current value, then validated by `engine_config.validate_value`, the same
  check the settings page uses; the full merged value is stored, so the run is reproducible.
  Applied to the sandbox's own settings only.
- `routing` (phase 4): `remote_care` "as_configured" or "off" (no HCP offers remote care), and
  `blocked_countries` (ISO 3166-1 alpha-2 codes no HCP may serve remotely). Applied to the
  sandbox's HCP rows only; the routing rules themselves (`care.country_match`, `hcp_options`)
  are the application's, unchanged. Which specialty suits which condition is clinical
  vocabulary in code and is not a scenario setting.
"""

import copy
import re
from typing import Any

from app.core import engine_config
from app.core.permissions import Permission as P
from app.core.permissions import permissions_for
from app.models.enums import Role

POLICIES = ("approve_all_eligible", "capacity_limited", "none")
DEFAULT_POLICY = "approve_all_eligible"
MAX_ALTERNATIVES = 4
CAPACITY_MIN, CAPACITY_MAX = 1, 500
DEFAULT_CAPACITY = 20
MULTIPLIER_MIN, MULTIPLIER_MAX = 0.5, 1.5
CHECKIN_MEAN_MIN, CHECKIN_MEAN_MAX = 0.30, 0.95
UPLIFT_MIN, UPLIFT_MAX = 0.0, 0.30
UPLIFT_LABEL = "Hypothetical uplift (assumption)"
# Engine settings a scenario may change (sandbox only), by what they are about.
ENGINE_KEYS = {
    "frequency_caps": "contact limits",
    "risk_weights": "prioritisation", "risk_cutoffs": "prioritisation",
    "nba_channel_cost": "prioritisation", "nba_hcp_min_score": "prioritisation",
    "nba_withheld_margin": "prioritisation",
    "checkin_reminders": "reminder policy",
}  # fmt: skip
REMOTE_CARE = ("as_configured", "off")
MAX_BLOCKED_COUNTRIES = 20
_COUNTRY = re.compile(r"^[A-Z]{2}$")
DEFAULT_ROUTING = {"remote_care": "as_configured", "blocked_countries": []}

# Which permission makes a person a reviewer of which recommendations (F10 D8).
REVIEW_PERMISSION = {"patient": P.NBA_REVIEW_PATIENT, "hcp": P.HCP_CONTACT_PROPOSE}
REVIEW_ROLES = {
    side: sorted(r.value for r in Role if perm in permissions_for(r.value))
    for side, perm in REVIEW_PERMISSION.items()
}
CAPACITY_ROLES = sorted({r for roles in REVIEW_ROLES.values() for r in roles})

DEFAULT_BEHAVIOUR = {
    "response_multiplier": 1.0,
    "refill_multiplier": 1.0,
    "checkin_mean": 0.70,
    "reminder_uplift": 0.0,
}
BEHAVIOUR_BOUNDS = {
    "response_multiplier": (MULTIPLIER_MIN, MULTIPLIER_MAX),
    "refill_multiplier": (MULTIPLIER_MIN, MULTIPLIER_MAX),
    "checkin_mean": (CHECKIN_MEAN_MIN, CHECKIN_MEAN_MAX),
    "reminder_uplift": (UPLIFT_MIN, UPLIFT_MAX),
}

TEMPLATES = {
    "current": {
        "name": "Current configuration", "kind": "baseline",
        "description": "The engine with today's settings; every eligible recommendation approved.",
    },
    "no_outreach": {
        "name": "No outreach", "kind": "no_outreach", "review_policy": "none",
        "description": "Recommendations are generated but nothing is sent.",
    },
    "review_capacity": {
        "name": "Limited review capacity", "kind": "review_capacity",
        "review_policy": "capacity_limited",
        "description": "Each reviewer handles a fixed number of reviews per simulated day.",
    },
    "behaviour_sensitivity": {
        "name": "Behaviour sensitivity", "kind": "behaviour_sensitivity",
        "description": "Population-level changes to simulated responses, refills and check-ins.",
    },
    "contact_limits": {
        "name": "Different contact limits", "kind": "contact_limits",
        "description": "Changed frequency caps for patients or HCPs.",
    },
    "prioritisation": {
        "name": "Different prioritisation", "kind": "prioritisation",
        "description": "Changed risk weights, cutoffs, channel costs or score thresholds.",
    },
    "routing": {
        "name": "Different HCP routing", "kind": "routing",
        "description": "Changed remote-care availability for HCP routing.",
    },
    "reminder_policy": {
        "name": "Different reminder policy", "kind": "reminder_policy",
        "description": "Changed missed check-in reminder settings.",
    },
}  # fmt: skip
ALTERNATIVE_TEMPLATES = (
    "no_outreach", "review_capacity", "behaviour_sensitivity", "contact_limits",
    "prioritisation", "routing", "reminder_policy",
)  # fmt: skip


class InvalidScenario(ValueError):
    pass


def _number(value, low: float, high: float, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidScenario(f"{what} must be a number.")
    if not low <= float(value) <= high:
        raise InvalidScenario(f"{what} must be from {low:g} to {high:g}.")
    return round(float(value), 4)


def _text(value, limit: int, what: str, required: bool) -> str | None:
    if value is None or value == "":
        if required:
            raise InvalidScenario(f"{what} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise InvalidScenario(f"{what} must be text of at most {limit} characters.")
    cleaned = " ".join(value.split())
    if any(ch in cleaned for ch in "<>") or "://" in cleaned:
        raise InvalidScenario(f"{what} may not contain markup or links.")
    return cleaned


def baseline() -> dict:
    t = TEMPLATES["current"]
    return {
        "name": t["name"], "description": t["description"], "kind": t["kind"],
        "is_baseline": True, "overrides": {
            "review_policy": DEFAULT_POLICY, "capacity": None,
            "behaviour": dict(DEFAULT_BEHAVIOUR), "engine": {},
            "routing": copy.deepcopy(DEFAULT_ROUTING),
        },
    }  # fmt: skip


def _merge(current: Any, given: Any) -> Any:
    """`given` laid over `current`, key by key for nested settings."""
    if isinstance(current, dict) and isinstance(given, dict):
        merged = {
            k: _merge(v, given[k]) if k in given else copy.deepcopy(v) for k, v in current.items()
        }
        # Unknown keys are kept so that validation refuses them.
        return merged | {k: v for k, v in given.items() if k not in current}
    return copy.deepcopy(given)


def clean_engine(given, current: dict) -> dict:
    """Allowlisted engine settings, merged into the current values and validated exactly as
    the settings page validates them."""
    if not given:
        return {}
    if not isinstance(given, dict) or set(given) - set(ENGINE_KEYS):
        raise InvalidScenario(
            f"Engine settings a scenario may change: {', '.join(sorted(ENGINE_KEYS))}."
        )
    out = {}
    for key, value in sorted(given.items()):
        merged = _merge(current.get(key, engine_config.DEFAULTS[key]), value)
        problem = engine_config.validate_value(key, merged)
        if problem:
            raise InvalidScenario(problem)
        if key == "risk_cutoffs" and not merged["high"] > merged["medium"]:
            raise InvalidScenario("risk_cutoffs.high must be above risk_cutoffs.medium.")
        out[key] = merged
    return out


def clean_routing(given) -> dict:
    routing = copy.deepcopy(DEFAULT_ROUTING)
    if not given:
        return routing
    if not isinstance(given, dict) or set(given) - set(DEFAULT_ROUTING):
        raise InvalidScenario("Routing settings: remote_care, blocked_countries.")
    remote = given.get("remote_care", "as_configured")
    if remote not in REMOTE_CARE:
        raise InvalidScenario("remote_care must be as_configured or off.")
    blocked = given.get("blocked_countries", [])
    if (
        not isinstance(blocked, list) or len(blocked) > MAX_BLOCKED_COUNTRIES
        or not all(isinstance(c, str) and _COUNTRY.match(c) for c in blocked)
    ):  # fmt: skip
        raise InvalidScenario(
            f"blocked_countries is a list of at most {MAX_BLOCKED_COUNTRIES} two-letter "
            "country codes."
        )
    return {"remote_care": remote, "blocked_countries": sorted(set(blocked))}


def clean_alternative(body: dict, position: int, current: dict | None = None) -> dict:
    """One alternative scenario, every value validated. Unknown keys are refused."""
    if not isinstance(body, dict):
        raise InvalidScenario("Each scenario must be an object.")
    unknown = set(body) - {
        "template",
        "name",
        "description",
        "review_policy",
        "capacity",
        "behaviour",
        "engine",
        "routing",
    }
    if unknown:
        raise InvalidScenario(f"Unknown scenario setting: {sorted(unknown)[0]}")
    template = body.get("template")
    if template not in ALTERNATIVE_TEMPLATES:
        raise InvalidScenario(f"Choose a template: {', '.join(ALTERNATIVE_TEMPLATES)}.")
    t = TEMPLATES[template]
    name = _text(body.get("name") or t["name"], 80, "The scenario name", True)
    description = _text(body.get("description") or t["description"], 300, "The description", False)
    policy = body.get("review_policy", t.get("review_policy", DEFAULT_POLICY))
    if policy not in POLICIES:
        raise InvalidScenario(f"The review policy must be one of: {', '.join(POLICIES)}.")
    capacity = None
    if policy == "capacity_limited":
        given = body.get("capacity") or {}
        if not isinstance(given, dict) or set(given) - set(CAPACITY_ROLES):
            raise InvalidScenario(f"Capacity is set per role: {', '.join(CAPACITY_ROLES)}.")
        capacity = {
            role: int(_number(given.get(role, DEFAULT_CAPACITY), CAPACITY_MIN, CAPACITY_MAX,
                              f"Daily capacity per person ({role})"))
            for role in CAPACITY_ROLES
        }  # fmt: skip
        if any(not float(v).is_integer() for v in given.values() if isinstance(v, int | float)):
            raise InvalidScenario("Daily capacity must be a whole number of reviews.")
    elif body.get("capacity"):
        raise InvalidScenario("Capacity applies only to the capacity_limited review policy.")
    behaviour = dict(DEFAULT_BEHAVIOUR)
    given = body.get("behaviour") or {}
    if not isinstance(given, dict) or set(given) - set(DEFAULT_BEHAVIOUR):
        raise InvalidScenario(f"Behaviour settings: {', '.join(DEFAULT_BEHAVIOUR)}.")
    for key, value in given.items():
        low, high = BEHAVIOUR_BOUNDS[key]
        behaviour[key] = _number(value, low, high, key.replace("_", " ").capitalize())
    return {
        "name": name, "description": description, "kind": t["kind"], "is_baseline": False,
        "position": position,
        "overrides": {
            "review_policy": policy, "capacity": capacity, "behaviour": behaviour,
            "engine": clean_engine(body.get("engine"), current or engine_config.DEFAULTS),
            "routing": clean_routing(body.get("routing")),
        },
    }  # fmt: skip


def clean_scenarios(items, current: dict | None = None) -> list[dict]:
    """The baseline plus 0 to 4 validated alternatives with distinct names. `current` is the
    application's engine configuration, into which partial engine settings are merged."""
    if items is None:
        items = []
    if not isinstance(items, list) or len(items) > MAX_ALTERNATIVES:
        raise InvalidScenario(f"Add at most {MAX_ALTERNATIVES} alternative scenarios.")
    out = [{**baseline(), "position": 0}]
    out += [clean_alternative(body, n, current) for n, body in enumerate(items, 1)]
    names = [s["name"].lower() for s in out]
    if len(set(names)) != len(names):
        raise InvalidScenario("Each scenario needs its own name.")
    return out
