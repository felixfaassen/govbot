"""Unit tests for reading the files behind Tweede Kamer documents: text extraction on files
fetched from the OData API, and get_document's host allowlist and time budget."""

import asyncio
import io
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader, PdfWriter

from countries.nl import parliament, parliament_files
from countries.nl.parliament import ODATA
from countries.nl.parliament_files import file_format, file_text
from govbot.core.errors import NotFound, SourceError, SourceUnavailable
from govbot.core.http import SourceClient
from govbot.servers.parliament import make_adapter

FILES = Path(__file__).parent / "files"
DOCX = (FILES / "5ad94fee-antwoord.docx").read_bytes()
MOTION = (FILES / "7fd809e0-motie.pdf").read_bytes()
SCAN = (FILES / "0d81d901-beslisnota-scan.pdf").read_bytes()
NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


def make_docx(body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(
            "word/document.xml",
            f"<w:document {NS}><w:body>{body}</w:body></w:document>",
        )
    return out.getvalue()


def paragraph(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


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


def test_a_docx_that_unpacks_past_the_cap_is_too_large(monkeypatch):
    # a zip bomb in small: 2 MB of document.xml compresses to a few kB
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "word/document.xml",
            f"<w:document {NS}><w:body>{paragraph('x' * 2_000_000)}</w:body></w:document>",
        )
    content = out.getvalue()
    monkeypatch.setattr(parliament_files, "MAX_BYTES", 1_000_000)
    assert len(content) < 1_000_000
    r = file_text(content)
    assert (r["format"], r["text_status"], r["text"]) == ("docx", "too_large", None)


def test_unsupported_formats():
    assert file_format(b"<html>") is None
    assert file_text(b"<html>")["text_status"] == "unsupported_format"
    assert file_text(b"%PDF-1.7 broken")["text_status"] == "unsupported_format"
    assert file_text(b"PK\x03\x04 broken")["format"] is None


KEY = "0d81d901-0fc1-4b03-a163-0258b0aa6a75"
RESOURCE = f"{ODATA}/Document({KEY})/resource"


def _adapter(file_answer, read_files=True):
    """An adapter whose OData record for KEY (document number 2026D55799) has a PDF file,
    answered by file_answer; read_files stands for the server setting GOVBOT_READ_FILES."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/resource"):
            return file_answer(request)
        if request.url.host != "gegevensmagazijn.tweedekamer.nl":
            return httpx.Response(200, content=MOTION)
        if "DocumentNummer" in request.url.params.get("$filter", ""):
            known = "'2026D55799'" in request.url.params["$filter"]
            return httpx.Response(200, json={"value": [{"Id": KEY}] if known else []})
        return httpx.Response(
            200,
            json={
                "Id": KEY,
                "Soort": "Bijlage",
                "Onderwerp": "Beslisnota",
                "Datum": "2026-12-09T00:00:00+01:00",
                "ContentType": "application/pdf",
                "ContentLength": len(MOTION),
                "Verwijderd": False,
            },
        )

    adapter = make_adapter("nl", httpx.MockTransport(answer))
    adapter.read_files = read_files
    return adapter


def test_get_document_reads_the_file_and_cites_it():
    adapter = _adapter(lambda r: httpx.Response(200, content=MOTION))
    r = asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))
    assert (r["format"], r["text_status"]) == ("pdf", "ok")
    assert "MOTIE VAN HET LID BIKKER" in r["text"]
    assert r["sources"][r["source"]]["url"] == RESOURCE


def test_get_document_refuses_a_file_from_another_host():
    adapter = _adapter(
        lambda r: httpx.Response(
            302, headers={"Location": "https://files.example.org/x.pdf"}
        )
    )
    with pytest.raises(SourceError, match="files.example.org"):
        asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))


def test_get_document_keeps_to_the_time_budget(monkeypatch):
    monkeypatch.setattr(parliament, "FILE_SECONDS", 0)
    adapter = _adapter(lambda r: httpx.Response(200, content=MOTION))
    with pytest.raises(SourceUnavailable):
        asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))


def test_a_body_longer_than_its_content_length_stops_at_the_cap(monkeypatch):
    # ContentLength says len(MOTION), the server sends far more: the read stops at the cap
    cap = len(MOTION)
    monkeypatch.setattr(parliament, "MAX_BYTES", cap)
    monkeypatch.setattr(parliament_files, "MAX_BYTES", cap)
    sent = []

    async def endless():
        yield MOTION
        for _ in range(1000):
            sent.append(1)
            yield b"x" * 1000

    adapter = _adapter(lambda r: httpx.Response(200, content=endless()))
    r = asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))
    assert r["text_status"] == "too_large"
    assert len(sent) == 1


def test_two_reads_never_extract_at_the_same_time(monkeypatch):
    running, overlap = [0], []
    real = parliament_files.file_text

    def slow_text(content):
        running[0] += 1
        overlap.append(running[0])
        time.sleep(0.2)
        running[0] -= 1
        return real(content)

    monkeypatch.setattr(parliament, "file_text", slow_text)
    adapter = _adapter(lambda r: httpx.Response(200, content=MOTION))

    async def both():
        return await asyncio.gather(
            adapter.get_document({"document_id": KEY, "read_file": True}),
            adapter.get_document({"document_id": KEY, "read_file": True}),
        )

    assert [r["text_status"] for r in asyncio.run(both())] == ["ok", "ok"]
    assert overlap == [1, 1]


def test_a_parse_past_the_timeout_keeps_the_lock(monkeypatch):
    monkeypatch.setattr(parliament, "FILE_SECONDS", 0.1)
    monkeypatch.setattr(parliament, "file_text", lambda content: time.sleep(0.3))
    adapter = _adapter(lambda r: httpx.Response(200, content=MOTION))

    async def run():
        with pytest.raises(SourceUnavailable):
            await adapter.get_document({"document_id": KEY, "read_file": True})
        assert adapter._extracting.locked()
        await asyncio.sleep(0.4)
        assert not adapter._extracting.locked()

    asyncio.run(run())


def test_get_document_accepts_a_document_number():
    adapter = _adapter(lambda r: httpx.Response(200, content=MOTION))
    r = asyncio.run(adapter.get_document({"document_id": "2026d55799"}))
    assert r["document_id"] == KEY


def test_get_document_unknown_document_number_is_not_found():
    adapter = _adapter(lambda r: httpx.Response(200, content=MOTION))
    with pytest.raises(NotFound):
        asyncio.run(adapter.get_document({"document_id": "2026D00000"}))


def test_a_slow_file_download_does_not_hold_up_api_calls():
    async def run():
        release = asyncio.Event()

        async def handler(request):
            if request.url.path == "/file":
                await release.wait()
            return httpx.Response(200, content=b"ok")

        client = SourceClient({}, transport=httpx.MockTransport(handler))
        slow = asyncio.create_task(client.get("https://a.test/file", file=True))
        await asyncio.sleep(0.01)
        api = await asyncio.wait_for(client.get("https://a.test/api"), 1)
        release.set()
        await slow
        return api.status

    assert asyncio.run(run()) == 200


def test_text_box_text_appears_once():
    box = f"<w:txbxContent>{paragraph('Kader met tekst')}</w:txbxContent>"
    body = (
        "<w:p><w:r><w:t>Voor het kader </w:t></w:r><w:r><mc:AlternateContent>"
        f"<mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback>"
        "</mc:AlternateContent></w:r><w:r><w:t>en erna.</w:t></w:r></w:p>"
        + paragraph("Volgende alinea")
    )
    text = file_text(make_docx(body))["text"]
    assert text.count("Kader met tekst") == 1
    assert text.split("\n") == [
        "Voor het kader en erna.",
        "Kader met tekst",
        "Volgende alinea",
    ]


def test_later_pages_of_a_file_need_no_second_download():
    downloads = []
    long = make_docx("".join(paragraph("woord " * 100) for _ in range(60)))

    def file_answer(request):
        downloads.append(request.url)
        return httpx.Response(200, content=long)

    adapter = _adapter(file_answer)
    first = asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))
    second = asyncio.run(
        adapter.get_document({"document_id": KEY, "page": 2, "read_file": True})
    )
    assert first["pages"] == second["pages"] == 2
    assert second["text"] != first["text"]
    assert len(downloads) == 1


def test_the_file_cache_keeps_no_file_bytes():
    adapter = _adapter(lambda r: httpx.Response(200, content=SCAN))
    r = asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))
    assert r["text_status"] == "no_text_layer"
    [(found, response)] = adapter._files.values()
    assert response.content == b""
    assert found["text"] is None


def _downloads(read_files, args):
    downloads = []

    def file_answer(request):
        downloads.append(request.url)
        return httpx.Response(200, content=MOTION)

    adapter = _adapter(file_answer, read_files)
    r = asyncio.run(adapter.get_document({"document_id": KEY, **args}))
    return r, downloads


def test_files_are_not_read_when_the_server_setting_is_off():
    r, downloads = _downloads(False, {"read_file": True})
    assert downloads == []
    assert (r["text"], r["text_status"], r["format"]) == (None, "reading_off", "pdf")
    assert r["size"] == len(MOTION)
    assert r["sources"][r["source"]]["url"] == RESOURCE


def test_files_are_not_read_without_read_file():
    r, downloads = _downloads(True, {})
    assert downloads == []
    assert r["text_status"] == "not_read"


def test_files_are_read_with_the_setting_and_read_file():
    r, downloads = _downloads(True, {"read_file": True})
    assert len(downloads) == 1
    assert r["text_status"] == "ok"


@pytest.mark.parametrize(
    "value, on", [("1", True), ("true", True), ("", False), ("0", False)]
)
def test_the_setting_comes_from_the_environment(monkeypatch, value, on):
    monkeypatch.setenv("GOVBOT_READ_FILES", value)
    assert make_adapter("nl").read_files is on


def test_a_file_read_once_serves_later_pages_without_read_file():
    downloads = []
    long = make_docx("".join(paragraph("woord " * 100) for _ in range(60)))

    def file_answer(request):
        downloads.append(request.url)
        return httpx.Response(200, content=long)

    adapter = _adapter(file_answer)
    first = asyncio.run(adapter.get_document({"document_id": KEY, "read_file": True}))
    second = asyncio.run(adapter.get_document({"document_id": KEY, "page": 2}))
    assert first["text_status"] == second["text_status"] == "ok"
    assert second["text"] != first["text"]
    assert len(downloads) == 1
