"""The SQLite index of every Tweede Kamer vote, and the counting that count_votes does over it.

See "Votes index" in docs/architecture.md.
"""

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from govbot.core.errors import InvalidInput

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
-- every party id with each abbreviation it was recorded under
CREATE TABLE IF NOT EXISTS parties (
  party_id TEXT NOT NULL,
  party    TEXT NOT NULL,
  PRIMARY KEY (party_id, party)
);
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
            if db.execute("SELECT 1 FROM parties LIMIT 1").fetchone() is None:
                with db:  # an index built before it had the parties table
                    db.execute(
                        "INSERT OR IGNORE INTO parties"
                        " SELECT DISTINCT party_id, party FROM positions"
                    )

    def meta(self, key: str) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, **values: str | None) -> None:
        """Store these values; None deletes the key."""
        with closing(self.connect()) as db, db:
            for key, value in values.items():
                if value is None:
                    db.execute("DELETE FROM meta WHERE key = ?", (key,))
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value)
                    )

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
                db.executemany(
                    "INSERT OR IGNORE INTO parties VALUES (?, ?)",
                    {(p["party_id"], p["party"]) for p in positions},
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

    def party_ids(self, db: sqlite3.Connection, party: str) -> set[str]:
        """The party ids recorded with this abbreviation or id, case ignored."""
        rows = db.execute(
            "SELECT DISTINCT party_id FROM parties"
            " WHERE party_id = :p OR lower(party) = lower(:p)",
            {"p": party},
        )
        return {r[0] for r in rows}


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


# The side of each party line per selected vote: split when it has both for and against
# (a roll call in which its members differ, or groups merged later that voted apart); members
# who did not take part leave the side of the others.
SIDE = """
CREATE TEMP TABLE side AS
SELECT p.vote, coalesce(l.line, p.party_id) AS line, max(p.party) AS party,
  CASE
    WHEN max(p.position = 'for') AND max(p.position = 'against') THEN 'split'
    WHEN max(p.position = 'for') THEN 'for'
    WHEN max(p.position = 'against') THEN 'against'
    ELSE 'not_participating'
  END AS side
FROM positions p LEFT JOIN line l ON l.party_id = p.party_id
WHERE p.vote IN sel
GROUP BY p.vote, coalesce(l.line, p.party_id)
"""


def tally(
    index: VotesIndex,
    lines: list[dict],
    view: str,
    date_from: date,
    date_to: date,
    match: str | None = None,
    areas: list[str] | None = None,
    vote_type: str | None = None,
    party: str | None = None,
    listed: int = 500,
) -> dict[str, Any]:
    """Count one selection of votes for one view. The counting runs in SQL, so a count over
    every vote since 2008 reads tens of rows into Python; it blocks, so call it in a thread.
    Returns counted, by_member, the newest `listed` votes, the party ids present and the view's
    rows; an unknown party raises InvalidInput."""
    where = ["day BETWEEN ? AND ?"]
    params: list[Any] = [date_from.isoformat(), date_to.isoformat()]
    if vote_type:
        where.append("type = ?")
        params.append(vote_type)
    if areas:
        where.append(f"area IN ({', '.join('?' * len(areas))})")
        params += areas
    if match:
        where.append("id IN (SELECT rowid FROM votes_fts WHERE votes_fts MATCH ?)")
        params.append(match)
    found: dict[str, Any] = {
        k: [] for k in ("parties", "agreement", "periods", "areas")
    }
    with closing(index.connect()) as db:
        db.execute("CREATE TEMP TABLE sel (id INTEGER PRIMARY KEY)")
        db.execute(
            f"INSERT INTO sel SELECT id FROM votes WHERE {' AND '.join(where)}", params
        )
        found["counted"], by_member = db.execute(
            "SELECT count(*), sum(method = 'by_member') FROM votes WHERE id IN sel"
        ).fetchone()
        found["by_member"] = by_member or 0
        found["votes"] = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM votes WHERE id IN sel ORDER BY day DESC, id DESC LIMIT ?",
                (listed,),
            )
        ]
        present = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT party_id FROM positions WHERE vote IN sel"
            )
        }
        found["present"] = present
        line = line_of(lines, present)
        target = None
        if party:
            ids = index.party_ids(db, party)
            if not ids:
                raise InvalidInput(
                    f"The party {party!r} is unknown; use an abbreviation from "
                    "list_parties."
                )
            # every group with that name counts as one line, such as 50PLUS before and
            # after its years outside the chamber
            targets = {line.get(i, i) for i in ids}
            target = min(targets)
            line |= {i: target for i in ids | targets} | {
                i: target for i, held in line.items() if held in targets
            }
        if view == "areas":
            found["areas"] = sorted(
                (
                    {"area": a, "name": n, "counted": c, "adopted": y, "rejected": r}
                    for a, n, c, y, r in db.execute(
                        "SELECT area, max(area_name), count(*), sum(outcome = 'adopted'),"
                        " sum(outcome = 'rejected') FROM votes WHERE id IN sel GROUP BY area"
                    )
                ),
                key=lambda r: (-r["counted"], r["area"] is None, r["area"] or ""),
            )
            return found
        if view == "over_time" and not party:
            found["periods"] = count_periods(
                db.execute("SELECT day, outcome, NULL FROM votes WHERE id IN sel"),
                date_from,
                date_to,
                False,
            )
            return found
        db.execute("CREATE TEMP TABLE line (party_id TEXT PRIMARY KEY, line TEXT)")
        db.executemany("INSERT INTO line VALUES (?, ?)", line.items())
        db.execute(SIDE)
        if target:
            db.execute("CREATE TEMP TABLE own (vote INTEGER PRIMARY KEY, side TEXT)")
            db.execute(
                "INSERT INTO own SELECT vote, side FROM side WHERE line = ?", (target,)
            )
        if view == "over_time":
            found["periods"] = count_periods(
                db.execute(
                    "SELECT v.day, v.outcome, o.side FROM votes v JOIN own o"
                    " ON o.vote = v.id"
                ),
                date_from,
                date_to,
                True,
            )
            return found
        # each line is named as recorded in its newest counted vote
        names = {
            r[0]: r[1]
            for r in db.execute(
                "SELECT s.line, s.party, max(v.day || printf('%012d', v.id))"
                " FROM side s JOIN votes v ON v.id = s.vote GROUP BY s.line"
            )
        }
        if view == "parties":
            found["parties"] = count_parties(
                db.execute(
                    "SELECT line, sum(side = 'for'), sum(side = 'against'),"
                    " sum(side = 'split'), sum(side = 'not_participating')"
                    " FROM side GROUP BY line"
                ),
                names,
            )
        elif view == "agreement":
            found["agreement"] = count_agreement(
                db.execute(
                    "SELECT s.line, sum(s.side = o.side), count(*) FROM side s"
                    " JOIN own o ON o.vote = s.vote WHERE s.line != ?"
                    " AND s.side IN ('for', 'against') AND o.side IN ('for', 'against')"
                    " GROUP BY s.line",
                    (target,),
                ),
                names,
            )
    return found


