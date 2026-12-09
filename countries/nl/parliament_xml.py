"""Plain text from parliamentary papers and speaker turns from Tweede Kamer reports (VLOS XML)."""

import re
import xml.etree.ElementTree as ET

from govbot.core.errors import SourceError

PAGE_CHARS = 20_000
VLOS = "{http://www.tweedekamer.nl/ggm/vergaderverslag/v1.0}"
# Elements of an officiële bekendmakingen paper that start a new line
PAPER_BLOCKS = {
    "al",
    "titel",
    "tekstregel",
    "stuknr",
    "datumtekst",
    "kop",
    "li",
    "tussenkop",
    "dossiernr",
    "entry",
    "ondertekening",
    "naam",
    "functie",
}


def xml_root(content: bytes, url: str) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError as e:
        raise SourceError(f"unreadable XML: {e}", url=url) from e


def _lines(text: str) -> str:
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def paper_text(root: ET.Element) -> str:
    """The text of a paper, one block element per line."""
    for el in root.iter():
        if el.tag in PAPER_BLOCKS:
            el.tail = "\n" + (el.tail or "")
    found = [root.find(name) for name in ("kamerstuk", "handelingen")]
    body = next((el for el in found if el is not None), root)
    return _lines("".join(body.itertext()))


def paginate(parts: list[str], size: int = PAGE_CHARS) -> list[list[int]]:
    """Group consecutive parts into pages of at most size characters; a longer part
    gets a page of its own. Returns the part indexes per page."""
    pages: list[list[int]] = []
    used = size
    for i, part in enumerate(parts):
        if used + len(part) > size:
            pages.append([])
            used = 0
        pages[-1].append(i)
        used += len(part)
    return pages


def text_pages(text: str, size: int = PAGE_CHARS) -> list[str]:
    lines = []
    for line in text.split("\n"):  # a line longer than a page is cut
        lines += [line[i : i + size] for i in range(0, len(line), size)] or [""]
    return ["\n".join(lines[i] for i in page) for page in paginate(lines, size + 1)]


def _child_text(el: ET.Element | None, name: str) -> str | None:
    found = el.find(VLOS + name) if el is not None else None
    text = (found.text or "").strip() if found is not None else ""
    return text or None


def _turn(el: ET.Element) -> dict | None:
    speaker = el.find(VLOS + "spreker")
    tekst = el.find(VLOS + "tekst")
    if speaker is None or tekst is None:
        return None
    # verslagnaam is the name as the report writes it, such as "Van Campen"
    surname = _child_text(speaker, "verslagnaam") or _child_text(speaker, "achternaam")
    name = " ".join(filter(None, (_child_text(speaker, "voornaam"), surname)))
    function = _child_text(speaker, "functie")
    if _child_text(el, "isvoorzitter") == "true":
        role = "chair"
    elif function and not function.lower().startswith("lid "):
        role = function
    else:
        role = None
    items = [_lines("".join(a.itertext())) for a in tekst.iter(VLOS + "alineaitem")]
    if items and items[0].endswith(":") and len(items[0]) < 120:
        items = items[1:]  # the label "De voorzitter:" or "Minister Karremans:"
    text = "\n".join(filter(None, items))
    if not name or not text:
        return None
    return {
        "speaker": name,
        "party": _child_text(speaker, "fractie"),
        "role": role,
        "text": text,
    }


def report(root: ET.Element, activity: str | None) -> dict | None:
    """Title, date and turns of a report, or of one activity in it (by its Nummer, which the
    report calls parlisid). None when the report does not hold that activity."""
    meeting = root.find(VLOS + "vergadering")
    if meeting is None:
        return None
    scope, title = meeting, _child_text(meeting, "titel")
    if activity:
        scope = next(
            (
                a
                for a in meeting.iter(VLOS + "activiteit")
                if _child_text(a, "parlisid") == activity
            ),
            None,
        )
        if scope is None:
            return None
        title = _child_text(scope, "onderwerp") or _child_text(scope, "titel")
    turns = [
        turn
        for el in scope.iter()
        if el.tag in (VLOS + "woordvoerder", VLOS + "interrumpant")
        and (turn := _turn(el))
    ]
    return {
        "title": title or "",
        "date": (_child_text(meeting, "datum") or "")[:10],
        "turns": turns,
    }
