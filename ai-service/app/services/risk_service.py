"""Source-grounded risk detection, scoring and staged LangGraph orchestration."""

import logging
import re
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import TypedDict
import json

from langgraph.graph import END, StateGraph

from app.services.category_registry import (
    _PROVISION_CONTENT_CHECKS,
    _PROVISION_SIGNALS,
    load_categories,
    load_common_risk_rules,
)
from app.services.evidence_service import is_reliable_source_text, original_excerpt
from app.services.fact_validation_service import _clause_fingerprint, _facts
from app.services.risk_schemas import RiskAnalysisResult, RiskEvidence, RiskFinding
from app.services.semantic_risk_service import review_semantic_risks

logger = logging.getLogger(__name__)
LEGAL_DISCLAIMER = (
    "LegalMind AI provides AI-assisted document analysis. Consult a qualified legal "
    "professional for legal advice and before making decisions based on this analysis."
)
_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "risk_taxonomy.json"
_UNCERTAIN_TERMS = re.compile(
    r"\b(?:except|unless|subject to|provided that|if|on condition that|to the extent)\b"
    r"|के अधीन|जब तक|सिवाय|શરતે|સિવાય|અપવાદ", re.I,
)
_NEGATED_MODAL = re.compile(r"\b(?:shall|may|must|will|does|do|is|are)\s+not\s+(\w+)", re.I)
_OVERRIDES = re.compile(
    r"\b(?:supersedes?|takes? precedence|shall prevail|is (?:hereby )?(?:amended|replaced)"
    r"|in lieu of (?:section|clause)|notwithstanding (?:section|clause|schedule))\b", re.I,
)
_CROSS_REFERENCE = re.compile(r"\b(?:subject to|(?:as )?set (?:out|forth) in|under|in accordance with)\s+(?:clause|section|schedule|annex)", re.I)
_ROLES = {
    "supplier": ("supplier", "vendor", "service provider", "आपूर्तिकर्ता", "સપ્લાયર"),
    "client": ("client", "customer", "ग्राहक", "ગ્રાહક"),
    "employer": ("employer", "नियोक्ता", "નિયોક્તા"),
    "employee": ("employee", "कर्मचारी", "કર્મચારી"),
    "landlord": ("landlord", "lessor", "मकान मालिक", "મકાનમાલિક"),
    "tenant": ("tenant", "lessee", "किरायेदार", "ભાડૂત"),
    "lender": ("lender", "ऋणदाता", "ધિરાણકર્તા"),
    "borrower": ("borrower", "उधारकर्ता", "ઋणी", "ઋણ લેનાર"),
    "buyer": ("buyer", "purchaser", "खरीदार", "ખરીદનાર"),
    "seller": ("seller", "विक्रेता", "વેચનાર"),
    "receiving party": ("receiving party", "प्राप्तकर्ता पक्ष", "પ્રાપ્તકર્તા"),
    "disclosing party": ("disclosing party", "प्रकटीकरण पक्ष", "જાહેર કરનાર"),
    "user": ("user", "data principal", "उपयोगकर्ता", "વપરાશકર્તા", "યુઝર"),
    "company": ("company", "कंपनी", "કંપની"),
    "shareholder": ("shareholder", "minority shareholder", "शेयरधारक", "શેરધારક"),
    "principal": ("principal", "grantor", "मूल पक्ष", "અધિકાર આપનાર"),
    "attorney": ("attorney", "agent", "प्रतिनिधि", "પ્રતિનિધિ"),
    "guarantor": ("guarantor", "जमानतदार", "જામીનદાર"),
    "first party": ("first party",), "second party": ("second party",),
}
_ACTOR = re.compile(
    r"^(?:[^\n]{0,80}\n\s*)?(?:the\s+)?(.{2,75}?)\s+(?:shall|must|will|may|agrees? to|accepts?|assumes?|is liable|has the right)",
    re.I,
)
_OPERATIVE = {"OPERATIVE_CLAUSE", "SCHEDULE", "ANNEXURE", "AMENDMENT", "TABLE", "DEFINITIONS"}
_CLAUSE_ALIASES = {
    "variation": {"amendment", "change_control"},
    "authority": {"power_of_attorney"},
    "liability": {"remedies"},
    "governing_law": {"governing_law_dispute"},
    "jurisdiction": {"governing_law_dispute"},
    "renewal": {"term"},
    "data_protection": {"disclosure", "return_deletion", "user_content"},
    "refund_cancellation": {"return_deletion"},
    "non_solicitation": {"covenant"},
}
_FINDING_CATEGORIES = {
    "indemnification": {"indemnity", "indemnification"},
    "cybersecurity": {"cybersecurity"},
    "data_privacy": {"privacy", "data_protection", "retention"},
    "intellectual_property": {"intellectual_property", "ownership"},
    "confidentiality": {"confidentiality", "non_disclosure"},
    "penalty": {"penalty"},
    "payment": {"payment", "repayment", "interest"},
    "liability": {"liability", "limitation_of_liability"},
    "property": {"rent", "deposit", "security_deposit", "maintenance", "access_rights"},
    "termination": {"termination", "renewal"},
    "employment": {"employment", "employment_obligations", "compensation", "non_compete", "non_solicitation", "training_bond"},
    "jurisdiction": {"jurisdiction", "governing_law"},
    "dispute_litigation": {"dispute_resolution", "arbitration", "remedies"},
    "governance": {"governance", "authority", "waiver", "assignment"},
    "fraud_misrepresentation": {"representation", "representations"},
    "compliance": {"compliance", "audit_rights", "statutory"},
    "regulatory": {"regulatory"},
    "performance": {"deliverables", "service_levels", "acceptance", "purpose_scope", "obligations"},
    "financial": {"insurance", "refund", "refund_cancellation"},
    "operational": {"variation", "force_majeure", "subcontracting", "digital_access"},
    "procedural": {"notice", "procedural"},
    "statutory": {"statutory"},
    "contractual": {"general_provisions", "entire_agreement", "amendment", "severability", "survival"},
}
_LEGAL_ASSERTION = re.compile(r"\b(?:is|are|constitutes?|renders?)\s+(?:clearly\s+)?(?:illegal|unlawful|unenforceable|statutorily required)\b", re.I)


@lru_cache(maxsize=1)
def risk_config() -> dict:
    return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=12)
def category_rules(category: str) -> tuple[dict, ...]:
    local = load_categories()[category].get("risk_rules", [])
    return tuple(rule for rule in [*local, *load_common_risk_rules()]
                 if not rule.get("categories") or category in rule["categories"])


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


@lru_cache(maxsize=4096)
def _regex(pattern: str) -> re.Pattern:
    return re.compile(pattern.removeprefix("(?i)"), re.I)


def _matches(patterns: list[str], text: str) -> bool:
    return any(_regex(pattern).search(text) for pattern in patterns)


def classify_risk_clauses(sources: list[dict], category: str) -> dict[str, list[str]]:
    labels = risk_config()["labels"]
    category_terms = load_categories()[category].get("clause_taxonomy", {})
    result = {}
    for source in sources:
        text = normalize(source["original_text"])
        types = [label for label, patterns in labels.items() if _matches(patterns, text)]
        for label, terms in category_terms.items():
            if label not in types and any(
                re.search(r"(?<![a-z])" + re.escape(normalize(term)) + r"(?![a-z])", text) for term in terms
            ):
                types.append(label)
        result[source["source_chunk_id"]] = types
    return result


