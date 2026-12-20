"""Unit tests for recon/blocking.py multi-channel candidate generation and boundary safety."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import ReconConfig, Row
from vn_invoice_mcp.recon.blocking import (
    amount_bucket_key,
    extract_rare_name_tokens,
    generate_candidates,
)
from vn_invoice_mcp.recon.normalize import normalize_row


@pytest.mark.unit
def test_blocking_amount_bucket_adjacent_boundaries_and_negatives() -> None:
    """Pairs straddling bucket boundaries (including negatives) always meet."""
    # Positive boundary: 4999 (bucket 0) vs 5001 (bucket 1) -> diff 2 VND <= 5000
    a1 = normalize_row(
        Row(source_id="a", ref="a1", amount=Decimal("4999"), row_date=date(2026, 7, 15))
    )
    b1 = normalize_row(
        Row(source_id="b", ref="b1", amount=Decimal("5001"), row_date=date(2026, 7, 15))
    )
    assert amount_bucket_key(a1, Decimal("5000")) == ("VND", 0)
    assert amount_bucket_key(b1, Decimal("5000")) == ("VND", 1)
    res1 = generate_candidates([a1], [b1])
    assert res1.pairs == ((0, 0),)
    assert "amount_date" in res1.channels[(0, 0)]

    # Larger boundary: 999999 vs 1004999 (diff = 5000 VND exactly)
    a2 = normalize_row(
        Row(source_id="a", ref="a2", amount=Decimal("999999"), row_date=date(2026, 7, 15))
    )
    b2 = normalize_row(
        Row(source_id="b", ref="b2", amount=Decimal("1004999"), row_date=date(2026, 7, 15))
    )
    res2 = generate_candidates([a2], [b2])
    assert res2.pairs == ((0, 0),)

    # Negative boundary: ROUND_FLOOR ensures -5001 -> -2 and -4999 -> -1 (adjacent!)
    a3 = normalize_row(
        Row(source_id="a", ref="a3", amount=Decimal("-5001"), row_date=date(2026, 7, 15))
    )
    b3 = normalize_row(
        Row(source_id="b", ref="b3", amount=Decimal("-4999"), row_date=date(2026, 7, 15))
    )
    assert amount_bucket_key(a3, Decimal("5000")) == ("VND", -2)
    assert amount_bucket_key(b3, Decimal("5000")) == ("VND", -1)
    res3 = generate_candidates([a3], [b3])
    assert res3.pairs == ((0, 0),)


@pytest.mark.unit
def test_blocking_date_window_crosses_month_and_year_boundaries() -> None:
    """Ordinal date window matches across 31/01 -> 01/02 and 30/12 -> 02/01."""
    a_jan = normalize_row(
        Row(source_id="a", ref="aj", amount=Decimal("100000"), row_date=date(2026, 1, 31))
    )
    b_feb = normalize_row(
        Row(source_id="b", ref="bf", amount=Decimal("100000"), row_date=date(2026, 2, 1))
    )
    assert generate_candidates([a_jan], [b_feb]).pairs == ((0, 0),)

    a_dec = normalize_row(
        Row(source_id="a", ref="ad", amount=Decimal("100000"), row_date=date(2025, 12, 30))
    )
    b_ny = normalize_row(
        Row(source_id="b", ref="bn", amount=Decimal("100000"), row_date=date(2026, 1, 2))
    )
    assert generate_candidates([a_dec], [b_ny]).pairs == ((0, 0),)

    b_far = normalize_row(
        Row(source_id="b", ref="bfar", amount=Decimal("100000"), row_date=date(2026, 1, 5))
    )
    assert generate_candidates([a_dec], [b_far]).pairs == ()


@pytest.mark.unit
def test_blocking_hard_key_fuzzy_key_and_tax_code_root_channels() -> None:
    """All hard/fuzzy keys and tax_code_root channels trigger correctly."""
    mst = make_synthetic_mst("1234")
    # Exact PNR channel
    a_pnr = normalize_row(
        Row(source_id="a", ref="ap", keys={"booking_code": "ABC123"}, amount=Decimal("100"))
    )
    b_pnr = normalize_row(
        Row(source_id="b", ref="bp", keys={"booking_code": "ABC123"}, amount=Decimal("999999"))
    )
    res_pnr = generate_candidates([a_pnr], [b_pnr])
    assert "hard_key" in res_pnr.channels[(0, 0)]

    # Fuzzy O/0 PNR channel
    b_fpnr = normalize_row(
        Row(source_id="b", ref="bfp", keys={"booking_code": "0BC123"}, amount=Decimal("999999"))
    )
    a_opnr = normalize_row(
        Row(source_id="a", ref="aop", keys={"booking_code": "OBC123"}, amount=Decimal("100"))
    )
    res_fpnr = generate_candidates([a_opnr], [b_fpnr])
    assert "hard_key_fuzzy" in res_fpnr.channels[(0, 0)]

    # Same tax_code_root with totally different amount & date
    a_tax = normalize_row(
        Row(
            source_id="a",
            ref="at",
            keys={"tax_code": mst},
            amount=Decimal("100000"),
            row_date=date(2026, 1, 1),
        )
    )
    b_tax = normalize_row(
        Row(
            source_id="b",
            ref="bt",
            keys={"tax_code": mst},
            amount=Decimal("900000"),
            row_date=date(2026, 12, 1),
        )
    )
    res_tax = generate_candidates([a_tax], [b_tax])
    assert "tax_code_root" in res_tax.channels[(0, 0)]

    # Oversized tax bucket triggers deterministic sub-filtering
    cfg = ReconConfig(max_tax_bucket_pairs=4)
    many_a = [
        normalize_row(
            Row(
                source_id="a",
                ref=f"a{i}",
                keys={"tax_code": mst},
                amount=Decimal(str(i * 100_000)),
                row_date=date(2026, 1, 1),
            )
        )
        for i in range(1, 5)
    ]
    many_b = [
        normalize_row(
            Row(
                source_id="b",
                ref=f"b{i}",
                keys={"tax_code": mst},
                amount=Decimal(str(i * 100_000)),
                row_date=date(2026, 1, 1),
            )
        )
        for i in range(1, 5)
    ]
    sub_res = generate_candidates(many_a, many_b, cfg)
    assert sub_res.stats.candidate_count == 16  # same date matches within bucket


@pytest.mark.unit
def test_blocking_name_stopwords_and_bucket_cap() -> None:
    """Common corporate stopwords are stripped and oversized rare-token buckets are skipped."""
    assert extract_rare_name_tokens("cong ty dich vu thuong mai viet nam") == ()
    assert extract_rare_name_tokens("cong ty tnhh sao mai ha noi") == ("sao",)
    assert extract_rare_name_tokens("cong ty tnhh sao bac ha noi") == ("bac", "sao")

    a_rows = [
        normalize_row(Row(source_id="a", ref=f"a{i}", name="Công ty TNHH Phượng Hoàng Alpha"))
        for i in range(5)
    ]
    b_rows = [
        normalize_row(Row(source_id="b", ref=f"b{i}", name="Công ty CP Phượng Hoàng Alpha"))
        for i in range(5)
    ]
    cfg = ReconConfig(max_name_token_bucket=3)
    res = generate_candidates(a_rows, b_rows, cfg)
    assert res.pairs == ()
    assert "phuong" in res.stats.skipped_name_tokens
    assert "alpha" in res.stats.skipped_name_tokens

    # Empty input
    empty = generate_candidates([], b_rows)
    assert empty.stats.cartesian_size == 0
    assert empty.pairs == ()


@pytest.mark.unit
def test_blocking_fx_conversion_and_missing_date_fallback() -> None:
    """USD row with fx_rate blocks against equivalent VND row; date=None fallback works."""
    a_usd = normalize_row(
        Row(
            source_id="a",
            ref="u1",
            amount=Decimal("100"),
            currency="USD",
            fx_rate=Decimal("25000"),
            row_date=date(2026, 7, 15),
        )
    )
    b_vnd = normalize_row(
        Row(
            source_id="b",
            ref="v1",
            amount=Decimal("2501000"),
            currency="VND",
            row_date=date(2026, 7, 15),
        )
    )
    res_fx = generate_candidates([a_usd], [b_vnd])
    assert res_fx.pairs == ((0, 0),)

    # Missing dates fallback
    a_nd = normalize_row(Row(source_id="a", ref="nd1", amount=Decimal("500000")))
    b_nd = normalize_row(Row(source_id="b", ref="nd2", amount=Decimal("502000")))
    res_nd = generate_candidates([a_nd], [b_nd])
    assert res_nd.pairs == ((0, 0),)
