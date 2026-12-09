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


def _turn(el: ET.Element, motions: bool = False) -> dict | None:
    """A turn; with motions, the text of the motions submitted in it follows the words."""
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
    if motions:
        items += [
            _lines("".join(a.itertext()))
            for f in el.findall(VLOS + "draadboekfragment")
            for a in f.iter(VLOS + "alineaitem")
        ]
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


def activity_turns(root: ET.Element) -> list[dict]:
    """Every turn of a VLOS report, with the Nummer (parlisid) and title of its activity."""
    meeting = root.find(VLOS + "vergadering")
    turns = []
    for a in meeting.iter(VLOS + "activiteit") if meeting is not None else ():
        title = _child_text(a, "onderwerp") or _child_text(a, "titel") or ""
        for el in a.iter():
            if el.tag in (VLOS + "woordvoerder", VLOS + "interrumpant") and (
                turn := _turn(el, motions=True)
            ):
                turns.append(
                    {**turn, "activity": _child_text(a, "parlisid"), "title": title}
                )
    return turns


def _surname(achternaam: str) -> str:
    """'Asten van' as the Handelingen write it, to 'Van Asten' as the report says it."""
    parts = achternaam.split()
    prefix = []
    while len(parts) > 1 and parts[-1].islower():
        prefix.insert(0, parts.pop())
    return " ".join(([" ".join(prefix).capitalize()] if prefix else []) + parts)


def handelingen_turns(root: ET.Element) -> list[dict]:
    """Every turn of a Handelingen item (officiële bekendmakingen h-tk-…), motions included."""
    turns: list[dict] = []
    chair = None
    for sb in root.iter("spreekbeurt"):
        speaker, tekst = sb.find("spreker"), sb.find("tekst")
        if speaker is None or tekst is None:
            continue
        name = " ".join(
            filter(
                None,
                (
                    (speaker.findtext("naam/voornaam") or "").strip(),
                    _surname((speaker.findtext("naam/achternaam") or "").strip()),
                ),
            )
        )
        party = (speaker.findtext("politiek") or "").strip() or None
        for motion in tekst.iter("motie"):  # drop the chair's note on who submitted it
            for info in motion.findall("motie-info"):
                motion.remove(info)
        items = [_lines("".join(al.itertext())) for al in tekst.iter("al")]
        label = (
            items[0] if items and items[0].endswith(":") and len(items[0]) < 120 else ""
        )
        if label:
            items = items[1:]
        if label.lower().startswith("de voorzitter"):
            chair = name
        # The chair's turns after the first carry no label; the chair keeps their own party.
        if name == chair and (label.lower().startswith("de voorzitter") or not label):
            role = "chair"
        elif not party and label:
            role = label.split()[0]
        else:
            role = None
        text = "\n".join(filter(None, items))
        if name and text:
            turns.append({"speaker": name, "party": party, "role": role, "text": text})
    return turns


def terms(query: str | None) -> list[str]:
    """Words and "quoted phrases" of a query, lower case."""
    return [
        (phrase or word).lower()
        for phrase, word in re.findall(r'"([^"]+)"|(\S+)', query or "")
        if (phrase or word).strip()
    ]


def passage(text: str, term: str, size: int = 400) -> str:
    """About size characters of text around the first place where term occurs."""
    at = text.lower().find(term) if term else 0
    start = max(0, at - size // 3)
    end = min(len(text), start + size)
    start = max(0, end - size)
    cut = re.sub(r"\s+", " ", text[start:end]).strip()
    return ("…" if start else "") + cut + ("…" if end < len(text) else "")


def matching(
    turns: list[dict],
    query: str | None,
    party: str | None = None,
    speaker: str | None = None,
) -> list[dict]:
    """The turns that hold every term of the query, by a party and a speaker, with a passage.
    The chair's turns only match a speaker filter, since the chair speaks for the house."""
    wanted = terms(query)
    found = []
    for turn in turns:
        text = turn["text"].lower()
        if party and (
            turn["role"] == "chair" or (turn["party"] or "").lower() != party.lower()
        ):
            continue
        if speaker and speaker.lower() not in turn["speaker"].lower():
            continue
        if not all(t in text for t in wanted):
            continue
        found.append(
            {**turn, "passage": passage(turn["text"], wanted[0] if wanted else "")}
        )
    return found
