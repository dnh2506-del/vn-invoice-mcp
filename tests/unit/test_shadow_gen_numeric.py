"""Unit tests for shadow numeric and relative-date generators."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from vn_invoice_mcp.shadow.gen_numeric import (
    DEFAULT_REFERENCE_DATE,
    choose_synthetic_anchor,
    sample_amount,
    sample_relative_date,
)
from vn_invoice_mcp.shadow.models import AmountStats, RelativeDateStats
from vn_invoice_mcp.shadow.privacy import FIXED_AMOUNT_BIN_EDGES
from vn_invoice_mcp.shadow.rng import Rng


@pytest.mark.unit
def test_choose_synthetic_anchor_preserves_weekday_and_no_clamping() -> None:
    stats = RelativeDateStats(
        anchor_weekday=2,  # Wednesday
        min_offset_days=0,
        max_offset_days=180,
        offset_bin_edges=(0, 30, 90, 180, 365),
        offset_bin_counts=(10, 20, 15, 5),
        tz_shift_rate=Decimal("0.5"),
    )
    rng = Rng(42)
    for _ in range(30):
        anchor = choose_synthetic_anchor(stats, reference_date=DEFAULT_REFERENCE_DATE, rng=rng)
        assert anchor.weekday() == stats.anchor_weekday
        assert anchor + timedelta(days=stats.max_offset_days) <= DEFAULT_REFERENCE_DATE
        sampled, iso_ts = sample_relative_date(stats, anchor, rng)
        assert anchor <= sampled <= DEFAULT_REFERENCE_DATE
        assert iso_ts.startswith(sampled.isoformat() + "T")

    # Fallback when histogram empty
    empty_stats = RelativeDateStats(
        anchor_weekday=0,
        min_offset_days=0,
        max_offset_days=10,
        offset_bin_edges=(0, 30),
        offset_bin_counts=(0,),
        tz_shift_rate=Decimal("0"),
    )
    anchor2 = choose_synthetic_anchor(empty_stats, reference_date=date(2026, 12, 31))
    d2, ts2 = sample_relative_date(empty_stats, anchor2, Rng(1))
    assert anchor2 <= d2 <= date(2026, 12, 31)
    assert ts2.endswith("+07:00")


@pytest.mark.unit
def test_sample_amount_zero_negative_and_round_thousand() -> None:
    rng = Rng(1234)
    counts = tuple(10 if i == 6 else 0 for i in range(len(FIXED_AMOUNT_BIN_EDGES) - 1))
    zero_stats = AmountStats(
        p1=0,
        p99=0,
        bin_edges=FIXED_AMOUNT_BIN_EDGES,
        bin_counts=counts,
        round_thousand_rate=Decimal("1"),
        zero_rate=Decimal("1"),
        negative_rate=Decimal("0"),
    )
    assert sample_amount(zero_stats, rng) == Decimal("0")

    neg_round_stats = AmountStats(
        p1=500_000,
        p99=1_000_000,
        bin_edges=FIXED_AMOUNT_BIN_EDGES,
        bin_counts=counts,
        round_thousand_rate=Decimal("1"),
        zero_rate=Decimal("0"),
        negative_rate=Decimal("1"),
    )
    for _ in range(50):
        amt = sample_amount(neg_round_stats, rng)
        assert amt < Decimal("0")
        assert int(amt) % 1000 == 0

    empty_bin_stats = AmountStats(
        p1=100_000,
        p99=200_000,
        bin_edges=FIXED_AMOUNT_BIN_EDGES,
        bin_counts=tuple(0 for _ in range(len(FIXED_AMOUNT_BIN_EDGES) - 1)),
        round_thousand_rate=Decimal("0"),
        zero_rate=Decimal("0"),
        negative_rate=Decimal("0"),
    )
    amt2 = sample_amount(empty_bin_stats, rng)
    assert Decimal("100000") <= amt2 <= Decimal("200000")
