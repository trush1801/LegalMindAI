"""Local Tesseract CLI adapter. Coordinates are normalized to the rendered PDF page."""
import csv
import io
import subprocess
from collections import defaultdict
from functools import lru_cache
from statistics import mean
from time import monotonic

import pymupdf
from PIL import Image, ImageOps

from app.config.settings import settings

PACKS = {"en": "eng", "hi": "hin", "gu": "guj"}
MAX_RASTER_PIXELS = 16_000_000


class OCRError(RuntimeError):
    pass


def _run(arguments, image=None, timeout=None):
    try:
        result = subprocess.run(
            ["tesseract", *arguments], input=image, capture_output=True, check=True,
            timeout=settings.OCR_TIMEOUT_SECONDS if timeout is None else max(0.01, timeout),
        )
    except FileNotFoundError:
        raise OCRError("Tesseract executable unavailable") from None
    except subprocess.TimeoutExpired:
        raise OCRError("OCR timed out") from None
    except (OSError, subprocess.CalledProcessError):
        raise OCRError("Tesseract failed") from None
    return result.stdout.decode("utf-8", errors="replace")


@lru_cache(maxsize=1)
def installed_languages():
    output = _run(["--list-langs"])
    return frozenset(output.splitlines()[1:])


def _parse_tsv(tsv, width, height):
    grouped = defaultdict(list)
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (row.get("text") or "").strip()
        if row.get("level") != "5" or not text:
            continue
        try:
            x, y, w, h = (int(row[key]) for key in ("left", "top", "width", "height"))
            raw_confidence = float(row["conf"])
        except (ValueError, KeyError, TypeError):
            continue
        if not (0 <= x < x + w <= width and 0 <= y < y + h <= height):
            continue
        box = [x / width, y / height, (x + w) / width, (y + h) / height]
        key = tuple(row[key] for key in ("block_num", "par_num", "line_num"))
        grouped[key].append({"text": text, "box": box,
                             "confidence": raw_confidence if 0 <= raw_confidence <= 100 else None})
    lines = []
    cursor = 0
    for words in grouped.values():
        start = cursor
        for word in words:
            word.update(start=cursor, end=cursor + len(word["text"]))
            cursor = word["end"] + 1
        rect = [min(w["box"][0] for w in words), min(w["box"][1] for w in words),
                max(w["box"][2] for w in words), max(w["box"][3] for w in words)]
        lines.append({"text": " ".join(w["text"] for w in words), "box": rect, "words": words,
                      "start": start, "end": cursor - 1})
    return "\n".join(line["text"] for line in lines), lines


def read_page(page, language_override=None):
    if settings.OCR_ENGINE == "disabled":
        raise OCRError("OCR is disabled")
    configured = settings.OCR_LANGUAGES.split("+")
    required = [PACKS[language_override]] if language_override in PACKS else configured
    available = installed_languages()
    missing = set(required) - available
    if missing:
        raise OCRError("Missing OCR language packs: " + ", ".join(sorted(missing)))
    # Use the explicit choice as the primary model while retaining available
    # configured models for pages containing multiple languages.
    packs = list(dict.fromkeys([*required, *(p for p in configured if p in available)]))
    if language_override and not settings.OCR_AUTO_LANGUAGE_SELECTION:
        packs = required
    # Tesseract's orientation-aware page segmentation keeps TSV boxes in
    # input-image coordinates. PyMuPDF has already applied the PDF rotation.
    mode = "1" if settings.OCR_AUTO_LANGUAGE_SELECTION and "osd" in available else "3"
    rect = page.rect
    scale = min(settings.OCR_DPI / 72, (MAX_RASTER_PIXELS / max(rect.width * rect.height, 1)) ** 0.5)
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
    image = ImageOps.autocontrast(image, cutoff=0.3)
    deadline = monotonic() + settings.OCR_TIMEOUT_SECONDS

    def recognize(raster, segmentation):
        encoded = io.BytesIO()
        raster.save(encoded, format="PNG")
        output = _run(["stdin", "stdout", "-l", "+".join(packs), "--psm", segmentation,
                       "--dpi", str(max(1, round(scale * 72))), "tsv"],
                      encoded.getvalue(), deadline - monotonic())
        return _parse_tsv(output, raster.width, raster.height)

    def quality(lines):
        scores = [(word["confidence"] or 0, len(word["text"])) for line in lines for word in line["words"]]
        return mean(score for score, _ in scores) * min(1, sum(length for _, length in scores) / 80) if scores else 0

    text, lines = recognize(image, mode)
    # A sideways scan can defeat OSD, particularly when only a few lines use
    # Gujarati. Check the alternate declared rotation when confidence is low.
    if page.rotation and settings.OCR_AUTO_LANGUAGE_SELECTION and quality(lines) < 82 and monotonic() < deadline:
        try:
            candidate, candidate_lines = recognize(image.rotate(page.rotation, expand=True), "3")
        except OCRError:
            candidate, candidate_lines = "", []
        if quality(candidate_lines) > quality(lines) + 4:
            text, lines = candidate, candidate_lines
            for line in lines:
                for item in [line, *line["words"]]:
                    x0, y0, x1, y1 = item["box"]
                    item["box"] = {
                        90: [1 - y1, x0, 1 - y0, x1],
                        180: [1 - x1, 1 - y1, 1 - x0, 1 - y0],
                        270: [y0, 1 - x1, y1, 1 - x0],
                    }[page.rotation]
    if not text:
        raise OCRError("OCR returned no readable text")
    return text, {"coordinate_system": "normalized-rendered-page", "width": rect.width,
                  "height": rect.height, "rotation": page.rotation, "lines": lines}
