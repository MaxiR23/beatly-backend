# INFO: Text helpers: control character detection and name matching.

import re
import unicodedata
from collections.abc import Iterable

# Same set as _LINE_SEPARATORS in models/errors.py. That model cleans the
# text; has_control_characters lets a caller reject it instead.
_LINE_SEPARATORS = frozenset({"\u2028", "\u2029"})

_CREDIT_SEPARATORS = re.compile(r",|&| feat\. | ft\. | featuring | with | x ")

# Edition suffixes of a title: "(Remastered 2011)", "[Live]", " - Remastered".
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_AFTER_DASH = re.compile(r" - .*", re.DOTALL)


def has_control_characters(
    value: str, *, allowed: frozenset[str] = frozenset()
) -> bool:
    return any(
        (unicodedata.category(ch) == "Cc" and ch not in allowed)
        or ch in _LINE_SEPARATORS
        for ch in value
    )


def normalize_for_match(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def artist_matches(requested: str, result_names: Iterable[str]) -> bool:
    # Exact equality after normalizing, never a substring: "Beyonce" does not
    # match "Beyonce Knowles". The requested credit may name several artists,
    # so each of its parts is also compared.
    names = {normalize_for_match(name) for name in result_names}
    wanted = normalize_for_match(requested)
    if wanted in names:
        return True
    parts = (part.strip() for part in _CREDIT_SEPARATORS.split(wanted))
    return any(part and part in names for part in parts)


def _title_key(value: str) -> str:
    # Letters and digits only (unicode), so a curly and a straight apostrophe,
    # or any punctuation, do not tell two titles apart.
    normalized = normalize_for_match(value)
    return " ".join(
        "".join(
            ch if unicodedata.category(ch)[0] in "LN" else " " for ch in normalized
        ).split()
    )


def _title_core(value: str) -> str:
    stripped = _AFTER_DASH.sub("", _BRACKETED.sub("", value))
    # A title that is only a suffix (for example "(Intro)") is compared whole.
    return _title_key(stripped) or _title_key(value)


def title_matches(requested: str, candidate: str) -> bool:
    # Equality after dropping edition suffixes and normalizing, never a
    # substring: "Halo" does not match "Halo Remix Version".
    wanted = _title_core(requested)
    return bool(wanted) and wanted == _title_core(candidate)
