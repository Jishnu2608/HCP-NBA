"""Claim-level grounding of model wording against the items each statement cites (audit AI-01).

`safety.check_text_fields` already proves that a cited item exists and that dates, numbers,
drugs and ids come from the items. A citation that exists is not a citation that supports the
claim: "clicked" restated as "opened", "no response" as "unread", a minimum gap read as time
already elapsed, history summarised from items the statement does not cite. These checks
compare the meaning-bearing words of every sentence with the structured values its cited items
record. They are deterministic and conservative: a word whose support cannot be shown rejects
the wording, and the deterministic template stands.

Checks (finding kinds):

- `unsupported_outcome`: an interaction outcome (opened, clicked, read, unread, declined, no
  response, replied, delivered, ...) that no cited item records; with a date in the sentence,
  the outcome must sit in a cited item with that date. Negated forms ("not opened", "never
  read") are their own outcome and are read before the positive word, so "not opened" can never
  borrow support from an item that says "opened".
- `unsupported_interpretation`: a judgement of a pattern (mixed, receptive, unresponsive,
  consistently, ...) that the cited items do not state.
- `unsupported_priority`: urgency or priority language when no cited item states a priority;
  list order is not priority.
- `rule_as_elapsed`: a number that the items give only as a rule (minimum gap, at least N days)
  restated as elapsed time.
- `leak:evidence_id`, `raw_code`: evidence ids or internal snake_case codes written in prose
  (the source chips are the citation; codes have readable labels).
- `leak:model_identity`: the text talks about the model or the product rather than the record.
- `markup`: HTML or script in model text. The browser renders text, never markup, but such
  output is still refused.
- `leak:secret`, `leak:personal`: credential-like strings and personal identifiers (dates of
  birth, street addresses, national identifiers), which no item ever carries.
"""

import re

from app.ai.contracts import ContextItem, GateFinding

# --- Numbers written as words ("five days") are numbers ----------------------------------------

_UNITS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}  # fmt: skip
NUMBER_WORD = re.compile(
    r"\b(?:("
    + "|".join(_TENS)
    + r")(?:[- ]("
    + "|".join(_UNITS[1:10])
    + r"))?|("
    + "|".join(_UNITS)
    + r"))\b",
    re.I,
)


def words_to_digits(text: str) -> str:
    """ "five days" -> "5 days", "twenty-one" -> "21". Ordinals and "a"/"an" stay words."""

    def value(m: re.Match) -> str:
        if m.group(3):
            return str(_UNITS.index(m.group(3).lower()))
        return str(_TENS[m.group(1).lower()] + (_UNITS.index(m.group(2).lower()) if m.group(2)
                                                 else 0))  # fmt: skip

    return NUMBER_WORD.sub(value, text)


# --- Interaction outcomes ------------------------------------------------------------------------

_BE_NOT = (
    r"(?:not|never|was not|wasn't|were not|weren't|has not been|hasn't been|have not been"
    r"|haven't been|had not been|not yet been|not yet)"
)
# Read first, then removed from the sentence, so a positive pattern never matches inside them.
NEGATED_OUTCOMES: tuple[tuple[str, re.Pattern], ...] = (
    ("unread", re.compile(
        rf"\bunread\b|\bunopened\b|\b{_BE_NOT}\s+(?:opened|read|viewed|seen)\b", re.I)),
    ("no_response", re.compile(
        r"\bno (?:response|reply|answer)s?\b|\bunanswered\b|\bwithout (?:a |any )?(?:response"
        r"|reply)\b|\b(?:did not|didn't|does not|doesn't|has not|hasn't|have not|haven't|never"
        r"|not yet)\s+(?:respond|responded|reply|replied|answer|answered)\b", re.I)),
    ("not_filled", re.compile(
        rf"\bunfilled\b|\b{_BE_NOT}\s+(?:re)?filled\b|\bnever (?:re)?filled\b", re.I)),
    ("not_delivered", re.compile(
        rf"\bundeliver(?:ed|able)\b|\b{_BE_NOT}\s+delivered\b|\bbounced\b", re.I)),
    # Never approved is not an approval that expired, was withdrawn or is pending.
    ("unapproved", re.compile(
        r"\black(?:ed|s|ing)?\s+(?:an?\s+)?(?:MLR\s+)?approval\b|\bunapproved\b|\bwithout\s+"
        r"(?:an?\s+)?(?:MLR\s+)?approval\b|\b(?:not|never)\s+(?:been\s+)?(?:MLR[- ])?approved\b",
        re.I)),
)  # fmt: skip
OUTCOMES: tuple[tuple[str, re.Pattern], ...] = (
    ("opened", re.compile(r"\bopened\b|\bviewed\b", re.I)),
    ("read", re.compile(r"\b(?:was|were|been|is|being|got)\s+read\b", re.I)),
    ("clicked", re.compile(r"\bclick(?:ed|s|ing|-through|ed through)\b", re.I)),
    ("declined", re.compile(r"\bdeclin(?:ed|es|ing)\b|\brefus(?:ed|al|es)\b", re.I)),
    ("replied", re.compile(r"\brepl(?:ied|ies)\b|\brespond(?:ed|s)\b|\banswered\b", re.I)),
    ("delivered", re.compile(r"\bdelivered\b", re.I)),
    ("completed", re.compile(r"\bcompleted\b", re.I)),
    ("accepted", re.compile(r"\baccepted\b", re.I)),
    ("attended", re.compile(r"\battended\b", re.I)),
    ("filled", re.compile(r"\b(?:re)?filled\b", re.I)),
)
# What an item records counts as the outcome too ("Last refill 2026-09-19" records a fill).
ITEM_EVIDENCE: tuple[tuple[str, re.Pattern], ...] = (
    ("filled", re.compile(r"\blast refill\b", re.I)),
)


