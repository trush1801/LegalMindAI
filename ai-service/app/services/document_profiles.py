"""Source-derived routing and structural evidence for legal document families."""

from bisect import bisect_right
from hashlib import sha256
import re

from pydantic import BaseModel, Field

from app.services.legal_text import INDIC_DIGIT_TRANSLATION
from app.services.public_law_agents import analyze_public_law


class SourceSpan(BaseModel):
    evidence_id: str
    page: int | None
    char_start: int
    char_end: int
    original_text: str


class StructuralUnit(SourceSpan):
    number: str
    parent_id: str | None = None
    kind: str
    end_page: int | None


class ProfileAnalysis(BaseModel):
    schema_version: int = 2
    family: str
    profile: str
    category: str
    subtype: str
    contract_analysis: bool
    classification_evidence: list[SourceSpan] = Field(default_factory=list)
    contract_record: dict[str, list[SourceSpan]] = Field(default_factory=dict)
    statutory_record: dict[str, list[SourceSpan]] = Field(default_factory=dict)
    court_record: dict[str, list[SourceSpan]] = Field(default_factory=dict)
    litigation_record: dict[str, list[SourceSpan]] = Field(default_factory=dict)
    completeness_checks: list[dict] = Field(default_factory=list)
    structure: list[StructuralUnit] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


# Match form evidence inside the opening document text. User categories and file
# names do not turn court proceedings or legislation into contracts.
_FAMILY_RULES = (
    ("judicial", "Court decision", "Judgment or order",
     r"(?mi)^\s*(?:IN THE )?(?:SUPREME COURT|HIGH COURT|DISTRICT COURT|[\w ]+ TRIBUNAL)[^\n]*",
     r"(?mi)^\s*(?:(?:ORAL|FINAL|INTERIM|CAV|RESERVED)\s+)?(?:J\s*U\s*D\s*G\s*M\s*E\s*N\s*T|O\s*R\s*D\s*E\s*R|RULING|DECREE)\b|^\s*CORAM\s*:"),
    ("legislative", "Legislation and regulation", "Act or regulation",
     r"(?mi)^[^\n]{2,110}\b(?:ACT|RULES|REGULATIONS|ORDINANCE|NOTIFICATION|CIRCULAR)[ ,]+\d{4}\s*$",
     r"(?i)\b(?:be it enacted|in exercise of the powers conferred|hereby makes the following rules|hereby notifies|hereby directs|hereby issues|sub-?sections?\s*\(\d)\b"),
    ("litigation", "Litigation and procedure", "Pleading or notice",
     r"(?mi)^\s*(?:LEGAL NOTICE|WRIT PETITION|AFFIDAVIT|STATEMENT OF CLAIM|WRITTEN STATEMENT)\s*$",
     r"(?i)\b(?:hereby call upon|prays? that|respectfully submits?|solemnly affirm|relief sought|demanding payment)\b"),
)
_PROFILE_TITLES = (
    ("contractual", "Business Agreement", "Service or vendor agreement", "service agreement|vendor agreement|supplier agreement|master services agreement|consulting agreement|partnership agreement"),
    ("contractual", "Employment Agreement", "Employment agreement", "employment agreement|employment contract|offer letter|appointment letter"),
    ("contractual", "Property Agreement", "Commercial lease", "commercial lease(?: agreement)?|rental agreement|lease agreement"),
    ("contractual", "Financial Agreement", "Loan or guarantee", "loan agreement|financial guarantee|guarantee agreement|credit facility agreement"),
    ("contractual", "Corporate Agreement", "Shareholder agreement", "shareholders?' agreement|shareholder agreement|share purchase agreement|merger agreement"),
    ("contractual", "Insurance", "Insurance policy", "insurance policy"),
    ("contractual", "Intellectual Property", "License agreement", "(?:software|intellectual property) licen[cs]e agreement"),
    ("contractual", "Digital and Privacy", "Digital policy", "privacy policy|terms of service|terms of use"),
    ("instruments", "Legal instrument", "Authority or testamentary instrument", "last will and testament|trust deed|power of attorney"),
    ("litigation", "Litigation and procedure", "Legal notice", "legal notice|cease and desist notice|demand notice"),
    ("litigation", "Litigation and procedure", "Pleading or petition", "writ petition|plaint|written statement|affidavit|petition|statement of claim"),
    ("litigation", "Litigation and procedure", "Police report", "first information report|fir"),
    ("litigation", "Litigation and procedure", "Arbitration proceeding", "notice of arbitration|arbitral award"),
)
_NDA = re.compile(r"(?mi)^\s*(?:MUTUAL |UNILATERAL )?(?:NON[ -]DISCLOSURE|CONFIDENTIALITY)(?: AND NON[ -]DISCLOSURE)? AGREEMENT\s*$")
_TRANSACTION = re.compile(r"(?i)\b(?:business combination|possible transaction|potential transaction|due diligence|acquisition|merger)\b")
_MARKER = re.compile(
    r"(?mi)^[ \t]*(?:(?P<main>(?:section|clause|article|chapter|part|धारा|अनुच्छेद|अध्याय|કલમ|અધ્યાય)[ \u00a0]+(?:\d+(?:\.\d+)*|[IVXLCDM]+))(?=[ \u00a0]*[.:–—-]|[ \t]*$)"
    r"|(?P<plain>\d+(?:\.\d+)*|[IVXLCDM]+)[.)](?=\s|$)|\((?P<sub>[a-z]|[ivxlcdm]{2,})\)(?=\s|$))"
)
_ROMAN = frozenset(("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"))


