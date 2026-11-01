"""Where an account holder lives, and what follows from it.

Collected at sign-up and invitation acceptance as a country (ISO 3166-1 alpha-2) and, for
the United States, a state. Nothing finer: no address, no postcode.

The age of adulthood is not the same everywhere. `adult_age()` returns the configured
default (`NBA_MINOR_AGE`, 18) unless the table below overrides it. The overrides are
starting values that must be confirmed by counsel before production, and new
jurisdiction-specific rules (for example guardian consent) belong here, not in callers.
"""

from app.auth.errors import AuthError
from app.core.config import get_settings

# The markets the product is designed for (United States, EU/EEA, UK, Switzerland), and
# "Other" for anyone else.
COUNTRIES: dict[str, str] = {
    "US": "United States",
    "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria", "HR": "Croatia", "CY": "Cyprus",
    "CZ": "Czechia", "DK": "Denmark", "EE": "Estonia", "FI": "Finland", "FR": "France",
    "DE": "Germany", "GR": "Greece", "HU": "Hungary", "IE": "Ireland", "IT": "Italy",
    "LV": "Latvia", "LT": "Lithuania", "LU": "Luxembourg", "MT": "Malta",
    "NL": "Netherlands", "PL": "Poland", "PT": "Portugal", "RO": "Romania",
    "SK": "Slovakia", "SI": "Slovenia", "ES": "Spain", "SE": "Sweden",
    "IS": "Iceland", "LI": "Liechtenstein", "NO": "Norway",
    "GB": "United Kingdom", "CH": "Switzerland",
    "IN": "India",
    "ZZ": "Other country",
}  # fmt: skip

EU_EEA = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
    "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
    "IS", "LI", "NO",
}  # fmt: skip

US_STATES: dict[str, str] = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}  # fmt: skip

# India's states and union territories (ISO 3166-2:IN, codes as revised in 2023), BIZ-11.
INDIA_REGIONS: dict[str, str] = {
    # States (28)
    "AP": "Andhra Pradesh", "AR": "Arunachal Pradesh", "AS": "Assam", "BR": "Bihar",
    "CG": "Chhattisgarh", "GA": "Goa", "GJ": "Gujarat", "HR": "Haryana",
    "HP": "Himachal Pradesh", "JH": "Jharkhand", "KA": "Karnataka", "KL": "Kerala",
    "MP": "Madhya Pradesh", "MH": "Maharashtra", "MN": "Manipur", "ML": "Meghalaya",
    "MZ": "Mizoram", "NL": "Nagaland", "OD": "Odisha", "PB": "Punjab", "RJ": "Rajasthan",
    "SK": "Sikkim", "TN": "Tamil Nadu", "TS": "Telangana", "TR": "Tripura",
    "UP": "Uttar Pradesh", "UK": "Uttarakhand", "WB": "West Bengal",
    # Union territories (8)
    "AN": "Andaman and Nicobar Islands", "CH": "Chandigarh",
    "DH": "Dadra and Nagar Haveli and Daman and Diu", "DL": "Delhi",
    "JK": "Jammu and Kashmir", "LA": "Ladakh", "LD": "Lakshadweep", "PY": "Puducherry",
}  # fmt: skip
INDIA_UNION_TERRITORIES = frozenset({"AN", "CH", "DH", "DL", "JK", "LA", "LD", "PY"})

# The geographic hierarchy (BIZ-11): countries with administrative regions. Adding a country's
# regions here is the only change another market needs; rules that depend on a place belong in
# this module, never in callers.
REGIONS: dict[str, dict[str, str]] = {"US": US_STATES, "IN": INDIA_REGIONS}
REGION_WORD = {"US": "State", "IN": "State or union territory"}


def regions_of(country: str | None) -> dict[str, str]:
    return REGIONS.get(country or "", {})


