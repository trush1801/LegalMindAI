"""Load category-specific analysis behavior from JSON configuration files."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config.settings import settings

logger = logging.getLogger(__name__)
CATEGORY_CONFIG_DIR = Path(__file__).resolve().parents[1] / "config" / "categories"


@lru_cache(maxsize=1)
def load_categories() -> dict[str, dict[str, Any]]:
    categories = {}
    for path in sorted(CATEGORY_CONFIG_DIR.glob("*.json")):
        config = json.loads(path.read_text(encoding="utf-8"))
        if config.get("category_id") != "common":
            categories[config["category_id"]] = config
    return categories


@lru_cache(maxsize=1)
def load_common_risk_rules() -> list[dict[str, Any]]:
    path = CATEGORY_CONFIG_DIR / "common.json"
    return json.loads(path.read_text(encoding="utf-8")).get("risk_rules", [])


def resolve_category(value: str | None) -> str | None:
    if not value:
        return None
    normalized = re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    if not normalized:
        return None
    categories = load_categories()

    specific = [(cid, cfg) for cid, cfg in categories.items() if cid != "general_other"]
    general = [("general_other", categories["general_other"])] if "general_other" in categories else []

    # Pass 1: exact match on category_id, display_name, or alias (specific before general_other)
    for cid, config in specific + general:
        options = [cid, config.get("display_name", ""), *config.get("aliases", [])]
        for option in options:
            candidate = re.sub(r"[^a-z0-9]+", " ", option.casefold()).strip()
            if candidate and normalized == candidate:
                return cid

    # Pass 2: longest substring match among specific categories before catch-all general_other
    for group in (specific, general):
        best_partial: tuple[int, str] | None = None
        for cid, config in group:
            options = [cid, config.get("display_name", ""), *config.get("aliases", [])]
            for option in options:
                candidate = re.sub(r"[^a-z0-9]+", " ", option.casefold()).strip()
                if candidate and candidate in normalized:
                    if best_partial is None or len(candidate) > best_partial[0]:
                        best_partial = (len(candidate), cid)
        if best_partial is not None:
            return best_partial[1]

    return None


def _encode_category_texts(model, tokenizer, texts):
    import torch

    inputs = tokenizer(texts, padding=True, truncation=True, max_length=256, return_tensors="pt")
    with torch.inference_mode():
        output = model(**inputs).last_hidden_state
        mask = inputs.attention_mask.unsqueeze(-1)
        pooled = (output * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1)
        return torch.nn.functional.normalize(pooled, dim=1)


@lru_cache(maxsize=2)
def _category_encoder(model_name: str):
    from transformers import AutoModel, AutoTokenizer

    try:
        tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True)
        model = AutoModel.from_pretrained(model_name, local_files_only=True).eval()
        categories = load_categories()
        descriptions = [
            " ".join([config["display_name"], *config.get("aliases", []),
                      *(term for terms in config.get("detection_keywords", {}).values() for term in terms)])
            for config in categories.values()
        ]
        vectors = _encode_category_texts(model, tokenizer, descriptions)
        return model, tokenizer, tuple(categories), vectors
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        logger.warning("Local category model unavailable (%s)", type(exc).__name__)
        return None


def _semantic_category_match(text: str, title: str = "") -> tuple[str, float] | None:
    model_name = settings.CATEGORY_EMBEDDING_MODEL.strip()
    if not model_name or not text.strip():
        return None
    # Never load a second independent copy of the InLegalBERT encoder.
    if model_name == settings.INLEGALBERT_MODEL_ID:
        return None
    try:
        encoder = _category_encoder(model_name)
        if not encoder:
            return None
        model, tokenizer, category_ids, vectors = encoder
        midpoint = len(text) // 2
        samples = [f"{title}\n{text[:800]}"]
        if len(text) > 2400:
            samples.extend((text[midpoint:midpoint + 800], text[-800:]))
        similarities = (vectors @ _encode_category_texts(model, tokenizer, samples).T).mean(dim=1)
        best = similarities.argsort(descending=True).tolist()[:2]
        if len(best) == 2 and float(similarities[best[0]] - similarities[best[1]]) < 0.04:
            return None
        return category_ids[best[0]], float(similarities[best[0]])
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        logger.warning("Local category classification unavailable (%s)", type(exc).__name__)
        return None


def detect_category(
    text: str,
    title: str = "",
    *,
    headings: list[str] | None = None,
    filename_hint: str = "",
) -> tuple[str, float, list[str]]:
    """Score multilingual configured keywords across headings, opening, body, title, and filename."""
    opening = (text or "")[:1200]
    if re.search(
        r"(?mi)^[^\n]{2,110}\b(?:ACT|RULES|REGULATIONS|ORDINANCE)\b[ ,]+\d{4}\s*$"
        r"|^\s*IN THE (?:SUPREME|HIGH|DISTRICT) COURT\b"
        r"|^\s*(?:LEGAL NOTICE|WRIT PETITION)\s*$",
        opening,
    ):
        return "general_other", 0.9, []
    headings_corpus = "\n".join(str(h) for h in (headings or []) if h).casefold()
    title_corpus = (title or "").casefold()
    filename_corpus = (filename_hint or "").casefold()
    opening_corpus = (text or "")[:4000].casefold()
    body_corpus = (text or "").casefold()

    best_id, best_score, best_hits = "general_other", 0.0, []
    for category_id, config in load_categories().items():
        hits = []
        score = 0.0
        for language_terms in config.get("detection_keywords", {}).values():
            for term in language_terms:
                term_norm = term.casefold()
                if not term_norm:
                    continue
                term_pat = r"(?<!\w)" + re.escape(term_norm) + r"(?!\w)" if term_norm.isascii() else None
                matched_in_title = bool(re.search(term_pat, title_corpus)) if term_pat else (term_norm in title_corpus)
                matched_in_headings = bool(re.search(term_pat, headings_corpus)) if term_pat else (term_norm in headings_corpus)
                matched_in_opening = bool(re.search(term_pat, opening_corpus)) if term_pat else (term_norm in opening_corpus)
                matched_in_body = bool(re.search(term_pat, body_corpus)) if term_pat else (term_norm in body_corpus)
                matched_in_filename = bool(re.search(term_pat, filename_corpus)) if term_pat else (term_norm in filename_corpus)

                if matched_in_title or matched_in_headings or matched_in_opening or matched_in_body or matched_in_filename:
                    hits.append(term)
                    if matched_in_title or matched_in_headings:
                        score += 3.25
                    elif matched_in_opening:
                        score += 2.0
                    elif matched_in_body:
                        score += 1.0
                    if matched_in_filename and not (matched_in_title or matched_in_headings or matched_in_opening):
                        # Filename alone is strictly a weak supporting signal.
                        score += 0.5
        if score > best_score:
            best_id, best_score, best_hits = category_id, score, hits
    confidence = min(0.98, 0.45 + best_score / (best_score + 5.0)) if best_score > 0 else 0.3
    if confidence < 0.7:
        semantic_match = _semantic_category_match(text, title)
        if semantic_match and semantic_match[1] >= 0.35:
            semantic_confidence = min(0.9, 0.45 + max(0.0, semantic_match[1] - 0.25))
            if semantic_confidence > confidence:
                best_id, confidence = semantic_match[0], semantic_confidence
    if best_score <= 0 and confidence == 0.3:
        return "general_other", confidence, []
    return best_id, confidence, best_hits[:8]


def select_category(
    text: str,
    title: str = "",
    user_choice: str = "",
    detected_choice: str = "",
    detected_confidence: float | None = None,
) -> dict[str, Any]:
    detected_id, inferred_confidence, hits = detect_category(text, title)
    detected_id = resolve_category(detected_choice) or detected_id
    confidence = detected_confidence if detected_confidence is not None else inferred_confidence
    selected_id = resolve_category(user_choice) or detected_id
    warnings = []
    if confidence < 0.55 or (user_choice and selected_id != detected_id and confidence >= 0.75):
        warnings.append(
            "Category confidence is low or the selected category differs from the detected category; review classification."
        )
    categories = load_categories()
    return {
        "selected": categories[selected_id],
        "detected": categories[detected_id],
        "confidence": confidence,
        "evidence": hits,
        "warnings": warnings,
    }


_PROVISION_SIGNALS = {
    "notice period": ("notice", "notice period", "termination notice"),
    "probation": ("probation", "confirmation"),
    "compensation": ("salary", "compensation", "remuneration", "wages"),
    "leave": ("leave", "holiday", "encashment"),
    "intellectual property": ("intellectual property", "work product", "inventions"),
    "confidentiality": ("confidentiality", "confidential information"),
    "termination": ("termination", "dismissal", "expiry"),
    "dispute resolution": ("dispute resolution", "resolve a dispute", "resolve any dispute", "direct discussion", "arbitration", "mediation", "conciliation", "competent courts", "disputes and governing law"),
    "governing law": ("governing law", "governed by", "laws applicable", "jurisdiction"),
    "provident fund": ("provident fund", "pf contributions", "employee provident"),
    "gratuity": ("gratuity",),
    "posh and grievance": ("posh", "sexual harassment", "grievance"),
    "scope": ("scope", "services", "statement of work", "deliverables"),
    "fees and payment": ("payment", "fees", "invoice", "consideration"),
    "acceptance criteria": ("acceptance criteria", "acceptance testing", "deemed acceptance"),
    "liability cap": ("liability cap", "limitation of liability", "aggregate liability"),
    "data protection": ("data protection", "personal data", "data processing"),
    "force majeure": ("force majeure", "act of god", "beyond reasonable control"),
    "execution": ("signature", "signed by", "in witness whereof", "execution"),
    "confidential information definition": ("confidential information means", "means any information", "definition of confidential"),
    "standard exclusions": ("public domain", "independently developed", "already known", "required by law"),
    "permitted purpose": ("permitted purpose", "solely for the purpose", "use only for"),
    "term and survival": ("term", "survive", "survival", "after termination"),
    "return or destruction": ("return", "destroy", "delete", "destruction"),
    "remedies": ("remedies", "injunctive relief", "damages"),
    "legal disclosure carve-out": ("required by law", "court order", "government authority", "legally compelled", "compelled disclosure", "कानून द्वारा आवश्यक", "કાયદા દ્વારા જરૂરી"),
    "mutuality": ("each party", "both parties", "mutual"),
    "rent and escalation": ("monthly rent", "rent escalation", "lease rent", "rent is", "rent payable"),
    "security deposit": ("security deposit", "refundable deposit"),
    "lease term and renewal": ("lease term", "tenancy shall commence", "extension or renewal", "renewal", "expiry"),
    "lock-in": ("lock-in", "lock in", "minimum lease"),
    "maintenance": ("maintenance", "repairs", "common area", "structural repairs"),
    "registration and stamp duty": ("registration", "stamp duty", "registered lease"),
    "termination and cure": ("termination", "terminate", "cure period", "remedy the breach", "remedy a breach"),
    "handover condition": ("handover condition", "handover details", "condition photographs", "jointly inspect", "inventory at handover", "condition of the premises", "vacant possession"),
    "deposit refund timeline": ("refund the deposit", "return the deposit", "refund the balance", "itemized statement", "vacates and returns all keys", "days of vacating", "refund"),
    "principal amount": ("principal amount", "loan amount"),
    "interest rate and reset": ("interest rate", "floating rate", "benchmark"),
    "loan tenure": ("tenure", "loan term", "maturity"),
    "repayment schedule": ("repayment schedule", "installment", "instalment", "amortization", "amortisation", "किश्त", "હપ્તા"),
    "prepayment": ("prepayment", "foreclosure", "early repayment"),
    "default and cure": ("default", "cure period", "remedy period"),
    "security and guarantees": ("security", "collateral", "guarantee"),
    "fees and charges": ("processing fee", "fees", "charges"),
    "set-off": ("set-off", "set off", "deduct"),
    "processing purposes": ("purpose", "process personal data", "processing"),
    "consent and lawful basis": ("consent", "lawful basis", "permission"),
    "retention": ("retention", "retain", "delete after"),
    "user rights and deletion": ("access", "correction", "erasure", "deletion"),
    "grievance officer": ("grievance officer", "complaint officer", "grievance"),
    "breach notification": ("breach notification", "notify of a breach", "security incident"),
    "third-party sharing": ("third party", "share with", "disclose to"),
    "cross-border transfer": ("cross-border", "outside india", "transfer outside"),
    "children's data": ("children", "minor", "guardian consent"),
    "terms change notice": ("change these terms", "update these terms", "notice of changes"),
    "ownership and voting": ("shares", "voting rights", "ownership"),
    "reserved matters": ("reserved matters", "prior approval", "veto"),
    "share transfer restrictions": ("transfer shares", "share transfer", "transfer restrictions"),
    "pre-emption rights": ("pre-emption", "right of first refusal", "rofr"),
    "tag-along or drag-along": ("tag-along", "drag-along", "tag along", "drag along"),
    "deadlock resolution": ("deadlock", "deadlock resolution"),
    "exit rights": ("exit", "buyout", "buy-back", "withdrawal"),
    "profit and loss allocation": ("profit sharing", "losses", "profit and loss"),
    "related-party transactions": ("related party", "related-party transaction"),
    "parties and scope": ("parties", "scope", "purpose"),
    "liability": ("liability", "indemnity", "damages"),
    "parties and scope": ("parties", "scope", "purpose"),
    "principal identity": ("principal", "executant"),
    "attorney identity": ("attorney", "attorney-in-fact", "agent"),
    "scope of authority": ("authority", "empowered", "authorized to"),
    "term and expiry": ("term", "expiry", "expires", "valid until"),
    "revocation": ("revoke", "revocation", "revocable"),
    "signatures": ("signature", "signed by"),
    "witnesses and notarization": ("witness", "notary", "notarized"),
    "verification or attestation": ("verified", "affirmed", "attested", "verification"),
    "notice sender and recipient": ("sender", "recipient", "to:", "from:"),
    "response deadline": ("within", "days", "respond"),
}

_PROVISION_CONTENT_CHECKS = {
    "notice period": r"\b\d{1,3}\s*(?:calendar\s+|business\s+)?(?:days?|weeks?|months?)\b",
    "probation": r"\b\d{1,3}\s*(?:days?|weeks?|months?)\b",
    "compensation": r"(?:₹|\bINR\b|\bRs\.?\b|\b\d[\d,]*\s+per\s+(?:month|annum|year))",
    "fees and payment": r"(?:₹|\bINR\b|\bRs\.?\b|\bwithin\s+\d+\s+days?\b|payment schedule)",
    "acceptance criteria": r"\b(?:acceptance test|objective criteria|deemed acceptance|review period)\b",
    "liability cap": r"\b(?:cap(?:ped)?|limited to|aggregate liability)\b",
    "security deposit": r"(?:₹|\bINR\b|\bRs\.?\b|\b\d+\s+months?\s+rent\b)",
    "lease term and renewal": r"\b\d{1,3}\s*(?:months?|years?)\b",
    "deposit refund timeline": r"(?:refund|return).{0,120}\b\d{1,3}\s*(?:calendar\s+|business\s+)?days?\b|\b\d{1,3}\s*(?:calendar\s+|business\s+)?days?\b.{0,120}(?:refund|return)",
    "dispute resolution": r"\b(?:arbitrat\w*|mediat\w*|conciliat\w*|direct discussion|resolve\s+(?:a|any)\s+dispute|competent courts?|exclusive jurisdiction|tribunal)\b",
    "repayment schedule": r"\b(?:instal[l]?ments?|repayment schedule|amorti[sz]ation|due on|किश्त|હપ્તા)\b",
    "interest rate and reset": r"\b\d+(?:\.\d+)?\s*%|\bbenchmark\b",
    "principal amount": r"(?:₹|\bINR\b|\bRs\.?\b|principal amount of\s+\d)",
    "loan tenure": r"\b\d{1,3}\s*(?:months?|years?)\b",
    "retention": r"\b\d{1,3}\s*(?:days?|months?|years?)\b|until the purpose is fulfilled",
    "breach notification": r"\b(?:within|no later than)\s+\d+\s*(?:hours?|days?)\b",
    "terms change notice": r"\b(?:days?|weeks?)\s+(?:advance )?notice\b",
    "term and expiry": r"\b(?:expires? on|valid until|\d{1,3}\s*(?:months?|years?))\b",
    "response deadline": r"\bwithin\s+\d+\s*(?:business\s+)?days?\b",
}


def evaluate_configured_provisions(clauses: list[Any], category_id: str) -> list[dict[str, Any]]:
    """Evaluate category checklist entries using clause type plus substantive text."""
    config = load_categories().get(category_id, load_categories()["general_other"])
    normalized = [c if isinstance(c, dict) else c.to_dict() for c in clauses]
    result = []
    taxonomy = config.get("clause_taxonomy", {})
    for provision in config.get("required_provisions", []):
        name = str(provision)
        key = name.casefold()
        signals = _PROVISION_SIGNALS.get(key, (key,))
        related_types = {
            clause_type for clause_type, terms in taxonomy.items()
            if any(signal in " ".join(terms).casefold() or signal in clause_type.replace("_", " ") for signal in signals)
        }
        candidates = []
        for clause in normalized:
            if clause.get("segment_type", "OPERATIVE_CLAUSE") not in ("OPERATIVE_CLAUSE", "DEFINITIONS", "SCHEDULE_ANNEXURE"):
                continue
            text = str(clause.get("text") or "")
            if re.search(r"\b(?:sample\s+(?:only|document)|not a legal instrument|software testing)\b", text, re.I):
                continue
            title = str(clause.get("section_title") or "")
            clause_type = str(clause.get("clause_type") or "")
            searchable = f"{title} {text}".casefold()
            signal_hits = [
                signal for signal in signals
                if re.search(r"(?<![a-z0-9])" + re.escape(signal.casefold()) + r"(?![a-z0-9])", searchable)
            ]
            has_minimum_content = bool(re.search(_PROVISION_CONTENT_CHECKS.get(key, r"\S{20}"), text, re.I))
            if clause_type in related_types and signal_hits and len(text.strip()) >= 60:
                candidates.append((clause, signal_hits, has_minimum_content))
            elif signal_hits and len(text.strip()) >= 30:
                candidates.append((clause, signal_hits, False))
        best = next((c for c in candidates if c[2]), candidates[0] if candidates else None)
        status = "PRESENT" if best and best[2] else "PARTIAL" if best else "MISSING"
        clause = best[0] if best else {}
        result.append({
            "id": re.sub(r"[^a-z0-9]+", "_", key).strip("_"),
            "provision_name": name,
            "name": name,
            "status": status,
            "legacy_status": "PARTIALLY_PRESENT" if status == "PARTIAL" else status,
            "actual_section_number": clause.get("section"),
            "actual_section_heading": clause.get("section_title"),
            "clause_reference": f"Section {clause.get('section')} ({clause.get('section_title')})" if clause else "None",
            "page": clause.get("page"),
            "supporting_text": str(clause.get("text", ""))[:350] if clause else "",
            "why_it_matters": f"A clear {name.lower()} term helps parties understand their rights and obligations.",
            "statutory_note": next((note for note in config.get("statutory_notes", []) if name.casefold() in note.get("topic", "").casefold()), None),
            "details": f"A {name.lower()} provision was identified." if status == "PRESENT" else f"The text mentions {name.lower()}, but does not clearly establish a complete provision." if status == "PARTIAL" else f"No substantive {name.lower()} provision was identified.",
            "commercial_significance": f"The {name.lower()} term can affect performance, cost, or enforcement.",
            "significance": "MEDIUM",
            "recommendation": "Define the parties, scope, time period, and process required for this provision." if status != "PRESENT" else "",
        })
    return result