def count_parties(counts, names: dict[str, str]) -> list[dict]:
    """Rows from (line, for, against, split, not_participating), most often for first."""
    rows = []
    for line, for_, against, split, absent in counts:
        took_part = for_ + against + split
        rows.append(
            {
                "party": names[line],
                "party_id": line,
                "took_part": took_part,
                "for": for_,
                "against": against,
                "split": split,
                "not_participating": absent,
                "for_pct": pct(for_, took_part),
                "against_pct": pct(against, took_part),
            }
        )
    rows.sort(
        key=lambda r: (r["for_pct"] is None, -(r["for_pct"] or 0), r["party"].lower())
    )
    return rows


def count_agreement(counts, names: dict[str, str]) -> list[dict]:
    """Rows from (line, same, both): of the votes in which both the line and the party asked
    for took a side, how often it took the same one."""
    rows = [
        {"party": names[line], "party_id": line, "same": same, "both": both,
         "pct": pct(same, both)}
        for line, same, both in counts
    ]  # fmt: skip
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
    votes, date_from: date, date_to: date, with_party: bool
) -> list[dict]:
    """Per period, from (day, outcome, side) rows: the votes counted, those adopted and the
    share adopted; with a party, only the votes it took part in, with those it voted for and
    their share. Each share has its own field, so a share for is never read as a share
    adopted."""
    unit = period_unit(date_from, date_to)
    rows = {
        p: {"period": p, "counted": 0, "adopted": 0, "for": 0}
        for p in periods_between(date_from, date_to, unit)
    }
    for day, outcome, side in votes:
        if with_party and side == "not_participating":
            continue
        row = rows[period_of(day, unit)]
        row["counted"] += 1
        row["adopted"] += outcome == "adopted"
        row["for"] += side == "for"
    return [
        {
            "period": r["period"],
            "counted": r["counted"],
            "adopted": r["adopted"],
            "adopted_pct": pct(r["adopted"], r["counted"]),
            "for": r["for"] if with_party else None,
            "for_pct": pct(r["for"], r["counted"]) if with_party else None,
        }
        for r in rows.values()
    ]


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
