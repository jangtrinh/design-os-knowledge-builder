"""Quote length and capture-body rules shared by the gate, promote, and verify.

A quote matches only in the capture body: the text after the first blank line
when the file starts with a capture header, and the whole file otherwise.
The quote never matches inside that header, must align on word boundaries, and
must not be immediately preceded in the same clause by a bare negation.
"""

import re

from knowledge_builder.quote_check import normalise_newlines

MIN_WORDS = 6
MIN_CHARS = 30
TOO_SHORT = "quote must be at least 6 words and 30 characters"
HEADER_PREFIXES = ("Source-URL:", "Fetched:", "Command:")
_CLAUSE_BREAK = re.compile(r"[.;:\n]")
_NEGATIONS = frozenset({
    "not", "never", "no", "without", "cannot", "can't", "won't",
    "don't", "doesn't", "didn't", "isn't", "aren't", "wasn't",
    "weren't", "không", "chưa",
})


def _is_word_char(ch):
    return ch.isalnum() or ch == "_"


def _bounded_match(body, pos, needle):
    if _is_word_char(needle[0]) and pos > 0 and _is_word_char(body[pos - 1]):
        return False
    end = pos + len(needle)
    if _is_word_char(needle[-1]) and end < len(body) and _is_word_char(body[end]):
        return False
    return True


def _negated_prefix(body, pos):
    before = _CLAUSE_BREAK.split(body[:pos])[-1]
    words = before.replace("\u2019", "'").split()[-3:]
    for raw in words:
        token = raw.strip("\"'()[]{}“”‘’,").casefold()
        if token in _NEGATIONS:
            return True
    return False


def quote_too_short(quote):
    """True unless quote has at least 6 words and 30 characters after newline normalisation."""
    if not isinstance(quote, str):
        return True
    text = normalise_newlines(quote)
    return len(text.split()) < MIN_WORDS or len(text) < MIN_CHARS


def capture_body(text):
    """Text a quote may match. Header lines before the first blank line are excluded."""
    norm = normalise_newlines(text if isinstance(text, str) else "")
    lines = norm.split("\n")
    if not lines or not any(lines[0].startswith(prefix) for prefix in HEADER_PREFIXES):
        return norm
    for index, line in enumerate(lines):
        if line.strip() == "":
            return "\n".join(lines[index + 1:])
    return ""


def quote_failure(text, quote):
    """None when quote may verify. A short quote reports the length rule first."""
    if not isinstance(quote, str) or quote.strip() == "":
        return "quote is not in the capture file"
    if quote_too_short(quote):
        return TOO_SHORT
    body = capture_body(text)
    needle = normalise_newlines(quote)
    start = 0
    saw_bounded = False
    while True:
        pos = body.find(needle, start)
        if pos == -1:
            break
        start = pos + 1
        if not _bounded_match(body, pos, needle):
            continue
        saw_bounded = True
        if not _negated_prefix(body, pos):
            return None
    if saw_bounded:
        return "quote is negated by preceding words in the capture file"
    return "quote is not in the capture file"
