"""Match product names against the words a user remembers."""

import re
from unicodedata import combining, normalize

FRENCH_CONNECTORS = frozenset({"a", "au", "aux", "d", "de", "des", "du", "l", "la", "le", "les"})
MIN_TYPO_WORD_LENGTH = 5


def name_words(value: str) -> tuple[str, ...]:
    """Split a name into case- and accent-insensitive words."""
    folded = normalize("NFKD", value.casefold().replace("œ", "oe"))
    plain = "".join(character for character in folded if not combining(character))
    return tuple(re.findall(r"[^\W_]+", plain))


def _is_one_typo(word: str, candidate: str) -> bool:
    """Check for one insertion, deletion, substitution, or adjacent swap."""
    if abs(len(word) - len(candidate)) > 1:
        return False

    shorter, longer = sorted((word, candidate), key=len)
    mismatch = 0
    while mismatch < len(shorter) and shorter[mismatch] == longer[mismatch]:
        mismatch += 1

    if len(shorter) < len(longer):
        return shorter[mismatch:] == longer[mismatch + 1 :]
    if mismatch == len(shorter):
        return False
    return shorter[mismatch + 1 :] == longer[mismatch + 1 :] or (
        shorter[mismatch : mismatch + 2] == longer[mismatch : mismatch + 2][::-1]
        and shorter[mismatch + 2 :] == longer[mismatch + 2 :]
    )


def name_match_rank(query: tuple[str, ...], name: str) -> int | None:
    """Rank exact, phrase-prefix, whole-word, partial, then typo matches."""
    if not query:
        return None

    words = name_words(name)
    if query == words:
        return 0
    if " ".join(words).startswith(" ".join(query)):
        return 1
    if len(query) == 1 and len(query[0]) == 1:
        return None

    terms = tuple(word for word in query if word not in FRENCH_CONNECTORS) or query
    missing = [term for term in terms if not any(word.startswith(term) for word in words)]
    if not missing:
        return 2 if all(term in words for term in terms) else 3
    has_one_typo = (
        len(missing) == 1
        and len(missing[0]) >= MIN_TYPO_WORD_LENGTH
        and any(_is_one_typo(missing[0], word) for word in words)
    )
    return 4 if has_one_typo else None
