"""parse_free_beds: deterministic Hindi bed-count parsing. Ambiguity is None, never a guess.

The phrases below are written for these tests (how staff might plausibly speak); they are not
recorded transcripts.
"""

from __future__ import annotations

import pytest

from rb_shared.parse_beds import MAX_PLAUSIBLE_BEDS, parse_free_beds


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # digits
        ("3 बेड खाली हैं", 3),
        ("अभी 12 बेड खाली", 12),
        ("Beds free: 7", 7),
        # Devanagari digits
        ("४ बेड खाली हैं", 4),
        ("१० जगह है", 10),
        # number words
        ("अभी तीन बेड खाली हैं", 3),
        ("पाँच बेड खाली", 5),
        ("पांच बेड खाली", 5),
        ("छह लोगों की जगह है", 6),
        ("दस बिस्तर खाली हैं", 10),
        ("बीस बेड", 20),
        ("सिर्फ एक बेड खाली है", 1),
        ("two beds", 2),
        # zero, said as a number
        ("शून्य", 0),
        ("ज़ीरो बेड", 0),
        ("0 बेड खाली", 0),
        # zero, said as "full"
        ("कोई जगह नहीं है", 0),
        ("कोई भी बेड खाली नहीं", 0),
        ("जगह नहीं है भाई", 0),
        ("एक भी बेड नहीं बचा", 0),
        ("एक भी जगह खाली नहीं", 0),
        ("बेड खाली नहीं हैं", 0),
        ("आज फुल है", 0),
        ("आज फ़ुल है", 0),
        ("shelter full", 0),
        ("सब भर गया", 0),
        ("पूरा भरा हुआ है", 0),
        ("शेल्टर भरा है, 0 बेड", 0),
        # punctuation and spacing
        ("बेड: 3!", 3),
        ("  तीन।  ", 3),
    ],
)
def test_parses(text, expected):
    assert parse_free_beds(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "   ",
        "नमस्ते",  # no number at all
        "हाँ जी",
        "3 या 4 बेड",  # two different numbers
        "दो तीन बेड खाली",
        "फुल है, 2 बेड बचे",  # full + non-zero contradicts itself
        "भर गया पर एक बेड है",
        str(MAX_PLAUSIBLE_BEDS + 1),  # implausible
        "9999 बेड",
    ],
)
def test_ambiguous_or_missing_is_none(text):
    assert parse_free_beds(text) is None


def test_ek_bhi_is_not_read_as_one():
    # "एक भी" ("not even one") must not leak the number 1 into the result.
    assert parse_free_beds("एक भी बेड नहीं") == 0


def test_repeated_same_number_is_fine():
    assert parse_free_beds("3 बेड, हाँ 3 बेड") == 3
    assert parse_free_beds("तीन, 3 बेड") == 3


def test_upper_bound_is_inclusive():
    assert parse_free_beds(str(MAX_PLAUSIBLE_BEDS)) == MAX_PLAUSIBLE_BEDS


def test_never_raises_on_odd_input():
    for text in ("🙏🙏", "\u093c\u0901", "-5", "3.5 बेड", "०", "a" * 10_000):
        parse_free_beds(text)  # no exception; the value may be None
