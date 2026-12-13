"""Script-aware detection. Only statistical scores from langdetect are reported."""
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass

import ftfy
from langdetect import DetectorFactory, LangDetectException, detect_langs

DetectorFactory.seed = 42
SUPPORTED_LANGUAGES = {"en": "English", "hi": "Hindi", "gu": "Gujarati"}
_SCRIPT = {
    "Devanagari": re.compile(r"[\u0900-\u097f]+"),
    "Gujarati": re.compile(r"[\u0a80-\u0aff]+"),
}
_ROMANIZED = {
    "hi": {"bhugtan", "kitne", "kab", "kaise", "kya", "karna", "hoga", "kitna", "chahiye", "dinon"},
    "gu": {"chukavani", "chukavni", "ketla", "ketli", "ketlu", "kyare", "karvani", "karvu", "padse",
           "divas", "shu", "chhe", "kevi", "jokham"},
}
_SHORT_ENGLISH = {"payment", "notice", "liability", "agreement", "termination", "confidentiality",
                  "arbitration", "summary", "rent", "who", "where", "what", "when", "how", "risk"}


@dataclass(frozen=True)
class LanguageDetectionResult:
    detected_language: str
    detected_languages: list[str]
    detection_status: str
    script: str
    confidence: float | None = None

    @property
    def language_name(self):
        return SUPPORTED_LANGUAGES.get(self.detected_language, "Unknown" if self.detected_language == "unknown"
                                       else self.detected_language.upper())

    @property
    def is_supported(self):
        return self.detected_language in SUPPORTED_LANGUAGES

    def to_dict(self):
        return asdict(self) | {"primary_language": self.detected_language,
                               "is_mixed_language": len(self.detected_languages) > 1}


def prepare_text_for_pipeline(text: str, language_code: str = "en") -> str:
    text = unicodedata.normalize("NFC", ftfy.fix_text(text))
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()


def _profile(text):
    try:
        result = detect_langs(text[:2400])[0]
        return result.lang, round(result.prob, 4)
    except (LangDetectException, IndexError):
        return "unknown", None


def detect_language(text: str, *, override: str | None = None) -> LanguageDetectionResult:
    text = prepare_text_for_pipeline(text or "")
    counts: Counter = Counter()
    scripts = Counter()
    latin_words = []
    other_letters = []
    devanagari = []
    for word in text.split():
        letters = [char for char in word if char.isalpha()]
        if len(letters) < 2:
            continue
        latin = sum("LATIN" in unicodedata.name(char, "") for char in letters)
        if latin == len(letters):
            latin_words.append(word)
        elif sum(bool(_SCRIPT["Gujarati"].fullmatch(char)) for char in letters) >= len(letters) / 2:
            counts["gu"] += len(letters)
            scripts["Gujarati"] += len(letters)
        elif sum(bool(_SCRIPT["Devanagari"].fullmatch(char)) for char in letters) >= len(letters) / 2:
            devanagari.append(word)
            scripts["Devanagari"] += len(letters)
        else:
            other_letters.append(word)
    confidence = {}
    if devanagari:
        code, score = _profile(" ".join(devanagari))
        if code in {"hi", "mr", "ne"} and len(devanagari) >= 3:
            counts[code] += scripts["Devanagari"]
            confidence[code] = score
        elif re.search(r"भुगतान|सूचना|किरायेदार|कर्मचारी|नियोक्ता|जिम्मेदारी|गोपनीयता", " ".join(devanagari)):
            counts["hi"] += scripts["Devanagari"]
    if latin_words:
        words = set(re.findall(r"[a-z]+", " ".join(latin_words).lower()))
        romanized = [(len(words & cues), lang) for lang, cues in _ROMANIZED.items()]
        romanized.sort(reverse=True)
        code, score = "unknown", None
        if romanized[0][0] >= 2 and romanized[0][0] > romanized[1][0]:
            code = romanized[0][1]
        elif len(latin_words) >= 3 and sum(map(len, latin_words)) >= 12:
            code, score = _profile(" ".join(latin_words))
        if code == "unknown" and words & _SHORT_ENGLISH:
            code = "en"
        if code != "unknown":
            counts[code] += sum(map(len, latin_words))
            confidence[code] = score
            scripts["Latin"] += sum(map(len, latin_words))
    if other_letters:
        code, score = _profile(" ".join(other_letters))
        if code not in SUPPORTED_LANGUAGES and code != "unknown":
            counts[code] += sum(map(len, other_letters))
            confidence[code] = score
    languages = [code for code, _ in counts.most_common()]
    primary = languages[0] if languages else "unknown"
    script = scripts.most_common(1)[0][0] if scripts else "Unknown"
    if override in SUPPORTED_LANGUAGES:
        return LanguageDetectionResult(override, list(dict.fromkeys([override, *languages])), "overridden", script)
    status = "detected" if primary in SUPPORTED_LANGUAGES else "unknown" if primary == "unknown" else "unsupported"
    return LanguageDetectionResult(primary, languages, status, script, confidence.get(primary))


def response_language_matches(text: str, expected: str) -> bool:
    """Validate narrative text using script shape and language evidence."""
    text = re.sub(r"(?i)https?://\S+|\b[A-Z0-9]+(?:[-_/][A-Z0-9]+)+\b", "", text)
    script_counts = Counter()
    for char in text:
        if char.isalpha():
            name = unicodedata.name(char, "")
            match = next((code for code, script in (("gu", "GUJARATI"), ("hi", "DEVANAGARI"),
                                                     ("en", "LATIN")) if script in name), "other")
            script_counts[match] += 1
    letters = sum(script_counts.values())
    if not letters:
        return False
    language = detect_language(text).detected_language
    if expected == "en":
        return script_counts["en"] >= 0.6 * letters and language in {"en", "unknown"}
    if expected == "hi" and language in {"mr", "ne"}:
        return False
    return script_counts[expected] >= 0.35 * letters and script_counts[expected] >= 4
