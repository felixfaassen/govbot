"""The language of an answer, from the function words it uses: Dutch or English.

Quotes, citation markers and the titles of the sources it cites are left out first, since they
are in the language of the source, not in that of the answer.
"""

import re

# words frequent in one language and rare in the other; "in", "is", "of" (Dutch "or"), "was",
# "over" and "door" (English "door") are common in both and in neither list
DUTCH = {
    "de",
    "het",
    "een",
    "en",
    "van",
    "dat",
    "die",
    "niet",
    "op",
    "voor",
    "met",
    "zijn",
    "wordt",
    "werd",
    "werden",
    "heeft",
    "hebben",
    "ook",
    "aan",
    "als",
    "bij",
    "er",
    "naar",
    "om",
    "dit",
    "deze",
    "maar",
    "kan",
    "worden",
    "hij",
    "zij",
    "wat",
    "nog",
    "geen",
    "uit",
    "stemde",
    "volgens",
    "tegen",
    "waren",
    "daarom",
    "omdat",
    "welke",
    "wel",
    "zich",
}
ENGLISH = {
    "the",
    "a",
    "an",
    "and",
    "that",
    "not",
    "on",
    "for",
    "with",
    "are",
    "were",
    "has",
    "have",
    "also",
    "to",
    "as",
    "at",
    "there",
    "it",
    "this",
    "these",
    "but",
    "can",
    "be",
    "from",
    "he",
    "she",
    "what",
    "no",
    "which",
    "voted",
    "against",
    "according",
    "would",
    "been",
    "its",
    "their",
    "they",
}
QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|‘[^’]*’|«[^»]*»|„[^”\"]*[”\"]")
MARKER = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")
WORD = re.compile(r"[a-zà-ÿ]+")
MIN_WORDS = 3  # fewer function words than this: too little text to tell


def language(text: str, titles: list[str] = ()) -> str | None:
    """ "nl" or "en" when one language's function words outnumber the other's twice over,
    else None (too short, or mixed)."""
    text = QUOTED.sub(" ", MARKER.sub(" ", text))
    for title in sorted(filter(None, titles), key=len, reverse=True):
        text = re.sub(re.escape(title), " ", text, flags=re.IGNORECASE)
    words = WORD.findall(text.lower())
    nl = sum(w in DUTCH for w in words)
    en = sum(w in ENGLISH for w in words)
    if nl + en < MIN_WORDS:
        return None
    if nl > 2 * en:
        return "nl"
    if en > 2 * nl:
        return "en"
    return None