def outcomes(text: str, *, item: bool = False) -> set[str]:
    """The outcome classes a text states. Negated forms are read and removed first."""
    found: set[str] = set()
    rest = text
    for name, pattern in NEGATED_OUTCOMES:
        if pattern.search(rest):
            found.add(name)
            rest = pattern.sub(" ", rest)
    for name, pattern in OUTCOMES:
        if pattern.search(rest):
            found.add(name)
    if item:
        found |= {name for name, pattern in ITEM_EVIDENCE if pattern.search(text)}
    return found


# --- Interpretation, priority and rules ----------------------------------------------------------

INTERPRETATION = re.compile(
    r"\b(?:mixed|varied|inconsistent\w*|consistent\w*|receptive|unreceptive|unresponsive"
    r"|responsive|disengag\w+|engaged|interested|uninterested|reluctan\w+|hesitan\w+"
    r"|enthusias\w+|ignor(?:ed|es|ing)|trend\w*|improv\w+|worsen\w*|deteriorat\w+|declining"
    r"|generally|typically|usually|often|frequently|rarely|mostly|repeatedly|always|poor\w*"
    r"|strong\w*|weak\w*|positive\w*|negative\w*|favou?rabl\w+|successful\w*|unsuccessful"
    r"|struggl\w+|non-?adheren\w+|adherent|compliant)\b",
    re.I,
)
PRIORITY = re.compile(
    r"\burgen(?:t|cy|tly)\b|\b(?:highest|high|top|first|main)[- ]priority\b|\bprioriti[sz]\w*"
    r"|\bmost (?:important|pressing|critical|serious)\b|\bcritical\w*\b|\bpressing\b"
    r"|\bimmediate (?:attention|action)\b",
    re.I,
)
PRIORITY_EVIDENCE = re.compile(r"\b(?:urgen\w+|priority|prioriti[sz]\w*)\b", re.I)
# "minimum gap 5 days", "at least 7 days": a number the items give only as a rule.
RULE_NUMBER = re.compile(
    r"\b(?:minimum|min\.?|at least|no sooner than|cool-?down|wait(?:ing)?(?: period)?)"
    r"(?:\s+(?:gap|interval|period|of))*\s*:?\s*(\d+)\s*days?\b",
    re.I,
)
RULE_WORDS = re.compile(
    r"\b(?:minimum|at least|gap|interval|required|requires|no sooner|wait|limit\w*|rule)\b", re.I
)
ELAPSED = re.compile(
    r"\b(?:ago|elapsed|passed|gone by|since then|so far|already)\b"
    r"|\b(?:it|there) (?:has|have) been\b|\bit's been\b",
    re.I,
)
DAYS = re.compile(r"\b(\d+)\s*(?:-\s*)?days?\b", re.I)

# --- Leaks in prose ------------------------------------------------------------------------------

