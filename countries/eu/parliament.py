"""ParliamentAdapter for the European Union: plenary votes and decisions of the European
Parliament, from its Open Data Portal API. A roll call names every member's vote; members come
with their political group and national party on the day of the vote. Documents and debates are
not served yet: those searches return no results with the portal as the searched source, and an
id is not found. See docs/sources-eu.md.
"""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

from govbot.core.adapters import Change
from govbot.core.config import CountryConfig
from govbot.core.errors import InvalidInput, NotFound, SourceError
from govbot.core.http import SourceClient
from govbot.core.sources import Sources, make_source

API = "https://data.europarl.europa.eu/api/v2"
PORTAL = "https://data.europarl.europa.eu/en/developer-corner/opendata-api"
READER = "https://www.europarl.europa.eu"
FORMAT = {"format": "application/ld+json"}
CHAMBER = "european-parliament"
TERM_START = "2024-07-16"  # the tenth term; groups and seats are served from it
ROLL_CALL = "VOTE_ELECTRONIC_ROLLCALL"
OUTCOMES = {"ADOPTED": "adopted", "REJECTED": "rejected"}
OUTCOME_WORDS = {
    "ADOPTED": "aangenomen",
    "REJECTED": "verworpen",
    "LAPSED": "vervallen",
}
GROUPS = {
    "PPE": "EPP"
}  # the API's French code for the group the EP's own pages call EPP
POSITIONS = {
    "had_voter_favor": "for",
    "had_voter_against": "against",
    "had_voter_abstention": "abstain",
}
VOTE_ID = re.compile(r"^(MTG-PL-\d{4}-\d{2}-\d{2})-DEC-\d+$")
DOC = re.compile(r"(RC-B|A|B)-(\d+)-(\d{4})-(\d{4})")
MINUTES = re.compile(r"(PV-\d+-\d{4}-\d{2}-\d{2}-(?:RCV|VOT))")
# the votes that decide an item: an agreement with the Council is tabled as an amendment too
FINAL = re.compile(
    r"voorlopig akkoord|gehele tekst|voorstel van de commissie|^ontwerp",
    re.IGNORECASE,
)
MARKS = re.compile(r"\s*\*+I*\s*$")  # the procedure stars after a title: ***I
BATCH = 100  # ids per members or bodies request, well under the URL limit
PARALLEL = 6
UNKNOWN_GROUP = "fractie onbekend"
CUT_NOTE = (
    "The search stopped before it had read every sitting in the range: narrow date_from and "
    "date_to to search the rest."
)
DEADLINE = 20  # seconds a search spends before it answers with what it has
READ_DEADLINE = 12  # of which reading the sittings' vote items, newest first


