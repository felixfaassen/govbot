"""A stand-in for govbot.agent:answer with the same events, for tests and for running the
website without a language model: GOVBOT_AGENT=govbot.web.fake_agent:answer."""

import asyncio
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
    yield {"type": "status", "text": STATUS[language]}
    await asyncio.sleep(0.2)
    for word in ANSWERS[language].split(" "):
        yield {"type": "text", "text": word + " "}
        await asyncio.sleep(0.01)
    yield {"type": "sources", "sources": SOURCES}
    yield {"type": "done", "request_id": uuid.uuid4().hex[:12]}
