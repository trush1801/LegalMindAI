"""
Text Extraction Service — Part 06 (v2 Section-Aware)
Extracts structured, section-aware text chunks from PDF, DOCX, and TXT files.

Key improvements in v2:
  - Section-aware PDF extraction: detects numbered legal clauses and schedules
    (e.g., "1. PARTIES...", "2. PURPOSE...", "SCHEDULE A...", "18. SIGNATURES")
    and outputs distinct, self-contained section chunks rather than page-dump blobs.
  - Recognizes two-column tables and preamble blocks.
  - Multi-page section continuation tracking: continuation text on subsequent pages
    inherits the parent section metadata.
  - Full metadata per chunk: document_id, chunk_index, page, section,
    section_title, text, char_count, word_count, extraction_method.
"""

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

SCANNED_PAGE_CHAR_THRESHOLD = 50



@dataclass
class TextChunk:
    document_id:       str
    chunk_index:       int
    page:              int
    section:           Optional[str]
    section_title:     Optional[str]
    text:              str
    char_count:        int
    word_count:        int
    extraction_method: str
    segment_type: str = "OPERATIVE_CLAUSE"
    content_kind: str = "PROSE"
    table_rows: list[list[str]] = field(default_factory=list)
    list_items: list[str] = field(default_factory=list)
    char_start: int | None = None
    char_end: int | None = None
    clause_id: str | None = None
    ocr_geometry: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ExtractionResult:
    document_id:             str
    file_format:             str
    extraction_method:       str
    total_pages:             int
    total_chunks:            int
    total_words:             int
    total_chars:             int
    raw_word_count:          int = 0
    estimated_page_count:    int = 0
    page_count_is_estimated: bool = False
    chunks:                  list[TextChunk] = field(default_factory=list)
    warnings:                list[str]       = field(default_factory=list)
    unread_pages:            list[int]       = field(default_factory=list)
    ocr_pages:                list[int]       = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ─────────────────────────────────────────────────────────────
# Top-level legal section numbering & schedule patterns
# ─────────────────────────────────────────────────────────────

TOP_SECTION_RE = re.compile(
    r'(?mi)^[ \t]*(?P<sec_num>(?:\d{1,3}(?:\.\d{1,3})*(?:\([a-zivx\d]{1,4}\))?[.)]|\d{1,3}(?:\.\d{1,3})+(?:\([a-zivx\d]{1,4}\))?(?=\s)|[IVXLCDM]{1,8}[.)]|ARTICLE\s+[IVXLCDM\d]+|(?:SECTION|CLAUSE|धारा|खंड|કલમ|ખંડ)\s+[\d.]+(?:\([a-z\d]+\))?|SCHEDULE\s+[A-Z0-9]+|ANNEX(?:URE)?\s+[A-Z0-9]+|EXHIBIT\s+[A-Z0-9]+|APPENDIX\s+[A-Z0-9]+))\s+(?P<sec_title>[^\n]+)'
)

_UNNUMBERED_HEADING_RE = re.compile(
    r'(?m)^[ \t]*(?P<heading>(?:[A-Z][A-Z0-9\s,&/\-]{3,68}|(?:Definitions?|Interpretation|Preamble|Recitals?|Scope of (?:Services|Work)|Payment(?:s| Terms)?|Rent(?: and Deposit)?|Security Deposit|Refund(?: Policy)?|Termination(?: and Renewal)?|Renewal|Limitation of Liability|Liability|Indemnification|Indemnity|Confidentiality|Non-Disclosure|Intellectual Property(?: Rights)?|Ownership|Data Protection(?: and Privacy)?|Privacy(?: Policy)?|Employment(?: Terms)?|Non-Compete|Non-Solicitation|Dispute Resolution|Arbitration|Jurisdiction|Governing Law|Force Majeure|Representations?(?: and Warranties)?|Warranties|Obligations?|Penalties?(?: and Remedies)?|Insurance|Maintenance(?: and Repairs)?|Access Rights|Assignment|Compliance|Audit Rights|Notices?|General Provisions?|Miscellaneous|Signatures?|Execution|In Witness Whereof|Schedules?|Annexures?)))\s*:?\s*(?=\n)'
)


