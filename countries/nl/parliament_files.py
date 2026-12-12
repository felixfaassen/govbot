"""Plain text from the files behind Tweede Kamer documents: PDF (pypdf) and Word (docx)."""

import io
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

from pypdf import PdfReader

MAX_BYTES = 40_000_000
MAX_PAGES = 500
MIN_PAGE_CHARS = 20  # a page with less is counted as a page without text
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
# one extraction at a time per process: a parse holds it until done, also after the reply
# that started it timed out, so large files never stack up in memory
_EXTRACTING = threading.Lock()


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


def _paragraphs(el: ET.Element, out: list[str]) -> None:
    """Each w:p below el as one line; a text box's paragraphs follow the paragraph that
    holds them. mc:Fallback repeats the mc:Choice content (an older drawing), so it is
    skipped."""
    for child in el:
        if child.tag == FALLBACK:
            continue
        if child.tag == f"{W}p":
            parts: list[str] = []
            inner: list[str] = []
            _runs(child, parts, inner)
            out.append("".join(parts))
            out.extend(inner)
        else:
            _paragraphs(child, out)


def _runs(el: ET.Element, parts: list[str], inner: list[str]) -> None:
    for child in el:
        if child.tag == FALLBACK:
            continue
        if child.tag == f"{W}txbxContent":
            _paragraphs(child, inner)
        elif child.tag == f"{W}t":
            parts.append(child.text or "")
        elif child.tag == f"{W}tab":
            parts.append(" ")
        elif child.tag in (f"{W}br", f"{W}cr"):
            parts.append("\n")
        else:
            _runs(child, parts, inner)


def _docx(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    paragraphs: list[str] = []
    _paragraphs(root, paragraphs)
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


def file_text_alone(content: bytes, wait: float) -> dict[str, Any]:
    """file_text, once no other extraction runs; TimeoutError when none ended within
    wait seconds. Runs in a thread."""
    if not _EXTRACTING.acquire(timeout=max(wait, 0)):
        raise TimeoutError
    try:
        return file_text(content)
    finally:
        _EXTRACTING.release()
