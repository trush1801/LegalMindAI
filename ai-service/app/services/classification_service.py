"""
Document Classification Service
Hierarchical legal document classification for LegalMind AI.

Supported Categories:
  1. Business Agreement (MSA, SOW, Vendor, Software Development Services)
  2. Employment Contract & Covenants
  3. Non-Disclosure Agreement (NDA)
  4. Property & Commercial Lease
  5. Corporate & Shareholder Agreement
  6. Financial & Loan Agreement
  7. Digital, Privacy & Terms of Service
  8. Legal & Power of Attorney
  9. General / Other Agreement
"""

import re
import logging
from dataclasses import dataclass, asdict
from pathlib import Path
from types import MappingProxyType
from typing import Any

logger = logging.getLogger(__name__)

CATEGORY_TAXONOMY = {
    "business": {
        "primary_category": "Business Agreement",
        "subtypes": [
            ("Software Development Services Agreement", "Services / Vendor Agreement", [
                "software development", "software development services", "web-based", "source code",
                "deliverables", "milestone", "acceptance testing", "development services",
                "software services agreement", "software services"
            ]),
            ("Master Services Agreement (MSA)", "Services / Vendor Agreement", [
                "master services agreement", "statement of work", "sow", "scope of services", "msa", "services agreement"
            ]),
            ("Vendor / Supplier Agreement", "Supply & Procurement", [
                "vendor agreement", "supplier agreement", "supply agreement", "purchase order"
            ]),
            ("Service Level Agreement (SLA)", "Services / Operations", [
                "service level agreement", "sla", "uptime", "availability", "service credits"
            ]),
            ("Consulting Agreement", "Professional Services", [
                "consulting agreement", "consultancy agreement", "consultant"
            ]),
        ],
        "default_subtype": "General Business Contract",
        "default_related": "Commercial / Trade Agreement",
    },
    "employment": {
        "primary_category": "Employment Contract & Covenants",
        "subtypes": [
            # Employment NDA must be checked BEFORE generic employment agreement
            # because an employment NDA will match both "employee" and "confidential"
            ("Non-Disclosure Agreement (Employment)", "Information Security & IP", [
                "non-disclosure", "confidentiality agreement", "confidential information",
                "nda", "proprietary information", "trade secret"
            ]),
            ("Employment Agreement", "Labor & HR", [
                "employment agreement", "employment contract", "appointment letter", "offer letter",
                "salary", "probation", "employee", "employer"
            ]),
            ("Non-Compete & Non-Solicitation Agreement", "Restrictive Covenants", [
                "non-compete", "non-solicitation", "restraint of trade", "covenant"
            ]),
            ("Severance Agreement", "Employment Separation", [
                "severance agreement", "separation agreement", "release of claims"
            ]),
        ],
        "default_subtype": "Employment Contract",
        "default_related": "HR & Labor Agreement",
    },
    "confidentiality": {
        "primary_category": "Non-Disclosure Agreement (NDA)",
        "subtypes": [
            ("Mutual Non-Disclosure Agreement", "Information Security & IP", [
                "mutual non-disclosure", "mutual nda", "both parties receive confidential"
            ]),
            ("Unilateral Non-Disclosure Agreement", "Information Security & IP", [
                "non-disclosure agreement", "confidentiality agreement", "proprietary information", "nda"
            ]),
        ],
        "default_subtype": "Non-Disclosure Agreement (NDA)",
        "default_related": "Information Protection Agreement",
    },
    "property": {
        "primary_category": "Property & Commercial Lease",
        "subtypes": [
            ("Commercial Lease Agreement", "Real Estate", [
                "commercial lease", "office lease", "premises", "lessor", "lessee", "rent"
            ]),
            ("Residential Tenancy Agreement", "Real Estate", [
                "tenancy agreement", "rental agreement", "landlord", "tenant"
            ]),
        ],
        "default_subtype": "Lease / Rental Agreement",
        "default_related": "Real Estate Contract",
    },
    "corporate": {
        "primary_category": "Corporate & Shareholder Agreement",
        "subtypes": [
            ("Shareholders Agreement", "Corporate Governance", [
                "shareholders agreement", "sha", "equity shares", "voting rights", "board of directors"
            ]),
            ("Partnership Agreement", "Business Formation", [
                "partnership agreement", "partnership deed", "partners"
            ]),
        ],
        "default_subtype": "Corporate Agreement",
        "default_related": "Governance Contract",
    },
    "financial": {
        "primary_category": "Financial & Loan Agreement",
        "subtypes": [
            ("Loan Agreement", "Credit & Financing", [
                "loan agreement", "borrower", "lender", "principal amount", "interest rate", "repayment"
            ]),
            ("Promissory Note", "Debt Instrument", [
                "promissory note", "promise to pay"
            ]),
        ],
        "default_subtype": "Loan / Credit Agreement",
        "default_related": "Financial Contract",
    },
    "digital": {
        "primary_category": "Digital, Privacy & Terms of Service",
        "subtypes": [
            ("Privacy Policy", "Compliance & Data", [
                "privacy policy", "personal data", "gdpr", "cookies", "data protection"
            ]),
            ("Terms of Service", "Digital Platform Terms", [
                "terms of service", "terms and conditions", "user agreement", "acceptable use"
            ]),
        ],
        "default_subtype": "Terms of Service / Privacy Policy",
        "default_related": "Digital Platform Agreement",
    },
    "legal": {
        "primary_category": "Legal & Power of Attorney",
        "subtypes": [
            ("Power of Attorney", "Authority & Agency", [
                "power of attorney", "poa", "attorney-in-fact", "grant of authority"
            ]),
            ("Settlement Agreement", "Dispute Resolution", [
                "settlement agreement", "release and settlement", "compromise deed"
            ]),
        ],
        "default_subtype": "Legal Document / Instrument",
        "default_related": "Legal Authority Instrument",
    },
}