def _detect_section_matches(text: str, current_sec: Optional[str] = None) -> list[tuple[int, str, Optional[str]]]:
    """Detect both numbered hierarchy markers and standalone unnumbered legal headings."""
    matches: list[tuple[int, str, Optional[str]]] = []
    seen_starts: set[int] = set()
    temp_sec = current_sec
    for m in TOP_SECTION_RE.finditer(text or ""):
        marker = m.group("sec_num").strip()
        raw_num = marker.rstrip(".)")
        title = m.group("sec_title").strip()
        explicit = re.fullmatch(r"(?:section|clause|article)\s+([IVXLCDM\d]+(?:\.\d+)*(?:\([a-z\d]+\))?)\.?", marker, re.I)
        if explicit:
            raw_num = explicit[1]
            title = re.split(r"\.\s+(?=[A-Z])", title, maxsplit=1)[0].rstrip(".")
        if raw_num.upper().startswith(("SCHEDULE", "ANNEX", "EXHIBIT", "APPENDIX")) and raw_num.upper() not in title.upper():
            clean_t = title.lstrip("— -:").strip()
            title = f"{raw_num} — {clean_t}" if clean_t else raw_num
        if explicit or _is_top_level_section(raw_num, title, temp_sec):
            matches.append((m.start(), raw_num, title))
            seen_starts.add(m.start())
            temp_sec = raw_num

    for bare in re.finditer(r"(?m)^[ \t]*(\d{1,3}(?:\.\d{1,3})*)\.[ \t]*$", text or ""):
        if bare.start() not in seen_starts:
            matches.append((bare.start(), bare[1], None))
            seen_starts.add(bare.start())

    heading_counter = 0
    for uh in _UNNUMBERED_HEADING_RE.finditer(text or ""):
        if uh.start() in seen_starts:
            continue
        title = uh.group("heading").strip().rstrip(":")
        words = title.split()
        if not (1 <= len(words) <= 8) or len(title) > 70:
            continue
        if re.search(r"\b(?:shall|must|whereas|hereby agrees?|plaintiff|defendant)\b", title, re.I):
            continue
        heading_counter += 1
        sec_id = f"H{heading_counter}"
        matches.append((uh.start(), sec_id, title))
        seen_starts.add(uh.start())

    matches.sort(key=lambda item: item[0])
    return matches

def _is_top_level_section(num_str: str, title_str: str, current_sec: Optional[str]) -> bool:
    """Filter out numbered list items or inline prose sub-clauses inside a parent section or schedule."""
    normalized_title = title_str.strip()
    if len(normalized_title) > 120 or re.search(r"[.!?;]$", normalized_title):
        return False
    if re.match(r"(?i)^(?:the\s+(?:employee|employer|company|party|parties)|employee\s+shall|employer\s+shall|company\s+may|party\s+shall|if\s+either|upon\s+termination|within\s+\d+|witness(?:es)?|signature|signed\s+by|in\s+witness\s+whereof|for\s+and\s+on\s+behalf)", normalized_title):
        return False
    # Inline prose sub-clauses (e.g., "2.1 The tenancy shall commence..." or "10.2 Landlord email: a@b.test")
    # stay grouped under their parent numbered section unless they are concise titled subheadings.
    if "." in num_str and current_sec:
        parent_root = str(current_sec).split(".", 1)[0]
        if num_str.split(".", 1)[0] == parent_root:
            if "@" in normalized_title or len(normalized_title.split()) > 6:
                return False
            if re.search(r"\b(?:shall|must|may|will|agrees?|is|are|was|were|neither|either|for|if|on|within|where|unless)\b", normalized_title, re.I) and not normalized_title.isupper():
                return False
    if current_sec and 'SCHEDULE' in str(current_sec).upper():
        if num_str.isdigit():
            val = int(num_str)
            if val < 10 and not title_str.isupper():
                return False
    return True


