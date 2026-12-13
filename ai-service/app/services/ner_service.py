"""
Named Entity Recognition & Legal Extraction Service — Part 08A (v2)

Extracts and structures:
  - Contracting Parties (names, roles, addresses, emails, signatories)
  - Financial Terms (total contract value, milestone installments, payment deadlines)
  - Dates and Deadlines (effective date, milestones, notice & cure periods)
  - Statutory Legal References
"""

import logging
import re
from dataclasses import dataclass, field, asdict
from typing import Optional

from app.services.legal_text import DURATION_PATTERN, parse_currency_amount, parse_duration
from app.services.legal_text import legal_terminology, split_legal_sentences
from app.services.category_registry import load_categories

logger = logging.getLogger(__name__)

_nlp = None


def _get_nlp():
    """Lazy-load spaCy with sentencizer."""
    global _nlp
    if _nlp is not None:
        return _nlp

    import spacy
    try:
        nlp = spacy.load("en_core_web_sm")
    except OSError:
        nlp = spacy.blank("en")
        if "sentencizer" not in nlp.pipe_names:
            nlp.add_pipe("sentencizer")

    _nlp = nlp
    return _nlp


@dataclass
class Entity:
    text:               str
    label:              str
    entity_type:        str
    start:              int
    end:                int
    page:               int
    section:            Optional[str]
    confidence:         float
    source_chunk_index: int
    detection_method:   str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PartyDetail:
    name:             str
    role:             str
    address:          Optional[str] = None
    email:            Optional[str] = None
    signatory_name:   Optional[str] = None
    signatory_title:  Optional[str] = None
    page:             int = 1
    section:          Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class FinancialDetail:
    original_text:    str
    amount:           float
    currency:         str
    term_type:        str          # TOTAL_CONTRACT_VALUE | MILESTONE_PAYMENT | INSTALLMENT | DEADLINE
    original_supporting_text: Optional[str] = None
    frequency: Optional[str] = None
    responsible_party: Optional[str] = None
    receiving_party: Optional[str] = None
    percentage:       Optional[str] = None
    trigger_event:    Optional[str] = None
    page:             int = 1
    section:          Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DateDetail:
    original_text:          str
    date_type:              str          # EFFECTIVE_DATE | PROJECT_DURATION | PAYMENT_DEADLINE | CLIENT_FEEDBACK_PERIOD | ACCEPTANCE_PERIOD | CURE_PERIOD | NOTICE_PERIOD | DISPUTE_DISCUSSION_PERIOD | MILESTONE
    value:                  str
    duration:               Optional[str] = None
    unit:                   Optional[str] = None
    event:                  Optional[str] = None
    responsible_party:      Optional[str] = None
    clause_reference:       Optional[str] = None
    original_supporting_text: Optional[str] = None
    page:                   int = 1
    section:                Optional[str] = None
    confidence:             float = 0.90
    semantic_category:      str = "DEADLINE"  # DEADLINE | DURATION | EFFECTIVE_DATE | EXPIRY_DATE | NOTICE_PERIOD | SURVIVAL_PERIOD | RECURRING_FREQUENCY | CONDITION_TRIGGERED_PERIOD

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class NERResult:
    document_id:         str
    entities:            list[Entity] = field(default_factory=list)
    parties:             list[str] = field(default_factory=list)
    structured_parties:  list[PartyDetail] = field(default_factory=list)
    dates:               list[str] = field(default_factory=list)
    structured_dates:    list[DateDetail] = field(default_factory=list)
    amounts:             list[str] = field(default_factory=list)
    structured_finances: list[FinancialDetail] = field(default_factory=list)
    obligations:         list[str] = field(default_factory=list)
    jurisdictions:       list[str] = field(default_factory=list)
    laws:                list[str] = field(default_factory=list)
    total_entities:      int = 0
    stats:               dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


# ─────────────────────────────────────────────────────────────
# Regex Patterns
# ─────────────────────────────────────────────────────────────

# Currency amount with strict word boundaries
_NUMBER_AMOUNT_TEXT = (
    r"(?:[\d,०-९૦-૯]+(?:\.\d{1,2})?|"
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|twenty|thirty|forty|fifty|sixty|seventy|"
    r"eighty|ninety|hundred|thousand|lakh|lakhs|crore|crores)(?:[- ](?:and[- ])?"
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|lakh|crore))*)"
)
AMOUNT_PAT = re.compile(
    r'(?<!\w)(?:'
    r'(?:INR|Rs\.?|USD|EUR|GBP|₹|रु\.?|રૂ\.?)\s*' + _NUMBER_AMOUNT_TEXT + r'(?:\s*(?:lakhs?|crores?|लाख|करोड़|લાખ|કરોડ))?' +
    r'|' + _NUMBER_AMOUNT_TEXT + r'\s*(?:rupees?|रुपया|रुपये|रुपए|રૂપિયા)'
    r')(?!\w)',
    re.IGNORECASE
)

# Standard calendar date (e.g., 1 November 2026, October 15, 2024, 2024-10-15)
DATE_PAT = re.compile(
    r'(?<!\w)(?:'
    r'\d{1,2}(?:st|nd|rd|th)?\s+(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|जनवरी|फ़रवरी|फरवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|अक्टूबर|नवंबर|दिसंबर|જાન્યુઆરી|ફેબ્રુઆરી|માર્ચ|એપ્રિલ|મે|જૂન|જુલાઈ|ઓગસ્ટ|સપ્ટેમ્બર|ઓક્ટોબર|નવેમ્બર|ડિસેમ્બર)\s+\d{4}'
    r'|(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}'
    r'|\d{4}-\d{2}-\d{2}'
    r'|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}'
    r')(?!\w)',
    re.IGNORECASE
)

# Durations and relative periods (e.g. 15 calendar days, 6 weeks, 30 days)
DURATION_PAT = DURATION_PATTERN

MILESTONE_PAT = re.compile(r'(?<!\w)Week\s+\d+(?!\w)', re.IGNORECASE)


def _is_invalid_date_candidate(text: str) -> bool:
    """Exclude postal PIN codes (395007), address numbers (44), and clause numbers (3.2)."""
    s = text.strip()
    # Digits only check
    if re.match(r'^\d+$', s):
        # 6-digit Indian PIN code or 5-digit zip
        if len(s) in (5, 6):
            return True
        # Standalone short digit (house numbers like 44, 12, or section numbers)
        if len(s) <= 3:
            return True
    # Decimal numbers (section numbers like 3.1, 3.2)
    if re.match(r'^\d+\.\d+$', s):
        return True
    return False


# ─────────────────────────────────────────────────────────────
# Party Extraction (Table & Inline)
# ─────────────────────────────────────────────────────────────

