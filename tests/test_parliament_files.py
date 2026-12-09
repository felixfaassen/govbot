"""Unit tests for reading the files behind Tweede Kamer documents (countries/nl/parliament_files),
on files fetched from the OData API."""

import io
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from countries.nl import parliament_files
from countries.nl.parliament_files import file_format, file_text

FILES = Path(__file__).parent / "files"
DOCX = (FILES / "5ad94fee-antwoord.docx").read_bytes()
MOTION = (FILES / "7fd809e0-motie.pdf").read_bytes()
SCAN = (FILES / "0d81d901-beslisnota-scan.pdf").read_bytes()


def test_docx_text():
    r = file_text(DOCX)
    assert r["format"] == "docx"
    assert r["text_status"] == "ok"
    assert "Antwoord van staatssecretaris Tielen" in r["text"]
    assert r["pages_total"] is None


def test_pdf_text():
    r = file_text(MOTION)
    assert (r["format"], r["text_status"]) == ("pdf", "ok")
    assert "MOTIE VAN HET LID BIKKER" in r["text"]
    assert (r["pages_with_text"], r["pages_total"]) == (1, 1)


def test_scan_has_no_text_layer():
    r = file_text(SCAN)
    assert (r["text"], r["text_status"]) == (None, "no_text_layer")
    assert (r["pages_with_text"], r["pages_total"]) == (0, 1)


def test_partial_text_layer_counts_pages():
    writer = PdfWriter()
    for content in (MOTION, SCAN, MOTION):
        writer.add_page(PdfReader(io.BytesIO(content)).pages[0])
    out = io.BytesIO()
    writer.write(out)
    r = file_text(out.getvalue())
    assert r["text_status"] == "ok"
    assert (r["pages_with_text"], r["pages_total"]) == (2, 3)


def test_limits(monkeypatch):
    monkeypatch.setattr(parliament_files, "MAX_PAGES", 0)
    assert file_text(MOTION)["text_status"] == "too_large"
    monkeypatch.setattr(parliament_files, "MAX_BYTES", 10)
    assert file_text(MOTION)["text_status"] == "too_large"


def test_unsupported_formats():
    assert file_format(b"<html>") is None
    assert file_text(b"<html>")["text_status"] == "unsupported_format"
    assert file_text(b"%PDF-1.7 broken")["text_status"] == "unsupported_format"
    assert file_text(b"PK\x03\x04 broken")["format"] is None
