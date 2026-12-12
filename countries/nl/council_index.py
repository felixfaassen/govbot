"""The SQLite index of every council motion with its member votes, and the counting that
count_council_votes does over it. See "The council votes index" in docs/design-local.md."""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from countries.nl.votes_index import count_periods, pct
from govbot.core.errors import InvalidInput

SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS motions (
  id            INTEGER PRIMARY KEY,
  motion_id     TEXT UNIQUE NOT NULL,
  source        TEXT NOT NULL,
  title         TEXT NOT NULL,
  kind          TEXT NOT NULL,
  outcome       TEXT NOT NULL,
  day           TEXT,
  meeting       TEXT,
  document      TEXT,
  tally_for     INTEGER,
  tally_against INTEGER,
  submitters    TEXT  -- a JSON list; NULL when the source gives none (iBabs)
);
CREATE INDEX IF NOT EXISTS motions_source_day ON motions(source, day);
-- members and groups once each, referred to by number
CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
  id INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS votes (
  motion   INTEGER NOT NULL REFERENCES motions(id) ON DELETE CASCADE,
  person   INTEGER NOT NULL,
  grp      INTEGER,
  position TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS votes_motion ON votes(motion);
CREATE VIRTUAL TABLE IF NOT EXISTS motions_fts USING fts5(
  title, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS motions_ad AFTER DELETE ON motions BEGIN
  DELETE FROM motions_fts WHERE rowid = old.id;
END;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

OUTCOMES = {
    "aangenomen": "adopted",
    "verworpen": "rejected",
    "ingetrokken": "withdrawn",
}
POSITIONS = {"voor": "for", "tegen": "against"}  # an abstention is an absence
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
COLUMNS = (
    "motion_id",
    "source",
    "title",
    "kind",
    "outcome",
    "day",
    "meeting",
    "document",
    "tally_for",
    "tally_against",
    "submitters",
)


def _day(moment: str | None) -> str | None:
    if not moment:
        return None
    return datetime.fromisoformat(moment).astimezone(AMSTERDAM).date().isoformat()


def motion_of(record: dict[str, Any]) -> tuple[dict, list[dict]]:
    """A motion and its member votes as the index keeps them, from one export record."""
    p = record["payload"]
    tally = p.get("tally") or {}
    motion = {
        "motion_id": record["entity_id"],
        "source": record["source_key"],
        "title": p.get("name") or record["entity_id"],
        "kind": "amendment"
        if "amendement" in (p.get("motion_type") or "").lower()
        else "motion",
        "outcome": OUTCOMES.get(p.get("result"), "other"),
        "day": _day(p.get("last_discussed_at") or p.get("date")),
        "meeting": p.get("meeting"),
        "document": (p.get("attachment") or [None])[0],
        "tally_for": tally.get("in_favour"),
        "tally_against": tally.get("against"),
        "submitters": json.dumps(p["parties"]) if p.get("parties") else None,
    }
    votes = [
        {
            "person": v.get("voter") or f"{record['source_key']}:{v.get('voter_name')}",
            "person_name": v.get("voter_name") or v.get("voter") or "",
            "group": v.get("group")
            or (
                f"{record['source_key']}:{v['group_name']}"
                if v.get("group_name")
                else None
            ),
            "group_name": v.get("group_name") or v.get("group") or "",
            "position": POSITIONS[v["option"]],
        }
        for v in p.get("votes") or []
        if v.get("option") in POSITIONS
    ]
    return motion, votes


class CouncilIndex:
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

    def set_meta(self, **values: str | None) -> None:
        """Store these values; None deletes the key."""
        self.put([], **values)

    def put(self, records: list[dict], **meta: str | None) -> None:
        """Apply export records in order, upserts and deletes of motions, and store meta in
        the same transaction, so a cursor never runs ahead of the motions it covers."""
        with closing(self.connect()) as db, db:
            for record in records:
                db.execute(
                    "DELETE FROM motions WHERE motion_id = ?", (record["entity_id"],)
                )
                if record.get("op") == "delete":
                    continue
                motion, votes = motion_of(record)
                cursor = db.execute(
                    f"INSERT INTO motions ({', '.join(COLUMNS)})"
                    f" VALUES ({', '.join('?' * len(COLUMNS))})",
                    [motion[c] for c in COLUMNS],
                )
                db.execute(
                    "INSERT INTO motions_fts (rowid, title) VALUES (?, ?)",
                    (cursor.lastrowid, motion["title"]),
                )
                rows = []
                for v in votes:
                    rows.append(
                        (
                            cursor.lastrowid,
                            _ref(db, "people", v["person"], v["person_name"]),
                            _ref(db, "groups", v["group"], v["group_name"])
                            if v["group"]
                            else None,
                            v["position"],
                        )
                    )
                db.executemany("INSERT INTO votes VALUES (?, ?, ?, ?)", rows)
            for key, value in meta.items():
                if value is None:
                    db.execute("DELETE FROM meta WHERE key = ?", (key,))
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value)
                    )

    def count(self) -> tuple[int, int]:
        with closing(self.connect()) as db:
            motions = db.execute("SELECT count(*) FROM motions").fetchone()[0]
            votes = db.execute("SELECT count(*) FROM votes").fetchone()[0]
        return motions, votes

    def voting_sources(self) -> set[str]:
        """The sources with at least one member vote. Blocks: call it in a thread."""
        with closing(self.connect()) as db:
            return {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT source FROM motions m"
                    " WHERE EXISTS (SELECT 1 FROM votes WHERE motion = m.id)"
                )
            }

    def lookup(self, ids: list[str]) -> dict[str, dict]:
        """Outcome, kind and submitters of the motions among ids that the index holds."""
        if not ids or not self.exists():
            return {}
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT motion_id, kind, outcome, submitters FROM motions"
                f" WHERE motion_id IN ({', '.join('?' * len(ids))})",
                ids,
            )
            return {
                r["motion_id"]: {
                    "kind": r["kind"],
                    "outcome": r["outcome"],
                    "submitters": json.loads(r["submitters"])
                    if r["submitters"]
                    else None,
                }
                for r in rows
            }