def _extract_structured_parties(chunks: list) -> list[PartyDetail]:
    parties: list[PartyDetail] = []

    # Section/heading strings that must NEVER be treated as party names
    _SECTION_HEADINGS_BLACKLIST = {
        "signatures", "signature", "witness", "witnesses", "execution",
        "signatories", "authorized signatory", "in witness whereof",
        "signed by", "for and on behalf", "schedule", "annexure", "exhibit",
        "appendix", "schedule a", "schedule b", "preamble",
    }

    # Supported role headings (two-column table pattern)
    _ROLE1_HEADERS = {
        "CLIENT", "EMPLOYER", "LANDLORD", "BUYER", "FIRST PARTY",
        "LESSOR", "LENDER", "COMPANY", "THE COMPANY",
    }
    _ROLE2_HEADERS = {
        "SERVICE PROVIDER", "EMPLOYEE", "TENANT", "SELLER", "SECOND PARTY",
        "LESSEE", "BORROWER", "DEVELOPER", "CONTRACTOR", "VENDOR", "THE EMPLOYEE",
    }
    _ROLE_CANONICAL = {
        "CLIENT": "CLIENT", "EMPLOYER": "EMPLOYER", "LANDLORD": "LANDLORD",
        "BUYER": "BUYER", "FIRST PARTY": "FIRST PARTY", "LESSOR": "LESSOR",
        "LENDER": "LENDER", "COMPANY": "COMPANY", "THE COMPANY": "COMPANY",
        "SERVICE PROVIDER": "SERVICE PROVIDER", "EMPLOYEE": "EMPLOYEE",
        "TENANT": "TENANT", "SELLER": "SELLER", "SECOND PARTY": "SECOND PARTY",
        "LESSEE": "LESSEE", "BORROWER": "BORROWER", "DEVELOPER": "DEVELOPER",
        "CONTRACTOR": "CONTRACTOR", "VENDOR": "VENDOR", "THE EMPLOYEE": "EMPLOYEE",
    }

    # 1. Combine first few chunks (Section 1 / Preamble) for party search
    p1_text = ""
    sig_text = ""
    for c in chunks:
        sec = str(getattr(c, "section", "")).upper()
        txt = getattr(c, "text", "")
        if getattr(c, "page", 1) == 1 or "PARTIES" in sec or sec == "1":
            p1_text += "\n" + txt
        # Only gather signature data for signatory name extraction
        if "SIGNATURE" in sec or "WITNESS" in txt.upper():
            sig_text += "\n" + txt

    # Defined parties often appear in the preamble as “Name (hereinafter
    # referred to as the Employer)”. Keep the full name and legal suffix.
    role_names = (
        "Employer|Employee|Lessor|Lessee|Landlord|Tenant|Lender|Borrower|"
        "Disclosing Party|Receiving Party|Principal|Attorney|Company|User|"
        "Licensor|Licensee|Client|Customer|Supplier|Service Provider|Vendor|Partner|Shareholder|"
        "Consultant|Buyer|Seller|First Party|Second Party|नियोक्ता|कर्मचारी|"
        "प्रकटीकरण पक्ष|प्राप्तकर्ता पक्ष|ऋणदाता|उधारकर्ता|मकान मालिक|"
        "मकानमालिक|किरायेदार|મકાનમાલિક|ભાડૂત|વપરાશકર્તા|કંપની|યુઝર"
    )
    alias_pattern = re.compile(
        r"(?P<name>[^()\n]{2,100}?)\s*"
        r"\(\s*(?:hereinafter(?:\s+referred\s+to\s+as|\s+called)?\s*)?"
        r"(?:the\s+)?[\"']?(?P<role>" + role_names + r")(?=[\"')\s]|$)[\"']?",
        re.I,
    )
    preamble_text = "\n".join(
        getattr(c, "text", "") for c in chunks
        if getattr(c, "page", 1) <= 2 or str(getattr(c, "section", "")).upper() in {"PREAMBLE", "1"}
    )[:12000]
    organization = re.compile(
        r"(?P<name>(?:[A-Z][\w&.’'-]*[ \t]+){1,12}"
        r"(?i:Pvt\.?\s*Ltd\.?|Private Limited|Limited|Ltd\.?|LLP|LLC|Inc\.?|Corporation))"
        r"\s*\(\s*(?:the\s+)?(?P<role>(?i:" + role_names + r"))\s*\)"
    )
    flattened = " ".join(preamble_text.split())
    organizations = list(organization.finditer(flattened))
    if len({match["role"].casefold() for match in organizations}) >= 2:
        registry = []
        for match in organizations:
            role = match["role"]
            source = next((c for c in chunks if match["name"] in " ".join(c.text.split())), None)
            location = re.match(r",\s*([A-Z][\w -]+,\s*[A-Z][\w -]+?)(?=, and |\.|$)", flattened[match.end():])
            signatory = next((person for c in chunks if re.search(r"execution|signature", c.section_title or "", re.I)
                              if (person := re.search(r"\bFor (?:the )?" + re.escape(role) +
                                  r":\s*([^,:.\n]+),\s*([^:.\n]+)", c.text, re.I))), None)
            registry.append(PartyDetail(name=match["name"], role=role.upper(), page=source.page if source else 1,
                                        address=location[1].strip() if location else None,
                                        signatory_name=signatory[1].strip() if signatory else None,
                                        signatory_title=signatory[2].strip() if signatory else None))
        return registry

    alias_parties = []
    seen_aliases = set()
    _role_prefix_re = re.compile(
        r"^(?:\d+(?:\.\d+)*[.)]?\s*)?(?:(?:" + role_names + r")\s*[:\-]\s*)+",
        re.I,
    )
    _addr_split_re = re.compile(
        r"\s*,\s*(?:residing\s+at|having\s+(?:its|his|her)\s+(?:principal\s+|registered\s+)?offices?\s+at|"
        r"with\s+(?:principal\s+|registered\s+)?offices?\s+at|located\s+at|situated\s+at|address\s*:\s*)\s*(.+)$",
        re.I,
    )
    for match in alias_pattern.finditer(preamble_text):
        sec_lead = re.match(r"^\s*(\d+(?:\.\d+)*)[.)]?\s+", match.group("name"))
        party_sec = sec_lead[1] if sec_lead else None
        raw_name = re.sub(r"\s+", " ", match.group("name")).strip(" ,.-")
        raw_name = re.split(r"\bbetween\b", raw_name, flags=re.I)[-1].strip()
        raw_name = re.sub(
            r"(?i)^(?:this\s+(?:agreement|instrument).*?\b(?:between|by)\s+|"
            r"यह\s+(?:समझौता|करार)\s+|આ\s+(?:કરાર|નીતિ)\s+|અને\s+)",
            "",
            raw_name,
        )
        raw_name = re.sub(r"^\s*\d+(?:\.\d+)*[.)]?\s*", "", raw_name)
        raw_name = re.sub(r"^and\s+", "", raw_name, flags=re.I)
        raw_name = _role_prefix_re.sub("", raw_name).strip(" ,.-")
        addr_val = None
        addr_match = _addr_split_re.search(raw_name)
        if addr_match:
            addr_val = addr_match.group(1).strip(" ,.")
            raw_name = raw_name[:addr_match.start()].strip(" ,.-")
        name = raw_name
        role = re.sub(r"\s+", " ", match.group("role")).upper()
        key = (name.casefold(), role)
        if len(name) >= 3 and key not in seen_aliases:
            seen_aliases.add(key)
            alias_parties.append(PartyDetail(name=name, role=role, address=addr_val, page=1, section=party_sec))
    if len(alias_parties) >= 2:
        full_doc_str = "\n".join(getattr(c, "text", "") for c in chunks)
        for p in alias_parties:
            if not p.email:
                em = re.search(rf"(?i)\b{re.escape(p.role)}\s+e-?mail\s*:\s*([^\s,;\n]+)", full_doc_str)
                if em:
                    p.email = em[1].strip()
            if not p.signatory_name and sig_text:
                if p.name.casefold() in sig_text.casefold():
                    p.signatory_name = p.name
        return alias_parties

    # Extract signatories from signature chunk (names/titles only — not party entities)
    names_titles = re.findall(r'Name:\s*([^\n_]+)\s*\n\s*Title:\s*([^\n_]+)', sig_text)
    client_sig_name = names_titles[0][0].strip() if len(names_titles) > 0 else None
    client_sig_title = names_titles[0][1].strip() if len(names_titles) > 0 else None
    sp_sig_name = names_titles[1][0].strip() if len(names_titles) > 1 else None
    sp_sig_title = names_titles[1][1].strip() if len(names_titles) > 1 else None

    lines = [l.strip() for l in p1_text.splitlines() if l.strip()]

    # Check for two-column table layout: ROLE1 \n ROLE2 \n Name1 ... \n Name2
    for i in range(len(lines) - 4):
        h1 = lines[i].upper()
        h2 = lines[i + 1].upper()

        # Skip if either header is a blacklisted section heading
        if h1.lower() in _SECTION_HEADINGS_BLACKLIST or h2.lower() in _SECTION_HEADINGS_BLACKLIST:
            continue

        if h1 in _ROLE1_HEADERS and h2 in _ROLE2_HEADERS:
            role1 = _ROLE_CANONICAL.get(h1, h1)
            role2 = _ROLE_CANONICAL.get(h2, h2)

            p1_name = lines[i + 2]
            p1_name = re.sub(r'^(?:CLIENT|SERVICE PROVIDER|COMPANY|EMPLOYEE)\s+', '', p1_name, flags=re.I).strip()

            # Guard: skip if extracted "name" is itself a blacklisted heading or too short
            if p1_name.lower() in _SECTION_HEADINGS_BLACKLIST or len(p1_name) < 3:
                continue

            idx = i + 3
            p1_addr_parts = []
            p1_email = None
            while idx < len(lines) and not lines[idx].lower().startswith('email:'):
                # Stop if we hit another role header
                if lines[idx].upper() in _ROLE2_HEADERS or lines[idx].upper() in _ROLE1_HEADERS:
                    break
                p1_addr_parts.append(lines[idx])
                idx += 1
            if idx < len(lines) and lines[idx].lower().startswith('email:'):
                p1_email = lines[idx].split(':', 1)[1].strip()
                idx += 1

            if idx < len(lines):
                p2_name = lines[idx]
                p2_name = re.sub(r'^(?:CLIENT|SERVICE PROVIDER|COMPANY|EMPLOYEE)\s+', '', p2_name, flags=re.I).strip()

                # Guard: skip if extracted "name" is a blacklisted heading
                if p2_name.lower() in _SECTION_HEADINGS_BLACKLIST or len(p2_name) < 3:
                    idx += 1
                    if idx < len(lines):
                        p2_name = lines[idx]
                        p2_name = re.sub(r'^(?:CLIENT|SERVICE PROVIDER|COMPANY|EMPLOYEE)\s+', '', p2_name, flags=re.I).strip()
                        idx += 1
                else:
                    idx += 1

                p2_addr_parts = []
                p2_email = None
                while idx < len(lines) and not lines[idx].lower().startswith('email:'):
                    p2_addr_parts.append(lines[idx])
                    idx += 1
                if idx < len(lines) and lines[idx].lower().startswith('email:'):
                    p2_email = lines[idx].split(':', 1)[1].strip()

                parties.append(PartyDetail(
                    name=p1_name,
                    role=role1,
                    address=", ".join(p1_addr_parts) if p1_addr_parts else None,
                    email=p1_email,
                    signatory_name=client_sig_name,
                    signatory_title=client_sig_title,
                    page=1,
                ))
                parties.append(PartyDetail(
                    name=p2_name,
                    role=role2,
                    address=", ".join(p2_addr_parts) if p2_addr_parts else None,
                    email=p2_email,
                    signatory_name=sp_sig_name,
                    signatory_title=sp_sig_title,
                    page=1,
                ))
                return parties

    # Fallback: standard inline "between Party A (the Company) and Party B (the Employee)"
    quote_pattern = r"['\"\u201c\u201d]"
    pair_match = re.search(
        r"(?i)between:?\s+([A-Z][A-Za-z0-9\s\.,&]+?)"
        r"(?:,\s*(?:a|an|having|with|residing|located)\s+[^\n(]+?)?"
        r"\s*\(\s*(?:the\s*)?" + quote_pattern + r"?\s*(Company|Client|Employer|Landlord|Lessor|Buyer|Lender)\s*" + quote_pattern + r"?\s*\)"
        r"\s*,?\s*and\s+([A-Z][A-Za-z0-9\s\.,&]+?)"
        r"(?:,\s*(?:a|an|having|with|residing|located)\s+[^\n(]+?)?"
        r"\s*\(\s*(?:the\s*)?" + quote_pattern + r"?\s*(Employee|Service\s*Provider|Vendor|Tenant|Lessee|Seller|Borrower|Developer|Contractor)\s*" + quote_pattern + r"?\s*\)",
        p1_text
    )
    if pair_match:
        p1_raw = pair_match.group(1).strip()
        r1_raw = pair_match.group(2).strip().upper()
        p2_raw = pair_match.group(3).strip()
        r2_raw = pair_match.group(4).strip().upper()

        p1_clean = re.sub(r",\s*(?:a|an|having|with|residing|located)\s+.*$", "", p1_raw).strip()
        p2_clean = re.sub(r",\s*(?:a|an|having|with|residing|located)\s+.*$", "", p2_raw).strip()

        addr1_m = re.search(r"(?i)(?:having\s+its\s+(?:principal\s+)?office\s+at|with\s+offices\s+at)\s+([^\n(]+?)\s*\(", p1_text)
        addr2_m = re.search(r"(?i)(?:residing\s+at|having\s+its\s+(?:principal\s+)?office\s+at|with\s+offices\s+at)\s+([^\n(]+?)\s*\(", p1_text)

        p1_addr = addr1_m.group(1).strip() if addr1_m else None
        p2_addr = addr2_m.group(1).strip() if addr2_m else None

        role1 = _ROLE_CANONICAL.get(r1_raw, r1_raw)
        role2 = _ROLE_CANONICAL.get(r2_raw, r2_raw)

        parties.append(PartyDetail(name=p1_clean, role=role1, address=p1_addr, page=1))
        parties.append(PartyDetail(name=p2_clean, role=role2, address=p2_addr, page=1))
        return parties

    # Secondary inline pattern: "between Party A ... and Party B ..."
    if not parties:
        inline2 = re.search(
            r"(?i)between:?\s+([A-Z][A-Za-z0-9\s\.,&]+?)(?:,\s*[^\n(]+?)?\s*\(\s*(?:the\s*)?" + quote_pattern + r"?([A-Za-z\s]+?)" + quote_pattern + r"?\s*\)"
            r"\s*,?\s*and\s+([A-Z][A-Za-z0-9\s\.,&]+?)(?:,\s*[^\n(]+?)?\s*\(\s*(?:the\s*)?" + quote_pattern + r"?([A-Za-z\s]+?)" + quote_pattern + r"?\s*\)",
            p1_text
        )
        if inline2:
            n1 = re.sub(r",\s*(?:a|an|having|with|residing|located)\s+.*$", "", inline2.group(1).strip()).strip()
            r1 = inline2.group(2).strip().upper()
            n2 = re.sub(r",\s*(?:a|an|having|with|residing|located)\s+.*$", "", inline2.group(3).strip()).strip()
            r2 = inline2.group(4).strip().upper()
            if len(n1) > 2 and len(n2) > 2 and n1.lower() not in _SECTION_HEADINGS_BLACKLIST:
                parties.append(PartyDetail(name=n1, role=_ROLE_CANONICAL.get(r1, r1), page=1))
                parties.append(PartyDetail(name=n2, role=_ROLE_CANONICAL.get(r2, r2), page=1))
                return parties

    return parties

