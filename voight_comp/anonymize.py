"""Find names, companies, places, emails, phone numbers and the like, and swap them for tokens.

Runs fully on your machine. Nothing here calls a model API. A transcript only reaches a model
after you approve its review screen, and `leak_check` runs again right before every call.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

REGEXES: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("URL", re.compile(r"\b(?:https?://|www\.)[^\s)>\]]+", re.I)),
    ("PHONE", re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\d)")),
    ("PHONE", re.compile(r"(?<!\w)\+\d{2,3}[\s.-]?\d{2,4}[\s.-]?\d{3,4}[\s.-]?\d{3,4}(?!\d)")),
    ("ID", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    (
        "ADDRESS",
        re.compile(
            r"\b\d{1,5}\s+(?:[NSEW]\.?\s+)?(?:[A-Z][a-z]+\s){1,3}"
            r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Place|Pl|Pike)\b\.?"
        ),
    ),
]

NER_LABELS = {"PERSON": "PERSON", "ORG": "COMPANY", "GPE": "PLACE", "LOC": "PLACE", "FAC": "PLACE"}

# Speaker labels that are roles, not names.
ROLE_SPEAKERS = {
    "interviewer", "moderator", "researcher", "facilitator", "host", "co-host", "cohost", "guest",
    "participant", "respondent", "user", "customer", "speaker", "narrator", "unknown", "q", "a",
}
ROLE_PATTERN = re.compile(
    r"^(?:p|r|q|a|participant|speaker|user|guest|host|co-host|interviewer|moderator|researcher|recruiter|candidate|"
    r"respondent|customer|hiring manager|manager|panelist|caller|agent|rep|interviewee)\s*(?:\d+|[a-z])?$", re.I)

# Words spaCy sometimes tags as names but that are not identifying.
NEVER_ENTITY = {
    "i", "yeah", "okay", "ok", "um", "uh", "so", "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday", "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "today", "tomorrow", "yesterday", "ai", "llm",
}

# Words that land before a colon at the start of a line but are never a speaker's name ("Exactly: ...",
# "Source: ..."). Kept to words that aren't also first names, so a real "Will:" or "Rose:" is still hidden.
NOT_SPEAKER = set("""
yeah yes yep no nope okay ok right exactly well really like also say so and but or because then now oh um uh
sure absolutely totally honestly actually basically literally anyway again first second third next finally
note notes source sources transcript question answer summary update edit example warning tip step answer
the a an this that these those it its i we you they he she my our your their here there what why how when where
who which yes thanks thank please look listen see wait hey hi hello good great cool awesome perfect correct true
""".split())

# Ordinary words that the name finder sometimes takes for a person ("Quite", "It’s"). Like NOT_SPEAKER, this
# leaves out words that are also first names (Will, May, Rose, Mark, Grace, Hope), so those are still hidden.
COMMON_WORDS = NOT_SPEAKER | set("""
quite very just maybe probably definitely certainly still even though however anyway lot lots kind sort
much many more most less least some any every each all both none nothing something everything anything
thing things stuff way ways time times year years day days people person someone everyone anyone nobody
not never always often sometimes usually already almost enough too only just simply clearly obviously
agreed interesting amazing wow huh hmm mhm mm ah aha nice fine fair true false indeed certainly course
""".split())
CONTRACTION = re.compile(r"^([a-z]+)('s|'re|'ve|'ll|'d|'m)$")


def _straight(s: str) -> str:
    return s.replace("\u2019", "'").replace("\u2018", "'")


def looks_common(word: str) -> bool:
    """True for a single ordinary English word or contraction ("Quite", "It’s"), which is almost never a name."""
    key = _straight(word).strip().strip(".,;:!?\"()[]").lower()
    if " " in key:
        return False
    if key in COMMON_WORDS or key.endswith("n't"):
        return True
    m = CONTRACTION.match(key)  # "it's", "we're"; but not "Dana's", whose stem is a name
    return bool(m) and m.group(1) in COMMON_WORDS


SPEAKER_LINE = re.compile(r"^\s*([A-Z][\w .'\-]{0,40}?):\s", re.M)


@dataclass
class Entity:
    original: str
    label: str
    detector: str
    token: str = ""
    count: int = 0
    enabled: bool = True
    aliases: list[str] = field(default_factory=list)


@lru_cache(maxsize=1)
def _nlp():
    try:
        import spacy

        return spacy.load("en_core_web_sm", exclude=["parser", "lemmatizer", "attribute_ruler", "tagger", "senter"])
    except Exception:  # model not installed: regex and speaker labels still work
        return None


def ner_available() -> bool:
    return _nlp() is not None


def _kept(key: str, keep_set: set[str]) -> bool:
    """True if this word is a glossary or never-hide term, or a word inside one ("SKU" in "SKU sheet")."""
    if key in keep_set:
        return True
    return any(re.search(rf"(?<!\w){re.escape(key)}(?!\w)", k) for k in keep_set)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip()).lower()


def _clean(s: str) -> str:
    s = s.strip().strip(".,;:!?\"'()[]")
    s = re.sub(r"'s$", "", s)
    return s.strip()


def detect(text: str, keep: list[str] | None = None, redact: list[tuple[str, str]] | None = None) -> list[Entity]:
    """Return what should be hidden. `keep` = glossary and never-hide words. `redact` = (term, label) to always hide."""
    keep_set = {_norm(k) for k in (keep or []) if k.strip()}
    found: dict[str, Entity] = {}

    def add(original: str, label: str, detector: str) -> None:
        original = original.strip() if detector == "regex" else _clean(original)
        if detector in ("ner", "speaker"):  # "Matt Alder Quite" -> "Matt Alder", "It’s Tracy" -> "Tracy"
            words = original.split()
            while len(words) > 1 and looks_common(words[-1]):
                words.pop()
            while len(words) > 1 and looks_common(words[0]):
                words.pop(0)
            original = " ".join(words)
        key = _norm(original)
        if len(key) < 2 or key in NEVER_ENTITY or _kept(key, keep_set):
            return
        if detector in ("ner", "speaker") and (not any(c.isupper() for c in original) or looks_common(original)):
            return
        if key not in found:
            found[key] = Entity(original=original, label=label, detector=detector)

    for term, label in redact or []:
        add(term, label or "OTHER", "custom")
    for label, pattern in REGEXES:
        for m in pattern.finditer(text):
            add(m.group(0).rstrip(".,"), label, "regex")
    for m in SPEAKER_LINE.finditer(text):
        name = m.group(1).strip()
        if name.lower() in ROLE_SPEAKERS or ROLE_PATTERN.match(name) or name.lower() in NOT_SPEAKER:
            continue
        add(name, "PERSON", "speaker")
    nlp = _nlp()
    if nlp is not None:
        nlp.max_length = max(nlp.max_length, len(text) + 1000)
        for ent in nlp(text).ents:
            label = NER_LABELS.get(ent.label_)
            if label:
                add(ent.text, label, "ner")

    # First and last names on their own ("Maria" after "Maria Lopez") get the same token.
    for ent in list(found.values()):
        if ent.label != "PERSON" or " " not in ent.original:
            continue
        for part in ent.original.split():
            part = _clean(part)
            key = _norm(part)
            if (len(part) < 3 or not part[0].isupper() or key in NEVER_ENTITY or _kept(key, keep_set)
                    or looks_common(part)):
                continue
            other = found.get(key)
            if other is not None and other.label == "PERSON" and " " not in other.original:
                del found[key]  # a lone "Dave" found on its own merges into "Dave Chen"
            if key not in found and part not in ent.aliases:
                ent.aliases.append(part)

    entities = sorted(found.values(), key=lambda e: _first_index(text, e))
    numbers: dict[str, int] = {}
    for ent in entities:
        numbers[ent.label] = numbers.get(ent.label, 0) + 1
        ent.token = f"[{ent.label}_{numbers[ent.label]}]"
        ent.count = 1
    return [e for e in entities if _first_index(text, e) < len(text)]


def _first_index(text: str, ent: Entity) -> int:
    m = _pattern_for(ent.original, ent.label).search(text)
    return m.start() if m else len(text)


CASE_INSENSITIVE = {"PERSON", "COMPANY", "PLACE", "OTHER"}


def _alternative(original: str, label: str) -> str:
    body = re.escape(original).replace(r"\ ", r"\s+")
    body = rf"(?<!\w){body}(?!\w)" if original[:1].isalnum() and original[-1:].isalnum() else body
    return f"(?i:{body})" if label in CASE_INSENSITIVE else body


def _pattern_for(original: str, label: str) -> re.Pattern[str]:
    return re.compile(_alternative(original, label))


def apply(text: str, redactions: list[dict]) -> str:
    """redactions: dicts with original, token, label, enabled. Longest first, in a single pass,
    so a token is never re-redacted and "Maria Lopez" wins over "Maria"."""
    items = [r for r in redactions if r.get("enabled", 1)]
    if not items:
        return text
    items.sort(key=lambda r: -len(r["original"]))
    lookup: list[tuple[re.Pattern[str], str]] = [(_pattern_for(r["original"], r["label"]), r["token"]) for r in items]
    combined = re.compile("|".join(f"({_alternative(r['original'], r['label'])})" for r in items))

    def swap(m: re.Match[str]) -> str:
        for i, group in enumerate(m.groups()):
            if group is not None:
                return lookup[i][1]
        return m.group(0)

    return combined.sub(swap, text)


def to_rows(entities: list[Entity], text: str) -> list[dict]:
    """One row per word to hide; first and last names become their own rows with the same token."""
    rows = []
    for e in entities:
        rows.append({"original": e.original, "label": e.label, "token": e.token, "detector": e.detector,
                     "count": 0, "enabled": 1})
        for alias in e.aliases:
            rows.append({"original": alias, "label": e.label, "token": e.token, "detector": "alias",
                         "count": 0, "enabled": 1})
    counts = match_counts(text, rows)
    for i, r in enumerate(rows):
        r["count"] = counts[i]
    return [r for r in rows if r["count"] > 0 or r["detector"] == "custom"]


def match_counts(text: str, redactions: list[dict]) -> list[int]:
    """How many times each row is actually replaced (longest match wins, same as apply)."""
    counts = [0] * len(redactions)
    if not redactions:
        return counts
    order = sorted(range(len(redactions)), key=lambda i: -len(redactions[i]["original"]))
    combined = re.compile("|".join(f"({_alternative(redactions[i]['original'], redactions[i]['label'])})" for i in order))
    for m in combined.finditer(text):
        for g, value in enumerate(m.groups()):
            if value is not None:
                counts[order[g]] += 1
                break
    return counts


def anonymize(text: str, keep: list[str] | None = None, redact: list[tuple[str, str]] | None = None) -> tuple[str, list[dict]]:
    rows = to_rows(detect(text, keep, redact), text)
    return apply(text, rows), rows


def leak_check(payload: str, redactions: list[dict]) -> list[str]:
    """Return any hidden word that still appears in text about to be sent to a model."""
    leaks = []
    for r in redactions:
        if r.get("enabled", 1) and len(r["original"]) >= 3 and _pattern_for(r["original"], r["label"]).search(payload):
            leaks.append(r["original"])
    return sorted(set(leaks))
