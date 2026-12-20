"""Unit tests for static shadow vocabulary."""

from __future__ import annotations

import unicodedata

import pytest

from vn_invoice_mcp.shadow.vocab import (
    MAX_VOCAB_NUMERIC_DIGITS,
    VOCAB,
    is_vocab_token,
    tokenize_text,
)


@pytest.mark.unit
def test_common_vietnamese_words_and_places_in_vocab() -> None:
    expected_phrases = (
        "Nguyễn Thị",
        "Lê Hoàng Anh",
        "Bùi Thanh Tùng",
        "Công ty TNHH",
        "Cổ phần",
        "Cty",
        "Đà Nẵng",
        "Hội An",
        "Hà Nội",
        "Hồ Chí Minh",
    )
    for phrase in expected_phrases:
        tokens = tokenize_text(phrase)
        assert tokens
        for tok in tokens:
            assert is_vocab_token(tok), f"Expected '{tok}' from '{phrase}' in VOCAB"
    # NFD input normalizes to NFC and matches.
    nfd = unicodedata.normalize("NFD", "Đà Nẵng")
    for tok in tokenize_text(nfd):
        assert is_vocab_token(tok)
    # Diacritic-folded tokens also match.
    for tok in tokenize_text("cong ty tnhh da nang hoi an"):
        assert is_vocab_token(tok)


@pytest.mark.unit
def test_numeric_token_length_rule() -> None:
    assert MAX_VOCAB_NUMERIC_DIGITS == 4
    assert is_vocab_token("0")
    assert is_vocab_token("2026")
    assert not is_vocab_token("12345")
    assert not is_vocab_token("0101234567")
    assert is_vocab_token("")


@pytest.mark.unit
def test_proprietary_tokens_not_in_vocab() -> None:
    assert "vinhomes" not in VOCAB
    assert not is_vocab_token("VINHOMES")
    assert not is_vocab_token("SECRETCODE99")
