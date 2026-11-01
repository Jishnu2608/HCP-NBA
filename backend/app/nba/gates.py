"""Hard eligibility gates: MLR approval, consent and contact frequency.

Deterministic, side-effect free and independent of any model or LLM. The engine calls
these when it builds recommendations, and the send path calls them again immediately
before delivery, so an approval that lapsed or a consent that was withdrawn in between
still stops the message.
"""

from datetime import date, timedelta

from app.core import jurisdiction
from app.features.engagement import EngagementState
from app.models import Consent, Content
from app.models.enums import Channel, ConsentPurpose, MlrStatus, TargetType

MLR_PREFIX = "mlr_"
CONSENT_MISSING = "consent_missing"
# HCP contact preferences (owner decision 2026-10-30): an opt-out stops contact at once; where
# the law asks for an opt-in, electronic contact waits for one.
HCP_OPTED_OUT = "hcp_opted_out"
HCP_OPT_IN_MISSING = "hcp_opt_in_missing"
CONSENT_CODES = frozenset({CONSENT_MISSING, HCP_OPTED_OUT, HCP_OPT_IN_MISSING})
ELECTRONIC_CHANNELS = frozenset({Channel.EMAIL, Channel.SMS, Channel.PHONE})
# A recommendation about a medication the care team has since stopped or not confirmed.
THERAPY_INACTIVE = "therapy_inactive"
FREQUENCY_CODES = frozenset({"frequency_cap", "min_gap"})
# Promotional content (BIZ-02): it names a catalogue product, promotable only in a country where
# that product is approved (no status recorded: not approved).
PRODUCT_MISSING = "product_missing"
PRODUCT_NOT_APPROVED = "product_not_approved"


def product_status(product, country: str | None, region: str | None) -> str:
    """A product's status for a place: a region's own record wins over the country's; nothing
    recorded is not approved (BIZ-11)."""
    rows = {(a.country, a.region): a.status for a in product.approvals}
    if region is not None and (country, region) in rows:
        return rows[(country, region)]
    return rows.get((country, None), "not_approved")


def product_failures(content: Content, country: str | None, region: str | None = None) -> list[str]:
    if getattr(content, "classification", "educational") != "promotional":
        return []
    product = content.product_ref
    if product is None:
        return [PRODUCT_MISSING]
    approved = product_status(product, country, region) == "approved"
    return [] if approved else [PRODUCT_NOT_APPROVED]


# Care content (BIZ-11): the hospital's own clinical, legal and governance clearance for the
# patient's place, separate from MLR approval.
CARE_CLEARANCE_MISSING = "care_clearance_missing"
JURISDICTION_MISSING = "jurisdiction_missing"


def care_failures(content: Content, country: str | None, region: str | None) -> list[str]:
    if content.audience != TargetType.PATIENT:
        return []
    cleared = any(
        c.decision == "cleared"
        and c.revoked_at is None
        and jurisdiction.covers(
            [jurisdiction.jurisdiction_code(c.country, c.region)], country, region
        )
        for c in getattr(content, "care_clearances", None) or []
    )
    return [] if cleared else [CARE_CLEARANCE_MISSING]


GATE_TEXT = {
    "audience_mismatch": "Content is not intended for this audience",
    "channel_not_allowed": "Content is not cleared for this channel",
    "mlr_draft": "Content is a draft that has not been submitted to MLR",
    "mlr_pending": "Content is still pending MLR review",
    "mlr_changes_requested": "MLR asked for changes to this content",
    "mlr_rejected": "Content was rejected at MLR review",
    "mlr_withdrawn": "Content was withdrawn by MLR",
    "mlr_superseded": "Content was replaced by a newer approved version",
    "jurisdiction_mismatch": "Content is not cleared for use where the recipient is",
    "mlr_not_effective": "Content approval is not yet effective",
    "mlr_expired": "Content approval has expired",
    CONSENT_MISSING: "Patient has not consented to outreach on this channel",
    HCP_OPTED_OUT: "The HCP opted out of contact on this channel",
    HCP_OPT_IN_MISSING: "The HCP has not opted in to contact on this channel (required where "
    "they practise)",
    "frequency_cap": "Contact frequency cap reached",
    "min_gap": "Too soon after the previous contact",
    THERAPY_INACTIVE: "The medication is no longer active (stopped or not confirmed)",
    PRODUCT_MISSING: "Promotional content names no product",
    JURISDICTION_MISSING: "Content is cleared for no country (none means nowhere)",
    CARE_CLEARANCE_MISSING: "The hospital has not cleared this content for the patient's place",
    PRODUCT_NOT_APPROVED: "The product is not approved where the recipient is",
}


def content_failures(
    content: Content, audience: str, channel: str, day: date, country=None, region=None
) -> list[str]:
    """`country` (or a (country, region) pair) is the recipient's place. Default deny
    (BIZ-11): content is used only where its permitted places cover the recipient's; an empty
    list covers nobody, as does an unknown place."""
    if isinstance(country, tuple):
        country, region = country
    failures = []
    if content.audience != audience:
        failures.append("audience_mismatch")
    if channel not in content.channels:
        failures.append("channel_not_allowed")
    if content.mlr_status != MlrStatus.APPROVED:
        failures.append(f"{MLR_PREFIX}{content.mlr_status}")
    elif content.effective_date is None or content.effective_date > day:
        failures.append("mlr_not_effective")
    elif content.expiry_date is not None and content.expiry_date <= day:
        failures.append("mlr_expired")
    return failures + place_failures(content, country, region)


