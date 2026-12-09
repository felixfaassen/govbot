"""facts.sqlite: the facts agent's state, its candidates and the published facts.

The website reads it with `latest` and `by_day`, read-only; only the facts agent writes.
"""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS candidates (
  id       TEXT PRIMARY KEY,       -- law:<law_id>, vote:<vote_id> or speech:<vote_id>
  kind     TEXT NOT NULL,          -- law, vote or speech
  day      TEXT NOT NULL,          -- the day it belongs to, country time zone
  margin   INTEGER,                -- |seats for - seats against|; null for a law
  happened TEXT NOT NULL,          -- date of the vote or of the law's version
  results  TEXT NOT NULL,          -- the tool results, a JSON list
  status   TEXT NOT NULL DEFAULT 'new',  -- new, published or rejected
  reason   TEXT                    -- why it was rejected
);
CREATE TABLE IF NOT EXISTS facts (
  id           TEXT PRIMARY KEY,   -- the candidate's id
  kind         TEXT NOT NULL,
  day          TEXT NOT NULL,
  published_at TEXT NOT NULL,
  fact         TEXT NOT NULL       -- {"nl": {headline, text, sources, question}, "en": {...}}
);
"""


def path() -> Path:
    # data/ is the volume in the container, as for the laws index
    return Path(os.environ.get("GOVBOT_FACTS_DB") or "data/facts.sqlite")


def connect(where: Path | str) -> sqlite3.Connection:
    """A writable connection with the tables in place; ":memory:" for a dry run."""
    if where != ":memory:":
        Path(where).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(where)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def _read(sql: str, args: tuple, where: Path | None) -> list[dict]:
    """Facts for the website; no database yet means no facts."""
    file = where or path()
    if not file.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"file:{file.resolve()}?mode=ro", uri=True)) as db:
            rows = db.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [{"id": r[0], "kind": r[1], "day": r[2], **json.loads(r[3])} for r in rows]


def latest(count: int = 5, where: Path | None = None) -> list[dict]:
    return _read(
        "SELECT id, kind, day, fact FROM facts ORDER BY day DESC, published_at DESC "
        "LIMIT ?",
        (count,),
        where,
    )


def by_day(
    before: str | None = None, days: int = 7, where: Path | None = None
) -> list[tuple[str, list[dict]]]:
    """The facts of the `days` newest days with facts before `before` (all days without it),
    newest day first, each day's facts in the order they were published."""
    facts = _read(
        "SELECT id, kind, day, fact FROM facts WHERE day IN (SELECT DISTINCT day FROM "
        "facts WHERE day < ? ORDER BY day DESC LIMIT ?) "
        "ORDER BY day DESC, published_at",
        (before or "9999-12-31", days),
        where,
    )
    grouped: dict[str, list[dict]] = {}
    for fact in facts:
        grouped.setdefault(fact["day"], []).append(fact)
    return list(grouped.items())