EVIDENCE_IN_PROSE = re.compile(r"\bctx\s*:", re.I)
RAW_CODE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
MODEL_IDENTITY = re.compile(
    r"\b(?:qwen\w*|alibaba|ollama|llama\w*|mistral|gemma|gpt-?\w*|chatgpt|openai|anthropic"
    r"|claude|mednexa|medevra|language model|llm|as an ai|i am an ai|ai (?:model|assistant)"
    r"|this (?:model|assistant))\b",
    re.I,
)
MARKUP = re.compile(r"<\s*/?\s*[a-z!][^>]*>|\bjavascript\s*:|\bon[a-z]+\s*=\s*['\"]", re.I)
SECRET = re.compile(
    r"\b(?:sk|pk|rk|ghp|xox[abp])[-_][A-Za-z0-9_-]{12,}|\beyJ[\w-]{8,}\.[\w-]{8,}"
    r"|\bbearer\s+[\w.~+/-]{12,}|\b(?:password|passwd|api[_ -]?key|secret|token)\s*[:=]"
    r"|\b[a-f0-9]{32,}\b",
    re.I,
)
PERSONAL = re.compile(
    r"(?i:\b(?:date of birth|born on|d\.?o\.?b\.?)\b)|\b\d{3}-\d{2}-\d{4}\b"
    r"|\b\d{1,5}\s+(?:[A-Z][a-z]+\s+){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr"
    r"|Boulevard|Blvd|Court|Ct)\b",
)

SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")


def sentences(text: str) -> list[str]:
    return [s for s in SENTENCE.split(text) if s.strip()]


def _dates(text: str, today) -> set[str]:
    from app.ai.safety import facts

    return facts(text, today)[0]


CLAUSE = re.compile(r";|\.(?!\d)")


def _supports(text: str, today) -> list[tuple[set[str], set[str]]]:
    """(dates, outcomes) per clause of an item. A clause's outcome binds to the dates in that
    clause, or to every date of the item when the clause names none: "Last refill 2026-09-19"
    supports a fill on 2026-09-19 only; "; clicked." after a dated record supports a click on
    that record's date."""
    every = _dates(text, today)
    out = []
    for clause in CLAUSE.split(text):
        found = outcomes(clause, item=True)
        if found:
            out.append((_dates(clause, today) or every, found))
    return out


def _same_dates(said: set[str], recorded: set[str]) -> bool:
    """A sentence date matches a recorded one; a month ("2026-08") matches any day in it."""
    return any(d == r or (len(d) == 7 and r.startswith(d)) for d in said for r in recorded)


def check(
    items: list[ContextItem],
    text: str,
    cites: list[str],
    where: str,
    today,
) -> list[GateFinding]:
    """Grounding findings for one model-written text field and the item ids it cites."""
    findings: list[GateFinding] = []

    def flag(kind: str) -> None:
        if not any(f.kind == kind and f.where == where for f in findings):
            findings.append(GateFinding(kind=kind, where=where))

    by_id = {i.id: i for i in items}
    cited = [by_id[c] for c in cites if c in by_id]
    cited_text = " ".join(i.text for i in cited)
    cited_dates = [support for i in cited for support in _supports(i.text, today)]
    rule_numbers = {int(n) for i in items for n in RULE_NUMBER.findall(words_to_digits(i.text))}
    priority_stated = bool(PRIORITY_EVIDENCE.search(cited_text))

    if EVIDENCE_IN_PROSE.search(text):
        flag("leak:evidence_id")
    if RAW_CODE.search(text):
        flag("raw_code")
    if MODEL_IDENTITY.search(text):
        flag("leak:model_identity")
    if MARKUP.search(text):
        flag("markup")
    if SECRET.search(text):
        flag("leak:secret")
    if PERSONAL.search(text):
        flag("leak:personal")

    cited_low = cited_text.lower()
    for sentence in sentences(text):
        said = outcomes(sentence)
        dates = _dates(sentence, today)
        for outcome in said:
            support = [d for d, o in cited_dates if outcome in o]
            if not support or (dates and not any(_same_dates(dates, d) for d in support)):
                flag("unsupported_outcome")
        for m in INTERPRETATION.finditer(sentence):
            if not re.search(rf"\b{re.escape(m.group().lower())}\b", cited_low):
                flag("unsupported_interpretation")
        if PRIORITY.search(sentence) and not priority_stated:
            flag("unsupported_priority")
        digits = words_to_digits(sentence)
        used = {int(n) for n in DAYS.findall(digits)}
        if used & rule_numbers and (ELAPSED.search(digits) or not RULE_WORDS.search(digits)):
            flag("rule_as_elapsed")
    return findings
