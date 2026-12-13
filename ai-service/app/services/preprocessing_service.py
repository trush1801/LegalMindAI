"""
Text Preprocessing & Normalization Service — Part 07 (v3 Offset-Preserving)

Cleans TextChunk objects without corrupting section boundaries or character coordinates:
  - Deep noise removal (running page numbers, watermarks)
  - Offset-preserving legal text normalization (Unicode NFC, quotes, dashes, whitespace)
  - Maintains character coordinate maps from normalized text back to original extracted text [start, end)
  - Retains canonical passage identity for exact InLegalBERT/NER/Clause evidence alignment
"""

from difflib import SequenceMatcher
import logging
import re
from dataclasses import dataclass, field, asdict
from typing import Optional

from app.services.language_service import prepare_text_for_pipeline
from app.services.extraction_service import TextChunk
from app.services.legal_text import split_legal_sentences

logger = logging.getLogger(__name__)

TARGET_WORDS  = 400
MIN_WORDS     = 100
MAX_WORDS     = 600
OVERLAP_WORDS = 50


@dataclass
class ProcessedChunk:
    document_id:            str
    chunk_index:            int
    page:                   int
    section:                Optional[str]
    section_title:          Optional[str]
    text:                   str
    char_count:             int
    word_count:             int
    extraction_method:      str
    has_overlap:            bool
    overlap_word_count:     int
    source_chunk_index:     int
    segment_type:           str = "OPERATIVE_CLAUSE"
    content_kind:           str = "PROSE"
    # Canonical passage identity & half-open [start, end) original character coordinates (Issue B)
    source_document_id:     str = ""
    source_revision:        str = ""
    passage_id:             str = ""
    page_number:            int = 1
    section_reference:      Optional[str] = None
    original_start_offset:  int = 0
    original_end_offset:    int = 0
    local_start_offset:     int = 0
    local_end_offset:       int = 0
    original_text:          str = ""
    processed_text:         str = ""
    offset_exact:           bool = True
    offset_uncertain:       bool = False
    char_offset_map:        list[tuple[int, int]] = field(default_factory=list, repr=False)

    def __post_init__(self):
        if not self.source_document_id:
            self.source_document_id = self.document_id
        if not self.passage_id:
            self.passage_id = f"original:c{self.source_chunk_index}"
        if not self.page_number or self.page_number < 1:
            self.page_number = self.page or 1
        if self.section_reference is None and self.section is not None:
            self.section_reference = self.section
        if not self.processed_text:
            self.processed_text = self.text
        if not self.original_text:
            self.original_text = self.text
        if self.original_end_offset <= self.original_start_offset and self.original_text:
            self.original_end_offset = self.original_start_offset + len(self.original_text)
        if self.local_end_offset <= self.local_start_offset and self.original_text:
            self.local_end_offset = self.local_start_offset + len(self.original_text)

    def map_span_to_original(self, clean_start: int, clean_end: int) -> tuple[int, int, bool]:
        """Map a cleaned-text [start, end) span back to global original_text [start, end)."""
        if not self.char_offset_map or clean_start < 0 or clean_end <= clean_start or clean_end > len(self.char_offset_map):
            if self.original_end_offset > self.original_start_offset:
                return self.original_start_offset, self.original_end_offset, False
            return 0, 0, False
        orig_local_start = self.char_offset_map[clean_start][0]
        orig_local_end = self.char_offset_map[clean_end - 1][1]
        if orig_local_end < orig_local_start:
            return self.original_start_offset, self.original_end_offset, False
        return self.original_start_offset + orig_local_start, self.original_start_offset + orig_local_end, not self.offset_uncertain

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("char_offset_map", None)
        return data


@dataclass
class PreprocessingResult:
    document_id:         str
    total_input_chunks:  int
    total_output_chunks: int
    total_words:         int
    total_chars:         int
    chunks:              list[ProcessedChunk] = field(default_factory=list)
    cleaning_stats:      dict                 = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "document_id": self.document_id,
            "total_input_chunks": self.total_input_chunks,
            "total_output_chunks": self.total_output_chunks,
            "total_words": self.total_words,
            "total_chars": self.total_chars,
            "chunks": [c.to_dict() for c in self.chunks],
            "cleaning_stats": self.cleaning_stats,
        }


