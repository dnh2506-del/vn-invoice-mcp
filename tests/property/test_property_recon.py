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
from vn_invoice_mcp.recon.explain_diff import explain_diff
from vn_invoice_mcp.recon.normalize import normalize_row
from vn_invoice_mcp.recon.report_xlsx import apply_review, write_recon_xlsx
from vn_invoice_mcp.recon.row_ids import build_row_id_map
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


@pytest.mark.property
@settings(max_examples=25, deadline=None)
@given(
    decisions_idx=st.lists(
        st.integers(min_value=0, max_value=6),
        min_size=3,
        max_size=3,
    ),
    shuffle_seed=st.integers(min_value=0, max_value=10_000),
)
def test_property_apply_review_conservation_and_manual_override_invariant(
    tmp_path_factory: pytest.TempPathFactory,
    decisions_idx: list[int],
    shuffle_seed: int,
) -> None:
    """Random review decisions always conserve totals & source rows per side, residual == 0."""
    import openpyxl

    d = date(2026, 7, 15)
    rows_a = [
        Row(
            source_id="a",
            ref=f"a#{i}",
            name=f"Công ty TNHH Review {i}",
            keys={"tax_code": make_synthetic_mst(str(7000 + i)), "invoice_no": str(i + 1)},
            row_date=d,
            amount=Decimal(str(1_000_000 + i * 100_000)),
        )
        for i in range(3)
    ]
    rows_b = [
        rows_a[i].model_copy(
            update={
                "source_id": "b",
                "ref": f"b#{i}",
                "amount": Decimal(str(1_000_000 + i * 100_000 + 1000)),
            }
        )
        for i in range(3)
    ] + [
        Row(
            source_id="b",
            ref="b#free",
            name="Free Unmatched B",
            keys={"tax_code": make_synthetic_mst("7999"), "invoice_no": "999"},
            row_date=date(2025, 1, 1),
            amount=Decimal("555000"),
        )
    ]
    base = reconcile_rows(rows_a, rows_b)
    id_map = build_row_id_map(base)
    b_ids = [
        id_map.b_ref_to_id["b#0"],
        id_map.b_ref_to_id["b#1"],
        id_map.b_ref_to_id["b#2"],
        id_map.b_ref_to_id["b#free"],
    ]
    choice_table = [
        ("", ""),
        ("Chấp nhận", ""),
        ("Từ chối", ""),
        ("ok?", ""),
        ("Sửa tay", b_ids[0]),
        ("Sửa tay", b_ids[1]),
        ("Sửa tay", b_ids[3]),
    ]

    tmp_dir = tmp_path_factory.mktemp("rev_prop")
    xlsx_path = write_recon_xlsx(base, tmp_dir / "review.xlsx", review_sheet=True)
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        ws_y = wb["Vàng"]
        yellow_rows = [
            (r_idx, str(ws_y.cell(row=r_idx, column=1).value))
            for r_idx in range(2, ws_y.max_row + 1)
        ]
        # Shuffle decision assignment order across workbook rows to verify determinism
        order = list(range(len(yellow_rows)))
        random.Random(shuffle_seed).shuffle(order)
        for pos, row_pos in enumerate(order):
            r_idx = yellow_rows[row_pos][0]
            dec_val, ref_val = choice_table[decisions_idx[pos % len(decisions_idx)]]
            ws_y.cell(row=r_idx, column=27, value=dec_val)
            ws_y.cell(row=r_idx, column=28, value=ref_val)
        wb.save(xlsx_path)
    finally:
        wb.close()

    reviewed = apply_review(base, xlsx_path)

    # Effective source rows per side (A and B separately) conserved identically
    a_refs_after = [m.a_ref for m in reviewed.row_matches if m.a_ref is not None]
    b_refs_after = [m.b_ref for m in reviewed.row_matches if m.b_ref is not None]
    assert sorted(a_refs_after) == sorted(r.ref for r in rows_a)
    assert sorted(b_refs_after) == sorted(r.ref for r in rows_b)
    assert reviewed.summary.total_amount_a == base.summary.total_amount_a
    assert reviewed.summary.total_amount_b == base.summary.total_amount_b
    assert reviewed.summary.rows_a_count == base.summary.rows_a_count
    assert reviewed.summary.rows_b_count == base.summary.rows_b_count

    exp = explain_diff(reviewed)
    assert exp.is_fully_explained is True
    assert exp.unexplained_residual == Decimal("0")

    # Tier invariant: GREEN with |Δ| > tol_green is allowed ONLY when manual_override=True
    for m in reviewed.row_matches:
        if (
            m.tier == MatchTier.GREEN
            and m.amount_diff is not None
            and abs(m.amount_diff) > reviewed.config.tol_green_vnd
        ):
            assert m.manual_override is True
