"""Vietnamese number-to-words conversion, canonical normalization, and words-to-int parser."""

from __future__ import annotations

import re
from decimal import Decimal

from vn_invoice_mcp.core.text import normalize_unicode

_DIGITS: tuple[str, ...] = (
    "không",
    "một",
    "hai",
    "ba",
    "bốn",
    "năm",
    "sáu",
    "bảy",
    "tám",
    "chín",
)

_DIGIT_WORD_MAP: dict[str, int] = {
    "không": 0,
    "một": 1,
    "mốt": 1,
    "hai": 2,
    "ba": 3,
    "bốn": 4,
    "tư": 4,
    "năm": 5,
    "lăm": 5,
    "nhăm": 5,
    "sáu": 6,
    "bảy": 7,
    "bẩy": 7,
    "tám": 8,
    "chín": 9,
}

_PUNCT_RE = re.compile(r"[.,;:!?()\"']+")
_MULTI_SPACE_RE = re.compile(r"\s+")


def _read_triplet(number: int, *, is_first_group: bool) -> str:
    hundreds = number // 100
    tens = (number % 100) // 10
    ones = number % 10

    parts: list[str] = []
    if hundreds > 0:
        parts.append(f"{_DIGITS[hundreds]} trăm")
    elif not is_first_group:
        parts.append("không trăm")

    if tens == 0:
        if ones > 0:
            if hundreds > 0 or not is_first_group:
                parts.append("lẻ")
            parts.append(_DIGITS[ones])
    elif tens == 1:
        parts.append("mười")
        if ones == 5:
            parts.append("lăm")
        elif ones > 0:
            parts.append(_DIGITS[ones])
    else:
        parts.append(f"{_DIGITS[tens]} mươi")
        if ones == 1:
            parts.append("mốt")
        elif ones == 4:
            parts.append("tư")
        elif ones == 5:
            parts.append("lăm")
        elif ones > 0:
            parts.append(_DIGITS[ones])

    return " ".join(parts)


def _read_under_billion(number: int, *, is_highest_block: bool) -> str:
    millions = number // 1_000_000
    thousands = (number % 1_000_000) // 1_000
    units = number % 1_000

    groups: list[tuple[int, str]] = [
        (millions, "triệu"),
        (thousands, "nghìn"),
        (units, ""),
    ]

    parts: list[str] = []
    started = not is_highest_block
    for value, unit in groups:
        if value == 0:
            continue
        triplet = _read_triplet(value, is_first_group=not started)
        started = True
        if unit:
            parts.append(f"{triplet} {unit}")
        else:
            parts.append(triplet)
    return " ".join(parts)


def to_words(
    n: int,
    *,
    currency_unit: str = "đồng",
    include_currency: bool = True,
) -> str:
    """Convert an integer amount into standard Vietnamese words."""
    if isinstance(n, bool):
        raise TypeError("bool is not supported by to_words")

    if n == 0:
        core = "không"
        return f"{core} {currency_unit}".strip() if include_currency else core

    negative = n < 0
    remaining = abs(n)

    billion_blocks: list[int] = []
    while remaining > 0:
        billion_blocks.append(remaining % 1_000_000_000)
        remaining //= 1_000_000_000

    parts: list[str] = []
    highest_idx = len(billion_blocks) - 1
    for idx in range(highest_idx, -1, -1):
        block_val = billion_blocks[idx]
        if block_val == 0:
            continue
        block_text = _read_under_billion(block_val, is_highest_block=(idx == highest_idx))
        if idx > 0:
            block_text = f"{block_text} {' '.join(['tỷ'] * idx)}"
        parts.append(block_text)

    core = " ".join(parts)
    if negative:
        core = f"âm {core}"
    if include_currency and currency_unit:
        return f"{core} {currency_unit}".strip()
    return core


def normalize_words(text: str) -> str:
    """Normalize Vietnamese currency words by standardizing regional & spelling variants."""
    cleaned = normalize_unicode(text).lower()
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return ""

    tokens = cleaned.split(" ")
    normalized_tokens: list[str] = []
    for tok in tokens:
        if tok == "ngàn":
            normalized_tokens.append("nghìn")
        elif tok == "linh":
            normalized_tokens.append("lẻ")
        elif tok == "tỉ":
            normalized_tokens.append("tỷ")
        elif tok == "bẩy":
            normalized_tokens.append("bảy")
        elif tok == "tư" and normalized_tokens and normalized_tokens[-1] == "mươi":
            normalized_tokens.append("bốn")
        elif tok in ("vnđ", "vnd"):
            normalized_tokens.append("đồng")
        else:
            normalized_tokens.append(tok)

    # Collapse "việt nam đồng" -> "đồng" and strip trailing "chẵn"/"chẳn"
    collapsed: list[str] = []
    idx = 0
    while idx < len(normalized_tokens):
        if normalized_tokens[idx : idx + 3] == ["việt", "nam", "đồng"]:
            collapsed.append("đồng")
            idx += 3
        else:
            collapsed.append(normalized_tokens[idx])
            idx += 1

    while collapsed and collapsed[-1] in ("chẵn", "chẳn"):
        collapsed.pop()

    # Deduplicate adjacent "đồng"
    while len(collapsed) >= 2 and collapsed[-1] == "đồng" and collapsed[-2] == "đồng":
        collapsed.pop()

    return " ".join(collapsed)


