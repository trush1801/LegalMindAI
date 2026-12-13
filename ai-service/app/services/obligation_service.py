"""Extract and normalize contractual obligations across English, Hindi, and Gujarati while retaining verbatim source evidence."""

from datetime import date, datetime, timezone
from hashlib import sha256
import re

from app.services.evidence_service import is_reliable_source_text

_INDIC_DIGIT_TRANS = str.maketrans("०१२३४५६७८९૦૧૨૩૪૫૬૭૮૯", "01234567890123456789")

_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
    "जनवरी": 1, "फ़रवरी": 2, "फरवरी": 2, "मार्च": 3, "अप्रैल": 4, "मई": 5,
    "जून": 6, "जुलाई": 7, "अगस्त": 8, "सितंबर": 9, "अक्टूबर": 10, "नवंबर": 11, "दिसंबर": 12,
    "જાન્યુઆરી": 1, "ફેબ્રુઆરી": 2, "માર્ચ": 3, "એપ્રિલ": 4, "મે": 5,
    "જૂન": 6, "જુલાઈ": 7, "ઓગસ્ટ": 8, "સપ્ટેમ્બર": 9, "ઓક્ટોબર": 10, "નવેમ્બર": 11, "ડિસેમ્બર": 12,
}

_WORD_TO_NUM = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "twelve": "12", "fifteen": "15", "twenty": "20", "thirty": "30",
    "forty": "40", "forty-five": "45", "fortyfive": "45",
    "fifty": "50", "sixty": "60", "ninety": "90", "hundred": "100",
}

_ROLES = (
    r"service provider|disclosing party|receiving party|affected party|breaching party|supplier|client|customer|vendor|"
    r"contractor|employee|employer|tenant|landlord|borrower|lender|licensee|licensor|lessee|lessor|"
    r"each party|either party|both parties"
)
_MODAL = re.compile(
    rf"\b(?:the\s+)?(?P<actor>{_ROLES})(?:\s+or\s+(?:its|an?)\s+(?:authorized\s+)?(?:representative|agent|designee))?\s+"
    r"(?P<modal>shall|must|may|will|agrees to|is required to)\s+(?P<action>.+)",
    re.I,
)
_DUE = re.compile(r"\bpayment is due\s+(?P<action>(?:within|on|by|before|after) .+)", re.I)
_EXPLICIT_DATE_MILESTONE = re.compile(
    r"\b(?:this agreement|the agreement|tenancy|contract|lease|term)?\s*"
    r"(?P<verb>commences\s+on|starts\s+on|effective\s+(?:from|on)|expires\s+on|terminates\s+on|ends\s+on|"
    r"is\s+executed\s+on|made\s+on)\s+(?P<rest>.+)",
    re.I,
)
_TIME = re.compile(
    r"\b(?:within|after\s+at\s+least|at\s+least|allowing|giving(?:\s+the\s+other\s+party)?|by|after|before|on\s+or\s+before|on|from|providing)\s+"
    r"(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|sixty|ninety)\s*\(?\d{1,3}\)?\s+(?:(?:calendar|business|working|written|of written)\s+)?(?:hours?|days?|weeks?|months?|years?)"
    r"|\d{1,3}\s+(?:(?:calendar|business|working|written|of written)\s+)?(?:hours?|days?|weeks?|months?|years?)"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}"
    r"|[A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"
    r"|\d+\s+days? of written notice)"
    r"|\b(\d{1,3}\s+(?:calendar\s+|business\s+|working\s+)?(?:hours?|days?)[’']?\s+(?:prior\s+)?(?:written\s+)?notice)\b"
    r"|\b(on\s+or\s+before\s+the\s+\d{1,2}(?:st|nd|rd|th)?\s+day\s+of\s+each(?:\s+calendar)?\s+month)\b"
    r"|\b(on\s+the\s+(?:first|second|third|fourth|fifth|\d{1,2}(?:st|nd|rd|th)?)\s+day\s+of\s+each(?:\s+calendar)?\s+month)\b"
    r"|\bindefinitely\b",
    re.I,
)
_ABS_DATE_PATTERNS = (
    re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"),
    re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+|\S+),?\s+(\d{4})\b"),
    re.compile(r"\b([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"),
    re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b"),
)
_FREQUENCY = re.compile(
    r"\b(monthly|weekly|annually|quarterly|per month|per day|each day|daily|each calendar month|"
    r"on\s+(?:or\s+before\s+)?the\s+(?:first|second|third|fourth|fifth|\d{1,2}(?:st|nd|rd|th)?)\s+day\s+of\s+each(?:\s+calendar)?\s+month)\b",
    re.I,
)
_TRIGGER = re.compile(
    r"\b((?:of receipt of|upon receipt of|after\s+(?:receipt of|the\s+(?:tenant|landlord|client|supplier|party)|vacates|written|its\s+due)|"
    r"upon(?:\s+termination|\s+expiry|\s+expiration|\s+delivery|\s+breach|\s+notice)?|before\s+(?:expiry|expiration|termination|vacating)|"
    r"prior\s+to\s+(?:expiry|expiration|termination)|for each day of)\s+[^.;]+)",
    re.I,
)
_QUALIFIER = re.compile(r"\b(?P<key>unless|except|subject to|provided that|if|only by)\s+(?P<term>.+)$", re.I)
_ACTIONS = (
    ("refund", r"^refund\b"),
    ("payment", r"^(?:pay|within|payment)\b"),
    ("notification", r"^(?:notify|inform|acknowledge|give\s+.*notice)\b"),
    ("delivery", r"^(?:deliver|hand\s+over|vacate|return)\b"),
    ("reporting", r"^provide\s+.*\breports?\b"),
    ("confidentiality", r"^keep\s+.*\bconfidential\b"),
    ("indemnification", r"^indemnify\b"),
    ("maintenance", r"^(?:arrange and pay for|maintain|replace|keep the premises)\b"),
    ("access", r"^enter\b"),
    ("termination", r"^(?:terminate|expires?|ends?)\b"),
    ("renewal_notice", r"^(?:renew|extension|give\s+.*renewal)\b"),
    ("services", r"^(?:develop|maintain)\b"),
)

