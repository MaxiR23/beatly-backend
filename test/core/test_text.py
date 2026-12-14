# test/core/test_text.py
#
# Tests for the text helpers.
#
# Tested:
# - has_control_characters flags Cc characters and U+2028/U+2029, and lets
#   the ones in `allowed` through
# - normalize_for_match decomposes (NFKD), drops accents, casefolds and
#   collapses whitespace
# - artist_matches: equality after normalizing, each part of a credit split
#   by every separator, and never a substring
#
# - title_matches: equality after dropping edition suffixes (parentheses,
#   brackets, " - ...") and punctuation; different titles never match
#
# What is covered:
# - core/text.py
#
# Run with: pytest test/core/test_text.py -v
#
# SEE: core/text.py

import pytest

from core.text import (
    artist_matches,
    has_control_characters,
    normalize_for_match,
    title_matches,
)


@pytest.mark.parametrize("value", ["a\x00b", "a\nb", "a\tb", "a\u2028b", "a\u2029b"])
def test_has_control_characters_flags_them(value):
    assert has_control_characters(value) is True


@pytest.mark.parametrize("value", ["plain", "Beyoncé", "日本語", ""])
def test_has_control_characters_accepts_plain_text(value):
    assert has_control_characters(value) is False


def test_has_control_characters_allows_the_listed_ones():
    assert has_control_characters("a\nb\tc", allowed=frozenset({"\n", "\t"})) is False
    assert has_control_characters("a\x00b", allowed=frozenset({"\n", "\t"})) is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Beyoncé", "beyonce"),
        ("  Jay   Z  ", "jay z"),
        ("ＢＴＳ", "bts"),
        ("ﬁnal", "final"),
        ("Straße", "strasse"),
        ("A\tB\nC", "a b c"),
    ],
)
def test_normalize_for_match(value, expected):
    assert normalize_for_match(value) == expected


@pytest.mark.parametrize(
    ("requested", "names"),
    [
        ("Beyoncé", ["beyonce"]),
        ("BEYONCE", ["Beyoncé"]),
        ("Beyonce", ["Other", "Beyonce"]),
        ("Beyonce & Jay-Z", ["Jay-Z"]),
        ("Beyonce, Jay-Z", ["jay-z"]),
        ("Beyonce feat. Jay-Z", ["Jay-Z"]),
        ("Beyonce ft. Jay-Z", ["Jay-Z"]),
        ("Beyonce featuring Jay-Z", ["Jay-Z"]),
        ("Beyonce with Jay-Z", ["Jay-Z"]),
        ("Beyonce x Jay-Z", ["Jay-Z"]),
        ("Beyonce  &  Jay-Z", ["Beyonce  & Jay-Z"]),
    ],
)
def test_artist_matches_by_equality_or_credit_part(requested, names):
    assert artist_matches(requested, names) is True


@pytest.mark.parametrize(
    ("requested", "names"),
    [
        ("Beyonce", ["Beyonce Knowles"]),
        ("Beyonce Knowles", ["Beyonce"]),
        ("Bey", ["Beyonce"]),
        ("Artist", []),
        ("Artist", ["Other"]),
        ("&", [""]),
        ("a & ", [""]),
    ],
)
def test_artist_matches_never_by_substring(requested, names):
    assert artist_matches(requested, names) is False


@pytest.mark.parametrize(
    ("requested", "candidate"),
    [
        ("Halo", "halo"),
        ("Déjà Vu", "Deja Vu"),
        ("Don\u2019t Stop", "Don't Stop"),
        ("Halo", "Halo (Remastered 2011)"),
        ("Halo [Live]", "Halo"),
        ("Halo", "Halo - Remastered"),
        ("Halo", "Halo - Live at Wembley"),
        ("Halo (Live)", "Halo [Remastered]"),
        ("Rock & Roll!", "Rock  Roll"),
        ("(Intro)", "(Intro)"),
    ],
)
def test_title_matches_ignores_case_accents_punctuation_and_suffixes(
    requested, candidate
):
    assert title_matches(requested, candidate) is True


@pytest.mark.parametrize(
    ("requested", "candidate"),
    [
        ("Halo", "Crazy in Love"),
        ("Halo", "Halo Remix Version"),
        ("Halo Remix", "Halo"),
        ("Halo (Intro)", "(Intro)"),
        ("(Intro)", "(Outro)"),
        ("!!!", "???"),
        ("", ""),
    ],
)
def test_title_matches_never_for_different_titles(requested, candidate):
    assert title_matches(requested, candidate) is False