def _parse_triplet_tokens(tokens: list[str]) -> int | None:
    """Parse a 0..999 Vietnamese triplet token slice into an int, or None if invalid."""
    if not tokens:
        return None

    idx = 0
    n = len(tokens)
    value = 0
    has_hundreds = False

    if n >= 2 and tokens[1] == "trăm":
        hundreds_digit = _DIGIT_WORD_MAP.get(tokens[0])
        if hundreds_digit is None:
            return None
        value += hundreds_digit * 100
        idx = 2
        has_hundreds = True
        if idx == n:
            return value

    if idx < n and tokens[idx] == "lẻ":
        idx += 1
        if idx != n - 1:
            return None
        ones = _DIGIT_WORD_MAP.get(tokens[idx])
        if ones is None or ones == 0:
            return None
        return value + ones

    if idx < n and tokens[idx] == "mười":
        value += 10
        idx += 1
        if idx == n:
            return value
        if idx != n - 1:
            return None
        ones = _DIGIT_WORD_MAP.get(tokens[idx])
        if ones is None or ones == 0:
            return None
        return value + ones

    if idx + 1 < n and tokens[idx + 1] == "mươi":
        tens = _DIGIT_WORD_MAP.get(tokens[idx])
        if tens is None or tens < 2:
            return None
        value += tens * 10
        idx += 2
        if idx == n:
            return value
        if idx != n - 1:
            return None
        ones = _DIGIT_WORD_MAP.get(tokens[idx])
        if ones is None or ones == 0:
            return None
        return value + ones

    if idx == n - 1:
        ones = _DIGIT_WORD_MAP.get(tokens[idx])
        if ones is None:
            return None
        if has_hundreds and ones == 0:
            return None
        return value + ones

    return None


def _parse_under_billion_tokens(tokens: list[str]) -> int | None:
    if not tokens:
        return None
    remaining = list(tokens)
    total = 0

    for scale_word, multiplier in (("triệu", 1_000_000), ("nghìn", 1_000)):
        if scale_word in remaining:
            pos = remaining.index(scale_word)
            left = remaining[:pos]
            right = remaining[pos + 1 :]
            triplet = _parse_triplet_tokens(left)
            if triplet is None:
                return None
            total += triplet * multiplier
            remaining = right
            if not remaining:
                return total

    triplet = _parse_triplet_tokens(remaining)
    if triplet is None:
        return None
    return total + triplet


def parse_words(text: str) -> int | None:
    """Parse Vietnamese amount-in-words back into an integer, or None if invalid."""
    norm = normalize_words(text)
    if not norm:
        return None

    tokens = norm.split(" ")
    if tokens and tokens[-1] == "đồng":
        tokens.pop()
    if not tokens:
        return None

    negative = False
    if tokens[0] == "âm":
        negative = True
        tokens = tokens[1:]
    if not tokens:
        return None

    if tokens == ["không"]:
        return 0

    total = 0
    idx = 0
    n = len(tokens)
    while idx < n:
        if "tỷ" not in tokens[idx:]:
            tail_val = _parse_under_billion_tokens(tokens[idx:])
            if tail_val is None:
                return None
            total += tail_val
            break

        ty_pos = tokens.index("tỷ", idx)
        block_tokens = tokens[idx:ty_pos]
        if not block_tokens:
            return None
        block_val = _parse_under_billion_tokens(block_tokens)
        if block_val is None:
            return None

        ty_count = 0
        while ty_pos + ty_count < n and tokens[ty_pos + ty_count] == "tỷ":
            ty_count += 1

        total += block_val * (1_000_000_000**ty_count)
        idx = ty_pos + ty_count

    return -total if negative else total


def words_match_amount(words: str, amount: Decimal) -> bool:
    """Return True if Vietnamese words `words` match integer VND `amount`."""
    if not words or not words.strip():
        return False
    if not amount.is_finite():
        return False
    if amount != amount.to_integral_value():
        return False
    target_int = int(amount)
    parsed = parse_words(words)
    if parsed is not None:
        return parsed == target_int
    return normalize_words(words) == normalize_words(to_words(target_int))