def jurisdiction_code(country: str | None, region: str | None = None) -> str | None:
    """ "US" for a whole country, "IN-MH" for a region of one."""
    return code(country, region)


def parse_jurisdiction(value: str) -> tuple[str, str | None] | None:
    """(country, region) for a valid code, else None."""
    value = (value or "").strip().upper()
    country, _, region = value.partition("-")
    if country not in COUNTRIES or country == "ZZ":
        return None
    if region and region not in regions_of(country):
        return None
    return country, region or None


def covers(jurisdictions: list[str] | None, country: str | None, region: str | None) -> bool:
    """Whether a list of cleared places covers this person's place. Default deny: an empty list
    covers nobody, and a person whose country is unknown is not covered. A whole country covers
    its regions; a region covers only itself."""
    if not jurisdictions or not country:
        return False
    return country in jurisdictions or (
        region is not None and f"{country}-{region}" in jurisdictions
    )


def place_of(person) -> tuple[str | None, str | None]:
    """(country, region) of an HCP or patient record. Synthetic records carry a US state and no
    country: they are in the United States (the US-market demo)."""
    region = getattr(person, "region", None) or getattr(person, "state", None)
    country = getattr(person, "country", None)
    if not country and region and getattr(person, "origin", None) == "synthetic":
        country = "US"
    if country and region and region not in regions_of(country):
        region = None
    return country, region


def jurisdiction_label(value: str) -> str:
    parsed = parse_jurisdiction(value)
    if parsed is None:
        return value
    country, region = parsed
    return label(country, region) or value


# The time zone a patient's own day follows (health-plan check-ins; owner decision 2026-10-30).
# One zone per European country; a US state uses the zone most of its people live in. "Other"
# and anything unknown fall back to UTC.
COUNTRY_ZONES: dict[str, str] = {
    "AT": "Europe/Vienna", "BE": "Europe/Brussels", "BG": "Europe/Sofia",
    "HR": "Europe/Zagreb", "CY": "Asia/Nicosia", "CZ": "Europe/Prague",
    "DK": "Europe/Copenhagen", "EE": "Europe/Tallinn", "FI": "Europe/Helsinki",
    "FR": "Europe/Paris", "DE": "Europe/Berlin", "GR": "Europe/Athens",
    "HU": "Europe/Budapest", "IE": "Europe/Dublin", "IT": "Europe/Rome", "LV": "Europe/Riga",
    "LT": "Europe/Vilnius", "LU": "Europe/Luxembourg", "MT": "Europe/Malta",
    "NL": "Europe/Amsterdam", "PL": "Europe/Warsaw", "PT": "Europe/Lisbon",
    "RO": "Europe/Bucharest", "SK": "Europe/Bratislava", "SI": "Europe/Ljubljana",
    "ES": "Europe/Madrid", "SE": "Europe/Stockholm", "IS": "Atlantic/Reykjavik",
    "LI": "Europe/Vaduz", "NO": "Europe/Oslo", "GB": "Europe/London", "CH": "Europe/Zurich",
    "IN": "Asia/Kolkata",
}  # fmt: skip
_EASTERN = ("CT DE DC FL GA IN KY ME MD MA MI NH NJ NY NC OH PA RI SC VT VA WV").split()
_CENTRAL = ("AL AR IL IA KS LA MN MS MO NE ND OK SD TN TX WI").split()
_MOUNTAIN = ("CO ID MT NM UT WY").split()
US_STATE_ZONES: dict[str, str] = {
    **dict.fromkeys(_EASTERN, "America/New_York"),
    **dict.fromkeys(_CENTRAL, "America/Chicago"),
    **dict.fromkeys(_MOUNTAIN, "America/Denver"),
    "AZ": "America/Phoenix", "CA": "America/Los_Angeles", "NV": "America/Los_Angeles",
    "OR": "America/Los_Angeles", "WA": "America/Los_Angeles", "AK": "America/Anchorage",
    "HI": "Pacific/Honolulu",
}  # fmt: skip


