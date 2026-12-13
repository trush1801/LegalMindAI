"""Conservative deterministic vetoes for comparable facts in original clauses."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from app.services.legal_text import (
    DURATION_PATTERN,
    INDIC_DIGIT_TRANSLATION,
    _NUMBER_WORD,
    parse_duration,
    split_legal_sentences,
    words_to_number,
)

# Use Unicode script ranges around word alternatives to retain Indic vowel marks.
_NUMBER = rf"(?:[+-]?\d[\d,]*(?:\.\d+)?(?:\s+(?:lakh|crore|million|billion|लाख|करोड़|લાખ|કરોડ)s?)?|{_NUMBER_WORD})"
_CURRENCIES = {
    "₹": "INR", "inr": "INR", "rs": "INR", "rs.": "INR", "rupees": "INR", "rupee": "INR",
    "रुपये": "INR", "रुपए": "INR", "रुपया": "INR", "રૂપિયા": "INR", "રૂ.": "INR",
    "usd": "USD", "us$": "USD", "$": "$", "eur": "EUR", "€": "EUR", "gbp": "GBP", "£": "GBP",
    "aed": "AED", "cad": "CAD", "aud": "AUD", "jpy": "JPY", "cny": "CNY", "sgd": "SGD",
}
_CURRENCY = "|".join(re.escape(item) for item in sorted(_CURRENCIES, key=len, reverse=True))
_MONEY = re.compile(
    rf"(?<!\w)(?:(?P<currency>{_CURRENCY})\s*(?P<amount>{_NUMBER})"
    rf"|(?P<suffix_amount>{_NUMBER})\s*(?P<suffix_currency>{_CURRENCY}))(?!\w)"
)
_PERCENT = re.compile(rf"(?<!\w)({_NUMBER})\s*(?:%|percent|per cent|प्रतिशत|ટકા)(?!\w)")
_MONTHS = dict(zip(
    "january february march april may june july august september october november december".split(),
    range(1, 13),
))
_MONTHS.update(dict(zip(
    "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split(), range(1, 13),
)))
_MONTHS.update(dict(zip(
    "જાન્યુઆરી ફેબ્રુઆરી માર્ચ એપ્રિલ મે જૂન જુલાઈ ઓગસ્ટ સપ્ટેમ્બર ઓક્ટોબર નવેમ્બર ડિસેમ્બર".split(),
    range(1, 13),
)))
_MONTH = "|".join(_MONTHS)
_DATE = re.compile(
    rf"(?<!\w)(?:(\d{{4}})-(\d{{2}})-(\d{{2}})|"
    rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\s*,?\s*(\d{{4}})|"
    rf"({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s*(\d{{4}}))(?!\w)"
)
_FEATURES = {
    "frequency": {
        "monthly": r"\b(?:monthly|each month|every month|per month)\b|हर महीन|प्रति माह|દર મહિને|માસિક",
        "weekly": r"\b(?:weekly|each week|every week|per week)\b|साप्ताहिक|દર અઠવાડિયે",
        "daily": r"\b(?:daily|each day|every day|per day)\b|प्रतिदिन|દરરોજ",
        "annually": r"\b(?:annually|yearly|each year|every year|per year)\b|वार्षिक|વાર્ષિક",
        "quarterly": r"\b(?:quarterly|each quarter|every quarter|per quarter)\b|त्रैमासिक|ત્રિમાસિક",
    },
    "modality": {
        "prohibited": (
            r"\b(?:must not|shall not|may not|cannot|prohibited|forbidden|not permitted)\b"
            r"|नहीं (?:कर सकता|करेगा|करना)|મનાઈ|નહીં (?:કરે|કરી શકે|કરવું)"
        ),
        "optional": r"\b(?:may(?!\s+not|\s+\d)|optional|permitted|at its discretion)\b|कर सकता|કરી શકે|વૈકલ્પિક",
        "required": r"\b(?:must|shall|required|mandatory|is due|are due)\b|अनिवार्य|करना होगा|देनी होगी|रखने होंगे|करना आवश्यक|ફરજિયાત|કરવું પડશે|કરવાની રહેશે|આપવી પડશે|આવશ્યક",
    },
    "bound": {
        "minimum": r"\b(?:at least|no less than|minimum(?: of)?)\b|कम से कम|ઓછામાં ઓછ",
        "maximum": r"\b(?:at most|no more than|maximum(?: of)?|up to)\b|अधिकतम|વધુમાં વધુ",
    },
    "sequence": {
        "before": r"\b(?:before|prior to)\b|से पहले|પહેલાં",
        "after": r"\b(?:after|following|subsequent to)\b|के बाद|પછી",
    },
    "inclusion": {"including": r"\binclud(?:es?|ing)\b", "excluding": r"\bexclud(?:es?|ing)\b"},
}
_TOPIC = {
    "payment": r"\b(?:pay(?:s|ing|ments?)?|fees?|rent|invoice|instal[l]?ments?)\b|भुगतान|किराया|ચુકવ|ભાડ",
    "termination": r"\bterminat\w*|\bnotice\b|समाप्ति|समापन|नोटिस|સમાપ્તિ|નોટિસ",
    "interest": r"\binterest\b|ब्याज|વ્યાજ",
    "penalty": r"\bpenalt\w*|\blate charges?\b|जुर्माना|દંડ",
    "effective": r"\beffective\b|\bcommenc\w*|प्रभावी|લાગુ",
    "insurance": r"\binsur(?:ance|ed|er)\b|बीमा|વીમા",
    "renewal": r"\brenew\w*|नवीकरण|નવીકરણ",
    "confidentiality": r"\b(?:disclos\w+|confidential\w*)|गोपनीय|ગોપનીય",
}
_STOP = frozenset(
    "a an and are as be been by for from in is it made of on or per shall the this to was will with "
    "within must may not due requires required payment payments pay pays paid paying days day month years "
    "january february march april may june july august september october november december".split()
)
_SUBCLAUSE = re.compile(
    r";\s*|,\s*(?=(?:and\s+)?(?:the\s+)?(?:payment|termination|notice|rent|interest|penalty)\b)"
    r"|\s+(?=and\s+(?:the\s+)?(?:payment|termination|notice|rent|interest|penalty)\b)",
    re.IGNORECASE,
)
_ROLE = r"(?:tenant|landlord|buyer|seller|borrower|lender|licensee|licensor|customer|supplier|employer|employee)"
_NAME = rf"(?:[A-Z][\w&'-]*(?:[ \t]+[A-Z][\w&'-]*){{0,4}}|(?i:{_ROLE}))"
_ACTOR = re.compile(
    rf"\b(?:[Tt]he )?({_NAME})\s+(?i:(?:(?:must|shall|may|will)\s+)?(?:not\s+)?(?:pay(?:s)?|deliver(?:s)?|provide(?:s)?|notify|disclose))\b"
)
_PAYER_PAIR = re.compile(
    rf"{_ACTOR.pattern}\s+(?:.*?)\b(?i:to)\s+(?:the\s+)?({_NAME})\b"
)
_QUALIFIER = re.compile(
    r"\b(?:unless|except(?: when| if| for)?|provided (?:that|the)|subject to|only if|conditional on|after receipt of)\b"
    r"|जब तक|के अधीन|के बाद|સિવાય|શરતે|પ્રાપ્ત થયા પછી"
)


@dataclass(frozen=True)
class FactConflict:
    field: str
    expected_value: str
    generated_value: str
    source_excerpt: str
    ambiguous: bool = False


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).translate(INDIC_DIGIT_TRANSLATION).casefold().split())


def _number(value: str) -> Decimal | None:
    scales = {"lakh": 100_000, "crore": 10_000_000, "million": 1_000_000, "billion": 1_000_000_000,
              "लाख": 100_000, "करोड़": 10_000_000, "લાખ": 100_000, "કરોડ": 10_000_000}
    digits = re.fullmatch(r"([+-]?\d[\d,]*(?:\.\d+)?)(?:\s+(lakh|crore|million|billion|लाख|करोड़|લાખ|કરોડ)s?)?", value)
    if digits:
        # Distinguish recognized decimal/grouping syntax from decimal commas.
        raw = digits[1]
        if "," in raw and not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d{1,2}(?:,\d{2})*,\d{3}(?:\.\d+)?", raw):
            return None
        return Decimal(raw.replace(",", "")) * scales.get(digits[2], 1)
    parsed = words_to_number(value)
    return Decimal(parsed) if parsed is not None else None


def _dates(text: str) -> set[str]:
    values = set()
    for match in _DATE.finditer(text):
        year, month, day, day_first, month_middle, year_end, month_first, day_middle, year_last = match.groups()
        try:
            values.add(date(
                int(year or year_end or year_last), int(month or _MONTHS[month_middle or month_first]),
                int(day or day_first or day_middle),
            ).isoformat())
        except ValueError:
            continue
    return values


def _facts(text: str) -> dict[str, set[str]]:
    clean = _normalize(text)
    clean = re.sub(r"(દિવસ|મહિના|માસ|વર્ષ|અઠવાડિયા|કલાક)(માં|ની|નો|નું|થી)", r"\1 \2", clean)
    facts: dict[str, set[str]] = {}
    occupied = []
    for match in _MONEY.finditer(clean):
        value = _number(match["amount"] or match["suffix_amount"])
        if value is not None:
            currency = _CURRENCIES[match["currency"] or match["suffix_currency"]]
            facts.setdefault("money", set()).add(f"{currency} {value.normalize():f}")
            occupied.append(match.span())
    for match in _PERCENT.finditer(clean):
        value = _number(match[1])
        if value is not None:
            facts.setdefault("percentage", set()).add(f"{value.normalize():f}%")
            occupied.append(match.span())
    for match in DURATION_PATTERN.finditer(clean):
        try:
            value, unit = parse_duration(match[0])
        except (ValueError, InvalidOperation):
            continue
        if value:
            facts.setdefault("duration", set()).add(f"{value} {unit.removesuffix('s') if value == '1' else unit if unit.endswith('s') else unit + 's'}")
            occupied.append(match.span())
    facts["date"] = _dates(clean)
    occupied.extend(match.span() for match in _DATE.finditer(clean))
    for match in re.finditer(r"(?<![\w.])([+-]?\d[\d,]*(?:\.\d+)?)(?!\w|\.\d)", clean):
        if any(start <= match.start() < end for start, end in occupied):
            continue
        if re.search(r"\b(?:section|clause|page|article)\s*$", clean[:match.start()]):
            continue
        value = _number(match[1].rstrip(","))
        if value is not None:
            facts.setdefault("number", set()).add(f"{value.normalize():f}")
    for feature, alternatives in _FEATURES.items():
        found = {label for label, pattern in alternatives.items() if re.search(pattern, clean)}
        if feature == "modality" and "prohibited" in found:
            # The positive modal verb inside the negation is part of the prohibition.
            found = {"prohibited"}
        if found:
            facts[feature] = found
    actor = _ACTOR.search(text)
    if actor:
        facts["actor"] = {_normalize(actor[1])}
    pair = _PAYER_PAIR.search(text)
    if pair:
        facts["actor_recipient"] = {f"{_normalize(pair[1])} → {_normalize(pair[2])}"}
    return {field: values for field, values in facts.items() if values}


def _context(text: str) -> tuple[set[str], set[str]]:
    text = _normalize(text)
    topics = {label for label, pattern in _TOPIC.items() if re.search(pattern, text)}
    tokens = set(re.findall(r"[a-z]{3,}", text)) - _STOP
    return topics, tokens


def _relevant_clauses(claim: str, source: str) -> list[str]:
    topics, tokens = _context(claim)
    candidates = [
        (clause, *_context(clause))
        for sentence in split_legal_sentences(source)
        for clause in _SUBCLAUSE.split(sentence)
        if clause.strip()
    ]
    if topics:
        matching = [item for item in candidates if topics & item[1]]
        candidates = matching or [item for item in candidates if not item[1]]
    if not candidates:
        return []
    # Prefer shared names and terms within the topic, rather than a number in a different clause.
    best = max(len(tokens & item[2]) for item in candidates)
    if not topics and len(candidates) > 1 and best == 0:
        return []
    return [item[0] for item in candidates if len(tokens & item[2]) == best]


def _specified_dollar_currency(sources: list[str]) -> str | None:
    aliases = {
        re.search(r"\b(?:usd|cad|aud|sgd)\b", match[0])[0].upper()
        for text in sources
        for match in re.finditer(
            r"\$\s*(?:means|denotes|=)\s*(?:usd|cad|aud|sgd)\b"
            r"|\b(?:usd|cad|aud|sgd)\s*\(\s*\$\s*\)", _normalize(text),
        )
    }
    return next(iter(aliases)) if len(aliases) == 1 else None


def validate_facts(claim: str, sources: list[str]) -> FactConflict | None:
    dollar_currency = _specified_dollar_currency(sources)
    generated = _facts(claim)
    clauses = [clause for source in sources for clause in _relevant_clauses(claim, source)]
    observed = [(clause, _facts(clause)) for clause in clauses]
    for field, proposed in generated.items():
        comparable = [(clause, facts[field]) for clause, facts in observed if field in facts]
        if not comparable:
            continue
        expected = set().union(*(facts for _, facts in comparable))
        if field == "money" and dollar_currency:
            expected = {value.replace("$ ", f"{dollar_currency} ", 1) if value.startswith("$ ") else value
                        for value in expected}
            proposed = {value.replace("$ ", f"{dollar_currency} ", 1) if value.startswith("$ ") else value
                        for value in proposed}
        if not proposed <= expected:
            ambiguous = field == "money" and any(
                left.split()[1] == right.split()[1] and "$" in {left.split()[0], right.split()[0]}
                for left in proposed - expected for right in expected
            )
            return FactConflict(
                field, ", ".join(sorted(expected)), ", ".join(sorted(proposed)), comparable[0][0], ambiguous,
            )

    # Identical short formulations with their only material condition deleted.
    normalized_claim = _normalize(claim).strip(".।")
    for clause in clauses:
        marker = _QUALIFIER.search(clause.casefold())
        if marker:
            lead = _normalize(clause[:marker.start()]).rstrip(" ,")
            if lead == normalized_claim:
                return FactConflict("condition", clause, claim, clause)
    return None


# A narrow ambiguity veto for parallel versions of the same clause. More complex
# precedence, incorporation and amendment questions still require semantic review.
_PARALLEL_FACTS = {"duration": DURATION_PATTERN, "money": _MONEY, "date": _DATE, "percentage": _PERCENT}
_PRECEDENCE = re.compile(
    r"\b(?:supersedes?|takes? precedence|shall prevail|is (?:hereby )?(?:amended|replaced))\b"
)


def _clause_fingerprint(text: str, field: str) -> str:
    clean = _normalize(text).strip(" .।")
    clean = re.sub(r"^.*?\b(?:states?|provides?|specifies) that ", "", clean, count=1)
    clean = re.sub(r"^\s*(?:section|clause|schedule)\s+[\w.]+[:.)]\s*", "", clean)
    if field == "duration":
        clean = re.sub(r"^notwithstanding (?:ordinary|standard|usual) (?:invoice|billing) (?:processing )?(?:practices|procedures),\s*", "", clean)
    return _PARALLEL_FACTS[field].sub("<value>", clean)


def find_parallel_conflict(claim: str, originals: list[str]) -> FactConflict | None:
    generated = _facts(claim)
    if any(_PRECEDENCE.search(_normalize(text)) for text in originals):
        return None
    clauses = [part for text in originals for sentence in split_legal_sentences(text)
               for part in _SUBCLAUSE.split(sentence) if part.strip()]
    for field in (field for field in _PARALLEL_FACTS if field in generated):
        fingerprint = _clause_fingerprint(claim, field)
        if "<value>" not in fingerprint:
            continue
        versions = [
            (part, _facts(part).get(field, set())) for part in clauses
            if _clause_fingerprint(part, field) == fingerprint
        ]
        values = set().union(*(facts for _, facts in versions))
        if generated[field] <= values and len(values) > len(generated[field]):
            return FactConflict(
                field, ", ".join(sorted(values)), ", ".join(sorted(generated[field])),
                versions[0][0], ambiguous=True,
            )
    return None