def analyze_profile(chunks, document_id, selected_category):
    text = "\n\n".join(chunk.text for chunk in chunks)
    offsets = []
    cursor = 0
    for chunk in chunks:
        offsets.append((cursor, cursor + len(chunk.text), chunk))
        cursor += len(chunk.text) + 2

    chunk_starts = [start for start, _, _ in offsets]

    def page_at(position):
        index = bisect_right(chunk_starts, position) - 1
        if index >= 0:
            _, end, chunk = offsets[index]
            if position < end and chunk.extraction_method not in {"docx", "txt"}:
                return chunk.page
        return None

    def span(start, end, key):
        return dict(evidence_id=sha256(f"{document_id}:{start}:{end}:{key}".encode()).hexdigest()[:24],
                    char_start=start, char_end=end, original_text=text[start:end], page=page_at(start))

    opening = text[:5500]
    family, category, subtype, supports_contract = "contractual", selected_category["display_name"], "", True
    evidence = []
    for name, label, detail, title, form in _FAMILY_RULES:
        title_match, form_match = re.search(title, opening), re.search(form, opening)
        if title_match and form_match and title_match.start() < 1200:
            family, category, subtype, supports_contract = name, label, detail, False
            evidence = [span(*match.span(), "classification") for match in (title_match, form_match)]
            break
    if not evidence:
        for name, label, detail, title in _PROFILE_TITLES:
            title_match = re.search(r"(?mi)^[ \t]*(?:" + title + r")[ \t]*$", opening[:1000])
            if title_match:
                family, category, subtype, supports_contract = name, label, detail, name == "contractual"
                evidence = [span(*title_match.span(), "classification")]
                break
    if supports_contract and (nda := _NDA.search(opening)) and nda.start() < 650:
        category = "Non-Disclosure Agreement (NDA)"
        mutual = "mutual" in nda[0].casefold() or bool(re.search(
            r"(?i)\b(?:each party|either party|both parties)\b.{0,110}\b(?:disclos|receiv)", " ".join(opening.split())))
        transaction = _TRANSACTION.search(opening)
        subtype = ("Mutual transaction NDA" if mutual else "Transaction NDA") if transaction else (
            "Mutual NDA" if mutual else "Non-Disclosure Agreement")
        evidence = [span(*nda.span(), "classification")]
        if transaction:
            evidence.append(span(*transaction.span(), "classification"))
    if family == "contractual" and selected_category["category_id"] == "general_other" and not evidence:
        if not re.search(r"(?i)\b(?:agreement|contract|lease|deed|policy|will and testament)\b", opening[:1000]):
            family, category, subtype, supports_contract = "adaptive", "Unclassified document", "Evidence-first review", False

    markers = []
    main = letter = None
    continuing_roman = False
    order_start = None
    numbered_units = {}
    for match in _MARKER.finditer(text):
        if match["sub"]:
            if main is None:
                continue
            if match["sub"].isupper() and letter:
                token = match["sub"]
                markers.append((match, f"{main[1]}({letter[1]})({token})", letter[0], "nested_subsection"))
                continue
            token = match["sub"].lower()
            # A new roman sequence follows its lettered parent; an expected
            # next letter remains at the lettered level (e.g. (h), (i), (j)).
            letter_token = letter[1] if letter else ""
            roman = token in _ROMAN and (len(token) > 1 or continuing_roman
                                        or token == "i" and letter_token and letter_token != "h")
            if roman and letter:
                markers.append((match, f"{main[1]}({letter_token})({token})", letter[0], "nested_subsection"))
                continuing_roman = True
            else:
                markers.append((match, f"{main[1]}({token})", main[0], "subsection"))
                letter = (len(markers) - 1, token)
                continuing_roman = False
        else:
            number = match["plain"] or match["main"].split()[-1]
            reference = number.translate(INDIC_DIGIT_TRANSLATION)
            parent = None
            parent_reference = reference.rpartition(".")[0]
            while parent_reference and parent is None:
                parent = numbered_units.get(parent_reference)
                parent_reference = parent_reference.rpartition(".")[0]
            kind = "paragraph" if family == "judicial" else "section"
            if family == "judicial" and reference == "1" and reference in numbered_units:
                if order_start is None:
                    order_start = match.start()
                numbered_units.clear()
            if order_start is not None:
                kind = "order_paragraph"
            numbered_units[reference] = len(markers)
            markers.append((match, number, parent, kind))
            main, letter, continuing_roman = (len(markers) - 1, number), None, False

    structure = []
    for index, (marker, number, parent, kind) in enumerate(markers):
        start = marker.start()
        end = markers[index + 1][0].start() if index + 1 < len(markers) else len(text)
        while end > start and text[end - 1].isspace():
            end -= 1
        structure.append(StructuralUnit(**span(start, end, kind), number=number, kind=kind,
                                        parent_id=structure[parent].evidence_id if parent is not None else None,
                                        end_page=page_at(end - 1)))

    court_record = {}
    if family == "judicial":
        patterns = {
            "court": r"(?mi)^\s*IN THE [^\n]+COURT[^\n]*",
            "case_reference": r"(?mi)^\s*(?:\d{4} INSC \d+|[^\n]*(?:APPEAL|PETITION) NO\.[^\n]*)",
            "parties": r"(?mi)^[^\n]+\s+(?:Appellant|Respondent|Petitioner)(?:\(s\))?\s*$",
            "bench": r"(?mi)^[ \t]*(?:HON['’]BLE[^\n]*JUSTICE[^\n]*)",
            "operative_text": r"(?i)\b(?:accordingly,?\s+)?(?:the\s+)?appeal is (?:allowed|dismissed)(?: in part)?[^.]{0,95}\.",
        }
        for key, pattern in patterns.items():
            area = opening if key not in {"operative_text", "bench"} else text
            court_record[key] = [SourceSpan(**span(*match.span(), key)) for match in re.finditer(pattern, area)
                                 if key != "operative_text" or match.start() > len(text) // 2][:20]
    observations = analyze_public_law(family, text, structure)
    records = {key: [SourceSpan(**span(start, end, key)) for start, end in ranges]
               for key, ranges in observations.items()}
    statutory_record = {}
    litigation_record = {}
    completeness_checks = []
    if family == "judicial":
        court_record.update(records)
        judicial_expectations = [
            ("court_identification", "Court & Bench Identification", bool(court_record.get("court") or court_record.get("bench")), court_record.get("court") or court_record.get("bench")),
            ("case_number", "Case / Proceeding Reference", bool(court_record.get("case_reference")), court_record.get("case_reference")),
            ("parties", "Litigant / Party Identification", bool(court_record.get("parties")), court_record.get("parties")),
            ("facts_and_issues", "Material Facts & Legal Issues", bool(court_record.get("material facts") or court_record.get("legal issues")), court_record.get("material facts") or court_record.get("legal issues")),
            ("reasoning", "Judicial Analysis & Reasoning", bool(court_record.get("court reasoning")), court_record.get("court reasoning")),
            ("operative_order", "Operative Order / Disposal", bool(court_record.get("operative_text")), court_record.get("operative_text")),
        ]
        for cid, cname, ok, ref_spans in judicial_expectations:
            supporting = ref_spans[0].original_text[:280] if ok and ref_spans else ""
            completeness_checks.append({
                "id": cid, "name": cname, "provision_name": cname,
                "status": "PRESENT" if ok else "MISSING",
                "details": f"{cname} extracted from judgment text." if ok else f"{cname} was not detected in the judgment.",
                "supporting_text": supporting, "page": ref_spans[0].page if ok and ref_spans else None,
            })
    elif family == "legislative":
        statutory_record = records | {"legislative identification": [SourceSpan(**item) for item in evidence]}
        statutory_expectations = [
            ("act_identification", "Statute / Regulation Title", bool(statutory_record.get("legislative identification")), statutory_record.get("legislative identification")),
            ("definitions", "Statutory Definitions", bool(statutory_record.get("definitions")), statutory_record.get("definitions")),
            ("applicability", "Commencement & Applicability", bool(statutory_record.get("commencement") or statutory_record.get("applicability")), statutory_record.get("commencement") or statutory_record.get("applicability")),
            ("duties_powers", "Statutory Duties, Powers & Rights", bool(statutory_record.get("statutory duties") or statutory_record.get("rights and powers") or statutory_record.get("prohibitions")), statutory_record.get("statutory duties") or statutory_record.get("rights and powers") or statutory_record.get("prohibitions")),
            ("exceptions_penalties", "Exceptions & Penalties", bool(statutory_record.get("exceptions") or statutory_record.get("penalties")), statutory_record.get("exceptions") or statutory_record.get("penalties")),
        ]
        for cid, cname, ok, ref_spans in statutory_expectations:
            supporting = ref_spans[0].original_text[:280] if ok and ref_spans else ""
            completeness_checks.append({
                "id": cid, "name": cname, "provision_name": cname,
                "status": "PRESENT" if ok else "MISSING",
                "details": f"{cname} identified in statutory text." if ok else f"{cname} was not detected.",
                "supporting_text": supporting, "page": ref_spans[0].page if ok and ref_spans else None,
            })
    elif family == "litigation":
        litigation_record = dict(records)
        litigation_patterns = {
            "sender": r"(?mi)^[^\n]*(?:advocate|counsel|petitioner|claimant)[^\n]*$",
            "recipient": r"(?mi)^\s*TO[:,]?\s*[^\n]+(?:\n[^\n]{2,120})?",
            "response_deadlines": r"(?i)\bwithin\s+\d+\s+(?:calendar\s+|working\s+)?days\b[^\n.]*\.?",
            "requested_relief": r"(?i)\b(?:hereby call upon|demands?|prays? that|relief sought|take notice that)[^\n.]*\.?",
        }
        for key, pattern in litigation_patterns.items():
            matched_spans = [SourceSpan(**span(*m.span(), key)) for m in re.finditer(pattern, text)][:10]
            if matched_spans:
                litigation_record.setdefault(key, []).extend(matched_spans)
        litigation_expectations = [
            ("sender_recipient", "Sender & Recipient Identification", bool(litigation_record.get("sender") or litigation_record.get("sender_counsel") or litigation_record.get("recipient") or litigation_record.get("recipient_noticee")), litigation_record.get("sender") or litigation_record.get("recipient")),
            ("claims", "Claims & Allegations", bool(litigation_record.get("claims_and_allegations")), litigation_record.get("claims_and_allegations")),
            ("relief", "Requested Relief / Demand", bool(litigation_record.get("requested_relief")), litigation_record.get("requested_relief")),
            ("deadlines", "Response / Notice Deadline", bool(litigation_record.get("response_deadlines")), litigation_record.get("response_deadlines")),
            ("authorities", "Cited Statutes / Provisions", bool(litigation_record.get("statutory_references")), litigation_record.get("statutory_references")),
        ]
        for cid, cname, ok, ref_spans in litigation_expectations:
            supporting = ref_spans[0].original_text[:280] if ok and ref_spans else ""
            completeness_checks.append({
                "id": cid, "name": cname, "provision_name": cname,
                "status": "PRESENT" if ok else "MISSING",
                "details": f"{cname} extracted from notice/pleading." if ok else f"{cname} was not detected.",
                "supporting_text": supporting, "page": ref_spans[0].page if ok and ref_spans else None,
            })
    contract_record = {}
    if subtype and "NDA" in subtype:
        topics = {
            "standstill": r"\bstandstill period\b",
            "securities restrictions": r"\b(?:acquir\w*|beneficial owner\w*|ownership)\b.{0,100}\b(?:securities|voting rights|capital stock)\b",
            "non-solicitation": r"\b(?:solicit|hire|employ)\b.{0,140}\b(?:employee|officer|director)\w*\b",
            "residual information": r"\b(?:residuals|unaided memory)\b",
            "financing restrictions": r"\b(?:financing|financ\w* source)\b.{0,140}\b(?:restrict\w*|shall not|may not|without|exclusiv\w*)\b",
            "compelled disclosures": r"\b(?:required|compelled)\b.{0,110}\b(?:disclos\w*|court order|legal process)\b",
        }
        for title, pattern in topics.items():
            passages = []
            for unit in structure:
                flattened = " ".join(unit.original_text.split())
                if re.search(pattern, flattened, re.I):
                    passages.append(SourceSpan(**span(unit.char_start, unit.char_end, title)))
            if passages:
                contract_record[title] = passages[:5]
    limitations = [] if supports_contract else [
        "This profile displays source-linked observations. Arguments, findings and final directions require contextual review."
    ]
    return ProfileAnalysis(family=family, profile=family, category=category, subtype=subtype,
                           contract_analysis=supports_contract, classification_evidence=evidence,
                           court_record=court_record, statutory_record=statutory_record,
                           litigation_record=litigation_record, contract_record=contract_record,
                           completeness_checks=completeness_checks, structure=structure, limitations=limitations)
