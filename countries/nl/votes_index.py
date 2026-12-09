"""The SQLite index of every Tweede Kamer vote, and the counting that count_votes does over it.

See "Votes index" in docs/architecture.md.
"""

import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import yaml

SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS votes (
  id            INTEGER PRIMARY KEY,
  vote_id       TEXT UNIQUE NOT NULL,
  day           TEXT NOT NULL,
  case_number   TEXT,
  subject       TEXT NOT NULL,
  type          TEXT NOT NULL,
  outcome       TEXT NOT NULL,
  method        TEXT NOT NULL,
  seats_for     INTEGER NOT NULL,
  seats_against INTEGER NOT NULL,
  area          TEXT,
  area_name     TEXT,
  url           TEXT NOT NULL,
  changed       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS votes_day ON votes(day);
-- one row per party, and per member for a roll call
CREATE TABLE IF NOT EXISTS positions (
  vote     INTEGER NOT NULL REFERENCES votes(id) ON DELETE CASCADE,
  party_id TEXT NOT NULL,
  party    TEXT NOT NULL,
  position TEXT NOT NULL,
  seats    INTEGER NOT NULL,
  member   TEXT
);
CREATE INDEX IF NOT EXISTS positions_vote ON positions(vote);
CREATE VIRTUAL TABLE IF NOT EXISTS votes_fts USING fts5(
  subject, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS votes_ad AFTER DELETE ON votes BEGIN
  DELETE FROM votes_fts WHERE rowid = old.id;
END;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

VOTE_COLUMNS = (
    "vote_id",
    "day",
    "case_number",
    "subject",
    "type",
    "outcome",
    "method",
    "seats_for",
    "seats_against",
    "area",
    "area_name",
    "url",
    "changed",
)
SIDES = ("for", "against")


class VotesIndex:
    def __init__(self, path: Path):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.is_file()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def create(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript(SCHEMA)

    def meta(self, key: str) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, **values: str) -> None:
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", values.items())

    def put(self, votes: list[tuple[dict, list[dict]]], gone: list[str] = ()) -> None:
        """Replace these votes with their positions and delete the gone ones, in one
        transaction."""
        with closing(self.connect()) as db, db:
            for vote_id in [*gone, *(v["vote_id"] for v, _ in votes)]:
                db.execute("DELETE FROM votes WHERE vote_id = ?", (vote_id,))
            for vote, positions in votes:
                cursor = db.execute(
                    f"INSERT INTO votes ({', '.join(VOTE_COLUMNS)})"
                    f" VALUES ({', '.join('?' * len(VOTE_COLUMNS))})",
                    [vote[c] for c in VOTE_COLUMNS],
                )
                db.execute(
                    "INSERT INTO votes_fts (rowid, subject) VALUES (?, ?)",
                    (cursor.lastrowid, vote["subject"]),
                )
                db.executemany(
                    "INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            cursor.lastrowid,
                            p["party_id"],
                            p["party"],
                            p["position"],
                            p["seats"],
                            p["member"],
                        )
                        for p in positions
                    ],
                )

    def count(self) -> tuple[int, int]:
        with closing(self.connect()) as db:
            votes = db.execute("SELECT count(*) FROM votes").fetchone()[0]
            rows = db.execute("SELECT count(*) FROM positions").fetchone()[0]
        return votes, rows

    def areas(self) -> dict[str, str]:
        """Every committee a vote is counted under: abbreviation and name."""
        with closing(self.connect()) as db:
            return dict(
                db.execute(
                    "SELECT area, max(area_name) FROM votes WHERE area IS NOT NULL"
                    " GROUP BY area ORDER BY area"
                ).fetchall()
            )

    def party_ids(self, party: str) -> set[str]:
        """The party ids recorded with this abbreviation or id, case ignored."""
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT DISTINCT party_id FROM positions"
                " WHERE party_id = :p OR lower(party) = lower(:p)",
                {"p": party},
            )
            return {r[0] for r in rows}

    def select(
        self,
        date_from: str,
        date_to: str,
        match: str | None = None,
        areas: list[str] | None = None,
        vote_type: str | None = None,
    ) -> tuple[list[dict], dict[int, list[dict]]]:
        """The votes in the selection, newest first, and their positions per vote."""
        where = ["day BETWEEN ? AND ?"]
        params: list[Any] = [date_from, date_to]
        if vote_type:
            where.append("type = ?")
            params.append(vote_type)
        if areas:
            where.append(f"area IN ({', '.join('?' * len(areas))})")
            params += areas
        if match:
            where.append("id IN (SELECT rowid FROM votes_fts WHERE votes_fts MATCH ?)")
            params.append(match)
        clause = " AND ".join(where)
        with closing(self.connect()) as db:
            votes = [
                dict(r)
                for r in db.execute(
                    f"SELECT * FROM votes WHERE {clause} ORDER BY day DESC, id DESC",
                    params,
                )
            ]
            positions: dict[int, list[dict]] = defaultdict(list)
            for r in db.execute(
                "SELECT vote, party_id, party, position FROM positions"
                f" WHERE vote IN (SELECT id FROM votes WHERE {clause})",
                params,
            ):
                positions[r[0]].append(
                    {"party_id": r[1], "party": r[2], "position": r[3]}
                )
        return votes, positions


