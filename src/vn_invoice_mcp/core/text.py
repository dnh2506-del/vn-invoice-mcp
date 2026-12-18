"""Pure Vietnamese text normalization, diacritic folding (including đ/Đ), and legal-form split."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_INVISIBLE_CHARS = frozenset({"\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00ad"})
_SPACE_CHARS = frozenset({"\u00a0", "\u202f", "\u2009", "\t", "\r", "\n"})
_PUNCT_TO_SPACE_RE = re.compile(r"[^\w\s]+", flags=re.UNICODE)
_MULTI_SPACE_RE = re.compile(r"\s+")
_CODE_STRIP_RE = re.compile(r"[\s\-._/\\]+")

# Ordered longest/most-specific first so multi-word legal forms match before short forms.
_LEGAL_FORM_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "TNHH_MTV",
        (
            "trach nhiem huu han mot thanh vien",
            "trach nhiem huu han mtv",
            "trach nhiem huu han 1tv",
            "tnhh mot thanh vien",
            "tnhh mtv",
            "tnhh 1tv",
        ),
    ),
    (
        "TNHH",
        (
            "trach nhiem huu han",
            "company limited",
            "co ltd",
            "tnhh",
            "ltd",
            "llc",
            "limited",
        ),
    ),
    (
        "CP",
        (
            "joint stock company",
            "joint stock",
            "co phan",
            "jsc",
            "cp",
        ),
    ),
    (
        "DNTN",
        (
            "doanh nghiep tu nhan",
            "dntn",
        ),
    ),
    (
        "HTX",
        (
            "hop tac xa",
            "htx",
        ),
    ),
    (
        "HKD",
        (
            "ho kinh doanh",
            "hkd",
        ),
    ),
    (
        "VPDD",
        (
            "van phong dai dien",
            "vpdd",
        ),
    ),
    (
        "CN",
        ("chi nhanh",),
    ),
    (
        "CORP",
        (
            "corporation",
            "corp",
        ),
    ),
)

_COMPANY_PREFIXES: tuple[str, ...] = (
    "cong ty",
    "cty",
    "c ty",
    "company",
)

_FUZZY_TRANSLATION = str.maketrans({"O": "0", "I": "1"})


@dataclass(frozen=True, slots=True)
class CompanyNameParts:
    """Normalized company core name separated from its canonical legal form."""

    raw: str
    core_name: str
    legal_form: str | None


def strip_invisible(text: str) -> str:
    """Remove zero-width/BOM/soft-hyphen characters and normalize exotic spaces."""
    chars: list[str] = []
    for ch in text:
        if ch in _INVISIBLE_CHARS:
            continue
        if ch in _SPACE_CHARS:
            chars.append(" ")
        else:
            chars.append(ch)
    return "".join(chars)


def normalize_unicode(text: str) -> str:
    """Normalize text to NFC after stripping invisible characters."""
    return unicodedata.normalize("NFC", strip_invisible(text))


def fold_diacritics(text: str) -> str:
    """Strip Vietnamese diacritics and map `đ/Đ` -> `d/D` idempotently."""
    nfc = normalize_unicode(text)
    nfd = unicodedata.normalize("NFD", nfc)
    without_marks = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    mapped = without_marks.replace("đ", "d").replace("Đ", "D")
    return unicodedata.normalize("NFC", mapped)


def normalize_text(text: str) -> str:
    """Fold diacritics, lowercase, replace punctuation with spaces, and collapse whitespace."""
    folded = fold_diacritics(text).lower()
    no_punct = _PUNCT_TO_SPACE_RE.sub(" ", folded).replace("_", " ")
    return _MULTI_SPACE_RE.sub(" ", no_punct).strip()


def _remove_phrase(tokens: list[str], phrase_tokens: list[str]) -> tuple[list[str], bool]:
    n = len(phrase_tokens)
    if n == 0 or len(tokens) < n:
        return tokens, False
    for idx in range(len(tokens) - n + 1):
        if tokens[idx : idx + n] == phrase_tokens:
            return tokens[:idx] + tokens[idx + n :], True
    return tokens, False


def split_company_name(name: str) -> CompanyNameParts:
    """Extract canonical legal form and core name from a Vietnamese/English company name."""
    norm = normalize_text(name)
    if not norm:
        return CompanyNameParts(raw=name, core_name="", legal_form=None)

    tokens = norm.split(" ")
    matched_legal_form: str | None = None

    for canonical_form, variants in _LEGAL_FORM_PATTERNS:
        found = False
        for variant in variants:
            variant_tokens = variant.split(" ")
            updated, removed = _remove_phrase(tokens, variant_tokens)
            if removed:
                tokens = updated
                matched_legal_form = canonical_form
                found = True
                break
        if found:
            break

    for prefix in _COMPANY_PREFIXES:
        prefix_tokens = prefix.split(" ")
        if len(tokens) >= len(prefix_tokens) and tokens[: len(prefix_tokens)] == prefix_tokens:
            tokens = tokens[len(prefix_tokens) :]
            break

    core_name = " ".join(tok for tok in tokens if tok).strip()
    return CompanyNameParts(raw=name, core_name=core_name, legal_form=matched_legal_form)


def norm_code(text: str) -> str:
    """Normalize an alphanumeric code (PNR, ticket, invoice no) for hard matching."""
    folded = fold_diacritics(text).upper()
    return _CODE_STRIP_RE.sub("", folded)


def norm_code_fuzzy(text: str) -> str:
    """Normalize a code and apply O/0 and I/1 equivalence for fuzzy matching ONLY."""
    return norm_code(text).translate(_FUZZY_TRANSLATION)
