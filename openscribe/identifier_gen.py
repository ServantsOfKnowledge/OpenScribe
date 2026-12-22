"""Multilingual Unicode transliteration and Internet Archive identifier generation."""
from __future__ import annotations

import re
import secrets
import unicodedata

IDENTIFIER_MAX = 80
IDENTIFIER_MIN = 5
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{4,79}$")
IDENTIFIER_ERR = "Identifier needs 5 to 80 characters (recommended Internet Archive limit): start with a letter or digit, using letters, digits, dots, dashes or underscores"

# Safe lowercase alphanumeric alphabet (omits visually ambiguous 0/O, 1/l)
_UID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"

# 9 Indic Unicode blocks share an identical 0x00..0x7F layout:
# Devanagari (0900), Bengali (0980), Gurmukhi (0A00), Gujarati (0A80),
# Oriya (0B00), Tamil (0B80), Telugu (0C00), Kannada (0C80), Malayalam (0D00).
_INDIC_BASES = (0x0900, 0x0980, 0x0A00, 0x0A80, 0x0B00, 0x0B80, 0x0C00, 0x0C80, 0x0D00)

_INDIC_INDEP_VOWELS = {
    0x04: "a", 0x05: "a", 0x06: "a", 0x07: "i", 0x08: "i",
    0x09: "u", 0x0A: "u", 0x0B: "ri", 0x0C: "li", 0x0D: "e",
    0x0E: "e", 0x0F: "e", 0x10: "ai", 0x11: "o", 0x12: "o",
    0x13: "o", 0x14: "au", 0x60: "ri", 0x61: "li",
}

_INDIC_MATRAS = {
    0x3E: "a", 0x3F: "i", 0x40: "i", 0x41: "u", 0x42: "u",
    0x43: "ri", 0x44: "ri", 0x45: "e", 0x46: "e", 0x47: "e",
    0x48: "ai", 0x49: "o", 0x4A: "o", 0x4B: "o", 0x4C: "au",
    0x55: "", 0x56: "ai", 0x57: "au", 0x62: "li", 0x63: "li",
}

_INDIC_CONSONANTS = {
    0x15: "k", 0x16: "kh", 0x17: "g", 0x18: "gh", 0x19: "ng",
    0x1A: "ch", 0x1B: "chh", 0x1C: "j", 0x1D: "jh", 0x1E: "ny",
    0x1F: "t", 0x20: "th", 0x21: "d", 0x22: "dh", 0x23: "n",
    0x24: "t", 0x25: "th", 0x26: "d", 0x27: "dh", 0x28: "n", 0x29: "n",
    0x2A: "p", 0x2B: "ph", 0x2C: "b", 0x2D: "bh", 0x2E: "m",
    0x2F: "y", 0x30: "r", 0x31: "r", 0x32: "l", 0x33: "l",
    0x34: "zh", 0x35: "v", 0x36: "sh", 0x37: "sh", 0x38: "s", 0x39: "h",
    0x58: "q", 0x59: "kh", 0x5A: "gh", 0x5B: "z", 0x5C: "d", 0x5D: "dh",
    0x5E: "f", 0x5F: "y", 0x79: "z", 0x7A: "y",
}

_INDIC_SIGNS = {
    0x01: "n", 0x02: "m", 0x03: "h", 0x3D: "", 0x70: "", 0x71: "",
}

_CYRILLIC_GREEK_FALLBACK = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "e", "θ": "th",
    "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p",
    "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "y", "φ": "ph", "χ": "ch", "ψ": "ps", "ω": "o",
}


def _indic_block(cp: int) -> tuple[int, int] | None:
    for base in _INDIC_BASES:
        if base <= cp <= base + 0x7F:
            return base, cp - base
    return None