def _clean_extracted_text(text: str) -> str:
    """Basic text sanitization."""
    if not text:
        return ""
    text = text.replace("\x00", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def classify_segment(section: object, title: object, text: str) -> str:
    """Assign a coarse legal segment type before clause and risk analysis."""
    label = f"{section or ''} {title or ''}".casefold()
    body = (text or "").strip()
    if re.search(r"\bsignature\s*:|\bwitness\s*\d*\s*:|\b(?:signed by|authorized signator\w*|for and on behalf of|in witness whereof|executed electronically|electronic(?:ally)?\s+sign\w*|digital signature)\b", body, re.I) or re.search(r"\b(?:signatures?|execution|witness(?:es)?|in witness whereof)\b", label):
        return "SIGNATURE_BLOCK"
    if "preamble" in label or str(section or "").upper() == "PREAMBLE":
        return "PREAMBLE"
    if re.search(r"\b(?:annex(?:ure)?|schedule|appendix|exhibit)\b", label):
        return "SCHEDULE_ANNEXURE"
    if "table" in label:
        return "TABLE"
    if re.search(r"\b(?:definitions?|interpretation)\b", label):
        return "DEFINITIONS"
    if re.search(r"\brecitals?\b", label) or body[:120].lstrip().casefold().startswith("whereas "):
        return "RECITAL"
    if body.count("\t") >= 2 or len(re.findall(r"(?m)^\s*\S+\s{3,}\S+\s{3,}\S+\s*$", body)) >= 2:
        return "TABLE"
    return "OPERATIVE_CLAUSE"


def _strip_repeating_page_matter(
    page_texts: list[str],
    margin_lines: list[set[str]] | None = None,
) -> list[str]:
    """Remove page counters, repeated lines, and text located in page margins."""
    if not page_texts:
        return []
    page_line_sets = []
    leading_lines = []
    counts: Counter[str] = Counter()
    page_counter = re.compile(r"^\s*(?:page\s+)?\d+\s*(?:of\s+\d+)?\s*$", re.I)
    for text in page_texts:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        page_line_sets.append(lines)
        first_heading = next((i for i, line in enumerate(lines) if TOP_SECTION_RE.match(line)), None)
        leading = set(lines[:first_heading]) if first_heading is not None else set()
        leading_lines.append(leading)
        counts.update(line.casefold() for line in leading if len(line) >= 3)
    threshold = max(2, math.ceil(len(page_texts) * 0.4))
    repeated = {line for line, count in counts.items() if count >= threshold}
    cleaned_pages = []
    margin_lines = margin_lines or [set() for _ in page_texts]
    for page_index, lines in enumerate(page_line_sets):
        kept = []
        for line in lines:
            normalized = re.sub(r"\d+", "#", line).casefold()
            margin_normalized = {re.sub(r"\d+", "#", item).casefold() for item in margin_lines[page_index]}
            if (page_counter.fullmatch(line) or normalized in margin_normalized
                    or (line in leading_lines[page_index] and line.casefold() in repeated)):
                continue
            kept.append(line)
        cleaned_pages.append("\n".join(kept).strip())
    return cleaned_pages


def _pdf_margin_lines(page: object) -> set[str]:
    """Collect short text blocks located within the outer 3.5% page bands."""
    height = float(page.rect.height)
    margin_text = set()
    for block in page.get_text("blocks"):
        if len(block) < 5:
            continue
        top, bottom, text = float(block[1]), float(block[3]), str(block[4] or "")
        if top > height * 0.035 and bottom < height * 0.965:
            continue
        for line in text.splitlines():
            line = line.strip()
            if line and len(line) <= 120:
                margin_text.add(line)
    return margin_text


def _pdf_page_parts(page: object) -> tuple[str, list[dict]]:
    """Return prose without table cells plus separately structured PDF tables."""
    tables = []
    consumed = set()
    try:
        found = page.find_tables(strategy="lines_strict")
        words = page.get_text("words", sort=True) if found.tables else []
        for table in found.tables:
            if table.row_count < 2 or table.col_count < 2:
                continue
            used = set()
            rows = []
            for row in table.rows:
                cells = []
                for bbox in row.cells:
                    if not bbox:
                        cells.append("")
                        continue
                    x0, y0, x1, y1 = bbox
                    indices = [
                        i for i, word in enumerate(words)
                        if i not in used and i not in consumed
                        and x0 <= (word[0] + word[2]) / 2 < x1
                        and y0 <= (word[1] + word[3]) / 2 < y1
                    ]
                    used.update(indices)
                    cells.append(" ".join(str(words[i][4]) for i in indices))
                rows.append(cells)
            if sum(sum(bool(cell) for cell in row) >= 2 for row in rows) >= 2:
                tables.append({"bbox": tuple(table.bbox), "rows": rows})
                consumed.update(used)
    except Exception as exc:
        logger.debug("PDF table detection unavailable on page: %s", exc)

    if not tables:
        return page.get_text("text"), []

    # Keep each native word in exactly one representation. Preserve paragraph
    # line boundaries even where a table shares its PDF text block with prose.
    lines: dict[tuple[int, int], list[str]] = {}
    for i, word in enumerate(words):
        if i not in consumed:
            lines.setdefault((word[5], word[6]), []).append(word[4])
    return "\n".join(" ".join(line) for line in lines.values()), tables



def _list_items(text: str) -> list[str]:
    """Keep common enumerated/bulleted line items as a parallel structure."""
    marker = re.compile(r"^\s*(?:[-*•▪◦]|\(?[a-zivx\d]{1,4}[.)])\s+(.+)$", re.I)
    return [match.group(1).strip() for line in (text or "").splitlines() if (match := marker.match(line))]


# ─────────────────────────────────────────────────────────────
# PDF Extraction — Section-Aware PyMuPDF
# ─────────────────────────────────────────────────────────────

def _extract_pdf_pymupdf(
    file_path: Path,
    document_id: str,
) -> tuple[list[TextChunk], int, list[str], set[int], int]:
    # Modern PyMuPDF import (PyMuPDF >= 1.24) with backwards-compatible alias
    import pymupdf as fitz

    chunks: list[TextChunk] = []
    warnings: list[str] = []
    scanned_pages: set[int] = set()
    chunk_index = 0
    raw_word_count = 0

    current_sec_num: Optional[str] = None
    current_sec_title: Optional[str] = None

    try:
        doc = fitz.open(str(file_path))
        total_pages = len(doc)
        raw_word_count = sum(len(doc[i].get_text("text").split()) for i in range(total_pages))
        logger.info(f"PyMuPDF opened {file_path.name}: {total_pages} pages, {raw_word_count} raw words")

        page_parts = [_pdf_page_parts(doc[i]) for i in range(total_pages)]
        raw_pages = [_clean_extracted_text(prose) for prose, _ in page_parts]
        page_tables = [tables for _, tables in page_parts]
        margin_lines = [_pdf_margin_lines(doc[i]) for i in range(total_pages)]
        page_texts = _strip_repeating_page_matter(raw_pages, margin_lines)

        for page_num, page_text in enumerate(page_texts):
            page = doc[page_num]
            pno = page_num + 1
            cleaned = raw_pages[page_num]
            # A short digital page can contain valid headings or signatures.
            # A dominant raster image with a sparse text layer needs OCR.
            dominant_image = any(
                (fitz.Rect(image["bbox"]) & page.rect).get_area() >= page.rect.get_area() * 0.5
                for image in page.get_image_info()
            )
            corrupt = cleaned.count("\ufffd") >= max(1, len(cleaned) // 10)
            if (not cleaned.strip() or corrupt or (dominant_image and len(cleaned) < SCANNED_PAGE_CHAR_THRESHOLD)) and not page_tables[page_num]:
                scanned_pages.add(pno)
                continue

            matches = _detect_section_matches(page_text, current_sec_num)

            if not matches:
                # No top-level section headers on this page; could be a preamble or continuation
                if page_text:
                    sec_title = f"{current_sec_title} (Cont.)" if current_sec_title else None
                    chunks.append(TextChunk(
                        document_id=document_id,
                        chunk_index=chunk_index,
                        page=pno,
                        section=current_sec_num,
                        section_title=sec_title,
                        text=page_text,
                        char_count=len(page_text),
                        word_count=len(page_text.split()),
                        extraction_method="pymupdf",
                        char_start=0,
                        char_end=len(page_text),
                    ))
                    chunk_index += 1
            else:
                # Handle text before the first section match on this page
                if matches[0][0] > 0:
                    pre_text = page_text[:matches[0][0]].strip()
                    if pre_text:
                        brief_page_heading = len(pre_text.split()) <= 8 and not re.search(
                            r"[.!?;]|\b(?:shall|must|may|will)\b", pre_text, re.I
                        )
                        if pno == 1 or brief_page_heading:
                            chunks.append(TextChunk(
                                document_id=document_id,
                                chunk_index=chunk_index,
                                page=pno,
                                section="PREAMBLE",
                                section_title="Document Header & Preamble",
                                text=pre_text,
                                char_count=len(pre_text),
                                word_count=len(pre_text.split()),
                                extraction_method="pymupdf",
                                char_start=0,
                                char_end=matches[0][0],
                            ))
                        else:
                            cont_title = f"{current_sec_title} (Cont.)" if current_sec_title else None
                            chunks.append(TextChunk(
                                document_id=document_id,
                                chunk_index=chunk_index,
                                page=pno,
                                section=current_sec_num,
                                section_title=cont_title,
                                text=pre_text,
                                char_count=len(pre_text),
                                word_count=len(pre_text.split()),
                                extraction_method="pymupdf",
                                char_start=0,
                                char_end=matches[0][0],
                            ))
                        chunk_index += 1

                # Extract each matched section on this page
                for i, (start, num, title) in enumerate(matches):
                    end = matches[i+1][0] if i+1 < len(matches) else len(page_text)
                    sec_text = page_text[start:end].strip()
                    current_sec_num = num
                    current_sec_title = title

                    chunks.append(TextChunk(
                        document_id=document_id,
                        chunk_index=chunk_index,
                        page=pno,
                        section=num,
                        section_title=title,
                        text=sec_text,
                        char_count=len(sec_text),
                        word_count=len(sec_text.split()),
                        extraction_method="pymupdf",
                        char_start=start,
                        char_end=end,
                    ))
                    chunk_index += 1

            for table_index, table in enumerate(page_tables[page_num], start=1):
                table_text = "\n".join(" | ".join(row) for row in table["rows"])
                detected_seg = classify_segment(current_sec_num, f"Table {table_index}", table_text)
                is_sig_table = detected_seg == "SIGNATURE_BLOCK"
                chunks.append(TextChunk(
                    document_id=document_id,
                    chunk_index=chunk_index,
                    page=pno,
                    section="SIGNATURES" if is_sig_table else current_sec_num,
                    section_title="Execution & Signatures" if is_sig_table else f"Table {table_index}",
                    text=table_text,
                    char_count=len(table_text),
                    word_count=sum(len(cell.split()) for row in table["rows"] for cell in row),
                    extraction_method="pymupdf_table",
                    segment_type="SIGNATURE_BLOCK" if is_sig_table else "TABLE",
                    content_kind="SIGNATURE_BLOCK" if is_sig_table else "TABLE",
                    table_rows=table["rows"],
                ))
                chunk_index += 1

        doc.close()

    except Exception as e:
        logger.error(f"PyMuPDF section extraction failed: {e}", exc_info=True)
        warnings.append(f"PyMuPDF extraction error: {str(e)}")
        total_pages = 0

    return chunks, total_pages, warnings, scanned_pages, raw_word_count


# ─────────────────────────────────────────────────────────────
# Fallback / DOCX / TXT Extractors
# ─────────────────────────────────────────────────────────────

def _extract_scanned_pages(file_path, document_id, page_numbers, language_override, start_chunk_index):
    import pymupdf
    from app.services.ocr_service import OCRError, read_page

    chunks = []
    warnings = []
    with pymupdf.open(file_path) as document:
        for number in sorted(page_numbers):
            try:
                text, geometry = read_page(document[number - 1], language_override)
            except OCRError as error:
                warnings.append(f"Page {number}: {error}.")
                continue
            except Exception as error:
                logger.warning("OCR page failed (%s)", type(error).__name__)
                warnings.append(f"Page {number}: OCR could not process the page.")
                continue
            boundaries = [(0, None, None)]
            for match in TOP_SECTION_RE.finditer(text):
                number_id = match["sec_num"].rstrip(".)")
                if _is_top_level_section(number_id, match["sec_title"], boundaries[-1][1]):
                    boundaries.append((match.start(), number_id, match["sec_title"]))
            for i, (start, section, title) in enumerate(boundaries):
                end = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(text)
                piece = text[start:end].rstrip()
                if not piece:
                    continue
                lines = []
                for line in geometry.get("lines", []):
                    if start <= line["start"] < end:
                        words = [word | {"start": word["start"] - start, "end": word["end"] - start}
                                 for word in line["words"]]
                        lines.append(line | {"start": line["start"] - start, "end": line["end"] - start, "words": words})
                chunks.append(TextChunk(document_id, start_chunk_index + len(chunks), number,
                                        section, title, piece, len(piece), len(piece.split()),
                                        "tesseract", ocr_geometry=geometry | {"lines": lines}))
    return chunks, warnings


def _extract_docx(file_path: Path, document_id: str) -> tuple[list[TextChunk], int, list[str], bool]:
    import docx

    chunks: list[TextChunk] = []
    warnings: list[str] = []
    chunk_index = 0
    total_pages = 1
    page_count_is_estimated = True

    try:
        doc = docx.Document(str(file_path))
        from docx.table import Table

        segments = []
        for item in doc.iter_inner_content():
            if isinstance(item, Table):
                for row in item.rows:
                    segments.append(" | ".join(cell.text.strip() for cell in row.cells))
            elif item.text.strip():
                segments.append(item.text)
        full_text = "\n".join(segments)
        total_words = len(full_text.split())

        # Check explicit page breaks in docx xml
        explicit_breaks = 0
        for p in doc.paragraphs:
            if hasattr(p, "_p") and p._p is not None and getattr(p._p, "xml", None):
                if 'w:type="page"' in p._p.xml or "w:lastRenderedPageBreak" in p._p.xml:
                    explicit_breaks += 1

        # Typography estimation: standard legal/contract page is ~450 words
        word_based_pages = max(1, math.ceil(total_words / 450)) if total_words > 0 else (1 if full_text.strip() else 0)
        total_pages = max(explicit_breaks + 1, word_based_pages)

        # Split on hierarchical section markers or standalone unnumbered headings
        matches = _detect_section_matches(full_text)
        running_words = 0
        if matches:
            if matches[0][0] > 0:
                pre = full_text[:matches[0][0]].strip()
                if pre:
                    pre_words = len(pre.split())
                    chunk_page = min(total_pages, max(1, math.ceil((running_words + 1) / 450)))
                    running_words += pre_words
                    chunks.append(TextChunk(document_id, chunk_index, chunk_page, "PREAMBLE", "Preamble", pre, len(pre), pre_words, "docx", char_start=0, char_end=matches[0][0]))
                    chunk_index += 1
            for i, (start, num, title) in enumerate(matches):
                end = matches[i+1][0] if i+1 < len(matches) else len(full_text)
                txt = full_text[start:end].strip()
                txt_words = len(txt.split())
                chunk_page = min(total_pages, max(1, math.ceil((running_words + 1) / 450)))
                running_words += txt_words
                chunks.append(TextChunk(document_id, chunk_index, chunk_page, num, title, txt, len(txt), txt_words, "docx", char_start=start, char_end=end))
                chunk_index += 1
        else:
            chunks.append(TextChunk(document_id, 0, 1, None, None, full_text, len(full_text), total_words, "docx", char_start=0, char_end=len(full_text)))
    except Exception as e:
        warnings.append(f"DOCX extraction error: {str(e)}")

    return chunks, total_pages, warnings, page_count_is_estimated


def _extract_txt(file_path: Path, document_id: str) -> tuple[list[TextChunk], int, list[str], bool]:
    chunks: list[TextChunk] = []
    warnings: list[str] = []
    total_pages = 1
    page_count_is_estimated = True

    try:
        text = file_path.read_text(encoding="utf-8", errors="replace").strip()
        total_words = len(text.split())
        # Estimation rule: ~450 words per standard page
        total_pages = max(1, math.ceil(total_words / 450)) if total_words > 0 else (1 if text else 0)

        matches = _detect_section_matches(text)
        chunk_index = 0
        running_words = 0
        if matches:
            if matches[0][0] > 0:
                pre = text[:matches[0][0]].strip()
                if pre:
                    pre_words = len(pre.split())
                    chunk_page = min(total_pages, max(1, math.ceil((running_words + 1) / 450)))
                    running_words += pre_words
                    chunks.append(TextChunk(document_id, chunk_index, chunk_page, "PREAMBLE", "Preamble", pre, len(pre), pre_words, "txt", char_start=0, char_end=matches[0][0]))
                    chunk_index += 1
            for i, (start, num, title) in enumerate(matches):
                end = matches[i+1][0] if i+1 < len(matches) else len(text)
                txt = text[start:end].strip()
                txt_words = len(txt.split())
                chunk_page = min(total_pages, max(1, math.ceil((running_words + 1) / 450)))
                running_words += txt_words
                chunks.append(TextChunk(document_id, chunk_index, chunk_page, num, title, txt, len(txt), txt_words, "txt", char_start=start, char_end=end))
                chunk_index += 1
        else:
            chunks.append(TextChunk(document_id, 0, 1, None, None, text, len(text), total_words, "txt", char_start=0, char_end=len(text)))
    except Exception as e:
        warnings.append(f"TXT extraction error: {str(e)}")

    return chunks, total_pages, warnings, page_count_is_estimated


# ─────────────────────────────────────────────────────────────
# Main extraction entry point
# ─────────────────────────────────────────────────────────────

def extract_text(
    file_path: str | Path,
    document_id: str,
    file_format: str,
    detected_language: str | None = None,
    *, on_ocr_started=None,
) -> ExtractionResult:
    file_path = Path(file_path)
    fmt = file_format.lower().strip(".")

    logger.info(f"Starting extraction: {file_path.name} | format={fmt} | doc_id={document_id}")

    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    chunks: list[TextChunk] = []
    warnings: list[str] = []
    total_pages = 0
    raw_word_count = 0
    primary_method = fmt
    page_count_is_estimated = False
    unread_pages = []
    scanned_pages = set()

    if fmt == "pdf":
        pymupdf_chunks, total_pages, pymupdf_warnings, scanned_pages, raw_word_count = _extract_pdf_pymupdf(file_path, document_id)
        chunks.extend(pymupdf_chunks)
        warnings.extend(pymupdf_warnings)
        primary_method = "pymupdf"
        page_count_is_estimated = False

        if scanned_pages:
            if on_ocr_started:
                on_ocr_started()
            ocr_chunks, ocr_warnings = _extract_scanned_pages(
                file_path=file_path,
                document_id=document_id,
                page_numbers=scanned_pages,
                language_override=detected_language,
                start_chunk_index=len(chunks),
            )
            chunks.extend(ocr_chunks)
            warnings.extend(ocr_warnings)
            primary_method = "pymupdf+tesseract" if ocr_chunks else "pymupdf"
            readable_ocr_pages = {chunk.page for chunk in ocr_chunks if chunk.text.strip()}
            unread_pages = sorted(scanned_pages - readable_ocr_pages)

    elif fmt == "docx":
        chunks, total_pages, warnings, page_count_is_estimated = _extract_docx(file_path, document_id)
        primary_method = "docx"

    elif fmt == "txt":
        chunks, total_pages, warnings, page_count_is_estimated = _extract_txt(file_path, document_id)
        primary_method = "txt"

    else:
        raise ValueError(f"Unsupported file format: {fmt}")

    if fmt == "pdf":
        chunks.sort(key=lambda chunk: chunk.page)
    for i, chunk in enumerate(chunks):
        chunk.chunk_index = i

    total_words = sum(c.word_count for c in chunks)
    total_chars = sum(c.char_count for c in chunks)
    for chunk in chunks:
        chunk.list_items = _list_items(chunk.text)
        if chunk.content_kind not in ("TABLE", "SIGNATURE_BLOCK"):
            chunk.content_kind = "LIST" if chunk.list_items and len(chunk.list_items) >= max(2, len([line for line in chunk.text.splitlines() if line.strip()]) // 2) else "PROSE"
            chunk.segment_type = classify_segment(chunk.section, chunk.section_title, chunk.text)
        chunk.clause_id = str(chunk.section) if re.fullmatch(r"\d{1,3}(?:\.\d+)*", str(chunk.section or "")) else None

    logger.info(
        f"Extraction complete: {len(chunks)} section chunks | "
        f"{total_pages} pages (estimated={page_count_is_estimated}) | {total_words} words | method={primary_method}"
    )

    return ExtractionResult(
        document_id=document_id,
        file_format=fmt,
        extraction_method=primary_method,
        total_pages=total_pages,
        estimated_page_count=total_pages,
        page_count_is_estimated=page_count_is_estimated,
        total_chunks=len(chunks),
        total_words=total_words,
        total_chars=total_chars,
        raw_word_count=raw_word_count or total_words,
        chunks=chunks,
        warnings=warnings,
        unread_pages=unread_pages,
        ocr_pages=sorted(scanned_pages),
    )
