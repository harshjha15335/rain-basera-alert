"""Deterministic free-bed parser for Hindi voice-note transcripts. No AI.

``parse_free_beds(text) -> int | None``

* Digits: ASCII and Devanagari (०-९).
* Number words 0-20 (शून्य ... बीस), with common spelling variants.
* "Full" phrases mean 0: कोई जगह नहीं, कोई बेड नहीं, जगह नहीं, एक भी ... नहीं, खाली नहीं, फुल/फ़ुल/full,
  भरा/भरी/भरे/भर गया.
* Ambiguity returns None, never a guess: two different numbers, or a non-zero number together
  with a "full" phrase. The caller then shows the 0 / 1-5 / 6+ quick buttons.

Whatever this returns is only a proposal: staff confirm it with a button before it is stored.
"""

from __future__ import annotations

import re
import unicodedata

__all__ = ["MAX_PLAUSIBLE_BEDS", "parse_free_beds"]

MAX_PLAUSIBLE_BEDS = 500

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_WORDS: dict[str, int] = {}
for _value, _spellings in {
    0: ("शून्य", "जीरो", "ज़ीरो", "zero"),
    1: ("एक", "one"),
    2: ("दो", "two"),
    3: ("तीन", "three"),
    4: ("चार", "four"),
    5: ("पांच", "पाँच", "पाच", "five"),
    6: ("छह", "छः", "छे", "छै", "six"),
    7: ("सात", "seven"),
    8: ("आठ", "eight"),
    9: ("नौ", "nine"),
    10: ("दस", "ten"),
    11: ("ग्यारह",),
    12: ("बारह",),
    13: ("तेरह",),
    14: ("चौदह",),
    15: ("पंद्रह", "पन्द्रह"),
    16: ("सोलह",),
    17: ("सत्रह",),
    18: ("अठारह",),
    19: ("उन्नीस",),
    20: ("बीस",),
}.items():
    for _s in _spellings:
        _WORDS[_s] = _value

# Matched on the normalised text (nukta removed, see _normalise).
_ZERO_PATTERNS = [
    re.compile(p)
    for p in (
        r"कोई\s+(भी\s+)?(जगह|बेड|बिस्तर|सीट)\s+(खाली\s+)?नहीं",
        r"(जगह|बेड|बिस्तर)\s+(बिल्कुल\s+)?(खाली\s+)?नहीं",
        r"एक\s+भी\s+(\S+\s+){0,2}नहीं",
        r"खाली\s+नहीं",
        r"(^|\s)(फुल|full)(\s|$)",
        r"(^|\s)(भरा|भरी|भरे)(\s|$)",
        r"भर\s+(गया|गयी|गई|गए|चुका|चुकी|चुके)",
    )
]
# "एक भी ... नहीं" contains the word एक; it must not also count as the number 1.
_EK_BHI = re.compile(r"एक\s+भी")
_DIGITS = re.compile(r"\d+")
_PUNCT = re.compile(r"[।॥,.!?;:\"'()\[\]{}\-–—…]")


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text).translate(_DEVANAGARI_DIGITS).lower()
    # Drop the nukta so फ़ुल / फुल and ज़ीरो / जीरो compare equal, and treat chandrabindu as anusvara.
    text = text.replace("\u093c", "").replace("\u0901", "\u0902")
    text = _PUNCT.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


_WORDS_NORMALISED = {_normalise(k): v for k, v in _WORDS.items()}


def parse_free_beds(text: str | None) -> int | None:
    """Free-bed count stated in ``text``, or None when it is missing or ambiguous."""
    if not text or not text.strip():
        return None
    norm = _normalise(text)
    says_full = any(p.search(norm) for p in _ZERO_PATTERNS)

    numbers = {int(d) for d in _DIGITS.findall(norm)}
    words_text = _EK_BHI.sub(" ", norm)
    numbers |= {_WORDS_NORMALISED[t] for t in words_text.split() if t in _WORDS_NORMALISED}

    if says_full:
        return 0 if numbers <= {0} else None
    if len(numbers) != 1:
        return None
    (value,) = numbers
    return value if value <= MAX_PLAUSIBLE_BEDS else None