def _party_role(value: str) -> str:
    normalized = normalize(value)
    if normalized in {"both", "both parties", "all parties"}:
        return "both parties"
    for role, aliases in _ROLES.items():
        if any(re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", normalized) for alias in aliases):
            return role
    return "unknown"


def _named_party(value: str, parties: list[dict], originals: list[str], *, require_source: bool = False) -> tuple[str, str]:
    role = _party_role(value)
    match = next((party for party in parties if normalize(party["name"]) == normalize(value)), None)
    if match:
        role = _party_role(match["role"])
        if require_source and not any(
            normalize(value) in normalize(text) or role != "unknown" and _party_role(text) == role
            for text in originals
        ):
            return "Unknown", "unknown"
        return match["name"], role
    if role == "unknown":
        return "Unknown", role
    if role == "both parties":
        return "Both parties", role
    matches = [party["name"] for party in parties if _party_role(party["role"]) == role]
    return (matches[0] if len(set(matches)) == 1 else role.title()), role


def _evidence(source: dict, sources: list[dict], doc: str, *, around: bool = True) -> RiskEvidence | None:
    text = source["original_text"]
    if (source["document_id"] != doc or not is_reliable_source_text(text)
        or not original_excerpt(source, text) or source["char_end"] - source["char_start"] != len(text)):
        return None
    position = source["chunk_index"]
    neighboring = [
        item["original_text"] for item in sources[max(0, position - 1):position + 2]
        if item["sentence_id"] != source["sentence_id"] and item["document_id"] == doc
        and is_reliable_source_text(item["original_text"])
        and (item["clause_id"] == source["clause_id"] or _UNCERTAIN_TERMS.match(item["original_text"].strip()))
    ]
    return RiskEvidence(
        document_id=doc, chunk_id=source["source_chunk_id"], vector_chunk_id=source.get("vector_chunk_id"),
        clause_id=source["clause_id"], clause_number=source["clause_number"], sentence_id=source["sentence_id"],
        page_number=source["page_number"], section_title=source["section_title"], source_excerpt=text,
        source_language=source["language"], char_start=source["char_start"], char_end=source["char_end"],
        surrounding_context=neighboring if around else [],
    )


_STATUTORY_SAVINGS = re.compile(r"\b(?:unless|subject to)\s+applicable\s+law(?:\s+(?:requires?|provides?)\s+another\s+method)?\b", re.I)


def _qualified(text: str) -> list[str]:
    stripped = _STATUTORY_SAVINGS.sub("", text or "")
    return [text] if _UNCERTAIN_TERMS.search(stripped) else []


def _make_finding(
    state, *, risk_type, title, level, labels, method, evidence, party, explanation, impact, mitigation,
    status="SUPPORTED", rule=None, conditions=None, exceptions=None, assumptions=None,
    absence=None, suggested_revision="", clarification_questions=None, contradiction_status=None,
):
    category = state["category"]
    current = risk_config()
    first = evidence[0] if evidence else None
    role = party[1]
    feature = (
        "financial exposure" if set(labels) & {"payment", "interest", "liability", "indemnity", "penalty", "compensation"}
        else "loss of rights or discretion" if set(labels) & {"termination", "authority", "variation", "assignment", "dispute_resolution"}
        else "operational obligations"
    )
    conditional = bool(conditions or exceptions)
    confidence = (
        "LOW" if status == "REQUIRES_REVIEW" else "MEDIUM" if status != "SUPPORTED"
        or not state["coverage"]["complete"] or role == "unknown"
        or method == "semantic" or any(e.source_language not in {"en", "hi", "gu", "english", "hindi", "gujarati"} for e in evidence)
        or any(state["by_id"][e.chunk_id].get("extraction_method") in {"easyocr", "tesseract"} for e in evidence)
        else "HIGH"
    )
    risk_category = next(
        (group for group, types in _FINDING_CATEGORIES.items() if set(labels) & types),
        next((lbl for lbl in labels if lbl in _FINDING_CATEGORIES), "contractual"),
    ) if labels else "contractual"
    if risk_type in {"cross_clause", "conflicting_payment_duration", "conflicting_liability_cap", "conflicting_termination_renewal"}:
        risk_category = "dispute_litigation" if risk_category == "contractual" else risk_category
    score = current["scoring"]["bands"].get(level, 15)
    locator = (f"Page {first.page_number}" if first and first.page_number else
               f"Clause {first.clause_number}" if first and first.clause_number else first.chunk_id if first else "")
    identity = "|".join((state["document_id"], risk_type, role, *(e.sentence_id for e in evidence)))
    return RiskFinding(
        risk_id=sha256(identity.encode()).hexdigest()[:24],
        document_id=state["document_id"], category=category, risk_category=risk_category, risk_type=risk_type, risk_title=title,
        risk_level=level, risk_score=score, clause_type=labels[0] if labels else "document_structure",
        clause_labels=labels, clause_text=first.source_excerpt if first else "",
        page_number=first.page_number if first else None, section=first.clause_number if first else None,
        explanation=explanation, contractual_concern=explanation, commercial_impact=impact, recommendation=mitigation,
        original_wording=first.source_excerpt if first else "",
        identified_concern=explanation,
        potential_impact=impact,
        suggested_improvement=suggested_revision or mitigation,
        evidence=locator, source_evidence=evidence, affected_party=party[0], affected_party_role=role,
        party_perspective=party[0], confidence_level=confidence, validation_status=status, contradiction_status=contradiction_status,
        evidence_validation={"factual_support": status, "method": method,
                             "extraction_coverage_complete": state["coverage"]["complete"],
                             "reason": explanation},
        rule_id=rule["id"] if rule else None, rule_ids=[rule["id"]] if rule else [],
        rule_versions={rule["id"]: rule.get("version", current["version"])} if rule else {},
        conditions=conditions or [], exceptions=exceptions or [], detection_methods=[method],
        assumptions=assumptions or [], absence_assessment=absence, suggested_revision=suggested_revision,
        clarification_questions=clarification_questions or ["Which clause and circumstances should control this exposure?"],
        requires_legal_review=level in {"high", "critical"} or status != "SUPPORTED",
        analysis_version=current["version"],
        severity_rationale=f"{level.title()} impact. {impact}",
        severity_factors={"potential_impact": feature, "scope": "qualified" if conditional else "unspecified",
                          "likelihood": "unknown", "loss_amount": "unknown", "reversibility": "unknown",
                          "contractual_imbalance": "possible" if role not in {"unknown", "both parties"} else "unknown",
                          "protection": "see exceptions" if exceptions else "unknown"},
    )


def _from_rule(state, rule, source=None, *, extra_source=None, absence=None):
    evidence = [
        item for candidate in (source, extra_source) if candidate
        if (item := _evidence(candidate, state["sources"], state["document_id"])) is not None
    ]
    if source and not evidence:
        return None
    text = source["original_text"] if source else ""
    party_hint = rule.get("party_perspective", "Unknown")
    risk_type = rule.get("risk_type", rule["id"].lower())
    if risk_type in {"uncapped_liability", "broad_indemnification", "common_broad_waiver"}:
        actor = re.search(r"\b(supplier|vendor|client|customer|employer|employee)\s+(?:shall|must|will)\s+(?:be liable|indemnify)\b", text, re.I) or _ACTOR.search(text)
        party_hint = actor[1].strip() if actor else "Unknown"
    affected_roles = {
        "unilateral_deduction": ("supplier", r"client|customer"),
        "unilateral_termination": ("supplier", r"client|customer"),
        "subjective_acceptance": ("supplier", r"client|customer"),
        "background_ip_assignment": ("supplier", r"supplier|vendor"),
        "one_way_confidentiality": ("supplier", r"supplier|vendor"),
        "uncapped_delay_penalty": ("supplier", r"supplier|vendor"),
        "indefinite_data_retention": ("client", r"client|customer"),
        "breach_notice_delay": ("client", r"client|customer"),
        "unrestricted_subcontracting": ("client", r"client|customer"),
    }
    mapped = affected_roles.get(risk_type)
    if mapped and re.search(r"\b(?:" + mapped[1] + r")\b", text, re.I):
        party_hint = mapped[0]
    cancellation = re.search(r"\bunless (?:the )?(supplier|client|vendor|customer) gives (?:written )?notice at least (\d+) days before", normalize(text))
    if risk_type == "automatic_renewal" and cancellation:
        party_hint = cancellation[1]
    party = _named_party(party_hint, state["parties"], [text])
    values = {"clause": text, "party": party[0]}
    affected_types = set(rule.get("applies_to_clause_types", []))
    detected = state["labels"].get(source["source_chunk_id"], []) if source else []
    labels = sorted(detected, key=lambda label: (label not in affected_types, label))
    conditions = _qualified(text)
    exceptions = [value for value in evidence[0].surrounding_context if _UNCERTAIN_TERMS.search(value)] if evidence else []
    level = rule.get("severity", "MEDIUM").lower()
    description = rule.get("description_template", "Review this provision.").format(**values)
    status = "POTENTIALLY_MISSING" if absence else "SUPPORTED"
    locally_resolved = (risk_type == "automatic_renewal" and cancellation) or risk_type == "asymmetric_liability_cap"
    if ((extra_source or conditions or exceptions) and not locally_resolved
            or source and (source.get("continuation") or _CROSS_REFERENCE.search(text))):
        status = "REQUIRES_REVIEW"
    if risk_type == "authority_term" and extra_source:
        description = "The grant describes no expiry, while a separate provision sets a duration. Clarify which term controls."
    if absence:
        description = f"A relevant protection may be missing. {description}"
    if not absence and risk_type in {"uncapped_liability", "asymmetric_liability_cap"}:
        for item in state["sources"]:
            if item is source or not _matches(risk_config()["labels"]["limitation_of_liability"], item["original_text"]):
                continue
            cap_owner = re.search(r"\b(supplier|vendor|client|customer|employer|employee)['’]s (?:aggregate )?liability", item["original_text"], re.I)
            if cap_owner and party[1] != "unknown" and _party_role(cap_owner[1]) != party[1]:
                continue
            status = "REQUIRES_REVIEW"
            conditions.append("A separate limit may cover the same party or apply across the agreement.")
            break
    title = rule["name"]
    if risk_type == "automatic_renewal" and cancellation:
        title = "Automatic renewal with a restrictive cancellation window"
        description = f"The agreement renews unless the {cancellation[1]} gives notice at least {cancellation[2]} days before expiry."
    return _make_finding(
        state, risk_type=risk_type, title=title, level=level, labels=labels,
        method="missing_provision" if absence else "rule_based", evidence=evidence, party=party,
        explanation=description, impact=rule.get("impact_template", "Review the potential exposure.").format(**values),
        mitigation=rule.get("recommendation_template", "Clarify the condition and responsibilities.").format(**values),
        status=status, rule=rule, conditions=conditions, exceptions=exceptions,
        assumptions=["Remaining qualifiers or exceptions may change the result."] if status == "REQUIRES_REVIEW" else None,
        absence=absence,
    )


def _rule_findings(state):
    findings = []
    rules = [rule for rule in category_rules(state["category"]) if not
             (rule.get("missing_when_all_text_lacks") or rule.get("missing_when_segment_type_absent"))]
    for source in state["sources"]:
        raw = source["original_text"]
        if source["segment_type"] not in _OPERATIVE or not is_reliable_source_text(raw):
            continue
        text = normalize(raw)
        labels = set(state["labels"][source["source_chunk_id"]])
        expanded = labels | set().union(*(_CLAUSE_ALIASES.get(label, set()) for label in labels))
        for rule in rules:
            allowed = set(rule.get("applies_to_clause_types", [])) - {"other"}
            if allowed and "*" not in allowed and not (allowed & expanded):
                continue
            if not _matches(rule.get("patterns", []), text):
                continue
            requires = rule.get("requires", [])
            if (requires and not _matches(requires, text)) or _matches(rule.get("exclusions", []), text):
                continue
            # Some rules intentionally detect a prohibition (e.g. non-compete or erasure).
            # A negated grant is allowed only when the rule explicitly matches the negation.
            negated = _NEGATED_MODAL.search(text)
            if negated and not any(
                match and match.start() <= negated.start() < match.end() and re.search(r"\bnot\b", match[0], re.I)
                for pattern in rule.get("patterns", []) if (match := _regex(pattern).search(text))
            ):
                continue
            extra = None
            if rule.get("risk_type") == "authority_term":
                extra = next((item for item in state["sources"] if
                              item["source_chunk_id"] != source["source_chunk_id"]
                              and _matches([r"\bauthority (?:continues|remains|expires)\b"], item["original_text"])
                              and "duration" in _facts(item["original_text"])), None)
            candidate = _from_rule(state, rule, source, extra_source=extra)
            if candidate:
                findings.append(candidate)
    for finding in list(findings):
        if finding.risk_type != "uncapped_liability" or not finding.source_evidence:
            continue
        first = next(item for item in state["sources"] if item["source_chunk_id"] == finding.source_evidence[0].chunk_id)
        actor = re.search(r"\b(supplier|client|customer|vendor) (?:shall be|is) liable", normalize(first["original_text"]))
        if not actor:
            continue
        for other in state["sources"]:
            if not first.get("clause_number") or other.get("clause_id") != first.get("clause_id"):
                continue
            cap = re.search(r"\b(supplier|client|customer|vendor)['’]s aggregate liability (?:shall not exceed|is capped at)", normalize(other["original_text"]))
            if cap and _party_role(cap[1]) != _party_role(actor[1]):
                rule = {"id": "ASYMMETRIC_LIABILITY_CAP", "name": "Different liability limits for the parties",
                        "risk_type": "asymmetric_liability_cap", "severity": "HIGH", "party_perspective": actor[1],
                        "description_template": "One party assumes uncapped liability while the other has an express aggregate limit.",
                        "impact_template": "The parties bear different maximum exposures.",
                        "recommendation_template": "Review both limits together and clarify any exceptions."}
                findings.append(_from_rule(state, rule, first, extra_source=other))
                break
    findings.extend(_universal_profile_risks(state))
    return findings


def _universal_profile_risks(state) -> list[RiskFinding]:
    """Profile-driven universal risk checks bounded strictly to verified original passages."""
    sources = state["sources"]
    findings: list[RiskFinding] = []
    corpus = normalize(" ".join(item["original_text"] for item in sources))

    for source in sources:
        if source["segment_type"] not in _OPERATIVE:
            continue
        raw = source["original_text"]
        if not is_reliable_source_text(raw):
            continue
        text = normalize(raw)
        labels = state["labels"].get(source["source_chunk_id"], [])

        # 1. Incomplete execution / placeholder detection (operative clauses only; form signature lines handled separately)
        if re.search(r"\[(?:tbd|insert[^\]]*|date|amount|•)\]|_{4,}|\bto be mutually agreed\b|\bunsigned\b", raw, re.I):
            if ev := _evidence(source, sources, state["document_id"]):
                findings.append(_make_finding(
                    state, risk_type="incomplete_execution_or_placeholder",
                    title="Placeholder or incomplete execution term",
                    level="medium", labels=labels or ["general_provisions"], method="rule_based",
                    evidence=[ev], party=("Both parties", "both parties"), status="REQUIRES_REVIEW",
                    explanation="This clause contains a blank placeholder, TBD marker, or incomplete execution detail.",
                    impact="Unresolved blanks or missing signatures may leave material terms unenforceable.",
                    mitigation="Replace placeholders with exact agreed values and confirm execution before signing.",
                ))

        # 2. Ambiguous timing or discretionary payment/termination terms
        if (set(labels) & {"payment", "termination", "rent", "security_deposit"}) and re.search(
            r"\b(?:from time to time|as may be determined|within a reasonable time|at (?:its|the company's|landlord's|client's) sole discretion)\b",
            text,
        ) and not re.search(r"\b\d+\s+(?:calendar\s+|business\s+)?days?\b", text):
            if ev := _evidence(source, sources, state["document_id"]):
                findings.append(_make_finding(
                    state, risk_type="ambiguous_condition_or_deadline",
                    title="Unclear deadline or discretionary condition",
                    level="medium", labels=labels or ["payment"], method="rule_based",
                    evidence=[ev], party=_named_party("counterparty", state["parties"], [raw]), status="REQUIRES_REVIEW",
                    explanation="A material payment or termination condition lacks an objective deadline or fixed standard.",
                    impact="Ambiguous discretion or undefined timing can create disputes over default or due dates.",
                    mitigation="Specify a concrete calendar timeframe (e.g., 15 or 30 days) and objective criteria.",
                ))

    # 3. Undefined capitalized key terms referenced without definition
    has_definitions = any("definition" in state["labels"].get(s["source_chunk_id"], []) or s["segment_type"] == "DEFINITIONS" for s in sources)
    for term in ("Confidential Information", "Background IP", "Service Levels", "Force Majeure", "Personal Data"):
        def_pat = re.compile(rf'(?:["“\']?{re.escape(term)}["”\']?\s+(?:means|shall mean|is defined as|hereinafter))', re.I)
        if not has_definitions and not any(def_pat.search(s["original_text"]) for s in sources):
            usage = next((s for s in sources if re.search(rf"\b{re.escape(term)}\b", s["original_text"]) and s["segment_type"] in _OPERATIVE), None)
            if usage and (ev := _evidence(usage, sources, state["document_id"])):
                findings.append(_make_finding(
                    state, risk_type=f"undefined_term_{term.lower().replace(' ', '_')}",
                    title=f"Capitalized term '{term}' lacks explicit definition",
                    level="informational", labels=state["labels"].get(usage["source_chunk_id"], []) or ["definition"],
                    method="rule_based", evidence=[ev], party=("Both parties", "both parties"), status="REQUIRES_REVIEW",
                    explanation=f"The agreement uses the key term '{term}' without a dedicated definition clause specifying its boundaries.",
                    impact="Scope disputes may arise if parties interpret the undefined term differently.",
                    mitigation=f"Add an explicit definition for '{term}' clarifying inclusions and exclusions.",
                ))

    # 4. Data protection / cybersecurity control check when personal data is processed
    if ("personal data" in corpus or "personal information" in corpus) and not re.search(
        r"\b(?:encryption|security controls?|access controls?|technical and organi[sz]ational measures|breach notification|security incident)\b", corpus
    ):
        usage = next((s for s in sources if re.search(r"\bpersonal (?:data|information)\b", s["original_text"], re.I)), None)
        if usage and (ev := _evidence(usage, sources, state["document_id"])):
            findings.append(_make_finding(
                state, risk_type="data_protection_controls_gap",
                title="Personal data processing lacks security/breach controls",
                level="medium", labels=["data_protection", "cybersecurity"], method="rule_based",
                evidence=[ev], party=("Data Subject / User", "user"), status="REQUIRES_REVIEW",
                explanation="The document addresses personal data or personal information without explicit security safeguards or breach notification obligations.",
                impact="Lack of defined safeguards or breach notice timelines increases regulatory and privacy exposure.",
                mitigation="Add minimum security standards (encryption/access controls) and breach notification timelines.",
            ))
    return findings


_CHECKLIST_ADDITIONS = {
    "employment": ["employment duration", "responsibilities"],
    "business": ["service deliverables"],
    "digital": ["security responsibilities", "service termination", "intellectual property"],
    "confidentiality": ["confidentiality obligations", "permitted disclosures"],
}
_CHECKLIST_SIGNALS = {
    "rent and escalation": ("monthly rent", "rent escalation", "lease rent", "rent is", "rent payable"),
    "lease term and renewal": ("lease term", "tenancy shall commence", "extension or renewal", "renewal", "expiry"),
    "handover condition": ("handover condition", "handover details", "condition photographs", "jointly inspect", "inventory at handover", "condition of the premises", "vacant possession"),
    "dispute resolution": (*_PROVISION_SIGNALS.get("dispute resolution", ()), "exclusive jurisdiction", "resolve a dispute", "direct discussion", "competent courts", "disputes and governing law"),
    "employment duration": ("employment period", "term of employment", "employment shall continue"),
    "responsibilities": ("duties", "responsibilities", "job description"),
    "service deliverables": ("deliverables", "milestones", "statement of work", "deliver the initial", "scope of services"),
    "security responsibilities": ("security measures", "security controls", "access controls", "encryption", "સુરક્ષા પગલાં"),
    "service termination": ("terminate the service", "account suspension", "close the account"),
    "confidentiality obligations": ("shall keep confidential", "confidential information", "गोपनीयता", "ગોપનીય"),
    "permitted disclosures": ("permitted disclosure", "required by law", "court order", "कानून द्वारा आवश्यक"),
    "interest rate and reset": ("interest rate", "benchmark", "ब्याज दर", "વ્યાજ દર"),
    "retention": ("retention", "retain personal data", "કાયમી રીતે રાખ", "डेटा संग्रहण"),
    "user rights and deletion": ("erasure", "delete personal data", "ડેટા કાઢી", "डेटा हटाने"),
    "breach notification": ("data breach", "security incident", "ડેટા ભંગ", "डेटा उल्लंघन"),
    "revocation": ("revoke", "revocation", "withdraw the grant", "cancel this power"),
    "deposit refund timeline": ("refund the balance", "refund the deposit", "return the deposit", "vacates and returns all keys", "itemized statement", "ડિપોઝિટ પરત"),
}
_NON_OPERATIVE_SAMPLE = re.compile(r"\b(?:sample\s+(?:only|document)|not a legal instrument|software testing|must be reviewed for applicable local law)\b", re.I)
_CHECKLIST_RELEVANCE = {
    "children's data": ("child", "parental consent", "minor user"),
    "cross-border transfer": ("international transfer", "cross-border", "outside the country", "foreign processor"),
    "third-party sharing": ("third party", "external provider", "subprocessor", "data sharing"),
    "related-party transactions": ("related party", "affiliate", "conflict of interest"),
    "registration and stamp duty": ("stamp duty", "registration", "registered lease"),
    "verification or attestation": ("attest", "verification", "notari"),
    "provident fund": ("provident fund", "pf contribution", "statutory benefits"),
    "gratuity": ("gratuity", "retirement benefit", "long-service benefit"),
    "posh and grievance": ("grievance", "sexual harassment", "posh", "internal committee"),
}
_NONPROVISION = re.compile(r"\b(?:no|without|not provided|not specified|to be agreed|to be determined)\b", re.I)


def _missing_findings(state):
    sources = state["sources"]
    operative_sources = [
        item for item in sources
        if item["segment_type"] != "PREAMBLE"
        and not _NON_OPERATIVE_SAMPLE.search(item["original_text"])
    ]
    corpus = normalize(" ".join(item["original_text"] for item in operative_sources))
    clause_text_by_sec = defaultdict(str)
    for item in operative_sources:
        sec_key = str(item.get("section") or "").casefold()
        if sec_key:
            clause_text_by_sec[sec_key] += " " + normalize(item["original_text"])
    category = state["category"]
    covered = state["coverage"]["complete"] and state["category_confirmed"]
    segment_types = {item["segment_type"] for item in sources}
    findings, provisions = [], []
    scope = {
        "source": "all authorized extracted passages, including definitions, schedules and annexures",
        "passages": len(sources), "extraction_coverage": state["coverage"],
        "category_confirmed": state["category_confirmed"],
    }
    references = {
        match[0].casefold() for item in sources for match in _INCORPORATED.finditer(item["original_text"])
        if _CROSS_REFERENCE.search(item["original_text"])
    }
    available = {(item.get("section") or "").casefold() for item in sources} | {
        (item.get("clause_number") or "").casefold() for item in sources
    }
    has_unresolved_reference = bool(references - available)
    covered = covered and not has_unresolved_reference
    scope["unresolved_references"] = sorted(references - available)
    for rule in category_rules(category):
        terms = rule.get("missing_when_all_text_lacks", [])
        segment = rule.get("missing_when_segment_type_absent")
        if (not terms and not segment) or (rule.get("relevance") and not _matches(rule["relevance"], corpus)):
            continue
        if _matches(rule.get("exclusions", []), corpus):
            continue
        if covered and ((terms and not any(normalize(term) in corpus for term in terms))
                        or (segment and segment not in segment_types)):
            finding = _from_rule(
                state, rule,
                absence=scope | {"searched_terms": terms, "reason": "No substantive matching term was identified.",
                                 "expected_segment": segment},
            )
            findings.append(finding)

    names = load_categories()[category].get("required_provisions", []) + _CHECKLIST_ADDITIONS.get(category, [])
    for name in dict.fromkeys(names):
        terms = _CHECKLIST_SIGNALS.get(name, _PROVISION_SIGNALS.get(name, (name,)))
        matching = []
        for item in operative_sources:
            searchable = normalize(f"{item.get('section_title') or ''} {item['original_text']}")
            if any(
                re.search(r"(?<![a-z0-9])" + re.escape(normalize(term)) + r"(?![a-z0-9])", searchable)
                if re.fullmatch(r"[a-z0-9\s\-']+", term, re.I) else normalize(term) in searchable
                for term in terms
            ):
                matching.append(item)
            elif name == "deposit refund timeline":
                sec_ctx = clause_text_by_sec.get(str(item.get("section") or "").casefold(), "")
                if ("deposit" in searchable or "security deposit" in sec_ctx) and re.search(r"\b(?:refund|return)\b", item["original_text"], re.I):
                    matching.append(item)
        if name == "confidential information definition":
            matching = [item for item in operative_sources if re.search(
                r"\bconfidential information[”\"']?\s+(?:means|includes|shall mean)\b", normalize(item["original_text"]))]
        elif name == "return or destruction":
            delivery = [item for item in operative_sources if re.search(
                r"\b(?:shall|must|will) (?:promptly )?(?:return|deliver|destroy|delete)\b.{0,130}\bconfidential information\b",
                normalize(item["original_text"]))]
            matching = delivery + [item for item in matching if item not in delivery]
        if name == "termination":
            operative = [item for item in operative_sources if re.search(r"\b(?:may|shall|can|right to)\s+terminate\b", normalize(item["original_text"]))]
            matching = operative or matching
        if name == "service deliverables":
            operative = [item for item in matching if re.search(r"\b(?:shall|must|will)\s+(?:deliver|develop|provide)\b", normalize(item["original_text"]))]
            matching = operative or matching
        applicable = not _CHECKLIST_RELEVANCE.get(name) or any(term in corpus for term in _CHECKLIST_RELEVANCE[name])
        substantive = next((item for item in matching if is_reliable_source_text(item["original_text"])
                            and not _NONPROVISION.search(item["original_text"])
                            and not re.match(r"^\s*(?:disclaimer|note:|for avoidance of doubt, nothing herein guarantees)", item["original_text"].strip(), re.I)
                            and (pattern := _PROVISION_CONTENT_CHECKS.get(name, r"\S+(?:\s+\S+){3}"))
                            and re.search(pattern, item["original_text"], re.I)), None)
        if name == "confidential information definition":
            substantive = next((item for item in matching if is_reliable_source_text(item["original_text"])), None)
        status = (
            "PRESENT" if substantive else "NEEDS_REVIEW" if not covered or has_unresolved_reference
            else "NOT_APPLICABLE" if not applicable else "PARTIALLY_PRESENT" if matching else "MISSING"
        )
        source = substantive or (matching[0] if matching else None)
        if name == "execution":
            unsigned = next((item for item in matching if re.search(r"\bunsigned\b|\[•\]|____", item["original_text"], re.I)), None)
            if unsigned:
                source, status = unsigned, "PARTIALLY_PRESENT"
        evidence = _evidence(source, sources, state["document_id"]) if source and status in {"PRESENT", "PARTIALLY_PRESENT"} else None
        reasons = {
            "PRESENT": "An operative source passage substantively addresses the provision.",
            "NEEDS_REVIEW": "Extraction, category, or incorporated document coverage is incomplete.",
            "NOT_APPLICABLE": "The extracted agreement does not indicate circumstances relevant to this provision.",
            "PARTIALLY_PRESENT": "A source passage references the topic, disclaimer, or blank detail without complete operative terms.",
            "MISSING": "Complete full-source search across clauses, definitions, and schedules did not find a matching provision.",
        }
        detail = reasons[status]
        if name == "execution" and status == "PARTIALLY_PRESENT" and source and re.search(r"\bunsigned\b", source["original_text"], re.I):
            detail = "A signature block is present and the source says it is unsigned."
        if name == "liability cap" and status == "PRESENT":
            limit = re.search(r"\b(supplier|vendor|client|customer)['’]s aggregate liability", source["original_text"], re.I)
            if limit:
                detail = f"The cited aggregate cap applies to the {limit[1]}. Review other parties’ liability separately."
        if name == "confidentiality" and status == "PRESENT":
            if re.search(r"\bno corresponding confidentiality obligation\b", corpus):
                detail = "Confidentiality duties are present and asymmetric."
        provisions.append({
            "id": re.sub(r"\W+", "_", name).strip("_"), "name": name, "provision_name": name, "status": status,
            "legacy_status": {"PARTIALLY_PRESENT": "PARTIAL", "NEEDS_REVIEW": "UNVERIFIABLE"}.get(status, status),
            "details": detail, "search_scope": scope | {"searched_terms": list(terms)},
            "why_it_matters": "Clear terms help the parties understand their rights and obligations.",
            "recommendation": "Review the provision and clarify scope, responsibilities, and exceptions."
            if status in {"MISSING", "PARTIALLY_PRESENT", "NEEDS_REVIEW"} else "",
            "supporting_text": evidence.source_excerpt if evidence else "",
            "clause_reference": evidence.clause_number if evidence else None,
            "actual_section_number": evidence.clause_number if evidence else None,
            "actual_section_heading": evidence.section_title if evidence else None,
            "page": evidence.page_number if evidence else None,
            "source_evidence": [evidence.model_dump()] if evidence else [],
        })
    # A presence determination based on exact evidence is shared by the
    # checklist and absence rules.
    present = {item["id"] for item in provisions if item["status"] == "PRESENT"}
    covered_provisions = {"nda_no_return_destruction": "return_or_destruction",
                          "nda_no_legal_disclosure_carveout": "legal_disclosure_carve_out"}
    findings = [finding for finding in findings if covered_provisions.get(finding.risk_type) not in present]
    return findings, provisions, "completed" if covered else "needs_review"

_CROSS_FACTS = {
    "payment": ("duration", "money"),
    "termination": ("duration",),
    "renewal": ("duration",),
    "liability": ("money",),
    "term": ("duration", "date"),
}
_FRAGMENT = re.compile(
    r"\b(?:except|unless|subject to|provided that|for (?:the )?(?:first|initial|subsequent)\b)\b", re.I,
)
_INCORPORATED = re.compile(r"\b(?:schedule|annex(?:ure)?|appendix)\s+([a-z0-9]+)\b", re.I)


def _cross_clause_findings(state):
    groups = defaultdict(list)
    for source in state["sources"]:
        raw = source["original_text"]
        if source["segment_type"] not in _OPERATIVE or not is_reliable_source_text(raw) or _FRAGMENT.search(raw):
            continue
        labels = state["labels"][source["source_chunk_id"]]
        normalized = re.sub(r"^\s*\d+(?:\.\d+)*[.)]\s*", "", normalize(raw))
        facts = _facts(raw)
        # Section headings identify evidence but do not qualify the obligation.
        if source.get("section_title") and "\n" in raw:
            heading, body = raw.split("\n", 1)
            if normalize(heading).endswith(normalize(source["section_title"])):
                normalized = normalize(body)
        for label in labels:
            for kind in _CROSS_FACTS.get(label, ()):
                if kind in facts:
                    signature = _clause_fingerprint(normalized, kind)
                    if "<value>" in signature:
                        groups[label, kind, signature].append((source, frozenset(facts[kind])))
        if "jurisdiction" in labels and (match := re.search(
            r"\b(?:courts? of|exclusive jurisdiction of courts? (?:in|at))\s+([a-z][a-z .'-]+)", normalized
        )):
            groups["jurisdiction", "forum", normalized[:match.start(1)]].append((source, frozenset({match[1].strip(". ")})))
        if "definition" in labels and (match := re.fullmatch(
            r'[“"\']?([\w -]{2,50})[”"\']?\s+(?:means|shall mean|is defined as)\s+(.+)', normalized
        )):
            groups["definition", "definition", match[1]].append((source, frozenset({match[2].strip(". ")})))
        if "confidentiality" in labels and (match := re.search(r"\b(shall|may|must) (not )?disclose\b", normalized)):
            signature = normalized[:match.start()] + "<permission>" + normalized[match.end():]
            groups["confidentiality", "permission", signature].append((source, frozenset({"denied" if match[2] else "allowed"})))

    # Universal Cross-Clause Checks:
    # A. Termination vs Renewal notice period conflict across separate clauses
    term_notices = []
    renewal_notices = []
    cap_sources = []
    unlimited_sources = []
    duty_claims: dict[str, list[tuple[dict, str]]] = defaultdict(list)

    for source in state["sources"]:
        raw = source["original_text"]
        if source["segment_type"] not in _OPERATIVE or not is_reliable_source_text(raw):
            continue
        norm = normalize(raw)
        labels = set(state["labels"].get(source["source_chunk_id"], []))
        facts = _facts(raw)
        if "termination" in labels and "duration" in facts and re.search(r"\b(?:notice|terminate)\b", norm):
            term_notices.append((source, frozenset(facts["duration"])))
        if ("renewal" in labels or "term" in labels) and "duration" in facts and re.search(
            r"\b(?:renew\w*|non-?renewal|lock-in).{0,55}\b(?:notice|\d)|(?:prior|advance)\s+written\s+notice.{0,35}\b(?:before|prior to)\s+(?:expiry|renewal)",
            norm,
        ):
            renewal_notices.append((source, frozenset(facts["duration"])))
        if _matches(risk_config()["labels"]["limitation_of_liability"], norm):
            cap_sources.append(source)
        if re.search(r"\bunlimited liability\b|\bindemnify.{0,80}(?:all|any)\s+losses\b", norm) and not re.search(r"\bsubject to\b|\bcap(?:ped)? at\b", norm):
            unlimited_sources.append(source)
        for duty in ("repairs", "maintenance", "stamp duty", "registration", "insurance", "property tax"):
            duty_match = re.search(rf"\b(?:the )?(landlord|lessor|tenant|lessee|supplier|vendor|client|customer|employer|employee)\s+(?:shall|must|is responsible (?:to|for)).{{0,50}}\b{duty}\b", norm)
            if duty_match:
                duty_claims[duty].append((source, _party_role(duty_match[1])))

    findings = []
    seen_pairs: set[tuple[str, str, str]] = set()
    if term_notices and renewal_notices:
        t_src, t_vals = term_notices[0]
        r_src, r_vals = renewal_notices[0]
        if t_src["clause_id"] != r_src["clause_id"] and t_vals != r_vals:
            evs = [e for e in (_evidence(t_src, state["sources"], state["document_id"]), _evidence(r_src, state["sources"], state["document_id"])) if e]
            if len(evs) == 2:
                seen_pairs.add(("termination_renewal", t_src["source_chunk_id"], r_src["source_chunk_id"]))
                findings.append(_make_finding(
                    state, risk_type="conflicting_termination_renewal",
                    title="Termination notice period differs from renewal/lock-in window",
                    level="medium", labels=["termination", "renewal"], method="cross_clause",
                    evidence=evs, party=("Both parties", "both parties"), status="REQUIRES_REVIEW",
                    contradiction_status="POTENTIAL_CONFLICT",
                    explanation="The termination clause and renewal/term clause specify different notice or duration periods.",
                    impact="Parties may dispute which notice deadline governs at contract expiration.",
                    mitigation="Harmonize termination and renewal notice timelines explicitly.",
                ))

    if cap_sources and unlimited_sources:
        c_src, u_src = cap_sources[0], unlimited_sources[0]
        if c_src["clause_id"] != u_src["clause_id"]:
            evs = [e for e in (_evidence(c_src, state["sources"], state["document_id"]), _evidence(u_src, state["sources"], state["document_id"])) if e]
            if len(evs) == 2:
                findings.append(_make_finding(
                    state, risk_type="conflicting_liability_cap_and_indemnity",
                    title="Liability cap conflicts with uncapped indemnity or unlimited liability wording",
                    level="high", labels=["liability", "indemnity"], method="cross_clause",
                    evidence=evs, party=("Both parties", "both parties"), status="REQUIRES_REVIEW",
                    contradiction_status="POTENTIAL_CONFLICT",
                    explanation="One provision caps aggregate liability while a separate provision assumes uncapped indemnification or unlimited liability without cross-referencing a carve-out.",
                    impact="Ambiguous precedence between indemnity and liability cap clauses leaves total exposure uncertain.",
                    mitigation="Expressly clarify whether indemnification obligations sit inside or outside the liability cap.",
                ))

    for duty, assignments in duty_claims.items():
        distinct_roles = {role for _, role in assignments if role != "unknown"}
        if len(distinct_roles) >= 2:
            s1, r1 = assignments[0]
            s2, r2 = next((s, r) for s, r in assignments[1:] if r != r1 and r != "unknown")
            evs = [e for e in (_evidence(s1, state["sources"], state["document_id"]), _evidence(s2, state["sources"], state["document_id"])) if e]
            if len(evs) == 2:
                findings.append(_make_finding(
                    state, risk_type=f"conflicting_party_duty_{duty.replace(' ', '_')}",
                    title=f"Conflicting party responsibility for {duty}",
                    level="medium", labels=["obligations"], method="cross_clause",
                    evidence=evs, party=("Both parties", "both parties"), status="REQUIRES_REVIEW",
                    contradiction_status="POTENTIAL_CONFLICT",
                    explanation=f"Separate clauses assign responsibility for {duty} to different parties ({r1.title()} vs {r2.title()}).",
                    impact="Unclear allocation of contractual obligations invites performance disputes.",
                    mitigation=f"Clarify explicitly which party bears {duty} obligations and reconcile conflicting clauses.",
                ))

    override_sources = [source for source in state["sources"] if is_reliable_source_text(source["original_text"])
                        and _OVERRIDES.search(source["original_text"])]
    for (label, field, _signature), group in groups.items():
        if len({value for _, value in group}) < 2:
            continue
        # Where an express amendment addresses this topic or names one of these clauses,
        # defer the precedence question to the semantic stage.
        if any(
            label in state["labels"][item["source_chunk_id"]] or any(
                source.get("clause_number") and re.search(
                    r"\b(?:section|clause|schedule)\s+" + re.escape(source["clause_number"]) + r"(?!\d|\.\d)",
                    item["original_text"], re.I,
                )
                for source, _ in group
            ) for item in override_sources
        ):
            continue
        first, value = group[0]
        second = next(source for source, values in group[1:] if values != value)
        evidence = [_evidence(item, state["sources"], state["document_id"]) for item in (first, second)]
        if any(item is None for item in evidence):
            continue
        section_ids = {first.get("clause_number"), second.get("clause_number")}
        equal_priority = next((item for item in state["sources"]
                              if None not in section_ids and len(section_ids) == 2
                              and item.get("clause_number") in section_ids
                              and re.search(r"\bequal (?:contractual )?priority\b", normalize(item["original_text"]))
                              and any(re.search(r"\b(?:clause|section) " + re.escape(number) + r"(?![\d.])",
                                                normalize(item["original_text"]))
                                      for number in section_ids - {item["clause_number"]})), None)
        priority_evidence = _evidence(equal_priority, state["sources"], state["document_id"]) if equal_priority else None
        confirmed = priority_evidence is not None
        if priority_evidence:
            evidence.append(priority_evidence)
        party = _named_party("both parties", state["parties"], [])
        findings.append(_make_finding(
            state, risk_type=f"conflicting_{label}_{field}", title=f"{'Confirmed textual' if confirmed else 'Potential'} conflict in {label.replace('_', ' ')} terms",
            level="high" if label in {"payment", "liability", "termination", "jurisdiction"} else "medium",
            labels=[label], method="cross_clause", evidence=evidence, party=party, status="SUPPORTED" if confirmed else "REQUIRES_REVIEW",
            contradiction_status="CONFIRMED_TEXTUAL_CONFLICT" if confirmed else "POTENTIAL_CONFLICT",
            explanation="The provisions specify different values and expressly have equal priority." if confirmed else "Two passages use parallel language but specify different terms. Their applicability or priority needs clarification.",
            impact="The parties may apply different requirements to the same obligation.",
            mitigation="Identify the controlling provision and reconcile the inconsistent wording.",
            assumptions=[] if confirmed else ["The cited provisions appear to govern the same obligation. Confirm whether their scope differs."],
        ))
    return findings


_RISK_TYPE_ALIASES = {
    "unlimited_liability": "uncapped_liability", "uncapped_financial_exposure": "uncapped_liability",
    "one_sided_indemnification": "broad_indemnification", "broad_indemnity": "broad_indemnification",
    "unilateral_amendment": "unilateral_modification", "unilateral_terms_changes": "unilateral_modification",
    "automatic_subscription_renewal": "automatic_renewal", "indefinite_retention": "data_retention_or_erasure",
}


def _semantic_findings(state):
    observed, status, calls = review_semantic_risks(
        state["sources"], state["category"], sorted(risk_config()["labels"]), state["parties"],
        list(dict.fromkeys(rule.get("risk_type", rule["id"].lower()) for rule in category_rules(state["category"]))),
    )
    findings = []
    for candidate, verdict in observed:
        evidence = [
            _evidence(state["by_id"][key], state["sources"], state["document_id"])
            for key in candidate.source_ids if key in state["by_id"]
        ]
        if len(evidence) != len(candidate.source_ids) or any(item is None for item in evidence):
            continue
        statements = [candidate.title, candidate.description, candidate.why_it_matters, candidate.potential_impact,
                      candidate.mitigation, candidate.suggested_revision, *candidate.assumptions]
        if any(_LEGAL_ASSERTION.search(text) for text in statements):
            continue
        party = _named_party(candidate.affected_party, state["parties"],
                             [item.source_excerpt for item in evidence], require_source=True)
        if party[1] == "unknown" and normalize(candidate.affected_party) not in {"unknown", "unclear"}:
            continue
        labels = [label for label in candidate.clause_labels if label in risk_config()["labels"]]
        if not labels:
            continue
        raw_type = re.sub(r"[^a-z0-9]+", "_", normalize(candidate.risk_type)).strip("_")
        if not raw_type:
            continue
        family = _RISK_TYPE_ALIASES.get(raw_type, raw_type)
        if family in {"uncapped_liability", "broad_indemnification", "common_broad_waiver"}:
            actor = _ACTOR.search(evidence[0].source_excerpt)
            if actor:
                actual = _named_party(actor[1].strip(), state["parties"], [evidence[0].source_excerpt])
                if actual[1] != "unknown" and party[1] != actual[1]:
                    continue
        confirmed = verdict == "SUPPORTED"
        # Model severity is advisory. High and critical require a supported
        # financial or rights impact and critical is reserved for explicit
        # high-exposure rule families.
        severity = candidate.suggested_severity
        rule = next((rule for rule in category_rules(state["category"])
                     if rule.get("risk_type", rule["id"].lower()) == family), None)
        if rule:
            bands = list(risk_config()["scoring"]["bands"])
            severity = bands[min(bands.index(severity), bands.index(rule["severity"].lower()))]
        elif severity == "critical" or severity == "high" and not (
            {"payment", "liability", "indemnity", "authority", "termination", "data_protection"} & set(labels)
        ):
            severity = "medium"
        if not confirmed:
            # Preserve review concerns with original text, without displaying the unverified assertion.
            findings.append(_make_finding(
                state, risk_type=family, title="Contract term requires review", level=severity,
                labels=labels, method="semantic", evidence=evidence, party=("Unknown", "unknown"),
                explanation="The cited wording could not be conclusively interpreted from the available context.",
                impact="The scope of the obligation remains uncertain.", mitigation="Confirm scope and exceptions with the parties.",
                status="REQUIRES_REVIEW",
            ))
            continue
        findings.append(_make_finding(
            state, risk_type=family, title=candidate.title,
            level=severity, labels=labels, method="semantic", evidence=evidence, party=party,
            explanation=candidate.description, impact=f"{candidate.why_it_matters} {candidate.potential_impact}",
            mitigation=candidate.mitigation, conditions=candidate.conditions, exceptions=candidate.exceptions,
            assumptions=candidate.assumptions, suggested_revision=candidate.suggested_revision,
            clarification_questions=candidate.clarification_questions,
        ))
    return findings, (status if not any(f.validation_status == "REQUIRES_REVIEW" for f in findings)
                      else "partial"), calls


def _deduplicate(findings: list[RiskFinding]) -> list[RiskFinding]:
    result = []
    for candidate in findings:
        current_ids = {item.sentence_id for item in candidate.source_evidence}
        existing = next((finding for finding in result if
                         finding.risk_type == candidate.risk_type
                         and (finding.affected_party_role == candidate.affected_party_role or
                              "unknown" in {finding.affected_party_role, candidate.affected_party_role})
                         and (current_ids & {item.sentence_id for item in finding.source_evidence}
                              or not current_ids and not finding.source_evidence)), None)
        if not existing:
            result.append(candidate)
            continue
        for name in ("detection_methods", "rule_ids", "clause_labels", "conditions", "exceptions", "assumptions"):
            values = [*getattr(existing, name), *getattr(candidate, name)]
            setattr(existing, name, list(dict.fromkeys(values)))
        existing.rule_versions |= candidate.rule_versions
        existing.source_evidence = list({item.chunk_id: item for item in
                                         [*existing.source_evidence, *candidate.source_evidence]}.values())
        if existing.affected_party_role == "unknown" and candidate.validation_status == "SUPPORTED":
            existing.affected_party, existing.affected_party_role = candidate.affected_party, candidate.affected_party_role
            existing.party_perspective = candidate.affected_party
        if existing.risk_level != candidate.risk_level and "semantic" in candidate.detection_methods:
            existing.assumptions.append("The detection methods suggested different impact bands. Review the severity.")
            existing.requires_legal_review = True
        if candidate.validation_status == "REQUIRES_REVIEW":
            existing.validation_status = "REQUIRES_REVIEW"
            existing.confidence_level = "LOW"
            existing.requires_legal_review = True
    return result


class RiskState(TypedDict, total=False):
    document_id: str
    category: str
    category_confirmed: bool
    sources: list[dict]
    by_id: dict[str, dict]
    labels: dict[str, list[str]]
    parties: list[dict]
    perspective: str
    coverage: dict
    rules: tuple[list[RiskFinding], str]
    semantic: tuple[list[RiskFinding], str, int]
    missing: tuple[list[RiskFinding], list[dict], str]
    cross: tuple[list[RiskFinding], str]
    result: RiskAnalysisResult


def _prepare(state: RiskState):
    sources = state["sources"]
    if any(item["document_id"] != state["document_id"] for item in sources):
        raise ValueError("Risk evidence is outside the authorized document.")
    by_id = {item["source_chunk_id"]: item for item in sources}
    if len(by_id) != len(sources):
        raise ValueError("Risk evidence has duplicate source identifiers.")
    return {"by_id": by_id, "labels": classify_risk_clauses(sources, state["category"])}


def _stage(operation, state, fallback):
    try:
        return operation(state)
    except Exception as exc:
        logger.warning("risk_stage_failed stage=%s type=%s", operation.__name__, type(exc).__name__)
        return fallback


def _run_rules(state):
    return {"rules": _stage(lambda s: (_rule_findings(s), "completed"), state, ([], "failed"))}


def _run_semantic(state):
    return {"semantic": _stage(_semantic_findings, state, ([], "failed", 0))}


def _run_missing(state):
    return {"missing": _stage(_missing_findings, state, ([], [], "failed"))}


def _run_cross(state):
    return {"cross": _stage(lambda s: (_cross_clause_findings(s), "completed"), state, ([], "failed"))}


def score_findings(findings, scoring):
    """Assign deterministic bounded contributions, counting related risks once and keeping low-confidence findings un-scored."""
    weights = {"HIGH": 1, "MEDIUM": 0.85, "LOW": 0.7}
    eligible = sorted(
        (
            item for item in findings
            if item.validation_status == "SUPPORTED"
            and item.confidence_level in {"HIGH", "MEDIUM"}
            and item.risk_level != "informational"
        ),
        key=lambda item: (-round(item.risk_score * weights[item.confidence_level]), item.risk_id),
    )
    for item in findings:
        item.score_contribution = 0
        item.score_reason = "Evidence review or provision search does not contribute."
    if not eligible:
        return eligible, 0, 0
    strongest = eligible[0]
    base = round(strongest.risk_score * weights[strongest.confidence_level])
    strongest.score_contribution = base
    strongest.score_reason = "Strongest supported finding, weighted by evidence confidence."
    related = {"asymmetric_liability_cap": "uncapped_liability"}
    seen = {related.get(strongest.risk_type, strongest.risk_type)}
    extra = 0
    for item in eligible[1:]:
        group = related.get(item.risk_type, item.risk_type)
        if group in seen:
            item.score_reason = "Related exposure already counted."
            continue
        seen.add(group)
        budget = min(scoring["max_additional_points"], 100 - base) - extra
        points = min(round(scoring["corroboration_points"] * weights[item.confidence_level]), budget)
        item.score_contribution = points
        item.score_reason = "Distinct supported exposure." if points else "Additional contribution cap reached."
        extra += points
    return eligible, base, extra


def _evidence_matches_registry(finding, state):
    if finding.validation_status == "POTENTIALLY_MISSING":
        return True
    if not finding.source_evidence:
        return False
    for citation in finding.source_evidence:
        source = state["by_id"].get(citation.chunk_id)
        if not source or citation.document_id != state["document_id"]:
            return False
        if any(getattr(citation, field) != source[key] for field, key in (
            ("clause_id", "clause_id"), ("clause_number", "clause_number"),
            ("sentence_id", "sentence_id"), ("page_number", "page_number"),
        )):
            return False
        relative_start = citation.char_start - source["char_start"]
        relative_end = citation.char_end - source["char_start"]
        if not 0 <= relative_start < relative_end <= len(source["original_text"]):
            return False
        if source["original_text"][relative_start:relative_end] != citation.source_excerpt:
            return False
    return True


def _complete(state):
    rule_findings, rules_status = state["rules"]
    semantic_findings, semantic_status, calls = state["semantic"]
    omissions, assessments, missing_status = state["missing"]
    cross_findings, cross_status = state["cross"]
    candidates = [*rule_findings, *cross_findings, *semantic_findings, *omissions]
    verified = [item for item in candidates if _evidence_matches_registry(item, state)]
    findings = _deduplicate(verified)
    rejected_evidence = len(candidates) - len(verified)
    stages = {
        "category_detection": "completed" if state["category_confirmed"] else "unverifiable",
        "extraction_quality": "completed" if state["coverage"]["complete"] else "unverifiable",
        "multi_label_classification": "completed", "rules": rules_status, "semantic": semantic_status,
        "missing_provisions": missing_status, "cross_clause": cross_status, "evidence_and_scoring": "completed",
    }
    partial = rejected_evidence > 0 or any(status != "completed" for status in stages.values())
    limitations = []
    if rejected_evidence:
        limitations.append(f"{rejected_evidence} findings were withheld because their citations could not be matched.")
    if semantic_status != "completed":
        limitations.append(f"Semantic detection or independent verification is {semantic_status.replace('_', ' ')}.")
    if not state["coverage"]["complete"]:
        limitations.append("Extraction coverage is incomplete or uncertain. Absence findings are withheld.")
    if not state["category_confirmed"]:
        limitations.append("Document type is uncertain. Review category-dependent findings.")
    if missing_status == "unverifiable" and state["category_confirmed"] and state["coverage"]["complete"]:
        limitations.append("Referenced schedules or attachments could not be located in the extracted text.")
    if any(status == "failed" for status in stages.values()):
        limitations.append("At least one detection stage failed. Available findings are preserved.")

    scoring = risk_config()["scoring"]
    eligible, base, extra = score_findings(findings, scoring)
    if any(finding.validation_status == "REQUIRES_REVIEW" for finding in findings):
        limitations.append("Findings requiring review are shown separately from the evidence-supported score.")
    uncertain = partial or any(finding.validation_status in {"REQUIRES_REVIEW", "POTENTIALLY_MISSING"} for finding in findings)
    score = min(100, base + extra) if eligible or not uncertain else None
    statuses = ["critical", "high", "medium", "low", "informational"]
    level = next((band for band in ("critical", "high", "medium", "low") if base >= scoring["bands"][band]), "low")
    breakdown = {band: sum(item.risk_level == band for item in findings) for band in statuses}
    sub_scores = {}
    weights = {"HIGH": 1, "MEDIUM": 0.85, "LOW": 0.7}
    for item in eligible:
        label = item.clause_type.replace("_", " ").title()
        weighted = round(item.risk_score * weights[item.confidence_level])
        sub_scores[label] = max(sub_scores.get(label, 0), weighted)
    status = "unverifiable" if not state["sources"] else "partial" if partial else "complete"
    logger.info("risk_analysis status=%s findings=%d semantic_calls=%d", status, len(findings), calls)
    return {"result": RiskAnalysisResult(
        document_id=state["document_id"], overall_risk_score=score, overall_risk_level=level,
        total_risks_found=len(findings), risk_breakdown=breakdown,
        category_counts=dict(Counter(item.risk_category for item in findings)), findings=findings, provisions=assessments,
        disclaimer=LEGAL_DISCLAIMER, summary=f"{len(findings)} contractual risk or review findings. Analysis status: {status}.",
        sub_scores=sub_scores, perspective=state["perspective"], analysis_status=status, stages=stages,
        limitations=limitations, extraction_coverage=state["coverage"], analysis_version=risk_config()["version"],
        provider_calls=calls, labels_by_source=state["labels"],
    )}


_workflow = StateGraph(RiskState)
for name, node in (("prepare", _prepare), ("rules", _run_rules), ("semantic", _run_semantic),
                   ("missing", _run_missing), ("cross", _run_cross), ("finalize", _complete)):
    _workflow.add_node(name, node)
_workflow.set_entry_point("prepare")
_branches = ["rules", "semantic", "missing", "cross"]
for branch in _branches:
    _workflow.add_edge("prepare", branch)
_workflow.add_edge(_branches, "finalize")
_workflow.add_edge("finalize", END)
risk_graph = _workflow.compile()


def analyze_document_risk(
    sources: list[dict], document_id: str, *, category_id="general_other",
    category_confirmed=False, coverage: dict | None = None, parties: list[dict] | None = None,
    perspective: str | None = None,
) -> RiskAnalysisResult:
    start = monotonic()
    sources = [item | {"chunk_index": i} for i, item in enumerate(sources)]
    category = category_id if category_id in load_categories() else "general_other"
    normalized_parties = [
        {"name": str(party.get("name") or "").strip(), "role": str(party.get("role") or "Unknown")}
        for party in parties or [] if party.get("name")
    ]
    if isinstance(coverage, dict) and coverage.get("complete") and any(
        not is_reliable_source_text(item["original_text"]) for item in sources
    ):
        coverage = coverage | {"complete": False, "filtered_passages": True}
    result = risk_graph.invoke({
        "document_id": document_id, "category": category, "category_confirmed": category_confirmed,
        "coverage": coverage or {"complete": False, "reason": "Extraction coverage was not supplied."},
        "sources": sources, "parties": normalized_parties, "perspective": perspective or "All parties",
    })["result"]
    logger.info("risk_analysis_latency_ms=%.1f", (monotonic() - start) * 1000)
    return result