@dataclass
class ClassificationResult:
    primary_category: str
    subtype:          str
    related_type:     str
    confidence:       float
    evidence:         str

    def to_dict(self) -> dict:
        return asdict(self)


def fallback_classify(title_hint: str = "", declared_type: str = "") -> ClassificationResult:
    """
    Safe fallback classification if full text classification fails or raises an error.
    Inspects title hint and declared type; otherwise safely falls back to General Commercial Agreement.
    Never defaults an unknown document to software_development_agreement.
    """
    title_lower = (title_hint or "").lower().replace("_", " ").replace("-", " ")
    decl_lower = (declared_type or "").lower().strip()

    # 1. Check title_hint for clear keywords across taxonomy
    for cat_key, cat_data in CATEGORY_TAXONOMY.items():
        for subtype_name, related_type, keywords in cat_data["subtypes"]:
            if any(re.search(r'\b' + re.escape(kw) + r'\b', title_lower) for kw in keywords[:3]):
                return ClassificationResult(
                    primary_category=cat_data["primary_category"],
                    subtype=subtype_name,
                    related_type=related_type,
                    confidence=0.60,
                    evidence=f"Fallback classification from filename/title signal: {title_hint}",
                )

    # 2. Check declared_type
    if decl_lower in CATEGORY_TAXONOMY:
        cat_data = CATEGORY_TAXONOMY[decl_lower]
        return ClassificationResult(
            primary_category=cat_data["primary_category"],
            subtype=cat_data["default_subtype"],
            related_type=cat_data["default_related"],
            confidence=0.55,
            evidence=f"Fallback based on user selection: {cat_data['primary_category']}",
        )

    # 3. Safe generic fallback
    return ClassificationResult(
        primary_category="General / Other Agreement",
        subtype="General Commercial Agreement",
        related_type="Commercial / Legal Agreement",
        confidence=0.30,
        evidence="Fallback classification: generic contract without distinctive category markers",
    )


