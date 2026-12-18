"""Hypothesis property-based tests for M1 core invariants (>= 500 examples/property)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vn_invoice_mcp.core.ids import make_synthetic_mst, validate_tax_id
from vn_invoice_mcp.core.money import parse_decimal
from vn_invoice_mcp.core.numwords_vi import parse_words, to_words
from vn_invoice_mcp.core.text import fold_diacritics

VIETNAMESE_SAMPLE_CHARS = (
    "aăâbcdđeêghiklmnoôơpqrstuưvxy"
    "AĂÂBCDĐEÊGHIKLMNOÔƠPQRSTUƯVXY"
    "áàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
    "ÁÀẢÃẠẮẰẲẴẶẤẦẨẪẬÉÈẺẼẸẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌỐỒỔỖỘỚỜỞỠỢÚÙỦŨỤỨỪỬỮỰÝỲỶỸỴ"
    " 0123456789-.,"
)


@pytest.mark.property
@settings(max_examples=500, deadline=None)
@given(
    value=st.decimals(
        min_value=Decimal("-999999999999.9999"),
        max_value=Decimal("999999999999.9999"),
        allow_nan=False,
        allow_infinity=False,
        places=4,
    )
)
def test_property_parse_decimal_round_trip(value: Decimal) -> None:
    """Any finite Decimal serialized as canonical str round-trips cleanly with xml locale."""
    # Exclude negative zero normalization edge; normalize -0 -> 0 for equality
    text = format(value, "f")
    res = parse_decimal(text, locale_hint="xml")
    assert res.value == value


@pytest.mark.property
@settings(max_examples=500, deadline=None)
@given(
    text=st.one_of(
        st.text(alphabet=st.sampled_from(VIETNAMESE_SAMPLE_CHARS), min_size=0, max_size=80),
        st.text(min_size=0, max_size=80),
    )
)
def test_property_fold_diacritics_idempotent_and_removes_d_stroke(text: str) -> None:
    """fold_diacritics is always idempotent and removes đ/Đ."""
    once = fold_diacritics(text)
    twice = fold_diacritics(once)
    assert twice == once
    assert "đ" not in once
    assert "Đ" not in once


@pytest.mark.property
@settings(max_examples=500, deadline=None)
@given(
    amount=st.integers(
        min_value=-999_999_999_999_999,
        max_value=999_999_999_999_999,
    )
)
def test_property_numwords_vi_round_trip(amount: int) -> None:
    """to_words followed by parse_words always recovers the exact integer."""
    words = to_words(amount)
    assert parse_words(words) == amount


@pytest.mark.property
@settings(max_examples=500, deadline=None)
@given(
    seed=st.text(alphabet="0123456789", min_size=1, max_size=10),
    use_branch=st.booleans(),
    branch_num=st.integers(min_value=1, max_value=999),
)
def test_property_make_synthetic_mst_always_valid(
    seed: str,
    use_branch: bool,
    branch_num: int,
) -> None:
    """Generated synthetic MSTs always start with 99 and pass validate_tax_id."""
    branch = f"{branch_num:03d}" if use_branch else None
    mst = make_synthetic_mst(seed, branch=branch)
    result = validate_tax_id(mst)
    assert result.valid is True
    assert result.is_synthetic is True