# Old IANA names some browsers still report, mapped to the canonical ones (F-06).
ZONE_ALIASES: dict[str, str] = {
    "Asia/Calcutta": "Asia/Kolkata", "US/Eastern": "America/New_York",
    "US/Central": "America/Chicago", "US/Mountain": "America/Denver",
    "US/Pacific": "America/Los_Angeles", "US/Arizona": "America/Phoenix",
    "US/Alaska": "America/Anchorage", "US/Hawaii": "Pacific/Honolulu",
    "Europe/Kiev": "Europe/Kyiv", "GB": "Europe/London", "Etc/UTC": "UTC", "Etc/GMT": "UTC",
}  # fmt: skip


def canonical_zone(tz: str) -> str:
    return ZONE_ALIASES.get(tz, tz)


def meeting_zones() -> list[str]:
    """The canonical IANA zones offered for a meeting: every zone of a supported place, and UTC."""
    return sorted({*COUNTRY_ZONES.values(), *US_STATE_ZONES.values(), "UTC"})


def time_zone(country: str | None, region: str | None) -> str:
    """The IANA zone for a place of residence, derived on the server (never from a browser)."""
    if country == "US":
        return US_STATE_ZONES.get(region or "", "America/New_York")
    return COUNTRY_ZONES.get(country or "", "UTC")


# Age of adulthood where it differs from the default. TO BE CONFIRMED BY COUNSEL.
ADULT_AGE_OVERRIDES: dict[str, int] = {"US-AL": 19, "US-NE": 19, "US-MS": 21}


def code(country: str | None, region: str | None) -> str | None:
    if not country:
        return None
    return f"{country}-{region}" if region else country


def validate(country: str, region: str | None) -> tuple[str, str | None]:
    """A known country, and a known region exactly when the country has regions (the United
    States and India)."""
    country = (country or "").strip().upper()
    region = (region or "").strip().upper() or None
    if country not in COUNTRIES:
        raise AuthError(422, "invalid_country", "Choose your country of residence.")
    if regions_of(country):
        if region not in regions_of(country):
            word = REGION_WORD.get(country, "region").lower()
            raise AuthError(422, "invalid_region", f"Choose your {word}.")
    elif region is not None:
        raise AuthError(422, "invalid_region", "This country has no regions to choose.")
    return country, region


def adult_age(country: str | None, region: str | None) -> int:
    key = code(country, region)
    return ADULT_AGE_OVERRIDES.get(key or "", get_settings().minor_age)


def is_eu_eea(country: str | None) -> bool:
    return country in EU_EEA


# Electronic contact with an HCP (email, text, phone) needs their recorded opt-in here (EU / EEA
# ePrivacy rules, UK PECR, Swiss UWG); elsewhere it is allowed until they opt out (US CAN-SPAM).
# Owner decision 2026-10-30. TO BE CONFIRMED BY COUNSEL.
HCP_OPT_IN_COUNTRIES = frozenset(EU_EEA | {"GB", "CH"})


def hcp_opt_in_required(country: str | None) -> bool:
    return country in HCP_OPT_IN_COUNTRIES


def label(country: str | None, region: str | None) -> str | None:
    """Readable place of residence, exactly as given: "Ireland", "California, United States"."""
    if not country:
        return None
    name = COUNTRIES.get(country, country)
    return f"{regions_of(country).get(region, region)}, {name}" if region else name


def options() -> dict:
    """For the sign-up and invitation forms."""
    return {
        "countries": [{"code": c, "name": n} for c, n in COUNTRIES.items()],
        "us_states": [{"code": c, "name": n} for c, n in US_STATES.items()],
        # Every country with regions, and what a region is called there (BIZ-11).
        "regions": {c: [{"code": k, "name": n} for k, n in r.items()] for c, r in REGIONS.items()},
        "region_words": REGION_WORD,
    }
