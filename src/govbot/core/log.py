"""JSON log lines for operators, on stdout (the stdio transport moves fd 1 to stderr)."""

import json
import sys
from datetime import UTC, datetime
from typing import Any


def log(level: str, event: str, **fields: Any) -> None:
    line = {
        "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": level,
    }
    line["event"] = event
    line.update(fields)
    print(
        json.dumps(line, ensure_ascii=False, default=str), file=sys.stdout, flush=True
    )
