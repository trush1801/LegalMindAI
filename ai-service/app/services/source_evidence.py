"""Original source passage and sentence offsets shared by indexing and risk analysis."""

import re
import regex
from app.services.language_service import detect_language
from collections.abc import Iterator

from app.services.legal_text import INDIC_DIGIT_TRANSLATION, split_legal_sentences

_HEADING = re.compile(
    r"^(?:(?:Section|Clause|Article|धारा|खंड|કલમ|ખંડ)\s+)?(?P<number>\d{1,3}(?:\.\d{1,3})*)[.)\s]+(?=\D)"
    r"|^(?P<schedule>(?:Schedule|Annex(?:ure)?|Exhibit|Appendix)\s+[A-Z0-9]+)\b",
    re.I,
)
# Paragraph/number boundaries in explicitly structured text. Sentence splitting handles the prose.
_BLOCK = re.compile(
    r"\n[ \t]*\n+|\n(?=[ \t]*(?:(?:section|clause|article|धारा|खंड|કલમ|ખંડ|schedule|annex(?:ure)?|exhibit|appendix)\s+"
    r"|[0-9०-९૦-૯]{1,3}(?:\.[0-9०-९૦-૯]{1,3})*[.)][ \t]"
    r"|[0-9०-९૦-૯]{1,3}(?:\.[0-9०-९૦-૯]{1,3})+(?:\([a-z\d]+\))?[ \t]+(?=\S)|[•▪●]))",
    re.I,
)


def _blocks(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    for boundary in _BLOCK.finditer(text):
        yield start, boundary.start()
        start = boundary.end()
    yield start, len(text)


def sentence_spans(text: str) -> Iterator[tuple[int, int]]:
    for start, end in _blocks(text):
        block = text[start:end]
        cursor = 0
        for sentence in split_legal_sentences("\n" + block) or [block]:
            if not sentence.strip():
                continue
            pos = block.find(sentence, cursor)
            if pos < 0:
                # Retain this original block if normalization prevented an exact mapping.
                if cursor < len(block) and block[cursor:].strip():
                    end = len(block.rstrip())
                    yield start + cursor, start + end
                break
            yield start + pos, start + pos + len(sentence)
            cursor = pos + len(sentence)


def source_passages(document_id: str, chunks: list, language: str) -> list[dict]:
    """Offsets are Unicode character offsets in the joined original extracted text."""
    payloads = []
    offset = 0
    for ordinal, raw in enumerate(chunks):
        chunk = raw if isinstance(raw, dict) else raw.to_dict()
        if chunk.get("document_id", document_id) != document_id:
            raise ValueError("Extraction contains an out-of-scope source chunk.")
        text = chunk.get("text", "")
        method = chunk.get("extraction_method")
        page = chunk.get("page") if method not in {"docx", "txt", "submitted"} else None
        section = chunk.get("section")
        title = chunk.get("section_title")
        clause_number = str(section) if section else None
        passage_index = 0
        for start, end in sentence_spans(text):
            sentence = text[start:end]
            detected = detect_language(sentence)
            source_language = detected.detected_language if detected.detected_language != "unknown" else language
            heading = _HEADING.match(sentence.translate(INDIC_DIGIT_TRANSLATION))
            if heading:
                clause_number = heading["number"] or heading["schedule"]
            # Use sentence-sized passages. A single unusually long sentence is
            # partitioned at original UTF-8 boundaries and kept adjacent.
            cursor = start
            while cursor < end:
                value = text[cursor:end]
                if len(value.encode()) > 1800:
                    chars, limit = 0, 0
                    for cluster in regex.finditer(r"\X", value):
                        chars += len(cluster.group().encode())
                        if limit and chars > 1800:
                            break
                        limit = cluster.end()
                    boundary = value.rfind(" ", 0, limit)
                    value = value[:boundary + 1 if boundary > limit // 2 else limit]
                length = len(value)
                passage_segment = chunk.get("segment_type", "OPERATIVE_CLAUSE")
                if passage_segment in {"OPERATIVE_CLAUSE", "TABLE", "SCHEDULE_ANNEXURE"} and re.search(
                    r"\b(?:signature\s*:|witness\s*\d*\s*:|authorized signatory|for and on behalf of)\b", value, re.I
                ):
                    passage_segment = "SIGNATURE_BLOCK"
                payloads.append({
                    "source_chunk_id": f"{document_id}:c{ordinal}:p{passage_index}",
                    "chunk_index": len(payloads),
                    "source_chunk_index": chunk.get("chunk_index", ordinal),
                    "document_id": document_id,
                    "clause_id": f"{document_id}:c{ordinal}:s{clause_number}" if clause_number else
                    f"{document_id}:c{ordinal}:at{start}",
                    "clause_number": clause_number,
                    "sentence_id": f"{document_id}:c{ordinal}:at{start}",
                    "page_number": page if type(page) is int and page > 0 else None,
                    "section": section, "section_title": title,
                    "original_text": value, "language": source_language,
                    "detected_languages": detected.detected_languages or [source_language],
                    "char_start": offset + cursor, "char_end": offset + cursor + length,
                    "segment_type": passage_segment,
                    "content_kind": "SIGNATURE_BLOCK" if passage_segment == "SIGNATURE_BLOCK" else chunk.get("content_kind", "PROSE"),
                    "extraction_method": method,
                    "continuation": cursor != start or cursor + length != end,
                })
                passage_index += 1
                cursor += length
        offset += len(text) + 2
    return payloads
