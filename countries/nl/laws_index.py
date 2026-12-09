"""The SQLite FTS5 index over the laws in force today.

See "Full-text index for laws" in docs/architecture.md.
"""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from countries.nl.laws_xml import Law

SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS laws (
  law_id       TEXT PRIMARY KEY,
  title        TEXT NOT NULL,
  short_title  TEXT,
  type         TEXT NOT NULL,
  version_date TEXT NOT NULL,
  valid_until  TEXT,
  xml_url      TEXT NOT NULL,
  modified     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS articles (
  id          INTEGER PRIMARY KEY,
  law_id      TEXT NOT NULL REFERENCES laws(law_id) ON DELETE CASCADE,
  label       TEXT,
  heading     TEXT,
  path        TEXT NOT NULL,
  anchor      TEXT NOT NULL,
  juriconnect TEXT NOT NULL,
  position    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS articles_law ON articles(law_id, label);
CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
  law_title, heading, text,
  tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
  DELETE FROM articles_fts WHERE rowid = old.id;
END;
CREATE TABLE IF NOT EXISTS scheduled (
  law_id     TEXT NOT NULL,
  valid_from TEXT NOT NULL,
  xml_url    TEXT NOT NULL,
  PRIMARY KEY (law_id, valid_from)
);
CREATE TABLE IF NOT EXISTS index_reports (
  refreshed_at TEXT PRIMARY KEY,
  report_json  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO articles_fts(articles_fts, rank) VALUES ('rank', 'bm25(10.0, 5.0, 1.0)');
"""

SEARCH = """
SELECT * FROM (
  SELECT a.id, a.law_id, a.label, a.heading, a.anchor, a.juriconnect,
         l.title, l.type, l.version_date,
         f.rank * CASE l.type WHEN 'act' THEN 2.0 ELSE 1.0 END AS rank,
         ROW_NUMBER() OVER (PARTITION BY a.law_id ORDER BY f.rank, a.position) AS n
  FROM (
    -- shortcut: only the 1000 best matches by bm25 are ranked and counted, so a search on
    -- common words stays fast; an act just past them is not lifted by its boost
    SELECT rowid, rank FROM articles_fts
    WHERE articles_fts MATCH :query
      AND (:type IS NULL OR rowid IN (
        SELECT a.id FROM articles AS a JOIN laws AS l ON l.law_id = a.law_id
        WHERE l.type = :type))
    ORDER BY rank LIMIT 1000
  ) AS f
  JOIN articles AS a ON a.id = f.rowid
  JOIN laws AS l ON l.law_id = a.law_id
) WHERE n <= 3
"""

NAMED = """
SELECT a.id, a.law_id, a.label, a.heading, a.anchor, a.juriconnect, l.title, l.type,
       l.version_date, substr(f.text, 1, 300) AS snippet
FROM articles AS a JOIN laws AS l ON l.law_id = a.law_id
JOIN articles_fts AS f ON f.rowid = a.id
"""
RANKED_IN_LAW = """
SELECT a.id, a.law_id, a.label, a.heading, a.anchor, a.juriconnect, l.title, l.type,
       l.version_date, substr(t.text, 1, 300) AS snippet
FROM (
  -- shortcut: within the 1000 best matches of the whole index, as SEARCH
  SELECT rowid, rank FROM articles_fts WHERE articles_fts MATCH :query
  ORDER BY rank LIMIT 1000
) AS f
JOIN articles AS a ON a.id = f.rowid
JOIN laws AS l ON l.law_id = a.law_id
JOIN articles_fts AS t ON t.rowid = a.id
WHERE a.law_id = :law
ORDER BY f.rank LIMIT 3
"""
# "artikel 10", "art. 1.1", "article 6", or a label with a colon such as 6:7
ARTICLE = re.compile(
    r"(?:\bartikel|\bart\.?|\barticle)\s*(\d+[a-z]*(?:[.:]\d+[a-z]*)*)|\b(\d+:\d+[a-z]*)",
    re.IGNORECASE,
)
OPERATORS = {"AND", "OR", "NOT", "NEAR"}
# Words that match nearly every article: with OR they add no ranking signal and make a search
# score most of the index (2 to 4 s on the full index for "recht op bijstand").
STOPWORDS = {
    "aan",
    "als",
    "bij",
    "dat",
    "de",
    "die",
    "door",
    "een",
    "en",
    "er",
    "het",
    "hoe",
    "ik",
    "in",
    "is",
    "je",
    "mag",
    "met",
    "naar",
    "niet",
    "of",
    "om",
    "op",
    "over",
    "te",
    "tot",
    "uit",
    "van",
    "voor",
    "wat",
    "welke",
    "wie",
    "zegt",
    "zijn",
}


def match_expression(query: str, operator: str = "OR") -> str | None:
    """The FTS5 MATCH for a visitor's query: quoted terms joined by OR (bm25 ranks rows with
    more of them first) or by AND for a count that needs every word, phrases in double quotes kept together, stopwords outside phrases left
    out, words of four letters or more also as prefix. None when no word is left."""
    terms = []
    for phrase, word in re.findall(r'"([^"]*)"|(\S+)', query):
        if phrase:
            words = re.findall(r"\w+", phrase)
            if words:
                terms.append('"' + " ".join(words) + '"')
            continue
        if word in OPERATORS or word.lower() in STOPWORDS:
            continue
        for part in re.findall(r"\w+", word):
            terms.append(f'"{part}"*' if len(part) >= 4 else f'"{part}"')
    return f" {operator} ".join(terms) or None


class Index:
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
            if db.execute(
                "SELECT name FROM sqlite_master WHERE name = 'laws'"
            ).fetchone():
                return
            db.executescript(SCHEMA)

    def meta(self, key: str) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, **values: str) -> None:
        with closing(self.connect()) as db, db:
            db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", values.items())

    def law(self, law_id: str) -> sqlite3.Row | None:
        if not self.exists():
            return None
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT * FROM laws WHERE law_id = ?", (law_id,)
            ).fetchone()

    def law_ids(self) -> dict[str, sqlite3.Row]:
        with closing(self.connect()) as db:
            return {r["law_id"]: r for r in db.execute("SELECT * FROM laws")}

    def article(self, law_id: str, label: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT a.*, f.text FROM articles AS a JOIN articles_fts AS f ON f.rowid = a.id"
                " WHERE a.law_id = ? AND a.label = ?",
                (law_id, label),
            ).fetchone()
        return dict(row) if row else None

    def put(self, record: dict[str, Any], law: Law) -> None:
        """Replace one law and its articles, in one transaction."""
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM laws WHERE law_id = ?", (record["law_id"],))
            db.execute(
                "INSERT INTO laws VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record["law_id"],
                    record["title"],
                    None,
                    record["type"],
                    record["version_date"],
                    record["valid_until"],
                    record["xml_url"],
                    record["modified"],
                ),
            )
            rows = [(None, None, [], "", f"jci1.3:c:{record['law_id']}", "")]
            rows += [
                (a.label, a.heading, a.path, a.anchor, a.juriconnect, a.text)
                for a in law.articles
            ]
            for position, (label, heading, path, anchor, jci, text) in enumerate(rows):
                cursor = db.execute(
                    "INSERT INTO articles (law_id, label, heading, path, anchor, juriconnect,"
                    " position) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        record["law_id"],
                        label,
                        heading,
                        json.dumps(path),
                        anchor,
                        jci,
                        position,
                    ),
                )
                db.execute(
                    "INSERT INTO articles_fts (rowid, law_title, heading, text)"
                    " VALUES (?, ?, ?, ?)",
                    (cursor.lastrowid, record["title"], heading, text),
                )

    def delete(self, law_id: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM laws WHERE law_id = ?", (law_id,))

    def search(
        self, match: str, law_type: str | None, limit: int, offset: int
    ) -> tuple[list[dict[str, Any]], int]:
        params = {"query": match, "type": law_type}
        with closing(self.connect()) as db:
            total = db.execute(f"SELECT count(*) FROM ({SEARCH})", params).fetchone()[0]
            rows = db.execute(
                f"{SEARCH} ORDER BY rank LIMIT :limit OFFSET :offset",
                params | {"limit": limit, "offset": offset},
            ).fetchall()
            ids = [r["id"] for r in rows]
            snippets = dict(
                db.execute(
                    "SELECT rowid, snippet(articles_fts, 2, '', '', '…', 30) FROM articles_fts"
                    f" WHERE articles_fts MATCH ? AND rowid IN ({','.join('?' * len(ids))})",
                    [match, *ids],
                ).fetchall()
            )
        return [dict(r) | {"snippet": snippets.get(r["id"]) or ""} for r in rows], total

    def named(
        self, query: str, match: str, law_type: str | None
    ) -> list[dict[str, Any]]:
        """Hits in the laws whose full title the query names: the article it names first
        ("Grondwet artikel 10", "6:7 Algemene wet bestuursrecht"), then the best matches in those
        laws. bm25 alone ranks an amending act with the same title words above the law itself."""
        words = set(re.findall(r"\w+", query.casefold()))
        labels = [(a or b).lower() for a, b in ARTICLE.findall(query)]
        with closing(self.connect()) as db:
            laws = [
                law_id
                for law_id, title in db.execute(
                    "SELECT law_id, title FROM laws WHERE :type IS NULL OR type = :type",
                    {"type": law_type},
                )
                if (named := set(re.findall(r"[^\W\d]\w*", title.casefold())))
                and named <= words
            ][:3]
            if not laws:
                return []
            rows = [
                dict(r)
                for law_id in laws
                for label in labels
                for r in db.execute(
                    f"{NAMED} WHERE a.law_id = ? AND lower(a.label) = ?",
                    (law_id, label),
                )
            ]
            for law_id in laws:
                rows += [
                    dict(r)
                    for r in db.execute(
                        RANKED_IN_LAW,
                        {"query": match, "law": law_id},
                    )
                ]
        seen: set[int] = set()
        return [r for r in rows if not (r["id"] in seen or seen.add(r["id"]))]

    # scheduled versions and refresh reports

    def schedule(self, law_id: str, valid_from: str, xml_url: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO scheduled VALUES (?, ?, ?)",
                (law_id, valid_from, xml_url),
            )

    def due(self, today: str) -> list[sqlite3.Row]:
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT * FROM scheduled WHERE valid_from <= ?", (today,)
            ).fetchall()

    def unschedule(self, law_id: str, valid_from: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "DELETE FROM scheduled WHERE law_id = ? AND valid_from = ?",
                (law_id, valid_from),
            )

    def expired(self, today: str) -> list[str]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT law_id FROM laws WHERE valid_until < ?", (today,))
            return [r[0] for r in rows]

    def add_report(self, refreshed_at: str, report: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO index_reports VALUES (?, ?)",
                (refreshed_at, json.dumps(report)),
            )

    def counts(self) -> tuple[int, int]:
        with closing(self.connect()) as db:
            laws = db.execute("SELECT count(*) FROM laws").fetchone()[0]
            articles = db.execute(
                "SELECT count(*) FROM articles WHERE label IS NOT NULL"
            ).fetchone()[0]
        return laws, articles
