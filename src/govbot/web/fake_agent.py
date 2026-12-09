"""A stand-in for govbot.agent:answer with the same events, for tests and for running the
website without a language model: GOVBOT_AGENT=govbot.web.fake_agent:answer."""

import asyncio
import re
import uuid
from collections.abc import AsyncIterator

ANSWERS = {
    "nl": (
        "Iedereen heeft recht op respect voor zijn persoonlijke levenssfeer. "
        "Dat staat in artikel 10 van de Grondwet.[1]\n\n"
        "De wet mag daar grenzen aan stellen. "
        "Voor persoonsgegevens doet de Uitvoeringswet AVG dat.[2]\n\n"
        "| Wet | Wat ze regelt |\n|---|---|\n"
        "| Grondwet | Het **recht** op privacy [1] |\n"
        "| Uitvoeringswet AVG | Regels voor *persoonsgegevens* [2] |\n\n"
        "Kort gezegd:\n\n1. Privacy is een grondrecht.\n2. De wet mag het begrenzen."
    ),
    "en": (
        "Everyone has the right to respect for their private life. "
        "That is Article 10 of the Dutch Constitution.[1]\n\n"
        "The law may set limits to it. "
        "For personal data, the GDPR Implementation Act does so.[2]\n\n"
        "| Law | What it covers |\n|---|---|\n"
        "| Constitution | The **right** to privacy [1] |\n"
        "| GDPR Implementation Act | Rules for *personal data* [2] |\n\n"
        "In short:\n\n1. Privacy is a fundamental right.\n2. The law may limit it."
    ),
}
VOTE_ANSWERS = {
    "nl": "De motie-Goudzwaard over natuurdoelen is op 8 december 2026 verworpen, "
    "met 54 stemmen voor en 96 tegen.[1]",
    "en": "The Goudzwaard motion on nature targets was rejected on 8 December 2026, "
    "54 votes for and 96 against.[1]",
}
TITLE = (
    "Motie van het lid Goudzwaard over bij de Europese Commissie pleiten voor een "
    "herbeoordeling van natuurdoelen die door klimaatverandering niet langer haalbaar zijn"
)
VOTE_SOURCES = [
    {
        "n": 1,
        "title": f"Stemming 2026Z26127: {TITLE}",
        "publisher": "Tweede Kamer der Staten-Generaal",
        "url": "https://www.tweedekamer.nl/kamerstukken/detail?id=2026Z26127&did=2026D60592",
        "identifier": "Besluit(615100cc-3ca3-46fe-a102-fe420fe1ced5)",
        "date": "2026-12-08",
        "retrieved_at": "2026-12-09T20:30:55Z",
        "licence": "CC0 1.0",
    }
]
# the recorded vote of countries/nl/examples.yaml, as govbot.agent.chart_vote gives it
SEATS = {
    "for": {"PVV": 19, "JA21": 9, "FVD": 7, "Groep Markuszower": 7, "ChristenUnie": 3,
            "BBB": 3, "SGP": 3, "50PLUS": 2, "Lid Keijzer": 1},
    "against": {"D66": 26, "VVD": 22, "PRO": 20, "CDA": 18, "DENK": 3, "SP": 3,
                "PvdD": 3, "Volt": 1},
}  # fmt: skip
VOTES = [
    {
        "source": 1,
        "title": TITLE,
        "date": "2026-12-08",
        "outcome": "rejected",
        "for": 54,
        "against": 96,
        "not_participating": 0,
        "parties": [
            {"party": party, "for": 0, "against": 0, "not_participating": 0} | {side: n}
            for side, seats in SEATS.items()
            for party, n in seats.items()
        ],
    }
]
STATUS = {"nl": "Zoeken in de wetten", "en": "Searching the laws"}
SOURCES = [
    {
        "n": 1,
        "title": "Grondwet, artikel 10",
        "publisher": "wetten.overheid.nl",
        "url": "https://wetten.overheid.nl/BWBR0001840/2023-02-22#Hoofdstuk1_Artikel10",
        "identifier": "BWBR0001840",
        "date": "2023-02-22",
        "retrieved_at": "2026-12-09T10:00:00Z",
        "licence": "CC0",
    },
    {
        "n": 2,
        "title": "Uitvoeringswet Algemene verordening gegevensbescherming",
        "publisher": "wetten.overheid.nl",
        "url": "https://wetten.overheid.nl/BWBR0040940",
        "identifier": "BWBR0040940",
        "date": "2021-07-01",
        "retrieved_at": "2026-12-09T10:00:00Z",
        "licence": "CC0",
    },
]


async def answer(messages: list[dict], language: str) -> AsyncIterator[dict]:
    # a question about a vote ("stem", "vote", "motie", "motion") gets the recorded vote
    vote = re.search(r"stem|vote|moti", messages[-1]["content"], re.IGNORECASE)
    yield {"type": "status", "text": STATUS[language]}
    await asyncio.sleep(0.2)
    for word in (VOTE_ANSWERS if vote else ANSWERS)[language].split(" "):
        yield {"type": "text", "text": word + " "}
        await asyncio.sleep(0.01)
    if vote:
        yield {"type": "sources", "sources": VOTE_SOURCES, "votes": VOTES}
    else:
        yield {"type": "sources", "sources": SOURCES}
    yield {"type": "done", "request_id": uuid.uuid4().hex[:12]}
