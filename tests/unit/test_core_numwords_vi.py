"""Unit tests for `vn_invoice_mcp.core.numwords_vi` (>= 200 number-words pairs)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from vn_invoice_mcp.core.numwords_vi import (
    normalize_words,
    parse_words,
    to_words,
    words_match_amount,
)

CANONICAL_PAIRS: list[tuple[int, str]] = [
    (0, "không đồng"),
    (1, "một đồng"),
    (4, "bốn đồng"),
    (5, "năm đồng"),
    (10, "mười đồng"),
    (11, "mười một đồng"),
    (14, "mười bốn đồng"),
    (15, "mười lăm đồng"),
    (19, "mười chín đồng"),
    (20, "hai mươi đồng"),
    (21, "hai mươi mốt đồng"),
    (24, "hai mươi tư đồng"),
    (25, "hai mươi lăm đồng"),
    (34, "ba mươi tư đồng"),
    (45, "bốn mươi lăm đồng"),
    (51, "năm mươi mốt đồng"),
    (99, "chín mươi chín đồng"),
    (100, "một trăm đồng"),
    (101, "một trăm lẻ một đồng"),
    (104, "một trăm lẻ bốn đồng"),
    (105, "một trăm lẻ năm đồng"),
    (110, "một trăm mười đồng"),
    (111, "một trăm mười một đồng"),
    (115, "một trăm mười lăm đồng"),
    (121, "một trăm hai mươi mốt đồng"),
    (124, "một trăm hai mươi tư đồng"),
    (125, "một trăm hai mươi lăm đồng"),
    (505, "năm trăm lẻ năm đồng"),
    (1_000, "một nghìn đồng"),
    (1_001, "một nghìn không trăm lẻ một đồng"),
    (1_005, "một nghìn không trăm lẻ năm đồng"),
    (1_015, "một nghìn không trăm mười lăm đồng"),
    (1_021, "một nghìn không trăm hai mươi mốt đồng"),
    (1_105, "một nghìn một trăm lẻ năm đồng"),
    (10_000, "mười nghìn đồng"),
    (15_420, "mười lăm nghìn bốn trăm hai mươi đồng"),
    (21_005, "hai mươi mốt nghìn không trăm lẻ năm đồng"),
    (100_000, "một trăm nghìn đồng"),
    (1_000_000, "một triệu đồng"),
    (1_000_005, "một triệu không trăm lẻ năm đồng"),
    (1_005_000, "một triệu không trăm lẻ năm nghìn đồng"),
    (1_234_567, "một triệu hai trăm ba mươi tư nghìn năm trăm sáu mươi bảy đồng"),
    (25_050_005, "hai mươi lăm triệu không trăm năm mươi nghìn không trăm lẻ năm đồng"),
    (1_000_000_000, "một tỷ đồng"),
    (1_000_000_005, "một tỷ không trăm lẻ năm đồng"),
    (1_002_003_004, "một tỷ không trăm lẻ hai triệu không trăm lẻ ba nghìn không trăm lẻ bốn đồng"),
    (
        123_456_789_012,
        (
            "một trăm hai mươi ba tỷ bốn trăm năm mươi sáu triệu "
            "bảy trăm tám mươi chín nghìn không trăm mười hai đồng"
        ),
    ),
    (
        987_654_321_999,
        "chín trăm tám mươi bảy tỷ sáu trăm năm mươi tư triệu "
        "ba trăm hai mươi mốt nghìn chín trăm chín mươi chín đồng",
    ),
    (-50_000, "âm năm mươi nghìn đồng"),
    (-1_005_240, "âm một triệu không trăm lẻ năm nghìn hai trăm bốn mươi đồng"),
]


def _build_200_plus_test_numbers() -> list[int]:
    numbers: list[int] = [n for n, _ in CANONICAL_PAIRS]
    # Add 0..105 systematically (covers all units/tens/le/mot/tu/lam transitions)
    numbers.extend(range(0, 106))
    # Add multi-scale benchmarks up to hundreds of billions
    for exp in range(3, 12):
        base = 10**exp
        for mult in (1, 2, 4, 5):
            val = base * mult
            numbers.extend((val, val + 1, val + 5, val + 21, val + 24, val + 25, val + 105))
    # Deduplicate while preserving order
    seen: set[int] = set()
    unique: list[int] = []
    for n in numbers:
        if n not in seen:
            seen.add(n)
            unique.append(n)
    return unique


ALL_TEST_NUMBERS = _build_200_plus_test_numbers()


@pytest.mark.unit
def test_canonical_pairs_exact_words() -> None:
    """Canonical Vietnamese number-word pairs match exact specification."""
    assert len(ALL_TEST_NUMBERS) >= 200
    for amount, expected_words in CANONICAL_PAIRS:
        actual = to_words(amount)
        assert actual == expected_words
        assert parse_words(actual) == amount
        assert words_match_amount(expected_words, Decimal(amount)) is True


@pytest.mark.unit
@pytest.mark.parametrize("amount", ALL_TEST_NUMBERS)
def test_200_plus_numbers_round_trip(amount: int) -> None:
    """Over 200 integers across scales round-trip cleanly through to_words and parse_words."""
    words = to_words(amount)
    assert parse_words(words) == amount
    assert words_match_amount(words, Decimal(amount)) is True


@pytest.mark.unit
def test_regional_and_spelling_variants() -> None:
    """normalize_words and words_match_amount accept ngàn/nghìn, linh/lẻ, tư/bốn, tỉ/tỷ, chẵn."""
    variants = [
        ("Một trăm linh năm ngàn đồng chẵn.", Decimal("105000")),
        ("Hai mươi tư triệu không trăm linh năm nghìn đồng chẳn", Decimal("24005000")),
        ("Hai mươi bốn triệu không trăm lẻ năm nghìn Việt Nam Đồng", Decimal("24005000")),
        ("Một tỉ hai trăm triệu VNĐ", Decimal("1200000000")),
        ("Bẩy trăm bẩy mươi mốt nghìn VND", Decimal("771000")),
        ("mười bốn triệu đồng", Decimal("14000000")),
    ]
    for words, amount in variants:
        assert words_match_amount(words, amount) is True

    assert normalize_words("Một trăm linh năm ngàn đồng chẵn") == "một trăm lẻ năm nghìn đồng"
    assert to_words(0, include_currency=False) == "không"


@pytest.mark.unit
def test_words_mismatch_and_invalid_inputs() -> None:
    """Invalid word strings or fractional/mismatched amounts return None/False cleanly."""
    assert parse_words("") is None
    assert parse_words("đồng") is None
    assert parse_words("âm") is None
    assert parse_words("một hai ba") is None
    assert parse_words("tỷ") is None
    assert parse_words("một trăm không") is None
    assert parse_words("hai mươi mươi") is None
    assert words_match_amount("", Decimal("100")) is False
    assert words_match_amount("một trăm đồng", Decimal("100.5")) is False
    assert words_match_amount("một trăm đồng", Decimal("NaN")) is False
    assert words_match_amount("một trăm đồng", Decimal("200")) is False
    with pytest.raises(TypeError):
        to_words(True)
