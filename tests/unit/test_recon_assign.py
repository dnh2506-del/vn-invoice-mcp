"""Unit tests for recon/assign.py Hungarian optimality, dummy filtering, and ambiguity."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.models import CandidateScore, MatchTier, ReasonCode, ReconConfig, Row
from vn_invoice_mcp.recon.assign import assign_global, hungarian_max_weight, hungarian_min_cost
from vn_invoice_mcp.recon.normalize import normalize_row
from vn_invoice_mcp.recon.scoring import ScoredCandidate, score_candidates


@pytest.mark.unit
def test_hungarian_optimality_and_non_square_dummy_filtering() -> None:
    """Kuhn-Munkres beats greedy on classic matrix and strictly filters dummy/zero edges."""
    # Classic matrix: greedy picks (0,0)=10 + (1,1)=1 = 11 vs optimal (0,1)=9 + (1,0)=9 = 18
    weights = [
        [10, 9],
        [9, 1],
    ]
    res = hungarian_max_weight(weights)
    assert sorted(res) == [(0, 1), (1, 0)]
    assert sum(weights[r][c] for r, c in res) == 18

    # Rectangular 2x4 with zero edges (dummy pads must be filtered out)
    rect_wide = [
        [0, 50, 0, 10],
        [0, 0, 0, 0],
    ]
    assert hungarian_max_weight(rect_wide) == [(0, 1)]

    # Rectangular 4x2 (non-tied optimum: (1,1)+(2,0)=105 > (1,0)=100)
    rect_tall = [
        [0, 0],
        [100, 10],
        [95, 0],
        [0, 0],
    ]
    res_tall = hungarian_max_weight(rect_tall)
    assert sorted(res_tall) == [(1, 1), (2, 0)]

    # Empty and all-zero matrices
    assert hungarian_min_cost([]) == []
    assert hungarian_max_weight([]) == []
    assert hungarian_max_weight([[0, 0], [0, 0]]) == []


@pytest.mark.unit
def test_assign_global_filters_below_min_match_score() -> None:
    """Edges below min_match_score are NEVER forced into an assignment."""
    ra = normalize_row(Row(source_id="a", ref="a1", name="Alpha", amount=Decimal("100")))
    rb = normalize_row(Row(source_id="b", ref="b1", name="Beta", amount=Decimal("200")))
    low_cand = CandidateScore(
        a_ref="a1",
        b_ref="b1",
        key_score=Decimal("0"),
        name_score=Decimal("0.20"),
        amount_score=Decimal("0"),
        date_score=Decimal("0"),
        total_score=Decimal("30.00"),
        amount_diff=Decimal("-100"),
    )
    sc = ScoredCandidate(
        idx_a=0,
        idx_b=0,
        candidate=low_cand,
        tier=MatchTier.RED,
        reason_code=ReasonCode.R_RED_LOW_SCORE,
        same_tax_root=False,
    )
    outcome = assign_global([ra], [rb], [sc], ReconConfig(min_match_score=Decimal("50")))
    assert outcome.assigned == ()
    assert outcome.unmatched_a == (0,)
    assert outcome.unmatched_b == (0,)


@pytest.mark.unit
def test_assign_global_two_sided_multi_candidate_ambiguity() -> None:
    """Identical symmetric 2-vs-2 competing rows downgrade GREEN -> R-YELLOW-MULTI-CANDIDATE."""
    d = date(2026, 7, 15)
    amt = Decimal("1500000")
    rows_a = [
        normalize_row(
            Row(
                source_id="a",
                ref="a1",
                name="Công ty TNHH Sao Mai",
                keys={"booking_code": "DUP123"},
                row_date=d,
                amount=amt,
            )
        ),
        normalize_row(
            Row(
                source_id="a",
                ref="a2",
                name="Công ty TNHH Sao Mai",
                keys={"booking_code": "DUP123"},
                row_date=d,
                amount=amt,
            )
        ),
    ]
    rows_b = [
        normalize_row(
            Row(
                source_id="b",
                ref="b1",
                name="Công ty TNHH Sao Mai",
                keys={"booking_code": "DUP123"},
                row_date=d,
                amount=amt,
            )
        ),
        normalize_row(
            Row(
                source_id="b",
                ref="b2",
                name="Công ty TNHH Sao Mai",
                keys={"booking_code": "DUP123"},
                row_date=d,
                amount=amt,
            )
        ),
    ]
    pairs = [(i, j) for i in range(2) for j in range(2)]
    scored = score_candidates(rows_a, rows_b, pairs)
    outcome = assign_global(rows_a, rows_b, scored)
    assert len(outcome.assigned) == 2
    for item in outcome.assigned:
        assert item.tier == MatchTier.YELLOW
        assert item.reason_code == ReasonCode.R_YELLOW_MULTI_CANDIDATE
        assert 1 <= len(item.alternatives) <= 3


@pytest.mark.unit
def test_assign_global_greedy_fallback_for_large_component() -> None:
    """Connected component exceeding hungarian_max_component_size uses deterministic greedy."""
    d = date(2026, 7, 15)
    n = 14
    rows_a = [
        normalize_row(
            Row(
                source_id="a",
                ref=f"a{i:02d}",
                name="Công ty TNHH Đồng Nhất",
                keys={"booking_code": "BIGPNR"},
                row_date=d,
                amount=Decimal(str(1_000_000 + i)),
            )
        )
        for i in range(n)
    ]
    rows_b = [
        normalize_row(
            Row(
                source_id="b",
                ref=f"b{i:02d}",
                name="Công ty TNHH Đồng Nhất",
                keys={"booking_code": "BIGPNR"},
                row_date=d,
                amount=Decimal(str(1_000_000 + i)),
            )
        )
        for i in range(n)
    ]
    pairs = [(i, j) for i in range(n) for j in range(n)]
    scored = score_candidates(rows_a, rows_b, pairs)
    cfg = ReconConfig(hungarian_max_component_size=5)
    outcome = assign_global(rows_a, rows_b, scored, cfg)
    assert len(outcome.assigned) == n
    assert outcome.unmatched_a == ()
    assert outcome.unmatched_b == ()
