"""A stand-in for govbot.agent:answer with the same events, for tests and for running the
website without a language model: GOVBOT_AGENT=govbot.web.fake_agent:answer."""

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from govbot.agent import cited_counts, step_label, step_outcome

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
    "met 54 stemmen voor en 96 tegen.[1]\n\n"
    "De Eerste Kamer nam op 27 oktober 2026 de motie-Roovers over lokale omroepen aan.[2]",
    "en": "The Goudzwaard motion on nature targets was rejected on 8 December 2026, "
    "54 votes for and 96 against.[1]\n\n"
    "The Senate adopted the Roovers motion on local broadcasters on 27 October 2026.[2]",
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
    },
    {
        "n": 2,
        "title": "Stemmingen moties Wijziging van de Mediawet 2008 in verband met de "
        "versterking van de uitvoering van de publieke mediaopdracht op lokaal niveau",
        "publisher": "Eerste Kamer der Staten-Generaal",
        "url": "https://zoek.officielebekendmakingen.nl/h-ek-20262027-6-6.html",
        "identifier": "h-ek-20262027-6-6",
        "date": "2026-10-27",
        "retrieved_at": "2026-12-09T22:41:55Z",
        "licence": "CC0 1.0",
    },
]
# the recorded votes of countries/nl/examples.yaml, as govbot.agent.chart_vote gives them;
# the Senate vote has no seats per group
POSITIONS = {
    "for": ["50PLUS", "BBB", "CDA", "ChristenUnie", "D66", "FVD",
            "Fractie-Visseren-Hamakers", "OPNL", "PRO", "PvdD", "SGP", "SP", "VVD", "Volt"],
    "against": ["Fractie-Beukering", "Fractie-Van Gasteren", "Fractie-Walenkamp", "JA21",
                "PVV"],
    "not_participating": ["Fractie-Van de Sanden"],
}  # fmt: skip
# the House vote's seats per group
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
    },
    {
        "source": 2,
        "title": "Motie-Roovers c.s. over de verdeelsleutel voor financiering van lokale "
        "omroepen",
        "date": "2026-10-27",
        "outcome": "adopted",
        "seats": False,
        "for": None,
        "against": None,
        "not_participating": None,
        "parties": [
            {"party": party, "position": position}
            for position, parties in POSITIONS.items()
            for party in parties
        ],
    },
]
# recorded count_votes results of the full votes index, their vote lists cut to eight
COUNTS = json.loads(
    (Path(__file__).parent / "fake_counts.json").read_text(encoding="utf-8")
)
# a question naming one of these words gets that view of the recorded counts
COUNT_WORDS = [
    ("agreement", r"hetzelfde|the same"),
    ("over_time_year", r"milieu|environment"),
    ("over_time_months", r"per maand|by month"),
    ("over_time", r"jaren|years"),
    ("areas", r"beleidsterrein|policy area"),
    ("parties", r"klimaat|climate"),
]
COUNT_ANSWERS = {
    "nl": {
        "parties": "In 2026 stemde de Tweede Kamer over 40 moties en amendementen met "
        "“klimaat” in het onderwerp. PRO stemde het vaakst voor (63%), JA21 het minst "
        "vaak (35%).[1]",
        "agreement": "Tussen 1 september en 30 november 2026 stemde de VVD in 84% van de "
        "1594 stemmingen hetzelfde als D66.[1]",
        "over_time": "PRO en zijn voorgangers stemden voor in 70% van de klimaatstemmingen "
        "in 2022 en in 63% in 2026.[1]",
        "over_time_months": "In 2026 stemde de PVV per maand voor in 78% tot 100% van de asielstemmingen.[1]",
        "over_time_year": "PRO stemde voor in 100% van de milieustemmingen in december "
        "2025 en in 50% in december 2026.[1]",
        "areas": "In 2026 vielen de meeste wetsvoorstellen onder Justitie en Veiligheid: 12, "
        "alle aangenomen.[1]",
    },
    "en": {
        "parties": "In 2026 the House voted on 40 motions and amendments with “klimaat” in "
        "the subject. PRO voted for most often (63%), JA21 least often (35%).[1]",
        "agreement": "Between 1 September and 30 November 2026 the VVD voted the same as "
        "D66 in 84% of 1594 votes.[1]",
        "over_time": "PRO and its predecessors voted for in 70% of the climate votes in 2022 "
        "and in 63% in 2026.[1]",
        "over_time_months": "In 2026 the PVV voted for in 78% to 100% of the asylum votes each month.[1]",
        "over_time_year": "PRO voted for in 100% of the environment votes in December 2025 "
        "and in 50% in December 2026.[1]",
        "areas": "In 2026 most bills fell under Justice and Security: 12, all adopted.[1]",
    },
}


def count_event(view: str) -> dict:
    """The sources event of an answer citing the recorded count, built by the agent's own
    cited_counts, so the checks see what the real agent sends."""
    result = COUNTS[view]
    record = result["sources"][result["source"]]
    cited = [record | {"n": 1}]
    calls = [{"tool": "count_votes", "result": json.dumps(result)}]
    counts = cited_counts(calls, {result["source"]: record}, cited)
    return {"type": "sources", "sources": cited, "counts": counts}


# the tool calls each kind of answer shows as steps, with the outcome the agent would give
# the titles the searches before them gave, as the agent's learn_titles keeps them
TITLES = {("law_id", "BWBR0001840"): "Grondwet", ("vote_id", "615100cc"): TITLE}
STEPS = {
    "laws": [
        ("search_laws", {"query": "privacy"}, {"results": [{}, {}], "total": 2}),
        (
            "get_article",
            {"law_id": "BWBR0001840", "article": "10"},
            {"law_id": "BWBR0001840"},
        ),
    ],
    "vote": [
        ("search_votes", {"query": "natuurdoelen"}, {"results": [{}, {}], "total": 2}),
        ("get_vote", {"vote_id": "615100cc"}, {"vote_id": "615100cc"}),
    ],
    "count": [("count_votes", {}, None)],  # the recorded count of the question's view
}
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
    question = messages[-1]["content"]
    view = next(
        (v for v, words in COUNT_WORDS if re.search(words, question, re.IGNORECASE)),
        None,
    )
    # a question about a vote ("stem", "vote", "motie", "motion") gets the recorded vote
    vote = not view and re.search(r"stem|vote|moti", question, re.IGNORECASE)
    for i, (tool, args, result) in enumerate(
        STEPS["count" if view else "vote" if vote else "laws"], 1
    ):
        yield {
            "type": "step",
            "id": i,
            "label": step_label(tool, args, language, titles=TITLES),
        }
        await asyncio.sleep(0.3)
        outcome = step_outcome(tool, json.dumps(result or COUNTS[view]), language)
        yield {"type": "step_done", "id": i, "outcome": outcome}
    text = (
        COUNT_ANSWERS[language][view]
        if view
        else (VOTE_ANSWERS if vote else ANSWERS)[language]
    )
    for word in text.split(" "):
        yield {"type": "text", "text": word + " "}
        await asyncio.sleep(0.01)
    if view:
        yield count_event(view)
    elif vote:
        yield {"type": "sources", "sources": VOTE_SOURCES, "votes": VOTES}
    else:
        yield {"type": "sources", "sources": SOURCES}
    yield {"type": "done", "request_id": uuid.uuid4().hex[:12]}
