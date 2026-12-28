"""Source numbering across one answer, and the citation check on the model's final text."""

import json
import re
from collections.abc import Collection
from typing import Any

# [3], [3, 5], and the 【3】, 【3†L1-L4】 or full-width ［3］ that gpt-oss writes by habit; in its
# 【2†source-3】 the first number counts the tool results and the source is 3
MARKER = re.compile(
    r"[\[【［]\s*(?:\d+†source-)?(\d+(?:\s*,\s*\d+)*)(?:†[^\]】］]*)?\s*[\]】］]"
)
# markers side by side back the same words
RUN = re.compile(rf"{MARKER.pattern}(?:\s*{MARKER.pattern})*")
# 1.000 or 1 000 as one number; "2028 750" is two, as a thousands group has at most three digits
GROUPED = re.compile(r"(?<=\d)(?<!\d{4})[.\s\u00a0\u202f](?=\d{3}(?!\d))")


# laws write small numbers as words: "achttien jaar", "drie maanden"
WORDS = {
    w: n
    for n, ws in enumerate(
        [
            "nul zero",
            "een één one",
            "twee two",
            "drie three",
            "vier four",
            "vijf five",
            "zes six",
            "zeven seven",
            "acht eight",
            "negen nine",
            "tien ten",
            "elf eleven",
            "twaalf twelve",
            "dertien thirteen",
            "veertien fourteen",
            "vijftien fifteen",
            "zestien sixteen",
            "zeventien seventeen",
            "achttien eighteen",
            "negentien nineteen",
            "twintig twenty",
        ]
    )
    for w in ws.split()
} | {"dertig": 30, "veertig": 40, "vijftig": 50, "zestig": 60, "honderd": 100}
WORD = re.compile(r"\b(" + "|".join(WORDS) + r")(?:de|ste)?\b", re.IGNORECASE)


# a sentence that links what was said to a vote: the model's own conclusion, never in a source
INFERENCE = re.compile(
    r"\b(daarmee|hiermee|daardoor) (gaf|geeft|liet|laat|maakte|maakt)\b|"
    r"\b(gaf|geeft|liet|maakte) (\w+ ){0,2}(daarmee|hiermee|daardoor)\b|"
    r"\b(wat|dit|dat|die|deze \w+) (\w+ ){0,3}(verklaart|verklaren)\b|"
    r"\bten grondslag\b|\bde reden (voor|van|die|waarom)\b|\bvormde?n? de reden\b|"
    r"\bstemde\w* (\w+ ){0,3}(tegen|voor)\b[^.]{0,40}\bomdat\b|"
    r"\b(which|this) (\w+ ){0,3}explains?\b|\bthe reason (for|why)\b|"
    r"\bvoted (against|for)\b[^.]{0,40}\bbecause\b",
    re.IGNORECASE,
)
# "found no statement giving the reason" reports a search, not a conclusion
NEGATED = re.compile(r"\b(geen|niet|niets|no|not|nothing)\b", re.IGNORECASE)


# a role or title for a person: the model adds them ("VVD-fractievoorzitter") when no source does
ROLE = re.compile(
    r"(?:fractievoorzitter|kamervoorzitter|minister-president|staatssecretaris|minister|"
    r"woordvoerder|kamervrouw|fractieleider|partijleider|lijsttrekker|burgemeester|wethouder|"
    r"hoogleraar|jurist|advocaat|spokesperson|party leader|chairman|chairwoman|"
    r"dijkgraaf|heemraad|"
    # only for a person ("VVD-raadslid", "raadslid Jansen"), not in "stemmen per raadslid"
    r"(?<=[-\u2011])(?:raadslid|statenlid)|(?:raadslid|statenlid)(?= (?-i:[A-Z])))(?!\w)",
    re.IGNORECASE,
)


def unsupported_roles(sentence: str, held: str) -> list[str]:
    """Role words in a sentence that the text its sources came with does not hold."""
    held = held.lower()
    return [r for r in ROLE.findall(sentence) if r.lower() not in held]


def inferred(sentence: str) -> bool:
    """A sentence that links what a member said to a vote by itself."""
    return bool(INFERENCE.search(sentence)) and not NEGATED.search(sentence)


SENTENCE = re.compile(r"(?<=[.!?\]】］])\s+(?=[A-Z\u00c0-\u00de\"“])")


def figures(text: str, words: bool = False) -> set[int]:
    """The numbers in a text, markers left out: counts, dates, article and paper numbers.

    With `words`, also the numbers a source writes as words."""
    found = {int(n) for n in re.findall(r"\d+", GROUPED.sub("", MARKER.sub("", text)))}
    if words:
        found |= {WORDS[w.lower()] for w in WORD.findall(text)}
    return found