def _extract_structured_finances(chunks: list) -> list[FinancialDetail]:
    finances: list[FinancialDetail] = []
    seen = set()

    for chunk in chunks:
        text = chunk.text
        pno = chunk.page
        sec = chunk.section

        # 2. Schedule A Milestones
        if "SCHEDULE A" in str(sec).upper() or "MILESTONES" in str(chunk.section_title or "").upper():
            # Robust extraction of numbered milestone rows with newlines and both em-dash and hyphen
            items = re.findall(
                r'(?m)^(\d+)\.\s+([^\n]+(?:\n[^\n]+)?)\n(Week\s+\d+)\n(\d+%\s*[-—]\s*INR\s*[\d,]+)',
                text
            )
            for num, desc_raw, week, pay_str in items:
                desc = re.sub(r'\s+', ' ', desc_raw).strip()
                amt_m = re.search(r'([\d,]+)', re.split(r'[-—]', pay_str)[-1])
                pct_m = re.search(r'(\d+%)', pay_str)
                if amt_m:
                    val = float(amt_m.group(1).replace(",", ""))
                    finances.append(FinancialDetail(
                        original_text=pay_str.strip(),
                        amount=val,
                        currency="INR",
                        term_type="MILESTONE_PAYMENT",
                        percentage=pct_m.group(1) if pct_m else None,
                        trigger_event=f"Payment {num}: {desc} ({week.strip()})",
                        page=pno,
                        section=sec,
                    ))

        # 3. Invoices payable deadline
        dead_m = re.search(r'(?i)invoices?\s+(?:are\s+)?payable\s+within\s+([^\n.]+)', text)
        if dead_m:
            finances.append(FinancialDetail(
                original_text=dead_m.group(0).strip(),
                amount=0.0,
                currency="N/A",
                term_type="PAYMENT_DEADLINE",
                trigger_event=dead_m.group(1).strip(),
                page=pno,
                section=sec,
            ))

    return finances


