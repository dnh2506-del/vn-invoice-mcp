"""Hypothesis property-based tests for Milestone M5 reconciliation invariants."""

from __future__ import annotations

import itertools
import random
from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import MatchTier, ReasonCode, ReconConfig, Row
from vn_invoice_mcp.recon.assign import hungarian_max_weight
from vn_invoice_mcp.recon.blocking import amount_bucket_key, generate_candidates
from vn_invoice_mcp.recon.engine import reconcile_rows
from vn_invoice_mcp.recon.normalize import normalize_row
from vn_invoice_mcp.recon.scoring import score_pair


@pytest.mark.property
@settings(max_examples=120, deadline=None)
@given(
    base_amt=st.integers(min_value=1, max_value=500_000_000),
    delta=st.integers(min_value=1, max_value=100_000),
    sign=st.sampled_from([-1, 1]),
)
def test_property_amount_mismatch_never_green_and_cap_enforced(
    base_amt: int,
    delta: int,
    sign: int,
) -> None:
    """Any |Δ_amount| > 0 is NEVER GREEN; any |Δ_amount| > 5000 is ALWAYS RED."""
    mst = make_synthetic_mst("1010")
    cfg = ReconConfig()
    ra = normalize_row(
        Row(
            source_id="a",
            ref="a1",
            name="Công ty TNHH Kiểm Thử",
            keys={"tax_code": mst, "invoice_no": "100", "series": "C26TAA"},
            row_date=date(2026, 7, 15),
            amount=Decimal(base_amt),
        )
    )
    rb = ra.model_copy(
        update={"source_id": "b", "ref": "b1", "amount": Decimal(base_amt + sign * delta)}
    )
    scored = score_pair(ra, rb, cfg)
    assert scored.tier != MatchTier.GREEN
    if delta > 5000:
        assert scored.tier == MatchTier.RED
        assert scored.reason_code == ReasonCode.R_RED_AMOUNT_MISMATCH


@pytest.mark.property
@settings(max_examples=120, deadline=None)
@given(
    base_amt=st.integers(min_value=-1_000_000, max_value=1_000_000),
    delta=st.integers(min_value=-5000, max_value=5000),
)
def test_property_amount_bucket_floor_never_misses_within_tol_yellow(
    base_amt: int,
    delta: int,
) -> None:
    """Adjacent ROUND_FLOOR buckets never miss pairs within tol_yellow=5000 (pos or neg)."""
    step = Decimal("5000")
    ra = normalize_row(
        Row(source_id="a", ref="a", amount=Decimal(base_amt), row_date=date(2026, 7, 15))
    )
    rb = normalize_row(
        Row(source_id="b", ref="b", amount=Decimal(base_amt + delta), row_date=date(2026, 7, 15))
    )
    ka = amount_bucket_key(ra, step)
    kb = amount_bucket_key(rb, step)
    assert ka is not None and kb is not None
    assert abs(ka[1] - kb[1]) <= 1
    assert generate_candidates([ra], [rb]).pairs == ((0, 0),)


@pytest.mark.property
@settings(max_examples=100, deadline=None)
@given(
    n=st.integers(min_value=1, max_value=5),
    m=st.integers(min_value=1, max_value=5),
    seed=st.integers(min_value=0, max_value=10_000),
)
def test_property_hungarian_matches_brute_force_optimum(n: int, m: int, seed: int) -> None:
    """Exact integer Hungarian matches brute-force optimal weight with zero dummy leaks."""
    rng = random.Random(seed)
    weights = [[rng.randint(0, 50) for _ in range(m)] for _ in range(n)]
    assigned = hungarian_max_weight(weights)
    assert len({r for r, _ in assigned}) == len(assigned)
    assert len({c for _, c in assigned}) == len(assigned)
    assert all(0 <= r < n and 0 <= c < m and weights[r][c] > 0 for r, c in assigned)
    got_total = sum(weights[r][c] for r, c in assigned)

    best_total = 0
    for k in range(1, min(n, m) + 1):
        for rows_pick in itertools.combinations(range(n), k):
            for cols_perm in itertools.permutations(range(m), k):
                val = sum(
                    weights[r][c]
                    for r, c in zip(rows_pick, cols_perm, strict=True)
                    if weights[r][c] > 0
                )
                if val > best_total:
                    best_total = val
    assert got_total == best_total


@pytest.mark.property
@settings(max_examples=80, deadline=None)
@given(
    province=st.integers(min_value=1, max_value=96),
    tail=st.integers(min_value=0, max_value=999_999_999),
)
def test_property_normalize_idempotent_and_cccd_preserved(province: int, tail: int) -> None:
    """normalize_row is idempotent and always keeps full 12-digit CCCD as tax_code_root."""
    cccd = f"{province:03d}{tail:09d}"
    raw_row = Row(
        source_id="a",
        ref="r1",
        name="Công ty TNHH Alpha",
        keys={"tax_code": cccd, "invoice_no": "0000123", "series": "1/C26TAA"},
        amount=Decimal("100000"),
    )
    once = normalize_row(raw_row)
    twice = normalize_row(once)
    assert twice == once
    assert once.tax_code_root == cccd
    assert len(once.tax_code_root or "") == 12


@pytest.mark.property
@settings(max_examples=50, deadline=None)
@given(
    perm_seed_a=st.integers(min_value=0, max_value=10_000),
    perm_seed_b=st.integers(min_value=0, max_value=10_000),
)
def test_property_two_way_permutation_invariance(perm_seed_a: int, perm_seed_b: int) -> None:
    """Two-way shuffling of both A and B always yields identical MatchResults."""
    d = date(2026, 7, 15)
    rows_a = [
        Row(
            source_id="a",
            ref=f"a#{i}",
            name=f"Công ty CP Mẫu {i}",
            keys={"tax_code": make_synthetic_mst(str(2000 + i)), "invoice_no": str(i + 1)},
            row_date=d,
            amount=Decimal(str(500_000 + i * 100_000)),
        )
        for i in range(5)
    ]
    rows_b = [
        rows_a[i].model_copy(
            update={
                "source_id": "b",
                "ref": f"b#{i}",
                "amount": Decimal(str(500_000 + i * 100_000 + (1000 if i == 2 else 0))),
            }
        )
        for i in range(5)
    ]
    base = reconcile_rows(rows_a, rows_b)
    shuf_a = list(rows_a)
    shuf_b = list(rows_b)
    random.Random(perm_seed_a).shuffle(shuf_a)
    random.Random(perm_seed_b).shuffle(shuf_b)
    got = reconcile_rows(shuf_a, shuf_b)
    assert got.row_matches == base.row_matches
    assert got.summary == base.summary