def _transliterate_indic_run(text: str) -> str:
    """Transliterate Unicode Indic characters cleanly with virama and inherent 'a' handling."""
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        cp = ord(ch)
        blk = _indic_block(cp)
        if blk is None:
            out.append(ch)
            i += 1
            continue
        base, off = blk
        if 0x66 <= off <= 0x6F:
            out.append(str(off - 0x66))
            i += 1
            continue
        if off in _INDIC_INDEP_VOWELS:
            out.append(_INDIC_INDEP_VOWELS[off])
            i += 1
            continue
        if off in _INDIC_CONSONANTS:
            cons = _INDIC_CONSONANTS[off]
            # Handle optional nukta (0x3C) right after consonant
            nxt_i = i + 1
            if nxt_i < n and ord(text[nxt_i]) == base + 0x3C:
                nxt_i += 1
            if nxt_i < n:
                nxt_cp = ord(text[nxt_i])
                nxt_off = nxt_cp - base if base <= nxt_cp <= base + 0x7F else -1
                if nxt_off == 0x4D:  # virama / halant suppresses inherent 'a'
                    out.append(cons)
                    i = nxt_i + 1
                    continue
                if nxt_off in _INDIC_MATRAS:
                    out.append(cons + _INDIC_MATRAS[nxt_off])
                    i = nxt_i + 1
                    continue
            out.append(cons + "a")
            i = nxt_i
            continue
        if off in _INDIC_MATRAS:
            out.append(_INDIC_MATRAS[off])
        elif off in _INDIC_SIGNS:
            out.append(_INDIC_SIGNS[off])
        # Nukta/virama stray or punctuation falls through silently
        i += 1
    return "".join(out)


def transliterate_text(text: str) -> str:
    """Transliterate arbitrary Unicode text (Indic, Latin accents, Cyrillic, CJK, etc.) to ASCII."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    step1 = _transliterate_indic_run(raw)
    if step1.isascii():
        return step1
    try:
        from unidecode import unidecode  # type: ignore
        step2 = unidecode(step1)
    except Exception:
        norm = unicodedata.normalize("NFKD", step1)
        chars: list[str] = []
        for ch in norm:
            if unicodedata.combining(ch):
                continue
            low = ch.lower()
            if low in _CYRILLIC_GREEK_FALLBACK:
                chars.append(_CYRILLIC_GREEK_FALLBACK[low])
            elif ord(ch) < 128:
                chars.append(ch)
            else:
                chars.append(" ")
        step2 = "".join(chars)
    return step2.encode("ascii", "ignore").decode("ascii")


def clean_prefix(prefix: str) -> str:
    """Transliterate and sanitize an operator-supplied identifier prefix for Internet Archive rules."""
    ascii_p = transliterate_text(prefix)
    # Keep case as entered where valid, strip spaces/disallowed chars
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_p)
    cleaned = re.sub(r"([._-])\1+", r"\1", cleaned)
    cleaned = re.sub(r"^[._-]+", "", cleaned)
    return cleaned


def slugify_title(title: str, max_len: int = 64) -> str:
    """Build a lowercase IA-safe ASCII slug from a title (transliterating non-Latin Unicode)."""
    ascii_t = transliterate_text(title).lower()
    words = re.findall(r"[a-z0-9]+", ascii_t)
    slug = "-".join(words)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if not slug:
        slug = "book"
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-") or "book"
    return slug


def random_uid(length: int = 4) -> str:
    return "".join(secrets.choice(_UID_ALPHABET) for _ in range(max(3, length)))


def compose_identifier(
    title: str,
    prefix: str = "",
    *,
    uid: str | None = None,
    max_length: int = IDENTIFIER_MAX,
) -> str:
    """Combine clean prefix + transliterated title slug + short unique suffix within 5..80 IA bounds."""
    uid_part = re.sub(r"[^a-z0-9]", "", (uid or random_uid(4)).lower()) or random_uid(4)
    p = clean_prefix(prefix)
    # Reserve space for at least 1 slug char + '-' + uid_part (<= 73 chars for prefix)
    reserve = 2 + len(uid_part)
    if len(p) > max_length - reserve:
        p = p[: max(0, max_length - reserve)]
    sep = "" if (not p or p[-1] in "._-") else "."
    budget_for_slug = max_length - len(p) - len(sep) - 1 - len(uid_part)
    slug = slugify_title(title, max_len=max(1, min(64, budget_for_slug)))
    candidate = f"{p}{sep}{slug}-{uid_part}"
    if len(candidate) > max_length:
        candidate = candidate[:max_length]
    candidate = re.sub(r"^[._-]+", "", candidate)
    while len(candidate) < IDENTIFIER_MIN:
        candidate += random_uid(2)
    return candidate[:max_length]
