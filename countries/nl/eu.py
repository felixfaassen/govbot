"""The Netherlands' side of the EU transposition link: which Dutch publication a notified measure
names, and which laws in force that publication made or amended.

The eu pack's index refresh calls this module; see docs/sources-eu.md.
"""

import re
import xml.etree.ElementTree as ET
from typing import Any

from govbot.core.errors import SourceError
from govbot.core.http import SourceClient

AUTHORITY = "NLD"  # the country in the EU authority tables
PUBLISHER = "Officiële bekendmakingen"
SRU = "https://zoekservice.overheid.nl/sru/Search"
READER = "https://zoek.officielebekendmakingen.nl"
JOURNALS = {
    "Staatsblad": "stb",
    "Stb": "stb",
    "Staatscourant": "stcrt",
    "Stcrt": "stcrt",
}
JOURNAL_NAMES = {"stb": "Staatsblad", "stcrt": "Staatscourant"}
# "201", "2004/201", "2004, 201", "Stb. 2004, nr. 201"
NUMBER = re.compile(
    r"(?:(?P<journal>Stb|Stcrt)\.?\s*)?(?:(?P<year>\d{4})\s*[,/-]\s*)?(?:nr\.?\s*)?(?P<number>\d+)",
    re.IGNORECASE,
)
# "Wet van 16/09/1993, Staatsblad nummer 503 van 07/10/1993": journal, number and year
IN_TITLE = re.compile(
    r"(?P<journal>Staatsblad|Staatscourant) nummer (?P<number>\d+) van (?:\d\d/\d\d/)?(?P<year>\d{4})"
)
# "(Stb. 2023, 29)" or "Stcrt. 2012, nr. 12345" anywhere in the title
CITED = re.compile(
    r"\b(?P<journal>Stb|Stcrt)\.?\s*(?P<year>\d{4}),?\s*(?:nr\.?\s*)?(?P<number>\d+)"
)
# the journal of a measure that names none, by its kind of act; a Besluit may be either
BY_KIND = {"Wet": "stb", "Rijkswet": "stb", "Ministeriele regeling": "stcrt"}
NS = {"srw": "http://www.loc.gov/zing/srw/", "dcterms": "http://purl.org/dc/terms/"}
# Staatscourant numbers before 2010 count issues, not publications: they have no page
FIRST_STCRT_PAGE = 2010


def publication(
    journal: str | None,
    number: str | None,
    date: str | None,
    title: str,
    kind: str | None = None,
) -> str | None:
    """The publication id a measure names, such as stb-2023-29, or None when it names none
    (an administrative measure, or a number in a form not read)."""
    found = IN_TITLE.search(title) or CITED.search(title)
    if found:
        prefix, year, nr = (
            JOURNALS[found["journal"]],
            found["year"],
            found["number"],
        )
    else:
        match = NUMBER.fullmatch((number or "").strip())
        prefix = next(
            (p for name, p in JOURNALS.items() if (journal or "").startswith(name)),
            None if journal else BY_KIND.get(kind or ""),
        )
        if not match or not (prefix or match["journal"]):
            return None
        prefix = JOURNALS[match["journal"].capitalize()] if match["journal"] else prefix
        year = match["year"] or (date or "")[:4]
        nr = match["number"]
    if (
        not year.isdigit() or int(year) < 1814
    ):  # CELLAR marks an unknown date 1001-01-01
        return None
    return f"{prefix}-{year}-{int(nr)}"


def publication_url(publication: str) -> str | None:
    prefix, year, _ = publication.split("-")
    if prefix == "stcrt" and int(year) < FIRST_STCRT_PAGE:
        return None
    return f"{READER}/{publication}.html"


def publication_title(publication: str) -> str:
    prefix, year, number = publication.split("-")
    return f"{JOURNAL_NAMES[prefix]} {year}, {number}"


async def laws(
    http: SourceClient, publication: str, today: str
) -> list[dict[str, Any]]:
    """The laws in force today that the publication made or amended: [{law_id, title}]."""
    query = f"overheidbwb.bekendmaking=={publication} and overheidbwb.geldigheidsdatum=={today}"
    params = {
        "x-connection": "BWB",
        "operation": "searchRetrieve",
        "version": "1.2",
        "query": query,
        "maximumRecords": "1000",
    }
    response = await http.get(SRU, params, cache=False)
    if response.status != 200:
        raise SourceError(
            f"SRU answered {response.status}", url=SRU, status=response.status
        )
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as e:
        raise SourceError(f"unreadable XML: {e}", url=SRU) from e
    found: dict[str, str] = {}
    for record in root.iterfind(".//srw:recordData", NS):
        law_id = record.findtext(".//dcterms:identifier", namespaces=NS)
        if law_id and re.fullmatch(r"BWB[RV]\d{7}", law_id):
            found[law_id] = record.findtext(".//dcterms:title", namespaces=NS) or law_id
    return [{"law_id": k, "title": v} for k, v in sorted(found.items())]