# a number given as a share: "84%", "84 procent", "84 percent"
PERCENT = re.compile(
    r"(\d+)[\s\u00a0\u202f]*(?:%|procent\b|per ?cent\b)", re.IGNORECASE
)
# a share in a tool result: a field such as for_pct or pct
PCT_FIELD = re.compile(r'"\w*pct\w*"\s*:\s*(\d+)')


def percentages(text: str, fields: bool = False) -> set[int]:
    """The numbers a text gives as percentages; with `fields`, also the percentage fields of
    the tool results it holds. A count never stands for a percentage."""
    plain = GROUPED.sub("", MARKER.sub("", text))
    found = {int(n) for n in PERCENT.findall(plain)}
    if fields:
        found |= {int(n) for n in PCT_FIELD.findall(text)}
    return found


class Numbering:
    """Gives every source a number for the whole answer; the same source keeps its number.

    A source is its URL and identifier, as in `Sources.add`: decisions on one case share the
    case page but are different records."""

    def __init__(self) -> None:
        self.sources: dict[int, dict] = {}
        self.texts: dict[int, str] = {}  # the results each source came with
        self.unread: set[tuple[str, str]] = (
            set()
        )  # files the server can read on request
        self._by_key: dict[tuple[str, str], int] = {}
        self._read: set[str] = set()  # identifiers of documents read in this turn

    def number(
        self, result: dict[str, Any], hidden: Collection[str] = ()
    ) -> dict[str, Any]:
        """The result with `sources` numbered and every `source` index turned into that number.
        The check text of its sources leaves out the hidden fields, which the model never sees,
        so a number only they hold supports nothing."""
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

        # a document, or a search result, with a file the server reads only on request; one
        # read in this turn gets no offer to read it again, under any of its urls: a search
        # result links the document's page, get_document the file, both with its identifier
        for item in [result, *result.get("results", [])]:
            i = item.get("source") if isinstance(item, dict) else None
            if not (isinstance(i, int) and 0 <= i < len(result["sources"])):
                continue
            s = result["sources"][i]
            file = (s["url"], s.get("identifier", ""))
            if item.get("text_status") == "not_read" and file[1] not in self._read:
                self.unread.add(file)
            elif item is result and item.get("text_status"):
                # the file was read, or cannot be (a scan, too large): no offer either way
                self._read.add(file[1])
                # in place: the trace holds this set
                self.unread -= {u for u in self.unread if u[1] == file[1]}
        text = json.dumps(
            {k: v for k, v in result.items() if k not in hidden},
            ensure_ascii=False,
            default=str,
        )
        for n in set(numbers):
            self.texts[n] = self.texts.get(n, "") + text
        numbered = walk(result)
        numbered["sources"] = [
            {"n": n, "title": s["title"], "url": s["url"], "date": s["date"]}
            for n, s in zip(numbers, result["sources"])
        ]
        return numbered


