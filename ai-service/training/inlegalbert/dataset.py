"""Import independently reviewed, document-grouped annotation manifests."""

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.services.inlegalbert_service import CLAUSE_LABELS, ENTITY_LABELS


SPLITS = ("train", "validation", "held_out")
FAMILIES = frozenset({
    "business", "employment", "confidentiality", "property", "corporate", "financial",
    "digital", "judicial", "legislative", "general_other",
})


class EntitySpan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    label: str


class Annotation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_group_id: str = Field(min_length=1, max_length=160)
    revision_id: str = Field(min_length=1, max_length=160)
    passage_id: str = Field(min_length=1, max_length=160)
    template_group_id: str | None = None
    text: str = Field(min_length=1, max_length=32_000)
    original_start: int = Field(ge=0)
    original_end: int = Field(gt=0)
    page: int | None = Field(default=None, ge=1)
    section: str | None = None
    language: Literal["en", "hi", "gu"]
    family: str
    category: str = Field(min_length=1, max_length=100)
    provenance: Literal["licensed", "authorized_anonymized", "synthetic"]
    review_status: Literal["human_reviewed", "synthetic_smoke"]
    reviewer_id: str | None = None
    annotation_version: str = Field(min_length=1, max_length=100)
    entities: list[EntitySpan]
    clause_labels: list[str]
    ambiguous_clause_labels: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_annotations(self):
        if self.family not in FAMILIES or self.original_end - self.original_start != len(self.text) or not self.text.strip():
            raise ValueError("Invalid document family or original text bounds")
        if self.review_status == "human_reviewed" and (
            self.provenance == "synthetic" or not (self.reviewer_id or "").strip()
        ):
            raise ValueError("Reviewed records require authorized provenance and a reviewer ID")
        labels, ambiguous = set(self.clause_labels), set(self.ambiguous_clause_labels)
        if (len(labels) != len(self.clause_labels) or len(ambiguous) != len(self.ambiguous_clause_labels)
                or labels & ambiguous or not (labels | ambiguous) <= CLAUSE_LABELS):
            raise ValueError("Invalid, duplicate or ambiguous clause labels")
        end = 0
        for item in sorted(self.entities, key=lambda span: (span.start, span.end)):
            if (item.label not in ENTITY_LABELS or not end <= item.start < item.end <= len(self.text)
                    or self.text[item.start:item.end] != self.text[item.start:item.end].strip()):
                raise ValueError("Invalid entity bounds, label or overlapping annotation")
            end = item.end
        return self


@dataclass(frozen=True)
class Corpus:
    splits: dict[str, list[Annotation]]
    digests: dict[str, str]
    synthetic: bool


def load_corpus(root: Path, *, synthetic: bool = False, require_all_families: bool = True) -> Corpus:
    splits, digests, keys = {}, {}, set()
    owners: dict[tuple[str, str], str] = {}
    signature_index: dict[str, set[int]] = {}
    signatures: list[tuple[str, set[str]]] = []
    for split in SPLITS:
        path = root / f"{split}.jsonl"
        if not path.is_file():
            raise ValueError(f"Missing reviewed split manifest: {split}.jsonl")
        contents = path.read_bytes()
        digests[split] = hashlib.sha256(contents).hexdigest()
        rows = []
        for line_num, line in enumerate(contents.splitlines(), 1):
            if not line.strip():
                continue
            position = f"{split}.jsonl record {line_num}"
            try:
                row = Annotation.model_validate_json(line)
            except ValidationError:
                # Pydantic exceptions can contain private input fields.
                raise ValueError(f"{position}: invalid annotation schema or offsets") from None
            if synthetic:
                if (row.provenance, row.review_status) != ("synthetic", "synthetic_smoke"):
                    raise ValueError(f"{position}: smoke runs accept only synthetic fixtures")
            elif row.review_status != "human_reviewed":
                raise ValueError(f"{position}: training requires human-reviewed records")
            identity = (row.document_group_id, row.revision_id, row.passage_id)
            if identity in keys:
                raise ValueError(f"{position}: duplicate passage identity")
            keys.add(identity)
            tokens = re.findall(r"\w+", re.sub(r"\d+", " 0 ", row.text.casefold()))
            normalized = " ".join(tokens)
            for kind, key in (("group", row.document_group_id), ("template", row.template_group_id),
                              ("normalized_text", hashlib.sha256(normalized.encode()).hexdigest())):
                if key and owners.setdefault((kind, key), split) != split:
                    raise ValueError(f"{position}: {kind} leakage across splits")
            # Long near-duplicates are detected without scanning unrelated records.
            shingles = {" ".join(tokens[i:i + 5]) for i in range(len(tokens) - 4)}
            if len(shingles) >= 12:
                candidates = set().union(*(signature_index.get(s, set()) for s in shingles))
                for index in candidates:
                    origin, other = signatures[index]
                    if origin != split and len(shingles & other) / len(shingles | other) >= .9:
                        raise ValueError(f"{position}: near-duplicate passage crosses splits")
                for shingle in shingles:
                    signature_index.setdefault(shingle, set()).add(len(signatures))
                signatures.append((split, shingles))
            rows.append(row)
        if not rows:
            raise ValueError(f"{split}.jsonl is empty")
        splits[split] = rows
    if require_all_families and {r.family for r in splits["train"] if r.language == "en"} != FAMILIES:
        raise ValueError("Reviewed English training split must represent all ten document families")
    return Corpus(splits, digests, synthetic)


def statistics(rows: list[Annotation]) -> dict:
    return {
        "passages": len(rows),
        "document_groups": len({r.document_group_id for r in rows}),
        "human_reviewed_groups": len({r.document_group_id for r in rows if r.review_status == "human_reviewed"}),
        "families": dict(Counter(r.family for r in rows)),
        "languages": dict(Counter(r.language for r in rows)),
        "entities": dict(Counter(item.label for r in rows for item in r.entities)),
        "clauses": dict(Counter(label for r in rows for label in r.clause_labels)),
        "ambiguous_clauses": dict(Counter(label for r in rows for label in r.ambiguous_clause_labels)),
    }
