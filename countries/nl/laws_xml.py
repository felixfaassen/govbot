"""Parser for the BWB toestand XML: title, table of contents and article texts."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

# BWB structure elements and the contract's kind for each
STRUCTURE = {
    "boek": "part",
    "deel": "part",
    "hoofdstuk": "chapter",
    "titeldeel": "chapter",
    "afdeling": "section",
    "divisie": "section",
    "paragraaf": "paragraph",
    "sub-paragraaf": "paragraph",
    "bijlage": "annex",
}
SKIP = {"meta-data", "kop", "jcis", "brondata"}
TYPES = {
    "wet": "act",
    "AMvB": "decree",
    "rijksKB": "decree",
    "ministeriele-regeling": "ministerial_regulation",
    "verdrag": "treaty",
}


def law_type(bwb_type: str | None) -> str:
    return TYPES.get(bwb_type or "", "other")


def _space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _text(el: ET.Element) -> str:
    """All text inside el, without metadata."""
    parts = [el.text or ""]
    for child in el:
        if child.tag not in SKIP:
            parts.append(_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _lines(el: ET.Element) -> list[str]:
    """Plain-text lines of an article body: one per paragraph, member or list item."""
    lines: list[str] = []
    for child in el:
        tag = child.tag
        if tag in SKIP or tag in ("lidnr", "li.nr"):
            continue
        if tag in ("lid", "li"):
            number = child.find("lidnr" if tag == "lid" else "li.nr")
            inner = _lines(child)
            prefix = _space(_text(number)) if number is not None else ""
            if prefix and inner:
                inner[0] = f"{prefix} {inner[0]}"
            lines.extend(inner)
        elif tag == "row":
            cells = [_space(_text(entry)) for entry in child.iter("entry")]
            if any(cells):
                lines.append(" | ".join(cells))
        elif tag in ("al", "redactie", "aanhef", "wij", "slotformulering"):
            text = _space(_text(child))
            if text:
                lines.append(text)
        else:
            lines.extend(_lines(child))
    return lines


def _kop(el: ET.Element) -> tuple[str | None, str | None]:
    """(label, heading) from an element's kop, such as ("Hoofdstuk 1", "Grondrechten")."""
    kop = el.find("kop")
    if kop is None:
        return el.get("label"), None
    words = [
        _space(_text(kop.find(t))) for t in ("label", "nr") if kop.find(t) is not None
    ]
    title = kop.find("titel")
    heading = _space(_text(title)) if title is not None else None
    return (" ".join(w for w in words if w) or el.get("label")), (heading or None)


@dataclass
class Article:
    label: str
    heading: str | None
    path: list[str]
    anchor: str
    juriconnect: str
    text: str


@dataclass
class Law:
    law_id: str
    title: str
    type: str
    version_date: str
    contents: list[dict] = field(default_factory=list)
    articles: list[Article] = field(default_factory=list)


def anchor(el: ET.Element) -> str:
    """The wetten.overheid.nl fragment: /Hoofdstuk1/Artikel1 becomes Hoofdstuk1_Artikel1."""
    return (el.get("bwb-ng-variabel-deel") or "").strip("/").replace("/", "_")


def _juriconnect(el: ET.Element, law_id: str, version_date: str) -> str:
    for jci in el.findall("meta-data/jcis/jci"):
        if jci.get("versie") == "1.3" and jci.get("verwijzing"):
            return jci.get("verwijzing")
    return f"jci1.3:c:{law_id}&z={version_date}&g={version_date}"


def parse(xml: bytes) -> Law:
    root = ET.fromstring(xml)
    law_id = root.get("bwb-id") or ""
    version_date = root.get("inwerkingtreding") or ""
    regeling = next(
        (
            c
            for c in root
            if c.tag
            not in ("bwb-inputbestand", "bwb-wijzigingen", "redactionele-correcties")
        ),
        root,
    )
    title_el = regeling.find("citeertitel")
    if title_el is None or not _space(_text(title_el)):
        title_el = regeling.find("intitule")
    title = _space(_text(title_el)) if title_el is not None else law_id
    law = Law(law_id, title, law_type(regeling.get("soort")), version_date)
    seen: set[str] = set()

    def walk(el: ET.Element, path: list[str], depth: int) -> None:
        for child in el:
            tag = child.tag
            if tag in SKIP or child.get("status") == "vervallen":
                continue
            if tag == "artikel":
                label, heading = _kop(child)
                number = child.find("kop/nr")
                label = (
                    _space(_text(number))
                    if number is not None
                    else anchor(child) or "?"
                )
                if label in seen:  # a second "Artikel 1", in an annex for instance
                    label = f"{label} ({anchor(child)})"
                seen.add(label)
                law.contents.append(
                    {
                        "kind": "article",
                        "label": label,
                        "heading": heading,
                        "depth": depth,
                    }
                )
                law.articles.append(
                    Article(
                        label=label,
                        heading=heading,
                        path=list(path),
                        anchor=anchor(child),
                        juriconnect=_juriconnect(child, law_id, version_date),
                        text="\n".join(_lines(child)),
                    )
                )
            elif tag in STRUCTURE:
                label, heading = _kop(child)
                label = label or tag.capitalize()
                law.contents.append(
                    {
                        "kind": STRUCTURE[tag],
                        "label": label,
                        "heading": heading,
                        "depth": depth,
                    }
                )
                walk(child, path + [label], depth + 1)
            else:
                walk(child, path, depth)

    walk(regeling, [], 0)
    return law