def classify_temporal_semantics(raw_text: str, context: str = "") -> str:
    """
    Classify a temporal expression into canonical semantic classes:
      - EXECUTION_DATE
      - EFFECTIVE_DATE
      - COMMENCEMENT_DATE
      - POSSESSION_DATE
      - EXPIRY_DATE
      - SURVIVAL_PERIOD
      - DURATION
      - NOTICE_PERIOD
      - CONDITION_TRIGGERED_PERIOD
      - DEADLINE
      - RECURRING_FREQUENCY
    """
    combined = f"{raw_text} {context}".lower()
    if re.search(r'\b(?:made\s+on|executed\s+on|signed\s+on|dated(?:\s+as\s+of)?)\b', combined) and not re.search(r'\b(?:within|after|notice)\b', combined):
        return "EXECUTION_DATE"
    if re.search(r'\bpossession(?:\s+date)?|hand\s*over\s+(?:vacant\s+)?possession\b', combined) and not re.search(r'\b(?:within|after|notice)\b', combined):
        return "POSSESSION_DATE"
    if re.search(r'\b(?:commenc\w+)\b', combined) and not re.search(r'\b(?:within|after|notice)\b', combined):
        return "COMMENCEMENT_DATE"
    if re.search(r'\b(?:effective(?:\s+date|\s+as\s+of)?)\b', combined) and not re.search(r'\b(?:within|after|notice)\b', combined):
        return "EFFECTIVE_DATE"
    if re.search(r'\b(?:expir\w*|ending\s+on|maturity(?:\s+date)?|valid\s+until)\b', combined) and not re.search(r'\b(?:surviv\w*|after|before|notice)\b', combined):
        return "EXPIRY_DATE"
    if re.search(r'\b(?:surviv\w+|post[- ]termination|after\s+employment\s+ends|confidential\w*.{0,50}continue.{0,40}(?:after|termination))\b', combined):
        return "SURVIVAL_PERIOD"
    if re.search(r'\b(?:convenience|without\s+cause)\b.*?\bnotice\b', combined) or re.search(r'\b(?:written\s+notice|prior\s+notice|notice\s+period|entry.{0,40}notice)\b', combined):
        return "NOTICE_PERIOD"
    if re.search(r'\b(?:after\s+the\s+(?:tenant|landlord|client|supplier|party)\s+vacates|refund|after\s+becoming\s+aware|upon\s+(?:written\s+)?request|after\s+(?:the\s+)?request|following\s+notice\s+of\s+breach|remedied\s+within|to\s+remedy\s+the\s+breach|cure\s+period|after\s+written\s+notice\s+of\s+the\s+dispute|unpaid\s+for\s+more\s+than|after\s+an?\s+incident)\b', combined):
        return "CONDITION_TRIGGERED_PERIOD"
    if re.search(r'\b(?:during\s+(?:the\s+)?employment|tenancy\s+shall.{0,40}for|continue\s+for\s+\d+|term\s+of\s+\d+|project\s+period\s+is|estimated\s+period)\b', combined):
        return "DURATION"
    if re.search(r'\b(?:monthly|quarterly|annually|every\s+\d+\s+days?|recurring|in\s+advance)\b', combined):
        return "RECURRING_FREQUENCY"
    if re.search(r'\b(?:within\s+\d+|payable\s+within|due\s+within|acknowledge.{0,30}within|no\s+later\s+than|test\s+it\s+and|feedback\s+within)\b', combined):
        return "DEADLINE"
    return "DEADLINE"


def _extract_duration_number_and_unit(s: str) -> tuple[Optional[str], Optional[str]]:
    return parse_duration(s)


# ─────────────────────────────────────────────────────────────
# Main Entity Extraction Entry Point
# ─────────────────────────────────────────────────────────────