# Native Hindi & Gujarati cues when translation is disabled or unavailable
_HI_ACTOR_CUES = (
    ("सेवा प्रदाता", "Service Provider"),
    ("ग्राहक", "Client"),
    ("किरायेदार", "Tenant"),
    ("मकान मालिक", "Landlord"),
    ("पट्टादाता", "Landlord"),
    ("विक्रेता", "Vendor"),
    ("कर्मचारी", "Employee"),
    ("नियोक्ता", "Employer"),
    ("पक्षकार", "Party"),
)
_GU_ACTOR_CUES = (
    ("સેવા પ્રદાતા", "Service Provider"),
    ("ગ્રાહક", "Client"),
    ("ભાડૂત", "Tenant"),
    ("મકાનમાલિક", "Landlord"),
    ("વિક્રેતા", "Vendor"),
    ("કર્મચારી", "Employee"),
    ("નોકરીદાતા", "Employer"),
    ("પક્ષકાર", "Party"),
)
_HI_OBLIGATION_CUES = re.compile(r"(करेगा|करना\s+होगा|अपेक्षित\s+है|देय\s+है|भुगतान|सूचना|नोटिस|दिनों|महीने|समाप्त|नवीनीकरण)", re.U)
_GU_OBLIGATION_CUES = re.compile(r"(કરશે|ચૂકવશે|આપશે|રહેશે|ચુકવણી|નોટિસ|દિવસ|મહિના|સમાપ્ત|નવીકરણ)", re.U)
_INDIC_DURATION = re.compile(r"(\d{1,3})\s*(calendar\s+|business\s+)?(दिनों|दिन|माह|महीने|वर्ष|साल|દિવસ|દિવસો|મહિના|વર્ષ)")


def _normalize_indic_digits(text: str) -> str:
    return (text or "").translate(_INDIC_DIGIT_TRANS)