# Party lines: a group that renames or merges continues the line of the groups it follows.


def load_lines(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or []


def line_of(lines: list[dict], present: set[str]) -> dict[str, str]:
    """Per party id that a later group follows, the newest of those later groups among the
    present ones. A group no present group follows stays its own line, so the groups GL and
    PvdA keep their own rows in a period before they merged."""
    after = {
        earlier["party_id"]: entry["party_id"]
        for entry in lines
        for earlier in entry["follows"]
    }
    found = {}
    for party_id in after:
        line = current = party_id
        while current in after:
            current = after[current]
            if current in present:
                line = current
        if line != party_id:
            found[party_id] = line
    return found


def changes(lines: list[dict], present: set[str]) -> list[dict]:
    """The renames and mergers between present groups, oldest first."""
    return sorted(
        (
            entry
            for entry in lines
            if entry["party_id"] in present
            and any(e["party_id"] in present for e in entry["follows"])
        ),
        key=lambda e: str(e["date"]),
    )


# Counting. Each vote counts once per party line, whatever its seats.


def pct(part: int, whole: int) -> int | None:
    """part of whole in whole percent, halves rounded up; None without a whole."""
    return (200 * part + whole) // (2 * whole) if whole else None


def sides(
    votes: list[dict], positions: dict[int, list[dict]], lines: dict[str, str]
) -> tuple[dict[int, dict[str, str]], dict[str, str]]:
    """Per vote, the position of every party line, and the name of each line as recorded in
    its newest counted vote. Members who did not take part leave the side of the others; a line
    with both for and against in a vote (a roll call in which its members differ, or groups
    merged later that voted apart) is split there."""
    found: dict[int, dict[str, str]] = {}
    names: dict[str, str] = {}
    for vote in votes:  # newest first
        held: dict[str, set[str]] = defaultdict(set)
        for p in positions.get(vote["id"], []):
            line = lines.get(p["party_id"], p["party_id"])
            held[line].add(p["position"])
            names.setdefault(line, p["party"])
        found[vote["id"]] = {
            line: "split"
            if set(SIDES) <= held_
            else next(iter(held_ - {"not_participating"} or held_))
            for line, held_ in held.items()
        }
    return found, names


def count_parties(
    by_vote: dict[int, dict[str, str]], names: dict[str, str]
) -> list[dict]:
    counts: dict[str, dict[str, int]] = defaultdict(
        lambda: dict.fromkeys(("for", "against", "split", "not_participating"), 0)
    )
    for positions in by_vote.values():
        for line, position in positions.items():
            counts[line][position] += 1
    rows = []
    for line, c in counts.items():
        took_part = c["for"] + c["against"] + c["split"]
        rows.append(
            {
                "party": names[line],
                "party_id": line,
                "took_part": took_part,
                **c,
                "for_pct": pct(c["for"], took_part),
                "against_pct": pct(c["against"], took_part),
            }
        )
    rows.sort(
        key=lambda r: (r["for_pct"] is None, -(r["for_pct"] or 0), r["party"].lower())
    )
    return rows


def count_agreement(
    by_vote: dict[int, dict[str, str]], names: dict[str, str], party: str
) -> list[dict]:
    """Per other line, of the votes in which both it and party took a side, how often it took
    the same one."""
    same: dict[str, int] = defaultdict(int)
    both: dict[str, int] = defaultdict(int)
    for positions in by_vote.values():
        own = positions.get(party)
        if own not in SIDES:
            continue
        for line, position in positions.items():
            if line != party and position in SIDES:
                both[line] += 1
                same[line] += position == own
    rows = [
        {
            "party": names[line],
            "party_id": line,
            "same": same[line],
            "both": n,
            "pct": pct(same[line], n),
        }
        for line, n in both.items()
    ]
    rows.sort(key=lambda r: (-r["pct"], r["party"].lower()))
    return rows


def period_of(day: str, unit: str) -> str:
    if unit == "month":
        return day[:7]
    if unit == "quarter":
        return f"{day[:4]}-Q{(int(day[5:7]) - 1) // 3 + 1}"
    return day[:4]


def period_unit(date_from: date, date_to: date) -> str:
    """Months for a span up to a year, quarters up to four years, years beyond."""
    days = (date_to - date_from).days
    return "month" if days <= 366 else "quarter" if days <= 1461 else "year"


def periods_between(date_from: date, date_to: date, unit: str) -> list[str]:
    found, year, month = [], date_from.year, date_from.month
    while (year, month) <= (date_to.year, date_to.month):
        label = period_of(f"{year:04d}-{month:02d}-01", unit)
        if label not in found:
            found.append(label)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return found


def count_periods(
    votes: list[dict],
    by_vote: dict[int, dict[str, str]],
    date_from: date,
    date_to: date,
    party: str | None,
) -> list[dict]:
    """Per period: the votes counted, those adopted and the share adopted; with party, only the
    votes it took part in, with those it voted for and their share. Each share has its own
    field, so a share for is never read as a share adopted."""
    unit = period_unit(date_from, date_to)
    rows = {
        p: {"period": p, "counted": 0, "adopted": 0, "for": 0}
        for p in periods_between(date_from, date_to, unit)
    }
    for vote in votes:
        position = by_vote[vote["id"]].get(party) if party else None
        if party and position in (None, "not_participating"):
            continue
        row = rows[period_of(vote["day"], unit)]
        row["counted"] += 1
        row["adopted"] += vote["outcome"] == "adopted"
        row["for"] += position == "for"
    return [
        {
            "period": r["period"],
            "counted": r["counted"],
            "adopted": r["adopted"],
            "adopted_pct": pct(r["adopted"], r["counted"]),
            "for": r["for"] if party else None,
            "for_pct": pct(r["for"], r["counted"]) if party else None,
        }
        for r in rows.values()
    ]


def count_areas(votes: list[dict]) -> list[dict]:
    rows: dict[str | None, dict] = {}
    for vote in votes:
        row = rows.setdefault(
            vote["area"],
            {
                "area": vote["area"],
                "name": vote["area_name"],
                "counted": 0,
                "adopted": 0,
                "rejected": 0,
            },
        )
        row["counted"] += 1
        row["adopted"] += vote["outcome"] == "adopted"
        row["rejected"] += vote["outcome"] == "rejected"
    return sorted(
        rows.values(), key=lambda r: (-r["counted"], r["area"] is None, r["area"] or "")
    )


# Reading votes from the source


def committee(committees: dict[str, tuple[str, str]], commissie_id: str | None):
    """(abbreviation, name) of a committee; None for the plenary (TK) or an unknown id."""
    found = committees.get(commissie_id or "")
    return found if found and found[0] not in (None, "TK") else None


def area_of(
    zaken: list[dict], debate: dict | None, committees: dict[str, tuple[str, str]]
) -> tuple[str, str] | None:
    """The committee of the debate in which the motion or amendment was submitted; for a
    plenary debate the committee among its actors; without such a debate, the committee of the
    case itself or of the bill or budget in its dossier."""
    if debate:
        actors = sorted(
            debate.get("ActiviteitActor") or [],
            key=lambda a: a.get("Relatie") != "Voortouwcommissie",
        )
        for commissie_id in [debate.get("Voortouwcommissie_Id")] + [
            a.get("Commissie_Id") for a in actors
        ]:
            if found := committee(committees, commissie_id):
                return found
    cases = list(zaken) + [
        z
        for zaak in zaken
        for k in zaak.get("Kamerstukdossier") or []
        for z in k.get("Zaak") or []
    ]
    for zaak in cases:
        for actor in zaak.get("ZaakActor") or []:
            if actor.get("Relatie") == "Voortouwcommissie" and (
                found := committee(committees, actor.get("Commissie_Id"))
            ):
                return found
    return None
