"""Plain text from the files behind Tweede Kamer documents: PDF (pypdf) and Word (docx)."""

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

from pypdf import PdfReader

MAX_BYTES = 40_000_000
MAX_PAGES = 500
MIN_PAGE_CHARS = 20  # a page with less is counted as a page without text
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def file_format(content: bytes) -> str | None:
    """pdf or docx from the first bytes; None for anything else."""
    if content.startswith(b"%PDF"):
        return "pdf"
    if content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                if "word/document.xml" in z.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            pass
    return None


def _clean(text: str) -> str:
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def _docx(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    paragraphs = []
    for p in root.iter(f"{W}p"):
        parts = []
        for el in p.iter():
            if el.tag == f"{W}t":
                parts.append(el.text or "")
            elif el.tag == f"{W}tab":
                parts.append(" ")
            elif el.tag in (f"{W}br", f"{W}cr"):
                parts.append("\n")
        paragraphs.append("".join(parts))
    return [_clean("\n".join(paragraphs))]


def _pdf(reader: PdfReader) -> list[str]:
    return [_clean(page.extract_text() or "") for page in reader.pages]


def file_text(content: bytes) -> dict[str, Any]:
    """The text of a file and how much of it could be read.

    text_status is ok, no_text_layer, too_large or unsupported_format; text is None
    unless some text was found. For a PDF, pages_with_text of pages_total pages had text.
    """
    result: dict[str, Any] = {
        "format": file_format(content),
        "text": None,
        "text_status": "unsupported_format",
        "pages_with_text": None,
        "pages_total": None,
    }
    if len(content) > MAX_BYTES:
        return result | {"text_status": "too_large"}
    try:
        if result["format"] == "pdf":
            reader = PdfReader(io.BytesIO(content))
            total = len(reader.pages)
            result["pages_total"] = total
            if total > MAX_PAGES:
                return result | {"text_status": "too_large"}
            pages = _pdf(reader)
        elif result["format"] == "docx":
            pages = _docx(content)
        else:
            return result
    except Exception:  # noqa: BLE001 - pypdf raises many types on a malformed file
        return result | {"text_status": "unsupported_format"}
    with_text = [p for p in pages if len(p) >= MIN_PAGE_CHARS]
    if result["format"] == "pdf":
        result["pages_with_text"] = len(with_text)
    if not with_text:
        return result | {"text_status": "no_text_layer"}
    return result | {"text": "\n\n".join(with_text), "text_status": "ok"}