def _ref(db: sqlite3.Connection, table: str, ref: str, name: str) -> int:
    """The number of a member or group; its name is the newest given."""
    db.execute(
        f"INSERT INTO {table} (ref, name) VALUES (?, ?)"
        " ON CONFLICT(ref) DO UPDATE SET name = excluded.name",
        (ref, name),
    )
    return db.execute(f"SELECT id FROM {table} WHERE ref = ?", (ref,)).fetchone()[0]


def _plain(group: str) -> str:
    """A group's name as compared: "Partij D66" and "Fractie D66" are D66."""
    name = group.casefold().strip()
    for prefix in ("partij ", "fractie "):
        name = name.removeprefix(prefix)
    return name


# The side of each group per selected motion: split when its members voted both ways;
# members who were absent leave the side of the others. A group is its plain name, so
# "Fractie D66" and "D66" are one line over terms; it shows the first of its names.
SIDE = """
CREATE TEMP TABLE side AS
SELECT v.motion, plain(g.name) AS grp, min(g.name) AS name,
  CASE
    WHEN max(v.position = 'for') AND max(v.position = 'against') THEN 'split'
    WHEN max(v.position = 'for') THEN 'for'
    ELSE 'against'
  END AS side
FROM votes v JOIN groups g ON g.id = v.grp
WHERE v.motion IN sel
GROUP BY v.motion, plain(g.name)
"""


def tally(
    index: CouncilIndex,
    source: str,
    view: str,
    date_from: date,
    date_to: date,
    match: str | None = None,
    party: str | None = None,
    listed: int = 500,
) -> dict[str, Any]:
    """Count the motions with member votes of one source in one view. Groups are counted by
    plain name, so a group keeps its line over terms. Blocks: call it in a thread. An unknown party
    raises InvalidInput."""
    where = [
        "source = ?",
        "day BETWEEN ? AND ?",
        "EXISTS (SELECT 1 FROM votes WHERE motion = motions.id)",
    ]
    params: list[Any] = [source, date_from.isoformat(), date_to.isoformat()]
    if match:
        where.append("id IN (SELECT rowid FROM motions_fts WHERE motions_fts MATCH ?)")
        params.append(match)
    found: dict[str, Any] = {"parties": [], "agreement": [], "periods": []}
    with closing(index.connect()) as db:
        db.execute("CREATE TEMP TABLE sel (id INTEGER PRIMARY KEY)")
        db.execute(
            f"INSERT INTO sel SELECT id FROM motions WHERE {' AND '.join(where)}",
            params,
        )
        db.create_function("plain", 1, _plain, deterministic=True)
        db.execute(SIDE)
        names = dict(db.execute("SELECT grp, min(name) FROM side GROUP BY grp"))
        target = None
        if party:
            target = _plain(party)
            if target not in names:
                raise InvalidInput(
                    f"The group {party!r} did not vote in the motions counted; the groups"
                    f" are: {', '.join(sorted(names.values())) or 'none'}."
                )
            if view == "over_time":  # only the motions the group voted on
                db.execute("DELETE FROM sel WHERE id NOT IN"
                           " (SELECT motion FROM side WHERE grp = ?)", (target,))  # fmt: skip
        found["counted"] = db.execute("SELECT count(*) FROM sel").fetchone()[0]
        found["motions"] = [
            {"motion_id": r[0], "title": r[1], "date": r[2], "outcome": r[3]}
            for r in db.execute(
                "SELECT motion_id, title, day, outcome FROM motions WHERE id IN sel"
                " ORDER BY day DESC, id DESC LIMIT ?",
                (listed,),
            )
        ]
        if view == "over_time":
            found["periods"] = [
                {k: r[k] for k in ("period", "counted", "adopted", "adopted_pct")}
                for r in count_periods(
                    db.execute(
                        "SELECT day, outcome, NULL FROM motions WHERE id IN sel"
                    ),
                    date_from,
                    date_to,
                    False,
                )
            ]
        elif view == "parties":
            rows = [
                {
                    "party": names[grp],
                    "took_part": took,
                    "for": for_,
                    "against": against,
                    "split": split,
                    "for_pct": pct(for_, took),
                    "against_pct": pct(against, took),
                }
                for grp, took, for_, against, split in db.execute(
                    "SELECT grp, count(*), sum(side = 'for'), sum(side = 'against'),"
                    " sum(side = 'split') FROM side GROUP BY grp"
                )
            ]
            rows.sort(key=lambda r: (-(r["for_pct"] or 0), r["party"].lower()))
            found["parties"] = rows
        elif view == "agreement":
            rows = [
                {
                    "party": names[grp],
                    "same": same,
                    "both": both,
                    "pct": pct(same, both),
                }
                for grp, same, both in db.execute(
                    "SELECT s.grp, sum(s.side = o.side), count(*) FROM side s"
                    " JOIN side o ON o.motion = s.motion AND o.grp = ?"
                    " WHERE s.grp != ? AND s.side != 'split' AND o.side != 'split'"
                    " GROUP BY s.grp",
                    (target, target),
                )
            ]
            rows.sort(key=lambda r: (-(r["pct"] or 0), r["party"].lower()))
            found["agreement"] = rows
    return found
