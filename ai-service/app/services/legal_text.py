"""Shared parsing helpers for legal document text."""

from __future__ import annotations

import re
import json
from functools import lru_cache
from pathlib import Path

INDIC_DIGIT_TRANSLATION = str.maketrans("०१२३४५६७८९૦૧૨૩૪૫૬૭૮૯", "01234567890123456789")

_LEXICAL_TERM = re.compile(r"[a-z]{3,}|[\u0900-\u097f\u0a80-\u0aff]+")


def lexical_terms(text: str) -> list[str]:
    """Index words with Indic combining marks and normalize them the same way at query time."""
    return list(dict.fromkeys(_LEXICAL_TERM.findall(text.casefold())))


_SMALL_NUMBERS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5,
    "छह": 6, "सात": 7, "आठ": 8, "नौ": 9, "दस": 10,
    "ग्यारह": 11, "बारह": 12, "तेरह": 13, "चौदह": 14, "पंद्रह": 15,
    "चौबीस": 24, "छत्तीस": 36,
    "એક": 1, "બે": 2, "ત્રણ": 3, "ચાર": 4, "પાંચ": 5, "છ": 6,
    "સાત": 7, "આઠ": 8, "નવ": 9, "દસ": 10, "અગિયાર": 11, "બાર": 12,
    "તેર": 13, "ચૌદ": 14, "પંદર": 15, "છત્રીસ": 36,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "बीस": 20, "तीस": 30, "चालीस": 40, "पचास": 50, "साठ": 60,
    "सत्तर": 70, "अस्सी": 80, "नब्बे": 90,
    "વીસ": 20, "ત્રીસ": 30, "ચાલીસ": 40, "પચાસ": 50, "સાઠ": 60,
    "સિત્તેર": 70, "એંસી": 80, "નેવું": 90,
}
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000,
           "crore": 10_000_000, "crores": 10_000_000,
           "लाख": 100_000, "करोड़": 10_000_000, "લાખ": 100_000, "કરોડ": 10_000_000}


def words_to_number(phrase: str) -> int | None:
    """Convert English cardinal number words, including Indian scales, to an int."""
    words = re.findall(r"[a-z]+|[\u0900-\u097f\u0a80-\u0aff]+", phrase.casefold().replace("-", " "))
    if not words:
        return None
    total = current = 0
    saw_number = False
    for word in words:
        if word == "and":
            continue
        if word in _SMALL_NUMBERS:
            current += _SMALL_NUMBERS[word]
            saw_number = True
        elif word in _TENS:
            current += _TENS[word]
            saw_number = True
        elif word == "hundred":
            current = max(current, 1) * 100
            saw_number = True
        elif word in _SCALES:
            scale = _SCALES[word]
            if scale == 100:
                current = max(current, 1) * scale
            else:
                total += max(current, 1) * scale
                current = 0
            saw_number = True
        else:
            return None
    return total + current if saw_number else None


def parse_number_phrase(phrase: str) -> int | float | None:
    """Parse digits, number words, or multiplier notation such as twice (2x)."""
    text = (phrase or "").translate(INDIC_DIGIT_TRANSLATION).strip().casefold()
    parenthetical = re.search(r"\(\s*([\d,]+(?:\.\d+)?)\s*x?\s*\)", text)
    if parenthetical:
        value = parenthetical.group(1).replace(",", "")
        return float(value) if "." in value else int(value)
    numeric = re.search(r"(?<!\w)[₹]?[\s]*([\d,]+(?:\.\d+)?)(?!\w)", text)
    if numeric:
        value = numeric.group(1).replace(",", "")
        return float(value) if "." in value else int(value)
    if re.search(r"\btwice\b", text):
        return 2
    if re.search(r"\bthrice\b", text):
        return 3
    return words_to_number(text)


def parse_currency_amount(text: str) -> tuple[str | None, int | float | None]:
    """Parse a currency amount with Indian digit grouping or lakh/crore words."""
    source = text or ""
    explicit = re.match(r"(?i)^(USD|EUR|GBP)\b\s*", source)
    if explicit:
        return explicit[1].upper(), parse_number_phrase(source[explicit.end():])
    currency_match = re.search(r"(?i)(₹|INR|Rs\.?|rupees?|रु\.?(?![\u0900-\u097f])|રૂ\.?(?![\u0a80-\u0aff]))", source)
    if currency_match:
        currency = "INR"
        amount_text = source[currency_match.end():].strip()
    else:
        suffix_match = re.search(r"(?i)(रुपया|रुपये|रुपए|રૂપિયા|રૂપિયાની?ે?|rupees?)\s*$", source)
        if not suffix_match:
            return None, None
        currency = "INR"
        amount_text = source[:suffix_match.start()].strip()
    scaled = re.fullmatch(r"([\d,.]+)\s*(lakh|lakhs|crore|crores|लाख|करोड़|લાખ|કરોડ)", amount_text.casefold())
    if scaled:
        value = parse_number_phrase(scaled[1])
        return currency, value * _SCALES[scaled[2]] if value is not None else None
    return currency, parse_number_phrase(amount_text)