_PAGE_NUMBER_PATTERNS = [
    re.compile(r"^\s*[Pp]age\s+\d+\s+of\s+\d+\s*$", re.MULTILINE),
    re.compile(r"^\s*-\s*\d+\s*-\s*$", re.MULTILINE),
]

_HEADER_FOOTER_PATTERNS = [
    re.compile(r"^\s*(SAMPLE DOCUMENT — FOR TESTING ONLY|CONFIDENTIAL|DRAFT)\s*$", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^[\-_=]{5,}\s*$", re.MULTILINE),
]

_QUOTE_MAP = {
    "\u2018": "'", "\u2019": "'", "\u201C": '"', "\u201D": '"',
    "\u00AB": '"', "\u00BB": '"', "\u2039": "'", "\u203A": "'",
}

_DASH_MAP = {
    "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-",
}


def _sub_with_coords(
    text: str,
    coords: list[tuple[int, int]],
    pattern: re.Pattern,
    repl: str,
) -> tuple[str, list[tuple[int, int]]]:
    if not text:
        return text, coords
    out_chars: list[str] = []
    out_coords: list[tuple[int, int]] = []
    pos = 0
    for match in pattern.finditer(text):
        m_start, m_end = match.span()
        if m_start > pos:
            out_chars.append(text[pos:m_start])
            out_coords.extend(coords[pos:m_start])
        if repl:
            if m_start < m_end:
                span_start = coords[m_start][0]
                span_end = coords[m_end - 1][1]
            elif out_coords:
                span_start = out_coords[-1][1]
                span_end = span_start
            else:
                span_start = span_end = 0
            out_chars.append(repl)
            out_coords.extend([(span_start, span_end)] * len(repl))
        pos = m_end
    if pos < len(text):
        out_chars.append(text[pos:])
        out_coords.extend(coords[pos:])
    return "".join(out_chars), out_coords


def _strip_span(text: str, coords: list[tuple[int, int]]) -> tuple[str, list[tuple[int, int]]]:
    left = len(text) - len(text.lstrip())
    right = len(text.rstrip())
    if right <= left:
        return "", []
    return text[left:right], coords[left:right]


def _align_prepared_with_coords(
    before: str,
    coords: list[tuple[int, int]],
    after: str,
) -> tuple[str, list[tuple[int, int]], bool]:
    if before == after:
        return after, coords, False
    if not after:
        return "", [], False

    out_coords: list[tuple[int, int]] = []
    uncertain = False
    matcher = SequenceMatcher(None, before, after, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out_coords.extend(coords[i1:i2])
        elif tag == "replace":
            span_start = coords[i1][0] if i1 < i2 else (out_coords[-1][1] if out_coords else 0)
            span_end = coords[i2 - 1][1] if i2 > i1 else span_start
            out_coords.extend([(span_start, span_end)] * (j2 - j1))
            if (i2 - i1) != (j2 - j1):
                # True multi-char rewrite (e.g. mojibake or decomposed Unicode sequence collapsed)
                uncertain = True
        elif tag == "insert":
            anchor = coords[i1 - 1][1] if i1 > 0 and i1 <= len(coords) else (coords[0][0] if coords else 0)
            out_coords.extend([(anchor, anchor)] * (j2 - j1))
            uncertain = True
        # "delete": intentionally omitted
    return after, out_coords, uncertain


def clean_text_with_offsets(text: str, language_code: str = "en") -> tuple[str, list[tuple[int, int]], bool]:
    """
    Clean extracted legal text while preserving an exact character-coordinate table back to `text`.
    Returns (cleaned_text, char_offset_map, offset_uncertain).
    """
    if not text or not text.strip():
        return "", [], False

    cur = text
    coords: list[tuple[int, int]] = [(i, i + 1) for i in range(len(text))]
    uncertain = False

    # 1. Remove running noise patterns
    for pattern in _PAGE_NUMBER_PATTERNS:
        cur, coords = _sub_with_coords(cur, coords, pattern, "")
    for pattern in _HEADER_FOOTER_PATTERNS:
        cur, coords = _sub_with_coords(cur, coords, pattern, "")

    # 2. Language-aware Unicode NFC + control char cleanup
    prepared = prepare_text_for_pipeline(cur, language_code)
    cur, coords, prep_uncertain = _align_prepared_with_coords(cur, coords, prepared)
    uncertain |= prep_uncertain

    # 3. Soft-hyphen & broken PDF hyphenated word join
    cur, coords = _sub_with_coords(cur, coords, re.compile("\u00ad"), "")
    cur, coords = _sub_with_coords(cur, coords, re.compile(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)"), "")

    # 4. 1-to-1 quote and dash normalization (coordinates stay invariant)
    repl_chars = list(cur)
    for idx, ch in enumerate(repl_chars):
        if ch in _QUOTE_MAP:
            repl_chars[idx] = _QUOTE_MAP[ch]
        elif ch in _DASH_MAP:
            repl_chars[idx] = _DASH_MAP[ch]
    cur = "".join(repl_chars)

    # 5. Line-by-line whitespace normalization preserving coordinates
    kept_parts: list[str] = []
    kept_coords: list[tuple[int, int]] = []
    line_start = 0
    # Split preserving newline positions
    for m in re.finditer(r"[^\n]*(?:\n|$)", cur):
        raw_line = m.group(0)
        if not raw_line:
            continue
        has_nl = raw_line.endswith("\n")
        body_len = len(raw_line) - (1 if has_nl else 0)
        seg = cur[line_start:line_start + body_len]
        seg_coords = coords[line_start:line_start + body_len]
        nl_coord = coords[line_start + body_len] if has_nl else None

        stripped, sc = _strip_span(seg, seg_coords)
        if stripped:
            collapsed, cc = _sub_with_coords(stripped, sc, re.compile(r"[ \t]+"), " ")
            if kept_parts:
                sep_coord = (nl_coord[0], nl_coord[1]) if nl_coord else (kept_coords[-1][1], cc[0][0])
                kept_parts.append("\n")
                kept_coords.append(sep_coord)
            kept_parts.append(collapsed)
            kept_coords.extend(cc)
        line_start += len(raw_line)

    cur = "".join(kept_parts)
    coords = kept_coords
    cur, coords = _sub_with_coords(cur, coords, re.compile(r"\n{3,}"), "\n\n")

    if len(cur) != len(coords):
        uncertain = True
        coords = coords[:len(cur)] + [(0, len(text))] * max(0, len(cur) - len(coords))

    return cur, coords, uncertain


def _remove_noise(text: str) -> str:
    if not text:
        return ""
    for pattern in _PAGE_NUMBER_PATTERNS:
        text = pattern.sub("", text)
    for pattern in _HEADER_FOOTER_PATTERNS:
        text = pattern.sub("", text)
    return text


def _normalize_legal_text(text: str, language_code: str = "en") -> str:
    if not text:
        return ""
    text = prepare_text_for_pipeline(text, language_code)
    text = text.replace("\u00ad", "")
    text = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", text)
    for q, rep in _QUOTE_MAP.items():
        text = text.replace(q, rep)
    for d, rep in _DASH_MAP.items():
        text = text.replace(d, rep)
    return text


def _normalize_whitespace(text: str) -> str:
    if not text:
        return ""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(l for l in lines if l)
    return re.sub(r"\n{3,}", "\n\n", text)


def clean_text(text: str, language_code: str = "en") -> str:
    cleaned, _, _ = clean_text_with_offsets(text, language_code)
    return cleaned


def _split_into_sentences(text: str) -> list[str]:
    return split_legal_sentences(text)


def _split_oversized_chunk(
    chunk: TextChunk,
    cleaned_text: str,
    coords: list[tuple[int, int]],
    chunk_doc_start: int,
) -> list[dict]:
    sentences = _split_into_sentences(cleaned_text)
    if not sentences:
        local_s = coords[0][0] if coords else 0
        local_e = coords[-1][1] if coords else len(chunk.text)
        return [{
            "text": cleaned_text,
            "source_chunk_index": chunk.chunk_index,
            "local_start_offset": local_s,
            "local_end_offset": local_e,
            "original_start_offset": chunk_doc_start + local_s,
            "original_end_offset": chunk_doc_start + local_e,
            "original_text": chunk.text[local_s:local_e],
            "char_offset_map": [(s - local_s, e - local_s) for s, e in coords],
            "offset_uncertain": False,
        }]

    # Locate each sentence span inside cleaned_text sequentially
    sent_spans: list[tuple[str, int, int]] = []
    search_pos = 0
    for sentence in sentences:
        found = cleaned_text.find(sentence, search_pos)
        if found == -1:
            found = search_pos
            end = min(len(cleaned_text), found + len(sentence))
        else:
            end = found + len(sentence)
        sent_spans.append((sentence, found, end))
        search_pos = end

    groups: list[list[tuple[str, int, int]]] = []
    current: list[tuple[str, int, int]] = []
    current_words = 0
    for item in sent_spans:
        swords = len(item[0].split())
        if current_words + swords > MAX_WORDS and current:
            groups.append(current)
            current = [item]
            current_words = swords
        else:
            current.append(item)
            current_words += swords
    if current:
        groups.append(current)

    sub_chunks: list[dict] = []
    for grp in groups:
        sub_text = " ".join(s for s, _, _ in grp)
        clean_s = grp[0][1]
        clean_e = grp[-1][2]
        if clean_s < len(coords) and 0 < clean_e <= len(coords):
            local_s = coords[clean_s][0]
            local_e = coords[clean_e - 1][1]
            sub_coords: list[tuple[int, int]] = []
            for idx_in_grp, (s_str, s_cstart, s_cend) in enumerate(grp):
                if idx_in_grp > 0:
                    prev_end = coords[grp[idx_in_grp - 1][2] - 1][1]
                    next_start = coords[s_cstart][0]
                    sub_coords.append((max(0, prev_end - local_s), max(0, next_start - local_s)))
                for c_s, c_e in coords[s_cstart:s_cend]:
                    sub_coords.append((c_s - local_s, c_e - local_s))
            uncertain = len(sub_coords) != len(sub_text)
        else:
            local_s = 0
            local_e = len(chunk.text)
            sub_coords = [(local_s, local_e)] * len(sub_text)
            uncertain = True

        sub_chunks.append({
            "text": sub_text,
            "source_chunk_index": chunk.chunk_index,
            "local_start_offset": local_s,
            "local_end_offset": local_e,
            "original_start_offset": chunk_doc_start + local_s,
            "original_end_offset": chunk_doc_start + local_e,
            "original_text": chunk.text[local_s:local_e],
            "char_offset_map": sub_coords[:len(sub_text)],
            "offset_uncertain": uncertain,
        })

    return sub_chunks


def preprocess_chunks(
    chunks: list[TextChunk],
    document_id: str,
    language_code: str = "en",
    *,
    source_revision: str = "",
) -> PreprocessingResult:
    logger.info(f"Preprocessing {len(chunks)} chunks for {document_id}")

    if not chunks:
        return PreprocessingResult(document_id, 0, 0, 0, 0, [], {})

    output_chunks: list[ProcessedChunk] = []
    total_words = 0
    total_chars = 0
    idx = 0
    doc_cursor = 0

    for chunk in chunks:
        raw_text = chunk.text or ""
        chunk_doc_start = getattr(chunk, "char_start", None)
        if chunk_doc_start is None:
            chunk_doc_start = doc_cursor
        doc_cursor = chunk_doc_start + len(raw_text) + 2

        cleaned, coords, norm_uncertain = clean_text_with_offsets(raw_text, language_code)
        if not cleaned:
            continue

        wc = sum(word != "|" for word in cleaned.split()) if chunk.content_kind == "TABLE" else len(cleaned.split())
        total_words += wc
        total_chars += len(cleaned)

        # If a single section exceeds MAX_WORDS (rare in typical contracts), split it
        if wc > MAX_WORDS:
            subs = _split_oversized_chunk(chunk, cleaned, coords, chunk_doc_start)
            for sub_i, sub in enumerate(subs):
                stext = sub["text"]
                has_ol = sub_i > 0
                ol_wc = min(OVERLAP_WORDS, len(subs[sub_i - 1]["text"].split())) if has_ol else 0
                uncertain = norm_uncertain or sub["offset_uncertain"]
                output_chunks.append(ProcessedChunk(
                    document_id=document_id,
                    chunk_index=idx,
                    page=chunk.page,
                    section=chunk.section,
                    section_title=chunk.section_title,
                    text=stext,
                    char_count=len(stext),
                    word_count=len(stext.split()),
                    extraction_method=chunk.extraction_method,
                    has_overlap=has_ol,
                    overlap_word_count=ol_wc,
                    source_chunk_index=chunk.chunk_index,
                    segment_type=getattr(chunk, "segment_type", "OPERATIVE_CLAUSE"),
                    content_kind=getattr(chunk, "content_kind", "PROSE"),
                    source_document_id=document_id,
                    source_revision=source_revision,
                    passage_id=f"original:c{chunk.chunk_index}:s{sub_i}",
                    page_number=chunk.page,
                    section_reference=chunk.section,
                    original_start_offset=sub["original_start_offset"],
                    original_end_offset=sub["original_end_offset"],
                    local_start_offset=sub["local_start_offset"],
                    local_end_offset=sub["local_end_offset"],
                    original_text=sub["original_text"],
                    processed_text=stext,
                    offset_exact=not uncertain,
                    offset_uncertain=uncertain,
                    char_offset_map=sub["char_offset_map"],
                ))
                idx += 1
        else:
            local_s = coords[0][0] if coords else 0
            local_e = coords[-1][1] if coords else len(raw_text)
            rel_coords = [(s - local_s, e - local_s) for s, e in coords]
            output_chunks.append(ProcessedChunk(
                document_id=document_id,
                chunk_index=idx,
                page=chunk.page,
                section=chunk.section,
                section_title=chunk.section_title,
                text=cleaned,
                char_count=len(cleaned),
                word_count=wc,
                extraction_method=chunk.extraction_method,
                has_overlap=False,
                overlap_word_count=0,
                source_chunk_index=chunk.chunk_index,
                segment_type=getattr(chunk, "segment_type", "OPERATIVE_CLAUSE"),
                content_kind=getattr(chunk, "content_kind", "PROSE"),
                source_document_id=document_id,
                source_revision=source_revision,
                passage_id=f"original:c{chunk.chunk_index}",
                page_number=chunk.page,
                section_reference=chunk.section,
                original_start_offset=chunk_doc_start + local_s,
                original_end_offset=chunk_doc_start + local_e,
                local_start_offset=local_s,
                local_end_offset=local_e,
                original_text=raw_text[local_s:local_e],
                processed_text=cleaned,
                offset_exact=not norm_uncertain,
                offset_uncertain=norm_uncertain,
                char_offset_map=rel_coords,
            ))
            idx += 1

    logger.info(f"Preprocessing complete: {len(chunks)} in -> {len(output_chunks)} out ({total_words} words)")

    return PreprocessingResult(
        document_id=document_id,
        total_input_chunks=len(chunks),
        total_output_chunks=len(output_chunks),
        total_words=total_words,
        total_chars=total_chars,
        chunks=output_chunks,
        cleaning_stats={"input": len(chunks), "output": len(output_chunks), "total_words": total_words},
    )