def classify_document(full_text: str, title_hint: str = "", declared_type: str = "") -> ClassificationResult:
    """
    Classify document hierarchically using full text content, headings, and parties.

    Special combination logic:
    - If a document contains both employment context (Company, Employee) and NDA
      terminology (confidential information, non-disclosure), it is classified as
      Employment Contract & Covenants / Non-Disclosure Agreement (Employment).
    - This combination check runs BEFORE the general keyword scan.
    """
    text_sample = full_text[:4000].lower()
    full_lower = full_text.lower()
    title_lower = (title_hint or "").lower().replace("_", " ").replace("-", " ")

    # ── Special combination: Employment NDA vs General Employment Contract ──
    # Signals indicating that an agreement is specifically an Employment NDA (pure confidentiality focus)
    _employment_nda_signals = [
        "employee", "employer", "company", "employment", "during employment",
        "term of employment", "employment relationship"
    ]
    _nda_signals = [
        "confidential information", "non-disclosure", "nda", "proprietary information",
        "trade secret", "confidentiality"
    ]
    _general_employment_signals = [
        "salary", "compensation", "remuneration", "wage", "ctc", "per annum",
        "monthly salary", "appointed to the position", "position and duties",
        "probation", "annual leave"
    ]

    has_employment = any(bool(re.search(r'\b' + re.escape(sig) + r'\b', text_sample)) for sig in _employment_nda_signals)
    has_nda = any(bool(re.search(r'\b' + re.escape(sig) + r'\b', text_sample)) for sig in _nda_signals)
    has_general_emp = any(bool(re.search(r'\b' + re.escape(sig) + r'\b', text_sample)) for sig in _general_employment_signals)
    is_nda_title = bool(re.search(r'\b(?:non[- ]disclosure|confidentiality\s+agreement|nda|proprietary\s+information)\b', title_lower)) or bool(re.search(r'\b(?:non[- ]disclosure|confidentiality\s+agreement|nda|proprietary\s+information)\b', text_sample[:600]))

    # An Employment NDA is identified when:
    # 1. The title explicitly indicates non-disclosure / confidentiality, OR
    # 2. Employment signals exist alongside NDA signals WITHOUT general salary/compensation covenants
    if has_employment and has_nda and (is_nda_title or not has_general_emp):
        matched = [s for s in _employment_nda_signals + _nda_signals if re.search(r'\b' + re.escape(s) + r'\b', text_sample)]
        logger.info(
            f"Employment NDA combination detected: {matched[:6]} — "
            "classifying as Employment Contract & Covenants / Non-Disclosure Agreement (Employment)"
        )
        return ClassificationResult(
            primary_category="Employment Contract & Covenants",
            subtype="Non-Disclosure Agreement (Employment)",
            related_type="Information Security & IP",
            confidence=min(0.98, 0.70 + (len(matched) * 0.03)),
            evidence=f"Employment NDA signals found: {', '.join(matched[:6])}",
        )

    # 1. Check title and headers with word boundaries
    best_match = None
    best_score = 0.0

    # Check each category taxonomy
    for cat_key, cat_data in CATEGORY_TAXONOMY.items():
        for subtype_name, related_type, keywords in cat_data["subtypes"]:
            matched_kws = []
            score = 0.0
            
            # Check title hint or top text with exact word boundary
            for kw in keywords:
                kw_pat = r'\b' + re.escape(kw) + r'\b'
                if re.search(kw_pat, text_sample):
                    score += 3.0
                    matched_kws.append(kw)
                elif re.search(kw_pat, full_lower):
                    score += 1.0
                    matched_kws.append(kw)
            
            # Exact title boost
            if any(bool(re.search(r'\b' + re.escape(kw) + r'\b', title_lower)) or bool(re.search(r'\b' + re.escape(kw) + r'\b', text_sample[:500])) for kw in keywords[:2]):
                score += 5.0
            
            if score > best_score:
                best_score = score
                evidence_text = f"Identified {len(matched_kws)} matching signals ({', '.join(matched_kws[:4])})"
                best_match = ClassificationResult(
                    primary_category=cat_data["primary_category"],
                    subtype=subtype_name,
                    related_type=related_type,
                    confidence=min(0.98, max(0.65, 0.50 + (score / 15.0))),
                    evidence=evidence_text,
                )

    if best_match and best_match.confidence >= 0.70:
        logger.info(f"Classified document as: {best_match.primary_category} / {best_match.subtype} (conf={best_match.confidence})")
        return best_match

    # Fallback to declared_type if provided
    decl = (declared_type or "").lower().strip()
    if decl in CATEGORY_TAXONOMY:
        cat_data = CATEGORY_TAXONOMY[decl]
        return ClassificationResult(
            primary_category=cat_data["primary_category"],
            subtype=cat_data["default_subtype"],
            related_type=cat_data["default_related"],
            confidence=0.75,
            evidence=f"Classified based on user selection: {cat_data['primary_category']}",
        )

    # General fallback
    return ClassificationResult(
        primary_category="General / Other Agreement",
        subtype="General Commercial Agreement",
        related_type="Commercial / Legal Agreement",
        confidence=0.50,
        evidence="General contractual terminology detected without distinctive category markers",
    )