def check(
    text: str,
    sources: dict[int, dict],
    texts: dict[int, str] | None = None,
    question: str = "",
) -> tuple[str, list[dict], int, list[str]]:
    """Keep the paragraphs a visitor may see, and renumber their markers by first citation.

    A paragraph, list item or table row that states something needs a marker; one without a
    marker, or with a marker that points to no source, is left out (a number without a source
    next to one with a source only loses that number), so no claim reaches the
    visitor without its source; so is a claim after a paragraph's last marker. The marker on
    the last item of a list covers the items without one of their own, and so does the marker in
    a lead-in ending in ":" for the list items or table rows right under it. A lead-in, heading
    or table header with nothing left under it goes too. Returns the text, the cited sources with their new `n`, how many markers pointed to no source, and the paragraphs left
    out.

    With `texts`, the results each source came with, a paragraph is also left out when it
    states a number (a count, a date, an article) that none of its cited sources holds, nor
    the question, or gives a percentage that none of them holds as one; and a sentence that
    gives a person a role (minister, fractievoorzitter) that none of them holds.
    """
    found = _paragraphs(text)
    header = [_header(found, i) for i in range(len(found))]
    keep, removed, dropped = [], [], 0
    # an item or row without a marker: the sources of the paragraph that covers it
    inherits = {
        i: known
        for i, by in _covered(found, sources).items()
        if (known := [n for n in _closing(found[by][1]) if n in sources])
    }
    for i, (block, p) in enumerate(found):
        # the model's own link between words and a vote goes, sentence by sentence
        sentences = SENTENCE.split(p)
        if any(inferred(x) for x in sentences):
            removed += [x.strip() for x in sentences if inferred(x)]
            p = " ".join(x for x in sentences if not inferred(x))
            found[i] = (block, p)
        # a role for a person that none of the paragraph's sources gives goes, by sentence
        if texts is not None:
            cites = _numbers(p) or inherits.get(i, [])
            held = question + " " + " ".join(texts.get(n, "") for n in cites)
            sentences = SENTENCE.split(p)
            if any(unsupported_roles(x, held) for x in sentences):
                removed += [x.strip() for x in sentences if unsupported_roles(x, held)]
                p = " ".join(x for x in sentences if not unsupported_roles(x, held))
                found[i] = (block, p)
        # a marker covers what comes before it: a claim after the last one has no source
        last = None
        for last in MARKER.finditer(p):
            pass
        if last is not None:
            close = re.match(r"[\s.,;:!?)\u200b]*", p[last.end() :])
            rest = p[last.end() + close.end() :]
            if states_something(rest) and not rest.lstrip().startswith("|"):
                found[i] = (block, p[: last.end()] + close.group().rstrip())
                removed.append(rest.strip())

    def known_only(run: re.Match) -> str:
        known = [n for n in _numbers(run.group()) if n in sources]
        return "".join(f"[{n}]" for n in known) if known else run.group()

    for i, (block, p) in enumerate(found):
        numbers = _numbers(p)
        dropped += sum(n not in sources for n in numbers)
        # a number without a source beside one with a source goes; the words keep theirs
        p = RUN.sub(known_only, p)
        found[i] = (block, p)
        numbers = _numbers(p)
        unknown = sum(n not in sources for n in numbers)
        numbers = numbers or inherits.get(i, [])
        # a paragraph the sentence rules emptied is no content, nor is a bare "1."
        ok = (
            bool(p.strip())
            and not ITEM.fullmatch(p + " ")
            and not unknown
            and bool(numbers or header[i] or not states_something(p))
        )
        if ok and texts is not None and numbers:
            held = figures(question).union(
                *(figures(texts.get(n, ""), words=True) for n in numbers)
            )
            shares = percentages(question).union(
                *(percentages(texts.get(n, ""), fields=True) for n in numbers)
            )
            # an item's own number in a list ("2.") states nothing
            stated = p[m.end() :] if (m := ITEM.match(p)) else p
            ok = figures(stated) <= held and percentages(stated) <= shares
        keep.append(ok)
        if not ok and p.strip():
            removed.append(p.strip())
    content, after = (
        False,
        None,
    )  # walking back: is there kept content below, and what follows
    for i in reversed(range(len(found))):
        if not keep[i]:
            continue
        p = found[i][1].strip()
        if SEPARATOR.fullmatch(p):
            keep[i] = after is not None and after.startswith("|")
        elif header[i]:
            keep[i] = after is not None and bool(SEPARATOR.fullmatch(after))
        elif _lead(p) and not MARKER.search(p):
            keep[i], content = content, False
        elif p.endswith(":") and MARKER.search(p):
            # it needs what is left of its own list or table, or else any text below it
            under = _under(found, i)
            keep[i] = any(keep[j] for j in under) if under else after is not None
        else:
            # a question, such as the offer to read a file, is nothing a heading introduces
            content = content or not p.endswith("?")
        if keep[i]:
            after = p
    order: dict[int, int] = {}

    def replace(match: re.Match) -> str:
        kept = []
        for part in match.group(1).split(","):
            new = order.setdefault(int(part), len(order) + 1)
            if new not in kept:
                kept.append(new)
        return "".join(f"[{k}]" for k in kept)

    shown = [(block, p) for (block, p), ok in zip(found, keep) if ok]
    # what covered an item or row is left out, or without that marker now: it shows its own
    covered = _covered(shown)
    for j, i in enumerate(i for i, ok in enumerate(keep) if ok):
        known = inherits.get(i)
        if known and not (j in covered and _closing(shown[covered[j]][1]) == known):
            block, p = shown[j]
            marker = "".join(f"[{n}]" for n in known)
            # in a table row, inside its last cell
            cells, bar = re.fullmatch(r"(.*?)(\s*\|)?\s*", p, re.DOTALL).groups()
            shown[j] = (block, f"{cells} {marker}{' |' if bar else ''}")
    joined = "".join(
        ("" if j == 0 else "\n" if block == shown[j - 1][0] else "\n\n") + p
        for j, (block, p) in enumerate(shown)
    )
    checked = MARKER.sub(replace, joined).strip()
    cited = [{"n": new, **sources[old]} for old, new in order.items()]
    return checked, cited, dropped, removed


