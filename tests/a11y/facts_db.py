"""A facts.sqlite with vote facts from the recorded votes in tests/files, so pa11y checks the
facts pages with their charts: one vote by party, one by member. The facts agent writes
facts on votes of the House only."""

import json
import sys
from pathlib import Path

from govbot.facts import store, vote_fact

FILES = Path(__file__).resolve().parents[1] / "files"

with store.connect(sys.argv[1]) as db:
    for i, name in enumerate(("by-party", "by-member")):
        vote = json.loads((FILES / f"vote-{name}.json").read_text())
        fact = vote_fact(vote, {"nl": None, "en": None})
        db.execute(
            "INSERT OR REPLACE INTO facts VALUES (?, 'vote', ?, ?, ?)",
            (f"vote:{vote['vote_id']}", vote["date"], f"2026-12-09T0{i}:00:00Z",
             json.dumps(fact, ensure_ascii=False)),
        )  # fmt: skip