def extract_entities(
    chunks: list,
    document_id: str,
    language_code: str = "en",
    category_id: str | None = None,
    legal_nlp_entities: list[dict] | None = None,
) -> NERResult:
    logger.info(f"NER starting: doc={document_id} | chunks={len(chunks)}")
    all_entities: list[Entity] = []

    # 1. Structured Parties
    structured_parties = _extract_structured_parties(chunks)
    aliases = {term.casefold(): role for role, terms in legal_terminology()["roles"].items() for term in (role, *terms)}
    role_line = re.compile(r"(?mi)^[ \t]*(" + "|".join(map(re.escape, aliases)) + r")[ \t]*[:：][ \t]*([^\n|।]{2,100})")
    known_parties = {(party.name.casefold(), party.role.casefold()) for party in structured_parties}
    known_roles = {party.role.casefold() for party in structured_parties}
    for chunk in chunks:
        for match in role_line.finditer(chunk.text):
            if re.search(r"\bemail\b", match[1], re.I) or "@" in match[2]:
                continue
            raw_val, role = match[2].strip(" ,.;"), aliases[match[1].casefold()]
            raw_val = re.sub(r"\s*\([^)]+\)\s*\.?$", "", raw_val).strip(" ,.;")
            addr_m = re.search(r"\s*,\s*(?:residing\s+at|located\s+at|having\s+.*?\s+office\s+at)\s+(.+)$", raw_val, re.I)
            addr_val = addr_m.group(1).strip(" ,.") if addr_m else None
            name = raw_val[:addr_m.start()].strip(" ,.;") if addr_m else raw_val
            key = (name.casefold(), role.casefold())
            if key not in known_parties and role.casefold() not in known_roles and any(char.isalpha() for char in name):
                known_parties.add(key)
                known_roles.add(role.casefold())
                structured_parties.append(PartyDetail(name=name, role=role, address=addr_val, page=chunk.page))
    party_names = [f"{p.name} — {p.role}" if p.role else p.name for p in structured_parties]
    if not party_names:
        # Fallback to simple company name search (avoiding signatures, appendix, or multi-line titles)
        for c in chunks:
            c_sec = str(getattr(c, "section", "")).upper()
            if "SIGNATURE" in c_sec or "APPENDIX" in c_sec or "PREAMBLE" in c_sec:
                continue
            for m in re.finditer(r'\b([A-Z][A-Za-z0-9\s\.\&\,\-]+?(?:Pvt\.?\s*Ltd\.?|Private Limited|Technologies|Solutions))\b', c.text):
                name = m.group(1).strip()
                if "\n" in name:
                    name = name.split("\n")[-1].strip()
                if any(bad in name.lower() for bad in ("signatures", "signature", "witness", "in witness", "appendix")):
                    continue
                if 5 < len(name) < 80 and name not in party_names:
                    party_names.append(name)
                    structured_parties.append(PartyDetail(name=name, role="Party", page=c.page))

    # 2. Structured Financials
    structured_finances = _extract_structured_finances(chunks)
    seen_finances = {(item.original_text.casefold(), item.section, item.term_type) for item in structured_finances}
    for c in chunks:
        for sentence in split_legal_sentences(c.text):
            for amount_match in AMOUNT_PAT.finditer(sentence):
                raw_amount = amount_match.group(0).strip()
                currency, numeric_amount = parse_currency_amount(raw_amount)
                if numeric_amount is None:
                    continue
                context = " ".join(sentence.casefold().split())
                term_type = "AMOUNT"
                frequency = None
                if re.search(r"\b(?:contract value|total (?:contract |project )?fee|contract price|fixed project fee)\b", context):
                    term_type = "TOTAL_CONTRACT_VALUE"
                elif re.search(r"\b(?:aggregate liability|liability cap|liability.{0,35}(?:capped|not exceed))\b", context):
                    term_type = "LIABILITY_CAP"
                elif re.search(r"\b(?:penalt(?:y|ies)|liquidated damages)\b", context):
                    term_type = "PENALTY"
                elif re.search(r"\b(?:per month|monthly)\b", context):
                    term_type = "RECURRING_PAYMENT"
                    frequency = "monthly"
                if re.search(r"\b(?:per day|for each day|daily)\b", context):
                    frequency = "daily"
                key = (raw_amount.casefold(), c.section, term_type)
                if key in seen_finances:
                    continue
                seen_finances.add(key)
                actor = re.search(r"\b(client|customer|supplier|vendor|employer|employee|lessor|lessee|tenant|landlord)(?:[’']s)?\s+(?:shall|must|will|may|aggregate liability)", context)
                recipient = re.search(r"\b(?:pay|paid|payable).{0,70}\bto (?:the )?(client|customer|supplier|vendor|employer|employee|lessor|lessee|tenant|landlord)\b", context)
                structured_finances.append(FinancialDetail(
                    original_text=raw_amount, amount=float(numeric_amount), currency=currency,
                    term_type=term_type, original_supporting_text=sentence, frequency=frequency,
                    responsible_party=actor[1].title() if actor else None,
                    receiving_party=recipient[1].title() if recipient else None,
                    page=c.page, section=c.section,
                ))
    amount_strings = []
    for f in structured_finances:
        if f.term_type == "TOTAL_CONTRACT_VALUE":
            amount_strings.append(f"Total: {f.original_text}")
        elif f.term_type == "MILESTONE_PAYMENT":
            amount_strings.append(f"{f.trigger_event}: {f.original_text}")
        elif f.term_type in {"RECURRING_PAYMENT", "PENALTY", "LIABILITY_CAP"}:
            cadence = f" ({f.frequency})" if f.frequency else ""
            amount_strings.append(f"{f.term_type.replace('_', ' ').title()}: {f.original_text}{cadence}")
        elif f.term_type == "PAYMENT_DEADLINE":
            amount_strings.append(f"Payment terms: {f.trigger_event}")

    # Fallback to amount regex if structured search found nothing
    if not amount_strings:
        for c in chunks:
            for m in AMOUNT_PAT.finditer(c.text):
                txt = m.group(0).strip()
                if txt not in amount_strings:
                    amount_strings.append(txt)

    # 3. Dates and Deadlines
    structured_dates: list[DateDetail] = []
    seen_date_keys = set()
    category_labels = load_categories().get(category_id or "", {}).get("date_duration_labels", {})

    for c in chunks:
        text = c.text
        pno = c.page
        sec = c.section
        sec_title = c.section_title or f"Section {sec}"
        sec_str = str(sec or "").upper()
        if "APPENDIX" in sec_str or "APPENDIX" in (sec_title or "").upper():
            continue  # Do not extract contractual deadlines or dates from testing appendices
        if re.match(r"^(?:SCHEDULE|ANNEX(?:URE)?|EXHIBIT)\b", sec_str):
            raw_t = re.sub(r"^\s*" + re.escape(sec_str) + r"\s*[—–\-:]*\s*", "", str(sec_title or ""), flags=re.I).strip()
            clause_ref = f"{sec.title()} ({raw_t.title()})" if raw_t else sec.title()
        elif sec and sec != "PREAMBLE":
            clean_title = re.sub(r'^(?:Section\s+)?\d+\.?\s*', '', sec_title, flags=re.I).strip()
            clause_ref = f"Section {sec} ({clean_title.title()})" if clean_title else f"Section {sec}"
        else:
            clause_ref = sec_title

        # A. Classify calendar dates against their local controlling phrase.
        for sentence in split_legal_sentences(text):
            sent_sub = re.match(r"^\s*(\d+(?:\.\d+)+)\s+", sentence)
            eff_sec = sent_sub[1] if sent_sub else sec
            for match in DATE_PAT.finditer(sentence):
                raw = match[0]
                if _is_invalid_date_candidate(raw):
                    continue
                lead = " ".join(sentence[max(0, match.start() - 80):match.start()].casefold().split())
                if re.search(r"\b(?:expires?|ends?|ending|expiry|expiration|valid until|maturity)\b[^.;]{0,38}$", lead):
                    kind, event = "EXPIRY_DATE", "Expiry date"
                elif re.search(r"\b(?:possession(?:\s+date)?|hand\s*over\s+(?:vacant\s+)?possession)\b[^.;]{0,55}$", lead):
                    kind, event = "POSSESSION_DATE", "Possession date"
                elif re.search(r"\b(?:commenc(?:e|es|ing|ement)|starts?\s+on|begins?\s+on)\b[^.;]{0,35}$", lead):
                    kind, event = "COMMENCEMENT_DATE", "Commencement date"
                elif re.search(r"\b(?:is\s+made\s+on|made\s+on|executed\s+on|signed\s+on|entered\s+into\s+on|dated)\b[^.;]{0,35}$", lead):
                    kind, event = "EXECUTION_DATE", "Agreement execution date"
                elif re.search(r"\b(?:effective(?:\s+date|\s+as\s+of|\s+from)?)\b[^.;]{0,32}$", lead):
                    kind, event = "EFFECTIVE_DATE", "Effective date"
                elif re.search(r"\b(?:rent|fee|amount|installment|payment).{0,55}\b(?:paid|payable|due)\s+(?:on\s+or\s+before|by)\b[^.;]{0,20}$", lead):
                    kind, event = "PAYMENT_DEADLINE", "Payment due date"
                elif re.search(r"\b(?:deliver|delivery|release|complete)\b[^.;]{0,45}$", lead):
                    kind, event = "DELIVERY_DEADLINE", "Delivery deadline"
                else:
                    kind, event = "DATE", "Contractual date"
                key = (eff_sec, kind, raw)
                if key in seen_date_keys:
                    continue
                seen_date_keys.add(key)
                actor = re.search(r"\b(?:the )?(supplier|client|customer|vendor|employer|employee|tenant|landlord|lessor|lessee|borrower|lender)\s+(?:shall|must|will|may)\b", lead)
                structured_dates.append(DateDetail(
                    original_text=raw, date_type=kind, value=raw, event=event,
                    responsible_party=actor[1].title() if actor else None,
                    clause_reference=clause_ref, original_supporting_text=sentence, page=pno,
                    section=eff_sec, semantic_category=kind,
                ))

        # B. Durations & Relative periods parsed sentence by sentence
        sentences = split_legal_sentences(text)
        for sent in sentences:
            sent_clean = re.sub(r'\s+', ' ', sent).strip()
            if not sent_clean:
                continue
            sent_sub = re.match(r"^\s*(\d+(?:\.\d+)+)\s+", sent_clean)
            eff_sec = sent_sub[1] if sent_sub else sec

            for m in DURATION_PAT.finditer(sent_clean):
                raw_val = m.group(0).strip()
                clean_val = re.sub(r'\s+', ' ', raw_val)
                if _is_invalid_date_candidate(clean_val):
                    continue

                num_val, unit_val = _extract_duration_number_and_unit(clean_val)
                sent_lower = sent_clean.lower()
                local_win = sent_clean[max(0, m.start() - 100):min(len(sent_clean), m.end() + 120)].lower()
                dtype = "DEADLINE"
                event_desc = "Contractual Deadline"
                resp_party = "Responsible Party"

                # Semantic classification based on local validated sentence context
                sec_title_lower = str(sec_title or "").lower()
                if ("schedule" in sent_lower and "project" in sent_lower) or "project period" in sent_lower or "project duration" in sec_title_lower:
                    dtype = "PROJECT_DURATION"
                    event_desc = "Project completion period"
                    resp_party = "Service Provider"
                elif ("notif" in sent_lower
                        and ("incident" in sent_lower or "security" in sent_lower or "loss" in sent_lower or "unauthorised" in sent_lower)):
                    dtype = "INCIDENT_NOTIFICATION"
                    event_desc = "Security incident notification deadline"
                    resp_party = "Receiving Party"
                elif ("refund" in sent_lower and ("deposit" in sent_lower or "deposit" in sec_title_lower or "balance" in sent_lower or "keys" in sent_lower or "vacat" in sent_lower)):
                    dtype = "REFUND_DEADLINE"
                    event_desc = "Security deposit refund period"
                    resp_party = "Landlord"
                elif ("return" in sent_lower and ("confidential" in sent_lower or "proprietary" in sent_lower or "company property" in sent_lower or "material" in sent_lower or "document" in sent_lower) and "refund" not in sent_lower):
                    dtype = "RETURN_DEADLINE"
                    event_desc = "Return of confidential information deadline"
                    resp_party = "Receiving Party"
                elif ("delet" in sent_lower or "destroy" in sent_lower or "destruction" in sent_lower):
                    dtype = "DELETION_DEADLINE"
                    event_desc = "Deletion of confidential information deadline"
                    resp_party = "Receiving Party"
                elif (re.search(r"\b(?:surviv\w*|post[- ]termination)\b", sent_lower)
                        or (("after termination" in sent_lower or "after employment ends" in sent_lower or "surviv" in sec_title_lower)
                            and ("confidential" in sent_lower or "non-solicit" in sent_lower or "non-compete" in sent_lower))):
                    dtype = "SURVIVAL_PERIOD"
                    event_desc = "Confidentiality survival period"
                    resp_party = "Both Parties"
                elif re.search(r"\b(?:enter|entry|inspect(?:ion)?|showing the premises)\b", sent_lower) and "notice" in sent_lower:
                    dtype = "ENTRY_NOTICE_PERIOD"
                    event_desc = "Property entry notice period"
                    resp_party = "Landlord"
                elif "acknowledge" in sent_lower and ("rent" in sent_lower or "payment" in sent_lower):
                    dtype = "PAYMENT_DEADLINE"
                    event_desc = "Rent acknowledgement deadline"
                    resp_party = "Landlord"
                elif ("unpaid" in sent_lower or "overdue" in sent_lower or "reminder" in sent_lower) and ("rent" in sent_lower or "fee" in sent_lower or "invoice" in sent_lower or "due date" in sent_lower):
                    dtype = "CURE_PERIOD"
                    event_desc = "Overdue rent reminder period"
                    resp_party = "Landlord"
                elif ((any(term in sent_lower for term in ("payable", "invoice", "भुगतान", "चालान", "ચુકવણી")))
                        and "breach" not in sent_lower and "cure" not in sent_lower and "remed" not in sent_lower):
                    dtype = "PAYMENT_DEADLINE"
                    event_desc = "Payment deadline"
                    resp_party = "Responsible Party" if re.search(r"[\u0900-\u097f\u0a80-\u0aff]", sent_clean) else "Client"
                elif "feedback" in sent_lower or ("submission" in sent_lower and "review" in sent_lower):
                    dtype = "CLIENT_FEEDBACK_PERIOD"
                    event_desc = "Client review and feedback period"
                    resp_party = "Client"
                elif "acceptance" in sent_lower or "non-conform" in sent_lower:
                    dtype = "ACCEPTANCE_PERIOD"
                    event_desc = "Acceptance testing and defect notification period"
                    resp_party = "Client"
                elif ("breach" in sent_lower or "default" in sent_lower) and ("remed" in sent_lower or "cure" in sent_lower):
                    dtype = "CURE_PERIOD"
                    event_desc = "Material breach cure / remedy period"
                    resp_party = "Breaching Party"
                elif "dispute" in sent_lower and ("discuss" in sent_lower or "resolve" in sent_lower or "amicabl" in sent_lower):
                    dtype = "DISPUTE_DISCUSSION_PERIOD"
                    event_desc = "Dispute resolution discussion period"
                    resp_party = "Both Parties"
                elif ("convenience" in sent_lower or "without cause" in sent_lower) and "written notice" in sent_lower:
                    dtype = "NOTICE_PERIOD"
                    event_desc = "Termination for convenience notice"
                    resp_party = "Terminating Party"
                elif (("terminat" in sent_lower and "notice" in sent_lower)
                        or (any(term in sent_clean for term in ("समाप्त", "समापन", "સમાપ્ત", "સમાપ્તિ"))
                            and any(term in sent_clean for term in ("सूचना", "नोटिस", "નોટિસ", "સૂચના")))):
                    dtype = "NOTICE_PERIOD"
                    event_desc = "Termination notice period"
                    resp_party = "Terminating Party"
                elif (("change" in sent_lower or "changing" in sent_lower or "update" in sent_lower) and "address" in sent_lower):
                    dtype = "NOTICE_UPDATE_PERIOD"
                    event_desc = "Notice address update deadline"
                    resp_party = "Either Party"
                elif ("tenancy" in sent_lower or "lease" in sent_lower or "term" in sec_title_lower) and re.search(r"\b(?:continue for|term of|period of|duration of)\b", sent_lower):
                    dtype = "DURATION"
                    event_desc = "Tenancy duration" if ("tenancy" in sent_lower or category_id == "property") else "Contractual duration"
                    resp_party = "Both Parties"
                elif event_desc == "Contractual Deadline":
                    if re.search(r"\b(?:probation|confirmation period)\b", sent_lower):
                        event_desc = category_labels.get("probation", "probation period")
                        dtype = "PROBATION_PERIOD"
                    elif re.search(r"\b(?:bond|training commitment|minimum service)\b", sent_lower):
                        event_desc = category_labels.get("bond", "bond period")
                        dtype = "BOND_PERIOD"
                    elif re.search(r"\b(?:lock[- ]in|minimum lease)\b", sent_lower):
                        event_desc = category_labels.get("lock_in", "lock-in period")
                        dtype = "LOCK_IN_PERIOD"
                    elif re.search(r"\b(?:notice period|written notice|prior notice)\b", sent_lower):
                        event_desc = category_labels.get("notice", "notice period")
                        dtype = "NOTICE_PERIOD"
                    elif re.search(r"\b(?:cure|remedy) period\b", sent_lower):
                        event_desc = category_labels.get("cure", "cure period")
                        dtype = "CURE_PERIOD"
                    elif re.search(r"\b(?:term of|period of|duration of|continue for)\b", sent_lower):
                        dtype = "DURATION"
                        event_desc = category_labels.get("duration", "contractual duration")
                    else:
                        event_desc = "Deadline / timeframe"
                if re.search(r"\b(?:renew(?:al|s)?|nonrenewal)\b", sent_lower) and "notice" in sent_lower:
                    notice_position = sent_lower.find("notice")
                    if "before" in sent_lower and (m.start() >= notice_position or "prior" in sent_lower):
                        dtype, event_desc = "RENEWAL_NOTICE", "Renewal notice period"
                role_match = (
                    re.search(r"\b(?:the )?(supplier|client|customer|vendor|employer|employee|tenant|landlord)\s+(?:shall|must|will|may)\s+(?:refund|pay|acknowledge|issue|enter|terminate|remedy|notify)", sent_lower)
                    or re.search(r"\b(?:the )?(supplier|client|customer|vendor|employer|employee|tenant|landlord)\s+(?:shall|must|will|may|gives?)\b", local_win)
                )
                if role_match:
                    resp_party = role_match[1].title()
                key = (eff_sec, dtype, clean_val, sent_clean)
                if key not in seen_date_keys:
                    seen_date_keys.add(key)
                    if dtype in {"TENANCY_DURATION", "DURATION", "PROJECT_DURATION"}:
                        sem_cat = "DURATION"
                    elif dtype in {"REFUND_DEADLINE", "CURE_PERIOD", "DISPUTE_DISCUSSION_PERIOD"}:
                        sem_cat = "CONDITION_TRIGGERED_PERIOD"
                    elif dtype in {"ENTRY_NOTICE_PERIOD", "NOTICE_PERIOD", "RENEWAL_NOTICE"}:
                        sem_cat = "NOTICE_PERIOD"
                    else:
                        sem_cat = classify_temporal_semantics(clean_val, sent_clean)
                    structured_dates.append(DateDetail(
                        original_text=raw_val,
                        date_type=dtype,
                        value=clean_val,
                        duration=num_val,
                        unit=unit_val,
                        event=event_desc,
                        responsible_party=resp_party,
                        clause_reference=clause_ref,
                        original_supporting_text=sent_clean,
                        page=pno,
                        section=eff_sec,
                        confidence=0.92,
                        semantic_category=sem_cat,
                    ))

        # C. Milestones (Week 1, Week 4, Week 6)
        for m in MILESTONE_PAT.finditer(text):
            raw_val = m.group(0).strip()
            clean_val = re.sub(r'\s+', ' ', raw_val)
            key = (sec, "MILESTONE", clean_val)
            if key not in seen_date_keys:
                seen_date_keys.add(key)
                w_num = re.search(r'\d+', clean_val)
                structured_dates.append(DateDetail(
                    original_text=raw_val,
                    date_type="MILESTONE",
                    value=clean_val,
                    duration=w_num.group(0) if w_num else None,
                    unit="week" if w_num else None,
                    event=f"Project Milestone Target ({clean_val})",
                    responsible_party="Service Provider",
                    clause_reference=clause_ref,
                    original_supporting_text=f"Target completion: {clean_val}",
                    page=pno,
                    section=sec,
                    confidence=0.95,
                    semantic_category="DEADLINE",
                ))

    clean_date_strings = [
        f"{d.value} — {d.event} ({d.clause_reference or f'Section {d.section}'})" if d.event
        else f"{d.value} ({d.date_type.replace('_', ' ').title()})"
        for d in structured_dates
    ]

    # Dynamic jurisdiction & governing law extraction
    _extracted_jurisdictions = []
    _extracted_laws = []
    _full_doc_text = " ".join(getattr(c, "text", "") for c in chunks if "APPENDIX" not in str(getattr(c, "section", "")).upper())

    # Extract court jurisdiction phrases
    for _jm in re.finditer(
        r'(?i)(?:courts?(?:\s+having\s+competent\s+jurisdiction)?\s+(?:in|at|of)|jurisdiction\s+(?:in|at|of)|competent\s+courts?\s+(?:in|at|of))\s+([A-Z][A-Za-z\s,]+?)(?:\s+shall|\.|\n|;)',
        _full_doc_text
    ):
        _jval = _jm.group(1).strip().rstrip(',')
        if _jval and len(_jval) < 60 and _jval not in _extracted_jurisdictions:
            _extracted_jurisdictions.append(_jval)

    if not _extracted_jurisdictions:
        for _jm in re.finditer(
            r'(?i)jurisdiction\s+over\s+disputes.*?in\s+([A-Z][A-Za-z\s,]+?)(?:\.|\n|;)',
            _full_doc_text
        ):
            _jval = _jm.group(1).strip().rstrip(',')
            if _jval and len(_jval) < 60 and _jval not in _extracted_jurisdictions:
                _extracted_jurisdictions.append(_jval)

    # Extract governing law phrases
    for _lm in re.finditer(
        r'(?i)(?:governed\s+by\s+the\s+laws\s+of|governed\s+by\s+laws\s+of|laws\s+of|governed\s+by|applicable\s+law)\s+(?:the\s+)?([A-Z][A-Za-z\s]+?)(?:\.|\n|,|;)',
        _full_doc_text
    ):
        _lval = _lm.group(1).strip()
        if _lval and len(_lval) < 60 and _lval not in _extracted_laws:
            _extracted_laws.append(_lval)

    if not _extracted_jurisdictions:
        _extracted_jurisdictions = ["Jurisdiction not specified in document"]
    if not _extracted_laws:
        _extracted_laws = ["Governing law not specified in document"]

    seen_entities: set[tuple[str, str, int]] = set()
    for p in structured_parties:
        key = ("PARTY", p.name.casefold(), p.page or 1)
        if p.name and key not in seen_entities:
            seen_entities.add(key)
            all_entities.append(Entity(
                text=p.name, label="PARTY", entity_type=p.role or "PARTY",
                start=0, end=0, page=p.page or 1, section=p.section,
                confidence=0.92, source_chunk_index=0, detection_method="rule_structured",
            ))
    for d in structured_dates:
        ent_label = "DURATION" if d.duration and not d.date_type.endswith("_DATE") else "DATE"
        txt = d.value or d.original_text
        key = (ent_label, txt.casefold(), d.page or 1)
        if txt and key not in seen_entities:
            seen_entities.add(key)
            all_entities.append(Entity(
                text=txt, label=ent_label, entity_type=d.date_type,
                start=0, end=0, page=d.page or 1, section=d.section,
                confidence=d.confidence, source_chunk_index=0, detection_method="rule_structured",
            ))
    for f in structured_finances:
        txt = getattr(f, "original_text", "") or ""
        key = ("AMOUNT", txt.casefold(), f.page or 1)
        if txt and key not in seen_entities:
            seen_entities.add(key)
            all_entities.append(Entity(
                text=txt, label="AMOUNT", entity_type=f.term_type,
                start=0, end=0, page=f.page or 1, section=f.section,
                confidence=getattr(f, "confidence", 0.90), source_chunk_index=0, detection_method="rule_structured",
            ))
    for j in _extracted_jurisdictions:
        if j == "Jurisdiction not specified in document":
            continue
        key = ("LOCATION", j.casefold(), 1)
        if key not in seen_entities:
            seen_entities.add(key)
            all_entities.append(Entity(
                text=j, label="LOCATION", entity_type="JURISDICTION",
                start=0, end=0, page=1, section=None,
                confidence=0.88, source_chunk_index=0, detection_method="rule_structured",
            ))
    for law in _extracted_laws:
        if law == "Governing law not specified in document":
            continue
        key = ("OTHER", law.casefold(), 1)
        if key not in seen_entities:
            seen_entities.add(key)
            all_entities.append(Entity(
                text=law, label="OTHER", entity_type="GOVERNING_LAW",
                start=0, end=0, page=1, section=None,
                confidence=0.88, source_chunk_index=0, detection_method="rule_structured",
            ))
    _HEAD_TO_ENTITY_LABEL = {
        "PERSON": "PARTY", "ORGANIZATION": "PARTY", "PARTY": "PARTY", "PARTY_ROLE": "PARTY",
        "LANDLORD": "PARTY", "TENANT": "PARTY", "EMPLOYER": "PARTY", "EMPLOYEE": "PARTY",
        "BUYER": "PARTY", "SELLER": "PARTY", "SUPPLIER": "PARTY", "CUSTOMER": "PARTY",
        "BORROWER": "PARTY", "LENDER": "PARTY", "DISCLOSING_PARTY": "PARTY", "RECEIVING_PARTY": "PARTY",
        "COURT": "OTHER", "JUDGE": "PARTY", "ADVOCATE": "PARTY", "STATUTE": "OTHER",
        "LEGAL_PROVISION": "OTHER", "CASE_NUMBER": "OTHER", "DOCUMENT_REFERENCE": "OTHER",
        "DATE": "DATE", "CONTRACT_TERM": "DURATION", "MONEY": "AMOUNT",
        "ADDRESS": "LOCATION", "JURISDICTION": "LOCATION",
    }
    chunks_by_source = {}
    for ch in chunks or []:
        s_idx = int(getattr(ch, "source_chunk_index", getattr(ch, "chunk_index", 0)) or 0)
        chunks_by_source.setdefault(s_idx, []).append(ch)

    for cand in (legal_nlp_entities or [])[:64]:
        if cand.get("validation_status") != "candidate" or not cand.get("text"):
            continue
        raw_lbl = str(cand.get("label", "OTHER"))
        mapped = _HEAD_TO_ENTITY_LABEL.get(raw_lbl, "OTHER")
        pg = cand.get("page") or 1
        cand_text = str(cand["text"]).strip()
        cand_start = int(cand.get("char_start") or 0)
        cand_end = int(cand.get("char_end") or 0)
        passage_idx = int(cand.get("passage_index") or 0)
        # Reconcile canonical original [start, end) coordinates when matching processed chunk bounds
        matched_section = cand.get("section")
        for src_ch in chunks_by_source.get(passage_idx, ()):
            orig_s = int(getattr(src_ch, "original_start_offset", 0) or 0)
            orig_e = int(getattr(src_ch, "original_end_offset", 0) or 0)
            orig_txt = getattr(src_ch, "original_text", "") or ""
            if orig_e > orig_s and orig_s <= cand_start < cand_end <= orig_e:
                rel_s = cand_start - orig_s
                rel_e = cand_end - orig_s
                if rel_e <= len(orig_txt) and orig_txt[rel_s:rel_e].strip():
                    cand_text = orig_txt[rel_s:rel_e].strip()
                matched_section = matched_section or getattr(src_ch, "section", None)
                break
        key = (mapped, cand_text.casefold(), pg)
        if key not in seen_entities:
            seen_entities.add(key)
            all_entities.append(Entity(
                text=cand_text, label=mapped, entity_type=raw_lbl,
                start=cand_start, end=cand_end,
                page=pg, section=matched_section, confidence=float(cand.get("score") or 0.5),
                source_chunk_index=passage_idx, detection_method="inlegalbert_head",
            ))

    return NERResult(
        document_id=document_id,
        entities=all_entities,
        parties=party_names,
        structured_parties=structured_parties,
        dates=clean_date_strings,
        structured_dates=structured_dates,
        amounts=amount_strings,
        structured_finances=structured_finances,
        obligations=[],
        jurisdictions=_extracted_jurisdictions,
        laws=_extracted_laws,
        total_entities=len(structured_parties) + len(structured_finances) + len(structured_dates),
        stats={"parties": len(structured_parties), "finances": len(structured_finances), "dates": len(structured_dates)},
    )