def strip_markers(text: str) -> str:
    """Earlier answers in the conversation lose their markers: those numbers are gone."""
    return MARKER.sub("", text)


# A list item or a table row is a paragraph of its own.
ITEM = re.compile(r"\s*([-*+]|\d+[.)])\s+")
ROW = re.compile(r"\s*\|")
CITED = re.compile(r"\[\d+\]")
SEPARATOR = re.compile(r"\|[\s|:-]*")
BOLD = re.compile(r"\*\*[^*]+\*\*:?")


def _paragraphs(text: str) -> list[tuple[int, str]]:
    """The paragraphs of an answer with the number of the block (between blank lines) each is
    in: a list item and a table row each stand apart."""
    found = []
    for block, part in enumerate(re.split(r"\n[ \t]*\n", text)):
        current: list[str] = []
        for line in part.split("\n"):
            row = line.lstrip().startswith("|")
            if current and (row or ITEM.match(line)):
                found.append((block, "\n".join(current)))
                current = []
            current.append(line)
            if row:
                found.append((block, line))
                current = []
        if current:
            found.append((block, "\n".join(current)))
    return [(b, p) for b, p in found if p.strip()]


def _under(found: list[tuple[int, str]], i: int) -> list[int]:
    """The indexes of the list items, or the table rows, right under a paragraph, in one block."""
    under: list[int] = []
    if i + 1 < len(found):
        block, first = found[i + 1]
        kind = ITEM if ITEM.match(first) else ROW
        for j in range(i + 1, len(found)):
            if found[j][0] != block or not kind.match(found[j][1]):
                break
            under.append(j)
    return under


def _covered(
    found: list[tuple[int, str]], known: Collection[int] | None = None
) -> dict[int, int]:
    """The list items and table rows without a marker that another paragraph's marker covers,
    each with the index of that paragraph: the lead-in ending in ":" right above their list or
    table, or else the last item of their list. Consecutive items in one block are a list.
    With `known`, the numbers of the sources, a lead-in that cites none of them covers nothing."""
    covered, last = {}, None
    for i in reversed(range(len(found))):
        block, p = found[i]
        if not ITEM.match(p):
            last = None
        elif last is None or found[last][0] != block:
            last = i
        elif MARKER.search(found[last][1]) and not MARKER.search(p):
            covered[i] = last
    for i, (_, lead) in enumerate(found):
        if (
            not lead.rstrip().endswith(":")
            or not MARKER.search(lead)
            or ITEM.match(lead)
            or ROW.match(lead)
            or (known is not None and not set(_closing(lead)) & set(known))
        ):
            continue
        for j in _under(found, i):
            p = found[j][1].strip()
            if not (MARKER.search(p) or SEPARATOR.fullmatch(p) or _header(found, j)):
                covered[j] = i
    return covered


def _numbers(text: str) -> list[int]:
    """The source numbers in the markers of a text."""
    return [int(n) for m in MARKER.finditer(text) for n in m.group(1).split(",")]


def _closing(p: str) -> list[int]:
    """The source numbers of the last markers side by side in a paragraph."""
    runs = list(RUN.finditer(p))
    return _numbers(runs[-1].group()) if runs else []


def _header(found: list[tuple[int, str]], i: int) -> bool:
    """A table row directly above the separator row."""
    return i + 1 < len(found) and bool(SEPARATOR.fullmatch(found[i + 1][1].strip()))


def _lead(plain: str) -> bool:
    """A heading or lead-in, which introduces what follows."""
    return plain.startswith("#") or bool(BOLD.fullmatch(plain)) or plain.endswith(":")


def states_something(paragraph: str) -> bool:
    """A paragraph that needs a marker: four words or more, and no heading, lead-in or question."""
    plain = paragraph.strip()
    return (
        len(re.findall(r"\w+", plain)) >= 4
        and not _lead(plain)
        and not SEPARATOR.fullmatch(plain)
        and not plain.endswith("?")
    )


def unsourced(text: str) -> list[str]:
    """Paragraphs that state something without a marker; a table's header row states nothing, and
    a lead-in's marker covers the list or table under it, a last item's marker its list."""
    found = _paragraphs(text)
    covered = _covered(found)
    return [
        p
        for i, (_, p) in enumerate(found)
        if states_something(p)
        and not CITED.search(p)
        and i not in covered
        and not _header(found, i)
    ]