def _label(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("nl") or value.get("en") or value.get("mul") or ""
    return MARKS.sub("", str(value or "")).strip()


def _last(uri: str | None) -> str:
    return (uri or "").rsplit("/", 1)[-1]


def _number(docs: str) -> str | None:
    """The document number as the Parliament writes it: eli/dl/doc/A-10-2025-0272 is
    A10-0272/2025."""
    found = DOC.search(docs or "")
    return f"{found[1]}{found[2]}-{found[4]}/{found[3]}" if found else None


def _outcome_text(decision: dict) -> str:
    """The outcome in words, with the counts where the vote has them."""
    status = _last(decision.get("decision_outcome"))
    text = OUTCOME_WORDS.get(status, status.lower())
    if decision.get("number_of_votes_favor") is not None:
        text += (
            f" ({decision['number_of_votes_favor']} voor, "
            f"{decision.get('number_of_votes_against', 0)} tegen, "
            f"{decision.get('number_of_votes_abstention', 0)} onthoudingen)"
        )
    return text


def _final(decision: dict) -> bool:
    return bool(FINAL.search(_label(decision.get("referenceText"))))


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", text.casefold()) if len(w) > 1]


def _no_bills(args: dict[str, Any]) -> None:
    if args.get("type") == "bill":
        raise InvalidInput("The European Parliament has no bills; search without type.")


class Adapter:
    def __init__(self, config: CountryConfig, http: SourceClient):
        self.config = config
        self.http = http
        self.parliament = config.section("parliament")
        self._meps: dict[str, dict] = {}
        self._bodies: dict[str, dict] = {}
        self._day = ""  # members and bodies are kept for this day
        self._limit = asyncio.Semaphore(PARALLEL)

    # ------------------------------------------------------------------ requests

    async def _data(self, path: str, **params: str) -> list[dict[str, Any]]:
        url = f"{API}/{path}"
        async with self._limit:
            response = await self.http.get(url, params | FORMAT)
        if response.status in (204, 404):
            return []
        if response.status != 200:
            raise SourceError(
                f"European Parliament API answered {response.status}",
                url=url,
                status=response.status,
            )
        try:
            return json.loads(response.content).get("data", [])
        except ValueError as e:
            raise SourceError(f"unreadable API result: {e}", url=url) from e

    async def _sittings(self, date_from: str, date_to: str) -> list[str]:
        """Plenary sittings in the range, newest first."""
        years = range(int(date_from[:4]), int(date_to[:4]) + 1)
        found = await asyncio.gather(
            *(self._data("meetings", year=str(y)) for y in years)
        )
        return sorted(
            (
                m["activity_id"]
                for meetings in found
                for m in meetings
                if m.get("activity_id", "").startswith("MTG-PL-")
                and date_from <= m.get("activity_date", "") <= date_to
            ),
            reverse=True,
        )

    async def _items(self, sitting: str) -> list[dict]:
        return await self._data(f"meetings/{sitting}/vote-results")

    async def _decisions(self, sitting: str) -> dict[str, dict]:
        rows = await self._data(f"meetings/{sitting}/decisions")
        return {_last(d["id"]): d for d in rows if d.get("type") == "Vote"}

    async def _load(self, store: dict, path: str, ids: set[str]) -> None:
        """Fetch the members or bodies not yet known today, a batch of ids per request."""
        if self._day != (today := self.config.today().isoformat()):
            self._meps.clear()
            self._bodies.clear()
            self._day = today
        missing = sorted(ids - set(store))
        batches = [missing[i : i + BATCH] for i in range(0, len(missing), BATCH)]
        for rows in await asyncio.gather(
            *(self._data(f"{path}/{','.join(b)}") for b in batches)
        ):
            store.update({r["identifier"]: r for r in rows})

    # ------------------------------------------------------------------ records

    def _source(self, decision: dict, title: str, sources: Sources) -> int:
        """The roll-call minutes for a roll call, the vote minutes for other votes."""
        recorded = " ".join(decision.get("recorded_in_a_realization_of") or [])
        minutes = MINUTES.search(recorded)
        url = (
            f"{READER}/doceo/document/{minutes[1]}_NL.html"
            if minutes
            else f"{READER}/plenary/nl/votes.html"
        )
        return sources.add(
            make_source(
                title=title,
                publisher=self.parliament["publisher"],
                url=url,
                identifier=decision["activity_id"],
                date=decision["activity_date"],
                retrieved_at=datetime.now(UTC),
                licence=self.parliament["licence"],
            )
        )

    def _case(self, decision: dict, item: dict | None) -> dict[str, Any]:
        heading = _label((item or {}).get("activity_label"))
        part = _label(decision.get("referenceText")) or _label(
            decision.get("activity_label")
        )
        docs = (item or {}).get("based_on_a_realization_of") or decision.get(
            "decided_on_a_realization_of"
        )
        number = _number(" ".join(docs or []))
        if "decisionAboutId" in decision and not _final(decision):
            kind = "amendment"
        elif number and number.startswith("A"):
            kind = "report"
        elif number:
            kind = "motion"
        else:
            kind = "other"
        return {
            "case_id": _last((item or {}).get("id")) or decision["activity_id"],
            "number": number,
            "title": " – ".join(t for t in (heading, part) if t),
            "type": kind,
        }

    def _vote(self, decision: dict, item: dict | None, sources: Sources) -> dict:
        case = self._case(decision, item)
        return {
            "vote_id": decision["activity_id"],
            "date": decision["activity_date"],
            "outcome": OUTCOMES.get(_last(decision.get("decision_outcome")), "other"),
            "method": "by_member",
            "for": decision.get("number_of_votes_favor"),
            "against": decision.get("number_of_votes_against"),
            "abstain": decision.get("number_of_votes_abstention"),
            "case": case,
            "source": self._source(decision, case["title"], sources),
            "debate": None,
            "chamber": CHAMBER,
        }

    def _decision(self, decision: dict, item: dict | None, sources: Sources) -> dict:
        case = self._case(decision, item)
        status = _last(decision.get("decision_outcome"))
        roll_call = _last(decision.get("decision_method")) == ROLL_CALL
        return {
            "decision_id": decision["activity_id"],
            "date": decision["activity_date"],
            "outcome": OUTCOMES.get(status, "other"),
            "outcome_text": _outcome_text(decision),
            "case": case,
            "vote_id": decision["activity_id"] if roll_call else None,
            "source": self._source(decision, case["title"], sources),
            "chamber": CHAMBER,
        }

    # ------------------------------------------------------------------ members

    @staticmethod
    def _member_of(mep: dict, kind: str, day: str) -> str | None:
        for m in mep.get("hasMembership", []):
            during = m.get("memberDuring") or {}
            if (
                m.get("membershipClassification", "").endswith("/" + kind)
                and during.get("startDate", "9999") <= day
                and day <= (during.get("endDate") or "9999")
            ):
                return _last(m.get("organization"))
        return None

    def _group(self, org: str | None) -> str:
        label = self._bodies.get(org or "", {}).get("label", "")
        # a few members have no group in the source on some days, chairs among them
        return GROUPS.get(label, label) or UNKNOWN_GROUP

    def _national(self, org: str | None) -> str:
        body = self._bodies.get(org or "", {})
        name, short = _label(body.get("prefLabel")), body.get("label", "")
        # a label of one letter is a Danish ballot letter, not an abbreviation
        return f"{name} ({short})" if len(short) > 1 and short != name else name

    async def _members(self, decision: dict) -> list[dict]:
        """Every member's vote, with the group and national party on the day."""
        day = decision["activity_date"]
        voted = {
            _last(person): position
            for key, position in POSITIONS.items()
            for person in decision.get(key) or []
        }
        await self._load(self._meps, "meps", set(voted))
        found = [
            (
                person,
                position,
                mep := self._meps.get(person, {}),
                self._member_of(mep, "EU_POLITICAL_GROUP", day),
                self._member_of(mep, "NATIONAL_POLITICAL_GROUP", day),
            )
            for person, position in voted.items()
        ]
        await self._load(
            self._bodies,
            "corporate-bodies",
            {org for f in found for org in f[3:] if org},
        )
        members = [
            {
                "name": " ".join(
                    n for n in (mep.get("givenName"), mep.get("familyName")) if n
                )
                or mep.get("label", person),
                "party": self._group(group),
                "national_party": self._national(national),
                "position": position,
            }
            for person, position, mep, group, national in found
        ]
        return sorted(members, key=lambda m: (m["party"], m["name"]))

    @staticmethod
    def _matches(member: dict, party: str) -> bool:
        """A member of the group, or of the national party by name or abbreviation."""
        wanted = party.casefold()
        national = member["national_party"].casefold()
        return (
            member["party"].casefold() == wanted
            or national == wanted
            or national.endswith(f"({wanted})")
            or national.startswith(f"{wanted} (")
        )

    # ------------------------------------------------------------------ searches

    def _range(self, args: dict[str, Any]) -> tuple[str, str]:
        today = self.config.today()
        date_to = args.get("date_to") or today.isoformat()
        # each sitting is a request or two: the default range keeps a search within seconds
        date_from = args.get("date_from") or (today - timedelta(days=91)).isoformat()
        if date_from > date_to:
            raise InvalidInput("date_from is after date_to.")
        return date_from, date_to

    async def _walk(self, args: dict[str, Any], roll_calls: bool, cut: list[bool]):
        """(decision, item) pairs for a search, best match first: items by the number of
        query words in their Dutch and English title, then newest first; within an item the
        final vote before the amendments. Stops at the deadline, and then appends to `cut`."""
        started = time.monotonic()
        sittings = await self._sittings(*self._range(args))
        # newest first, one at a time: the client asks a host one request at a time anyway
        all_items = []
        for sitting in sittings:
            if time.monotonic() - started > READ_DEADLINE:
                sittings = sittings[: len(all_items)]
                cut.append(True)
                break
            all_items.append(await self._items(sitting))
        words = _words(args.get("query") or "")
        number = (args.get("case_number") or "").replace(" ", "").casefold()
        ranked = []
        for sitting, items in zip(sittings, all_items, strict=True):
            for item in items:
                label = item.get("activity_label")
                titles = [_label(label)] + (
                    [label.get("en", "")] if isinstance(label, dict) else []
                )
                title = " ".join(titles).casefold()
                score = sum(w in title for w in words)
                docs = " ".join(item.get("based_on_a_realization_of") or [])
                if not item.get("consists_of") or (words and not score):
                    continue
                if number and (_number(docs) or "").casefold() != number:
                    continue
                ranked.append((score, sitting, item))
        ranked.sort(key=lambda r: r[1], reverse=True)
        ranked.sort(key=lambda r: r[0], reverse=True)  # stable: newest first per score
        decisions: dict[str, dict[str, dict]] = {}
        for _, sitting, item in ranked:
            if time.monotonic() - started > DEADLINE:
                cut.append(True)
                return
            if sitting not in decisions:
                decisions[sitting] = await self._decisions(sitting)
            found = [
                decisions[sitting][_last(d)]
                for d in item["consists_of"]
                if _last(d) in decisions[sitting]
            ]
            if roll_calls:
                found = [
                    d for d in found if _last(d.get("decision_method")) == ROLL_CALL
                ]
            found.sort(
                key=lambda d: (not _final(d), float(d.get("activity_order") or 0))
            )
            for d in found:
                yield d, item

    def _page(
        self,
        results: list[dict],
        offset: int,
        more: bool,
        cut: list[bool],
        sources: Sources,
    ) -> dict[str, Any]:
        """The page asked for, with only its own sources; the total is unknown when more
        follow or the search stopped early, as the API has no search that counts."""
        page, kept = results[offset:], Sources()
        for r in page:
            r["source"] = kept.add(sources[r["source"]])
        return {
            "results": page,
            "total": None if more or cut else len(results),
            "next_offset": offset + len(page) if more else None,
            "note": CUT_NOTE if cut else None,
            "sources": list(kept) or self._collection(),
        }

    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        _no_bills(args)
        offset, limit = args.get("offset", 0), args.get("limit", 10)
        party, position = args.get("party"), args.get("position")
        sources, results, more, cut = Sources(), [], False, []
        async for decision, item in self._walk(args, roll_calls=True, cut=cut):
            vote = self._vote(decision, item, sources)
            if args.get("outcome") and vote["outcome"] != args["outcome"]:
                continue
            if args.get("type") and vote["case"]["type"] != args["type"]:
                continue
            if party:
                mine = [
                    m for m in await self._members(decision) if self._matches(m, party)
                ]
                took = {m["position"] for m in mine}
                # the party's position as get_vote gives it: its one position, else split
                if not mine or (
                    position and (took.pop() if len(took) == 1 else "split") != position
                ):
                    continue
            if len(results) == offset + limit:
                more = True
                break
            results.append(vote)
        return self._page(results, offset, more, cut, sources)

    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]:
        _no_bills(args)
        offset, limit = args.get("offset", 0), args.get("limit", 10)
        sources, results, more, cut = Sources(), [], False, []
        async for decision, item in self._walk(args, roll_calls=False, cut=cut):
            found = self._decision(decision, item, sources)
            if args.get("outcome") and found["outcome"] != args["outcome"]:
                continue
            if args.get("type") and found["case"]["type"] != args["type"]:
                continue
            if len(results) == offset + limit:
                more = True
                break
            results.append(found)
        return self._page(results, offset, more, cut, sources)

    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]:
        vote_id = args["vote_id"]
        found = VOTE_ID.match(vote_id)
        if not found:
            raise NotFound(f"There is no European Parliament vote {vote_id}.")
        decisions, items = await asyncio.gather(
            self._decisions(found[1]), self._items(found[1])
        )
        decision = decisions.get(vote_id)
        if not decision or _last(decision.get("decision_method")) != ROLL_CALL:
            raise NotFound(
                f"There is no European Parliament roll-call vote {vote_id}; only a roll call "
                "has a vote per member. search_decisions gives the outcome of other votes."
            )
        item_id = _last((decision.get("inverse_consists_of") or [""])[0])
        item = next((i for i in items if _last(i.get("id")) == item_id), None)
        sources = Sources()
        vote = self._vote(decision, item, sources)
        members = await self._members(decision)
        grouped: dict[str, list[str]] = {}
        for m in members:
            grouped.setdefault(m["party"], []).append(m["position"])
        return {
            "vote_id": vote_id,
            "date": vote["date"],
            "outcome": vote["outcome"],
            "outcome_text": _outcome_text(decision),
            "method": "by_member",
            "case": vote["case"],
            "totals": {
                "for": vote["for"],
                "against": vote["against"],
                "abstain": vote["abstain"],
                "not_participating": 0,  # the API lists the members who voted only
            },
            "parties": [
                {
                    "party": party,
                    "seats": len(positions),
                    "position": positions[0] if len(set(positions)) == 1 else "split",
                }
                for party, positions in sorted(grouped.items())
            ],
            "members": members,
            "source": vote["source"],
            "sources": list(sources),
            "debate": None,
            "chamber": CHAMBER,
        }

    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]:
        today = self.config.today().isoformat()
        day = args.get("date") or today
        if day < TERM_START:
            return {
                "parties": [],
                "sources": self._collection(),
                "seats_note": f"Only the groups of the current term, from {TERM_START}, "
                "are served.",
            }
        bodies = await self._data("corporate-bodies/show-current")
        groups = {
            b["identifier"]
            for b in bodies
            if b.get("classification", "").endswith("/EU_POLITICAL_GROUP")
        }
        await self._load(self._bodies, "corporate-bodies", groups)
        seats: dict[str, int] = {}
        if day == today:
            for mep in await self._data("meps/show-current"):
                code = mep.get("api:political-group") or ""
                seats[GROUPS.get(code, code)] = seats.get(GROUPS.get(code, code), 0) + 1
        sources = Sources()
        n = sources.add(
            make_source(
                title="Europees Parlement: leden per fractie",
                publisher=self.parliament["publisher"],
                url=f"{READER}/meps/nl/full-list/all",
                identifier="meps/show-current",
                date=today,
                retrieved_at=datetime.now(UTC),
                licence=self.parliament["licence"],
            )
        )
        parties = [
            {
                "party_id": org,
                "abbreviation": self._group(org),
                "name": _label(self._bodies.get(org, {}).get("prefLabel"))
                or self._group(org),
                "seats": seats.get(self._group(org)) if day == today else None,
                "seated_from": TERM_START,
                "seated_until": None,
                "source": n,
            }
            for org in groups
        ]
        return {
            "parties": sorted(parties, key=lambda p: (-(p["seats"] or 0), p["name"])),
            "sources": list(sources),
            "seats_note": None
            if day == today
            else "The seats per group are known for today only.",
        }

    # ------------------------------------------------------------------ not served yet

    def _collection(self) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        return [
            make_source(
                title="Europees Parlement: open data",
                publisher=self.parliament["publisher"],
                url=PORTAL,
                identifier="EP open data",
                date=now.date(),
                retrieved_at=now,
                licence=self.parliament["licence"],
            )
        ]

    def _empty(self, **extra: Any) -> dict[str, Any]:
        return {
            "results": [],
            "total": 0,
            "next_offset": None,
            **extra,
            "sources": self._collection(),
        }

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._empty()

    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._empty()

    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]:
        today = self.config.today()
        return self._empty(
            searched={
                "date_from": args.get("date_from")
                or (today - timedelta(days=365)).isoformat(),
                "date_to": args.get("date_to") or today.isoformat(),
            }
        )

    async def get_document(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(
            f"There is no European Parliament document {args['document_id']}."
        )

    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]:
        raise NotFound(f"There is no European Parliament report {args['report_id']}.")

    async def count_votes(self, args: dict[str, Any]) -> dict[str, Any]:
        today = self.config.today()
        selection = {
            "view": args.get("view", "parties"),
            "date_from": args.get("date_from")
            or date(today.year - 1, today.month, min(today.day, 28)).isoformat(),
            "date_to": args.get("date_to") or today.isoformat(),
        }
        return {
            "view": selection["view"],
            "selection": selection
            | {k: args[k] for k in ("query", "area", "type", "party") if k in args},
            "counted": 0,
            "by_member": 0,
            "data_until": today.isoformat(),
            "parties": [],
            "agreement": [],
            "periods": [],
            "areas": [],
            "changes": [],
            "source": 0,
            "votes": [],
            "sources": self._collection(),
        }

    async def changes(self, cursor: str | None) -> AsyncIterator[Change]:
        return
        yield  # makes this an async generator