_ENGLISH_NUMBER_WORD = r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?(?:\s+(?:and\s+)?(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh|lakhs|crore|crores))*"
_INDIC_NUMBER_WORD = r"(?:एक|दो|तीन|चार|पांच|पाँच|छह|सात|आठ|नौ|दस|ग्यारह|बारह|तेरह|चौदह|पंद्रह|चौबीस|छत्तीस|बीस|तीस|चालीस|पचास|साठ|सत्तर|अस्सी|नब्बे|એક|બે|ત્રણ|ચાર|પાંચ|છ|સાત|આઠ|નવ|દસ|અગિયાર|બાર|તેર|ચૌદ|પંદર|છત્રીસ|વીસ|ત્રીસ|ચાલીસ|પચાસ|સાઠ|સિત્તેર|એંસી|નેવું)"
_NUMBER_WORD = rf"(?:{_ENGLISH_NUMBER_WORD}|{_INDIC_NUMBER_WORD})"
_DURATION_UNITS = r"(?:calendar\s+days?|business\s+days?|hours?|days?|weeks?|months?|years?|घंटे|घंटों|दिन|दिनों|सप्ताह|महीने|महीनों|वर्ष|साल|કલાક|કલાકો|દિવસ|અઠવાડિયા|મહિના|માસ|વર્ષ)"
_DURATION_RE = re.compile(
    rf"(?<!\w)(?P<number>\d[\d,]*|{_NUMBER_WORD})(?:\s*\((?P<parenthetical>\d[\d,]*)\))?\s*"
    rf"(?P<unit>{_DURATION_UNITS})(?:(?:માં|ની|નો|નું|થી)(?!\w)|(?!\w))",
    re.IGNORECASE,
)
DURATION_PATTERN = _DURATION_RE


def parse_duration(text: str) -> tuple[str | None, str | None]:
    """Return the full duration number and unit; parenthesized digits take precedence."""
    match = _DURATION_RE.search(text or "")
    if not match:
        return None, None
    raw_number = match.group("parenthetical") or match.group("number")
    digits = re.sub(r"[,]", "", raw_number)
    number = str(int(digits)) if digits.isdigit() else words_to_number(raw_number)
    unit = re.sub(r"\s+", " ", match.group("unit")).casefold()
    unit_map = {
        "घंटे": "hours", "घंटों": "hours", "दिन": "days", "दिनों": "days",
        "सप्ताह": "weeks", "महीने": "months", "महीनों": "months", "वर्ष": "years", "साल": "years",
        "કલાક": "hours", "કલાકો": "hours", "દિવસ": "days", "અઠવાડિયા": "weeks",
        "મહિના": "months", "માસ": "months", "વર્ષ": "years",
    }
    return (str(number) if number is not None else None, unit_map.get(unit, unit))


_ABBREVIATIONS = re.compile(
    r"(?i)(?<!\w)(?:mr|mrs|ms|dr|no|rs|pvt|ltd|co|sec|art|viz|i\.e|e\.g)\."
)


def split_legal_sentences(text: str) -> list[str]:
    """Split prose at sentence ends or numbered sub-clauses without breaking abbreviations or numbers."""
    protected = _ABBREVIATIONS.sub(lambda m: m.group(0)[:-1] + "<DOT>", text or "")
    protected = re.sub(r"(?m)(?<=\n)(\s*\d{1,3})\.(?=\s)", r"\1<DOT>", protected)
    protected = re.sub(r"(?m)(?<=\n)(\s*\d{1,3}(?:\.\d+)+)\.(?=\s)", r"\1<DOT>", protected)
    protected = re.sub(r"\b(\d{1,3})\.(?=\d)", r"\1<DOT>", protected)
    sentences = re.split(
        r"(?<=[.!?।॥])\s+(?=[A-Z\u0900-\u097f\u0a80-\u0aff]|\d{1,3}(?:<DOT>\d+)+(?:\([a-z\d]+\))?\s+\S)"
        r"|\n(?=\s*[1-9]\d?(?:<DOT>\d+)+(?:\([a-z\d]+\))?[ \t]+[A-Za-z\u0900-\u097f\u0a80-\u0aff])"
        r"|\n{2,}",
        protected,
    )
    return [re.sub(r"<DOT>", ".", sentence).strip() for sentence in sentences if sentence.strip()]


@lru_cache(maxsize=1)
def legal_terminology():
    path = Path(__file__).resolve().parents[1] / "config" / "legal_terminology.json"
    return json.loads(path.read_text(encoding="utf-8"))