def place_failures(content: Content, country: str | None, region: str | None = None) -> list[str]:
    """Whether this content may be used for a recipient in this place, whatever the channel or
    date: its cleared places (default deny), its product's approval there (promotional), and
    the hospital's clearance (patient content). The one place rule for delivery, meeting
    pitches, file access and the reviewer's reach count (F-03, F-22)."""
    failures = []
    if not content.jurisdictions:
        failures.append(JURISDICTION_MISSING)
    elif not jurisdiction.covers(content.jurisdictions, country, region):
        failures.append("jurisdiction_mismatch")
    return (
        failures
        + product_failures(content, country, region)
        + care_failures(content, country, region)
    )


def has_consent(consents: list[Consent], channel: str, day: date) -> bool:
    """True only if a granted outreach consent for this channel is in effect on the day."""
    return any(
        c.granted
        and c.purpose == ConsentPurpose.OUTREACH
        and c.channel == channel
        and c.effective_from <= day
        and (c.effective_to is None or day < c.effective_to)
        for c in consents
    )


def hcp_preferences_in_force(prefs: list, day: date) -> dict:
    """channel (None: all promotional contact) -> the latest recorded preference on or before
    `day`."""
    current: dict = {}
    for p in sorted(prefs, key=lambda p: (p.recorded_at, p.id or 0)):
        if p.recorded_at.date() <= day:
            current[p.channel] = p
    return current


def hcp_contact_failures(prefs: list, channel: str, day: date, country: str | None) -> list[str]:
    """An opt-out (of everything, or of this channel) always stops the contact; a channel the
    HCP opted in to is open; with nothing recorded, electronic channels need an opt-in where the
    HCP practises in an opt-in jurisdiction, and are open elsewhere."""
    current = hcp_preferences_in_force(prefs, day)
    everything = current.get(None)
    if everything is not None and not everything.granted:
        return [HCP_OPTED_OUT]
    own = current.get(channel)
    if own is not None:
        return [] if own.granted else [HCP_OPTED_OUT]
    if channel in ELECTRONIC_CHANNELS and jurisdiction.hcp_opt_in_required(country):
        return [HCP_OPT_IN_MISSING]
    return []


def frequency_failures(state: EngagementState, day: date, cap: dict) -> list[str]:
    failures = []
    if state.recent(day, cap["window_days"] - 1) >= cap["max_touches"]:
        failures.append("frequency_cap")
    if state.days and (day - state.days[-1]).days < cap["min_gap_days"]:
        failures.append("min_gap")
    return failures


def next_allowed_day(state: EngagementState, day: date, cap: dict, horizon: int) -> date | None:
    """The first day from `day` on which the contact limits allow a touch, within `horizon`
    days; None if there is none that soon."""
    for offset in range(horizon + 1):
        candidate = day + timedelta(days=offset)
        if not frequency_failures(state, candidate, cap):
            return candidate
    return None


def evaluate(
    target_type: str,
    content: Content,
    channel: str,
    day: date,
    consents: list[Consent],
    state: EngagementState,
    caps: dict,
    country=None,
) -> list[str]:
    """All gate failures for one proposed touch. Empty list means it may proceed. `consents`
    are the patient's consents, or the HCP's recorded contact preferences. `country` is the
    recipient's country or (country, region)."""
    region = None
    if isinstance(country, tuple):
        country, region = country
    failures = content_failures(content, target_type, channel, day, country, region)
    if target_type == TargetType.PATIENT and not has_consent(consents, channel, day):
        failures.append(CONSENT_MISSING)
    if target_type == TargetType.HCP:
        failures += hcp_contact_failures(consents, channel, day, country)
    failures += frequency_failures(state, day, caps[target_type])
    return failures


def is_compliance(code: str) -> bool:
    return code.startswith(MLR_PREFIX) or code in (
        "audience_mismatch",
        "channel_not_allowed",
        "jurisdiction_mismatch",
        JURISDICTION_MISSING,
        CARE_CLEARANCE_MISSING,
    )


def compliance_ok(failures: list[str]) -> bool:
    return not any(is_compliance(f) for f in failures)


def consent_ok(failures: list[str]) -> bool:
    return not any(f in CONSENT_CODES for f in failures)


def frequency_limited(failures: list[str]) -> bool:
    return any(f in FREQUENCY_CODES for f in failures)


def is_content_failure(code: str) -> bool:
    """A gate failure caused by the content itself (its MLR approval and what it is cleared
    for), as opposed to the person's consent or the contact limits."""
    return code.startswith(MLR_PREFIX) or code in (
        "audience_mismatch",
        "channel_not_allowed",
        "jurisdiction_mismatch",
        PRODUCT_MISSING,
        PRODUCT_NOT_APPROVED,
        JURISDICTION_MISSING,
        CARE_CLEARANCE_MISSING,
    )


def describe(failures: list[str]) -> str:
    return "; ".join(GATE_TEXT.get(f, f) for f in failures)