def classify_unified_document(
    chunks: list[Any],
    document_id: str,
    *,
    original_name: str = "",
    declared_type: str = "",
) -> tuple[dict[str, Any], Any]:
    """Single canonical document classification unifying taxonomy, registry, filename hint, and profile."""
    from app.services.category_registry import detect_category, load_categories, resolve_category
    from app.services.document_profiles import analyze_profile

    full_text = "\n".join(
        chunk.text if hasattr(chunk, "text") else str(chunk.get("text", ""))
        for chunk in (chunks or [])
    )
    opening_lines = full_text[:1500].splitlines()
    source_title = next((line.strip() for line in opening_lines if 6 <= len(line.strip()) <= 160), "")
    headings = list(dict.fromkeys(
        str(getattr(chunk, "section_title", None) or getattr(chunk, "section", None) or "").strip()
        for chunk in (chunks or [])
        if str(getattr(chunk, "section_title", None) or getattr(chunk, "section", None) or "").strip()
    ))
    filename_stem = Path(original_name).stem.replace("_", " ").replace("-", " ").strip() if original_name else ""
    clean_declared = "" if (declared_type or "").strip().casefold() in {"", "other", "unknown"} else declared_type.strip()

    categories = load_categories()

    # ── Stage 1: Contractual Taxonomy + Registry Signals (content + headings weighted above filename)
    try:
        clf_res = classify_document(
            full_text=full_text,
            title_hint=source_title or filename_stem,
            declared_type=clean_declared,
        )
        clf_method = "unified_taxonomy_and_profile"
    except Exception as exc:
        logger.warning("Classification fallback activated (%s)", type(exc).__name__)
        clf_res = fallback_classify(title_hint=source_title or filename_stem, declared_type=clean_declared)
        clf_method = "unified_fallback"

    detected_reg_id, reg_confidence, reg_hits = detect_category(
        full_text,
        title=source_title,
        headings=headings,
        filename_hint=filename_stem,
    )
    clf_cat_id = resolve_category(clf_res.primary_category) or resolve_category(clf_res.subtype)
    # Content-derived registry signal takes precedence when strongly supported; combine with subtype match
    if detected_reg_id == "general_other" and clf_cat_id and clf_cat_id != "general_other" and clf_res.confidence >= 0.72:
        detected_id = clf_cat_id
        detected_conf = float(clf_res.confidence)
    elif reg_confidence >= clf_res.confidence or detected_reg_id != "general_other":
        detected_id = detected_reg_id
        detected_conf = float(reg_confidence)
    else:
        detected_id = clf_cat_id or "general_other"
        detected_conf = float(clf_res.confidence)

    # Check if filename alone suggests a conflicting category against strong text detection
    warnings: list[str] = []
    if filename_stem and detected_conf >= 0.70:
        fn_cat, fn_conf, _ = detect_category("", title="", filename_hint=filename_stem)
        if fn_cat == "general_other":
            resolved_fn = resolve_category(filename_stem)
            if resolved_fn and resolved_fn != "general_other":
                fn_cat, fn_conf = resolved_fn, 0.55
        if fn_cat != "general_other" and fn_conf >= 0.50 and fn_cat != detected_id:
            warnings.append(
                f"Uploaded filename hint suggests '{categories[fn_cat]['display_name']}', "
                f"which conflicts with detected document content ('{categories[detected_id]['display_name']}')."
            )

    user_selected_id = resolve_category(clean_declared)
    if user_selected_id and user_selected_id != detected_id and detected_conf >= 0.75:
        warnings.append(
            "Category confidence is high or the selected category differs from the detected category; review classification."
        )
    if detected_conf < 0.55 and not user_selected_id:
        warnings.append(
            "Category confidence is low or the selected category differs from the detected category; review classification."
        )

    # ── Stage 2: Structural Document Family Profile (executed once) ──
    provisional_selected_id = user_selected_id or detected_id
    provisional_selected = categories.get(provisional_selected_id, categories["general_other"])
    profile = analyze_profile(chunks, document_id, provisional_selected)

    final_selected_id = provisional_selected_id
    if not profile.contract_analysis:
        # Non-contractual families (judicial, legislative, litigation, instruments, adaptive) are authoritative over contract taxonomy
        final_category_id = profile.family
        selected_meta = {
            "category_id": profile.family,
            "display_name": profile.category,
        }
        detected_meta = {
            "category_id": profile.family,
            "display_name": profile.category,
        }
        primary_category = profile.category
        detected_primary_category = profile.category
        subtype = profile.subtype or profile.category
        related_type = profile.profile or ""
        final_conf = 0.90 if profile.classification_evidence else (0.30 if profile.family == "adaptive" else 0.75)
        evidence_summary = (
            "; ".join(ev.original_text[:120] for ev in profile.classification_evidence[:3])
            or clf_res.evidence
        )
        clf_method = f"unified_{profile.family}_profile"
        warnings = list(dict.fromkeys([*warnings, *(profile.limitations or [])]))
    else:
        # Contractual family: honor NDA profile detection unless Employment NDA applies
        if (
            profile.classification_evidence
            and profile.category == "Non-Disclosure Agreement (NDA)"
            and detected_id != "employment"
        ):
            final_selected_id = "confidentiality"
            detected_id = "confidentiality"
            detected_conf = max(detected_conf, 0.88)

        selected_meta = categories.get(final_selected_id, categories["general_other"])
        detected_meta = categories.get(detected_id, categories["general_other"])
        final_category_id = selected_meta["category_id"]
        primary_category = selected_meta["display_name"]
        detected_primary_category = detected_meta["display_name"]
        # Keep taxonomy subtype when aligned with selected category; otherwise use profile subtype or category display name
        if profile.subtype and (
            resolve_category(profile.category) == final_category_id
            or final_category_id in {"confidentiality", "business", "property", "employment", "financial", "corporate", "digital"}
        ):
            subtype = profile.subtype
        elif resolve_category(clf_res.subtype) == final_category_id or final_category_id == clf_cat_id:
            subtype = clf_res.subtype
        else:
            subtype = selected_meta["display_name"]
        related_type = clf_res.related_type if final_category_id == clf_cat_id else "Category-specific agreement"
        final_conf = round(max(detected_conf, clf_res.confidence if final_category_id == clf_cat_id else 0.0), 4)
        evidence_parts = []
        if reg_hits:
            evidence_parts.append(f"Registry terms: {', '.join(reg_hits[:6])}")
        if clf_res.evidence:
            evidence_parts.append(clf_res.evidence)
        if headings:
            evidence_parts.append(f"Headings: {', '.join(headings[:4])}")
        if filename_stem:
            evidence_parts.append(f"Filename hint: {filename_stem}")
        evidence_summary = " | ".join(evidence_parts) if evidence_parts else clf_res.evidence

    classification_evidence_list = [
        ev.model_dump() if hasattr(ev, "model_dump") else ev
        for ev in (profile.classification_evidence or [])
    ]

    detected_cat_id = profile.family if not profile.contract_analysis else detected_meta["category_id"]
    result = {
        # Unified immutable fields
        "primary_category": primary_category,
        "detected_primary_category": detected_primary_category,
        "category_id": final_category_id,
        "detected_category_id": detected_cat_id,
        "subtype": subtype,
        "related_type": related_type,
        "document_family": profile.family,
        "profile_analysis": profile.model_dump(),
        "classification_confidence": final_conf if profile.contract_analysis or profile.classification_evidence else None,
        "classification_evidence": {
            "summary": evidence_summary,
            "registry_hits": reg_hits,
            "source_spans": classification_evidence_list,
            "headings_sampled": headings[:8],
            "filename_hint": filename_stem or None,
        },
        "classification_method": clf_method,
        "classification_immutable": True,
        # Backward-compatible keys expected by Express & historical schemas
        "selected_category": selected_meta["display_name"],
        "detected_category": detected_meta["display_name"],
        "confidence": final_conf if profile.contract_analysis else None,
        "category_confidence": detected_conf if profile.contract_analysis else final_conf,
        "evidence": evidence_summary,
        "warnings": list(dict.fromkeys(warnings)),
    }
    return result, profile