def _normalize_display_terms(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return value
    res = _normalize_indic_digits(value)

    def _repl(match: re.Match) -> str:
        word = match.group(1).lower()
        num = match.group(2)
        kind = (match.group(3) or "").strip()
        unit = match.group(4)
        if word in _WORD_TO_NUM:
            u = unit.capitalize()
            k = f"{kind.capitalize()} " if kind else ""
            return f"{num} {k}{u}"
        return match.group(0)

    res = re.sub(
        r"\b([a-zA-Z-]+)\s*\(?(\d+)\)?\s*(business\s+|calendar\s+|working\s+)?(days?|months?|years?|weeks?|hours?)\b",
        _repl,
        res,
        flags=re.I,
    )
    res = re.sub(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|sixty|ninety)\s+(\d+)\b",
        r"\2",
        res,
        flags=re.I,
    )
    return " ".join(res.split()).strip()


def _parse_verified_calendar_date(raw: str | None) -> str | None:
    """Parse explicit calendar dates to strict YYYY-MM-DD without inferring relative dates."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = _normalize_indic_digits(raw)
    cleaned = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", cleaned, flags=re.I)

    for idx, pattern in enumerate(_ABS_DATE_PATTERNS):
        match = pattern.search(cleaned)
        if not match:
            continue
        try:
            if idx == 0:  # YYYY-MM-DD
                y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
            elif idx == 1:  # DD Month YYYY
                month_token = match.group(2).strip().rstrip(",").casefold()
                m = _MONTHS.get(month_token)
                if not m:
                    continue
                d, y = int(match.group(1)), int(match.group(3))
            elif idx == 2:  # Month DD, YYYY
                month_token = match.group(1).strip().casefold()
                m = _MONTHS.get(month_token)
                if not m:
                    continue
                d, y = int(match.group(2)), int(match.group(3))
            else:  # DD/MM/YYYY or DD-MM-YYYY (Indian convention first, fallback MDY if d > 12 impossible)
                p1, p2, y = int(match.group(1)), int(match.group(2)), int(match.group(3))
                if p1 > 12:
                    d, m = p1, p2
                elif p2 > 12:
                    m, d = p1, p2
                else:
                    d, m = p1, p2
            if 1990 <= y <= 2100:
                parsed = date(y, m, d)
                return parsed.isoformat()
        except ValueError:
            continue
    return None


def _classify_date_type(
    due_date_iso: str | None,
    deadline_raw: str | None,
    frequency_val: str | None,
    trigger_val: str | None,
    body_text: str,
) -> str:
    if due_date_iso:
        return "absolute"
    if frequency_val or re.search(r"\b(each\s+(?:calendar\s+)?month|fifth\s+day\s+of\s+each|every\s+month|annually|monthly|weekly)\b", body_text, re.I):
        return "recurring"
    if trigger_val or re.search(r"\b(upon|after\s+(?:receipt|termination|expiry|vacating)|before\s+(?:expiry|termination)|if\s+|unless\s+|subject\s+to)\b", body_text, re.I):
        return "conditional"
    if deadline_raw and re.search(r"\d+\s*(?:hours?|days?|weeks?|months?|years?|दिन|દિવસ|माह|મહિના)", _normalize_indic_digits(deadline_raw), re.I):
        return "relative"
    return "undetermined"


def _derive_priority(category: str, due_date_iso: str | None, mandatory: bool) -> str:
    if due_date_iso:
        try:
            target = date.fromisoformat(due_date_iso)
            delta = (target - datetime.now(timezone.utc).date()).days
            if delta <= 14:
                return "high"
            if delta <= 60:
                return "medium"
            return "low"
        except ValueError:
            pass
    if category in {"payment", "refund", "termination", "renewal_notice", "penalty"} and mandatory:
        return "high"
    if category in {"notification", "delivery", "reporting", "confidentiality", "indemnification"}:
        return "medium"
    return "low"


def _extract_native_indic_obligation(
    source: dict,
    lang: str,
    registry: dict[str, str],
) -> dict | None:
    original = source["original_text"]
    normalized = _normalize_indic_digits(original)
    cue_match = _HI_OBLIGATION_CUES.search(original) if lang == "hi" else _GU_OBLIGATION_CUES.search(original)
    if not cue_match:
        return None

    actor_pairs = _HI_ACTOR_CUES if lang == "hi" else _GU_ACTOR_CUES
    actor_label = None
    for cue, eng_role in actor_pairs:
        if cue in original:
            actor_label = eng_role
            break

    due_iso = _parse_verified_calendar_date(normalized)
    dur_match = _INDIC_DURATION.search(normalized)
    unit_map = {
        "दिन": "days", "दिनों": "days", "દિવસ": "days", "દિવસો": "days",
        "माह": "months", "महीने": "months", "મહિના": "months",
        "वर्ष": "years", "साल": "years", "વર્ષ": "years",
    }
    deadline_raw = None
    if due_iso:
        deadline_raw = due_iso
    elif dur_match:
        u = unit_map.get(dur_match.group(3), dur_match.group(3))
        deadline_raw = f"{dur_match.group(1)} {u}"

    if any(k in original for k in ("भुगतान", "किराया", "ચુકવણી", "ભાડું")):
        cat = "payment"
    elif any(k in original for k in ("नोटिस", "सूचना", "નોટિસ")):
        cat = "notification"
    elif any(k in original for k in ("समाप्त", "સમાપ્ત")):
        cat = "termination"
    elif any(k in original for k in ("नवीनीकरण", "નવીકરણ")):
        cat = "renewal_notice"
    else:
        cat = "other"

    date_type = _classify_date_type(due_iso, deadline_raw, None, None, normalized)
    if any(k in original for k in ("प्राप्त होने", "रद्द होने", "મળ્યાના", "સમાપ્ત થયેથી")) and not due_iso:
        date_type = "conditional"
    elif any(k in original for k in ("प्रत्येक माह", "हर महीने", "દર મહિને")) and not due_iso:
        date_type = "recurring"

    clean_body = " ".join(original.split()).strip(".")
    section = source.get("clause_number")
    role_key = actor_label.casefold() if actor_label else None
    responsible = registry.get(role_key, actor_label) if role_key else "unknown"
    certainty = (
        "EXPLICIT" if date_type == "absolute"
        else "CONDITIONAL" if date_type == "conditional"
        else "INFERRED" if date_type in {"relative", "recurring"}
        else "UNCERTAIN"
    )
    return {
        "obligation_id": sha256(f'{source["sentence_id"]}:native:{lang}'.encode()).hexdigest()[:24],
        "responsible_party": responsible,
        "responsible_role": actor_label or "unknown",
        "beneficiary": None,
        "obligation_type": cat,
        "modality": "conditional" if date_type == "conditional" else "mandatory",
        "mandatory": True,
        "title": f"{responsible}: {cat.replace('_', ' ').title()}" if responsible != "unknown" else clean_body[:90],
        "obligation": clean_body[:300],
        "action": clean_body[:240],
        "object": clean_body[:140],
        "deadline": _normalize_display_terms(deadline_raw),
        "original_date_text": deadline_raw,
        "due_date": due_iso,
        "date_type": date_type,
        "certainty": certainty,
        "frequency": "monthly" if date_type == "recurring" else None,
        "triggering_event": None,
        "conditions": [],
        "exceptions": [],
        "clause_number": section,
        "section": section,
        "source_clause": section,
        "source_page": source["page_number"],
        "supporting_evidence": original,
        "source_chunk_id": source["source_chunk_id"],
        "source_passage_id": source.get("sentence_id") or source["source_chunk_id"],
        "char_start": source["char_start"],
        "char_end": source["char_end"],
        "detected_language": lang,
        "extraction_confidence": 0.72 if due_iso or dur_match else 0.62,
        "validation_status": "REQUIRES_REVIEW" if source.get("continuation") or source["extraction_method"] == "tesseract" else "SUPPORTED",
    }


def extract_obligations(sources, parties, *, validated_translations: dict[str, str] | None = None):
    registry = {item["role"].casefold(): item["name"] for item in (parties or []) if item.get("role") and item.get("name")}
    translations = validated_translations or {}
    obligations = []
    seen_dedup_keys: set[tuple] = set()

    for source in sources:
        original = source["original_text"]
        if source.get("segment_type") != "OPERATIVE_CLAUSE" or not is_reliable_source_text(original):
            continue

        lang = (source.get("language") or "en").lower()
        chunk_id = source["source_chunk_id"]
        translated = translations.get(chunk_id) if lang in {"hi", "gu"} else None

        # Only use translated text when validated; never overwrite original_text / offsets
        analysis_source_text = translated if translated else original
        if lang in {"hi", "gu"} and not translated:
            native_item = _extract_native_indic_obligation(source, lang, registry)
            if native_item:
                dedup_key = (
                    re.sub(r"\W+", " ", native_item["action"].lower()).strip()[:90],
                    native_item["source_clause"] or f'p{native_item["source_page"]}',
                    native_item["original_date_text"] or "",
                )
                if dedup_key not in seen_dedup_keys:
                    seen_dedup_keys.add(dedup_key)
                    obligations.append(native_item)
            continue

        body = _normalize_indic_digits(analysis_source_text)
        if source.get("section_title") and "\n" in body:
            heading, remainder = body.split("\n", 1)
            if heading.casefold().endswith(source["section_title"].casefold()):
                body = remainder
        body = " ".join(body.split()).rstrip(".")
        body = re.sub(r"^\d+(?:\.\d+)*(?:\([a-z\d]+\))?[.)]?\s*", "", body)

        match = _MODAL.search(body)
        due = _DUE.search(body)
        milestone = _EXPLICIT_DATE_MILESTONE.search(body)
        renewal = re.search(rf"\bautomatically renew\w*.+\bunless (?:the )?(?P<actor>{_ROLES}) (?P<action>gives .+)", body, re.I)
        lead_context = ""

        if due:
            actor, modal, action = None, "shall", due["action"]
        elif renewal:
            actor, modal, action = renewal["actor"], "conditional", renewal["action"]
        elif match:
            lead_context = body[:match.start()].strip(" ,;:")
            actor, modal, action = match["actor"], match["modal"].casefold(), match["action"]
        elif milestone:
            actor, modal, action = None, "shall", f'{milestone["verb"]} {milestone["rest"]}'
        else:
            continue

        role = actor.casefold() if actor else None
        # Split coordinated service verbs only where each item is a distinct action.
        actions = [action]
        if re.match(r"develop and maintain\b", action, re.I):
            actions = re.split(r",\s*(?:and\s+)?(?=deliver\b|provide\b)", action, flags=re.I)

        for index, item in enumerate(actions):
            if not re.search(r"[^\W\d_]{2,}", item):
                continue
            search_text = f"{lead_context}, {item}".strip(" ,") if lead_context else item
            qualifier = _QUALIFIER.search(search_text)
            deadline = _TIME.search(search_text)
            frequency = _FREQUENCY.search(search_text)
            trigger = _TRIGGER.search(search_text)

            raw_deadline_val = (
                next((g for g in (deadline.groups() if deadline else ()) if g), None)
                or (deadline.group(0) if deadline else None)
            )
            if raw_deadline_val:
                raw_deadline_val = raw_deadline_val.strip(" ,;.")
                # Trim leading prepositions only for date-like phrases while preserving relative durations like "15 calendar days"
                trimmed_time = re.sub(
                    r"^(?:within|after\s+at\s+least|at\s+least|allowing|giving(?:\s+the\s+other\s+party)?|by|after|before|on\s+or\s+before|on|from|providing)\s+",
                    "",
                    raw_deadline_val,
                    flags=re.I,
                ).strip()
                if trimmed_time:
                    raw_deadline_val = trimmed_time

            due_date_iso = _parse_verified_calendar_date(raw_deadline_val or search_text)
            if due_date_iso and re.search(r"\d+\s+(?:calendar\s+|business\s+)?(?:hours?|days?|weeks?|months?|years?)", raw_deadline_val or "", re.I):
                # Do not conflate relative duration text with another unrelated calendar date elsewhere in sentence unless deadline itself parses cleanly
                due_date_iso = _parse_verified_calendar_date(raw_deadline_val)

            date_type = _classify_date_type(due_date_iso, raw_deadline_val, frequency[0] if frequency else None, trigger[1] if trigger else None, search_text)
            display_deadline = due_date_iso if (date_type == "absolute" and not raw_deadline_val) else _normalize_display_terms(raw_deadline_val)

            category = "renewal_notice" if renewal else next((kind for kind, pattern in _ACTIONS if re.search(pattern, item, re.I)), "other")
            if category == "payment" and re.search(r"\bpenalty\b", item, re.I):
                category = "penalty"
            if milestone and not match and not due and not renewal:
                if re.search(r"\b(commences|effective|starts|executed|made)\b", action, re.I):
                    category = "commencement"
                elif re.search(r"\b(expires|terminates|ends)\b", action, re.I):
                    category = "expiration"

            recipient = re.search(rf"\b(?:notify|indemnify|pay|deliver to|rent to) (?:the )?({_ROLES})\b", item, re.I)
            kind = (
                "conditional" if (renewal or (qualifier and qualifier["key"].lower() == "only by") or date_type == "conditional")
                else "prohibited" if re.match(r"not\b", item, re.I)
                else "permission" if modal == "may" else "mandatory"
            )
            conds = []
            if renewal:
                conds.append("If cancellation is intended")
            elif lead_context and not _TIME.fullmatch(lead_context):
                conds.append(lead_context)
            elif qualifier and qualifier["key"].lower() != "except":
                conds.append(qualifier[0])

            section = source.get("clause_number")
            obj_match = re.sub(r"\b(?:within|after|on or before|unless|subject to|provided that|except)\b.*$", "", item, flags=re.I).strip(" ,;.")
            responsible = registry.get(role, actor) if actor else "unknown"
            certainty = (
                "EXPLICIT" if date_type == "absolute"
                else "CONDITIONAL" if date_type == "conditional"
                else "INFERRED" if date_type in {"relative", "recurring"}
                else "UNCERTAIN"
            )
            action_clean = _normalize_display_terms(item) or item
            dedup_key = (
                re.sub(r"\W+", " ", action_clean.lower()).strip()[:90],
                section or f'p{source["page_number"]}',
                raw_deadline_val or "",
                source["char_start"],
            )
            if dedup_key in seen_dedup_keys:
                continue
            seen_dedup_keys.add(dedup_key)

            obligations.append({
                "obligation_id": sha256(f'{source["sentence_id"]}:{index}'.encode()).hexdigest()[:24],
                "responsible_party": responsible,
                "responsible_role": actor or "unknown",
                "beneficiary": registry.get(recipient[1].casefold(), recipient[1]) if recipient else None,
                "obligation_type": category,
                "modality": kind,
                "mandatory": kind in {"mandatory", "prohibited"},
                "priority": _derive_priority(category, due_date_iso, kind in {"mandatory", "prohibited"}),
                "title": obj_match[:90] if obj_match else action_clean[:90],
                "obligation": item,
                "action": item,
                "object": obj_match[:140] if obj_match else None,
                "deadline": display_deadline,
                "original_date_text": raw_deadline_val,
                "due_date": due_date_iso,
                "date_type": date_type,
                "certainty": certainty,
                "frequency": frequency[0] if frequency else None,
                "triggering_event": trigger[1] if trigger else None,
                "conditions": conds,
                "exceptions": [qualifier[0]] if qualifier and qualifier["key"].lower() == "except" else [],
                "clause_number": section,
                "section": section,
                "source_clause": section,
                "source_page": source["page_number"],
                "supporting_evidence": original,
                "source_chunk_id": chunk_id,
                "source_passage_id": source.get("sentence_id") or chunk_id,
                "char_start": source["char_start"],
                "char_end": source["char_end"],
                "detected_language": lang,
                "extraction_confidence": 0.85 if date_type == "absolute" else 0.78 if deadline else 0.68,
                "validation_status": "REQUIRES_REVIEW" if source.get("continuation") or source["extraction_method"] == "tesseract" else "SUPPORTED",
            })
    return obligations
