"""Source numbering across one answer, and the citation check on the model's final text."""

import re
from typing import Any

# [3], [3, 5], and the 【3】 or 【3†L1-L4】 that gpt-oss writes by habit
MARKER = re.compile(r"[\[【]\s*(\d+(?:\s*,\s*\d+)*)(?:†[^\]】]*)?\s*[\]】]")


class Numbering:
    """Gives every source a number for the whole answer; the same source keeps its number.

    A source is its URL and identifier, as in `Sources.add`: decisions on one case share the
    case page but are different records."""

    def __init__(self) -> None:
        self.sources: dict[int, dict] = {}
        self._by_key: dict[tuple[str, str], int] = {}

    def number(self, result: dict[str, Any]) -> dict[str, Any]:
        """The result with `sources` numbered and every `source` index turned into that number."""
        numbers = []
        for source in result["sources"]:
            key = (source["url"], source.get("identifier", ""))
            n = self._by_key.get(key)
            if n is None:
                n = self._by_key[key] = len(self.sources) + 1
                self.sources[n] = source
            numbers.append(n)

        def walk(value):
            if isinstance(value, dict):
                return {
                    k: numbers[v]
                    if k == "source" and isinstance(v, int) and 0 <= v < len(numbers)
                    else walk(v)
                    for k, v in value.items()
                    if k != "sources"
                }
            if isinstance(value, list):
                return [walk(v) for v in value]
            return value

        numbered = walk(result)
        numbered["sources"] = [
            {"n": n, "title": s["title"], "url": s["url"], "date": s["date"]}
            for n, s in zip(numbers, result["sources"])
        ]
        return numbered


def check(text: str, sources: dict[int, dict]) -> tuple[str, list[dict], int]:
    """Drop markers that point to no source and renumber the rest by first citation.

    Returns the text, the cited sources with their new `n`, and how many markers were dropped.
    """
    order: dict[int, int] = {}
    dropped = 0

    def replace(match: re.Match) -> str:
        nonlocal dropped
        kept = []
        for part in match.group(1).split(","):
            n = int(part)
            if n not in sources:
                dropped += 1
                continue
            new = order.setdefault(n, len(order) + 1)
            if new not in kept:
                kept.append(new)
        return "".join(f"[{k}]" for k in kept)

    checked = MARKER.sub(replace, text)
    if dropped:  # a dropped marker leaves "word ." behind
        checked = re.sub(r"[ \t]+([.,;:])", r"\1", checked)
    checked = checked.strip()
    cited = [{"n": new, **sources[old]} for old, new in order.items()]
    return checked, cited, dropped


def strip_markers(text: str) -> str:
    """Earlier answers in the conversation lose their markers: those numbers are gone."""
    return MARKER.sub("", text)
