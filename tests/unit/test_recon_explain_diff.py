"""Unit tests for recon/explain_diff.py accounting closure, FX isolation, and bounded MITM."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import (
    Invoice,
    MatchResult,
    MatchTier,
    Party,
    ReasonCode,
    ReconResult,
    RelatedInvoice,
    RelatedInvoiceKind,
    Row,
)
from vn_invoice_mcp.recon.engine import reconcile_invoices_and_rows, reconcile_rows
from vn_invoice_mcp.recon.explain_diff import explain_diff, find_subset_sum_mitm


@pytest.mark.unit
def test_explain_diff_closed_identity_with_groups_duplicates_replaced_and_manual() -> None:
    """Accounting identity closes to 0 across 1-1, group_matches, dup, replaced, manual_override."""
    d = date(2026, 7, 15)
    mst1 = make_synthetic_mst("1001")
    mst2 = make_synthetic_mst("1002")
    mst3 = make_synthetic_mst("1003")

    # Active group (2 rows on A summing 3_000_000 vs 1 row on B = 2_998_000 -> group delta +2_000)
    ga1 = Row(
        source_id="a",
        ref="a#g1",
        name="Công ty TNHH Nhóm",
        keys={"tax_code": mst1},
        row_date=d,
        amount=Decimal("1000000"),
        group_id="grp_1",
    )
    ga2 = Row(
        source_id="a",
        ref="a#g2",
        name="Công ty TNHH Nhóm",
        keys={"tax_code": mst1},
        row_date=d,
        amount=Decimal("2000000"),
        group_id="grp_1",
    )
    gb1 = Row(
        source_id="b",
        ref="b#g1",
        name="Công ty TNHH Nhóm",
        keys={"tax_code": mst1},
        row_date=d,
        amount=Decimal("2998000"),
        group_id="grp_b1",
    )

    # Normal 1-1 pair with small delta (+500)
    pa = Row(
        source_id="a",
        ref="a#p1",
        name="Công ty TNHH Cặp",
        keys={"tax_code": mst2, "invoice_no": "10", "series": "C26TAA"},
        row_date=d,
        amount=Decimal("1000500"),
    )
    pb = Row(
        source_id="b",
        ref="b#p1",
        name="Công ty TNHH Cặp",
        keys={"tax_code": mst2, "invoice_no": "10", "series": "C26TAA"},
        row_date=d,
        amount=Decimal("1000000"),
    )

    # Missing in B (company mst3, 2 rows)
    ma1 = Row(
        source_id="a",
        ref="a#m1",
        name="Công ty CP Thiếu B",
        keys={"tax_code": mst3, "invoice_no": "201"},
        row_date=d,
        amount=Decimal("500000"),
    )
    ma2 = Row(
        source_id="a",
        ref="a#m2",
        name="Công ty CP Thiếu B",
        keys={"tax_code": mst3, "invoice_no": "202"},
        row_date=d,
        amount=Decimal("700000"),
    )

    # Duplicate on B (R-RED-DUPLICATE)
    pb_dup = pb.model_copy(update={"ref": "b#p1_dup"})

    # Missing in A
    mb_only = Row(
        source_id="b",
        ref="b#only",
        name="Công ty TNHH Chỉ B",
        keys={"tax_code": make_synthetic_mst("1004"), "invoice_no": "999"},
        row_date=date(2025, 1, 1),
        amount=Decimal("300000"),
    )

    res = reconcile_rows([ga1, ga2, pa, ma1, ma2], [gb1, pb, pb_dup, mb_only])
    # Mark pair GREEN with manual_override=True to verify it still contributes delta
    patched_matches = tuple(
        m.model_copy(update={"tier": MatchTier.GREEN, "manual_override": True})
        if (m.a_ref == "a#p1" and m.b_ref == "b#p1")
        else m
        for m in res.row_matches
    )
    res_patched = res.model_copy(update={"row_matches": patched_matches})

    exp = explain_diff(res_patched)
    assert exp.is_fully_explained is True
    assert exp.unexplained_residual == Decimal("0")
    assert exp.explained_diff == exp.total_diff
    assert exp.group_deltas_sum == Decimal("2000")
    assert exp.pair_deltas_sum == Decimal("500")
    assert exp.missing_in_b_sum == Decimal("1200000")
    assert exp.duplicate_in_b_sum == Decimal("1000000")
    assert exp.missing_in_a_sum == Decimal("300000")
    assert len(exp.missing_by_company) >= 2
    assert exp.missing_by_company[0].company_key == mst3
    assert exp.missing_by_company[0].missing_side == "missing_in_b"
    assert exp.missing_by_company[0].row_count == 2
    assert exp.missing_by_company[0].total_amount_vnd == Decimal("1200000")

    # Replaced invoice excluded completely from totals & decomposition
    orig = Invoice(
        file="orig.xml",
        template_code="1",
        series="C26TAA",
        number="1",
        issue_date=d,
        seller=Party(name="Công ty TNHH Thay Thế", tax_code=mst1),
        total_payable=Decimal("5000000"),
    )
    repl = orig.model_copy(
        update={
            "file": "repl.xml",
            "number": "2",
            "total_payable": Decimal("4500000"),
            "related_invoice": RelatedInvoice(
                kind=RelatedInvoiceKind.REPLACE,
                template_code="1",
                series="C26TAA",
                number="1",
            ),
        }
    )
    res_rep = reconcile_invoices_and_rows([orig, repl], [])
    exp_rep = explain_diff(res_rep)
    assert exp_rep.excluded_replaced_count == 1
    assert exp_rep.total_a == Decimal("4500000")
    assert exp_rep.is_fully_explained is True
    assert exp_rep.unexplained_residual == Decimal("0")


@pytest.mark.unit
def test_explain_diff_fx_isolation_and_cross_wired_group() -> None:
    """Unconverted FX rows are isolated by currency; FX with rate converts into VND cleanly."""
    d = date(2026, 7, 15)
    mst = make_synthetic_mst("2001")
    a_usd_norate = Row(
        source_id="a",
        ref="a#fx1",
        name="Global Corp",
        keys={"tax_code": mst},
        row_date=d,
        amount=Decimal("100"),
        currency="USD",
        fx_rate=None,
    )
    b_eur_norate = Row(
        source_id="b",
        ref="b#fx2",
        name="Euro Corp",
        keys={"tax_code": make_synthetic_mst("2002")},
        row_date=d,
        amount=Decimal("50"),
        currency="EUR",
        fx_rate=None,
    )
    a_usd_rate = Row(
        source_id="a",
        ref="a#fx3",
        name="FX Rate Co",
        keys={"tax_code": make_synthetic_mst("2003")},
        row_date=d,
        amount=Decimal("10"),
        currency="USD",
        fx_rate=Decimal("25000"),
    )
    res = reconcile_rows([a_usd_norate, a_usd_rate], [b_eur_norate])
    exp = explain_diff(res)
    assert exp.total_a == Decimal("250000")
    assert exp.total_b == Decimal("0")
    assert "USD" in exp.unconverted_fx
    assert exp.unconverted_fx["USD"].count_a == 1
    assert exp.unconverted_fx["USD"].sum_a == Decimal("100")
    assert "EUR" in exp.unconverted_fx
    assert exp.unconverted_fx["EUR"].count_b == 1
    assert exp.unconverted_fx["EUR"].sum_b == Decimal("50")
    assert exp.is_fully_explained is True

    # Cross-wired 1-1 pair where one side is covered by an active 2-sided group
    ra1 = Row(source_id="a", ref="a1", amount=Decimal("100"), group_id="gA")
    ra2 = Row(source_id="a", ref="a2", amount=Decimal("200"), group_id="gA")
    rb1 = Row(source_id="b", ref="b1", amount=Decimal("300"), group_id="gB")
    rb_extra = Row(source_id="b", ref="b_extra", amount=Decimal("50"))
    synthetic = ReconResult(
        rows_a=(ra1, ra2),
        rows_b=(rb1, rb_extra),
        group_matches=(
            MatchResult(
                tier=MatchTier.GREEN,
                reason_code=ReasonCode.R_GREEN_KEY,
                level="group",
                a_ref="gA",
                b_ref="gB",
                a_group_id="gA",
                b_group_id="gB",
                a_amount=Decimal("300"),
                b_amount=Decimal("300"),
                a_member_refs=("a1", "a2"),
                b_member_refs=("b1",),
            ),
        ),
        row_matches=(
            MatchResult(
                tier=MatchTier.YELLOW,
                reason_code=ReasonCode.R_YELLOW_NAME_FUZZY,
                a_ref="a1",
                b_ref="b_extra",
                a_amount=Decimal("100"),
                b_amount=Decimal("50"),
            ),
        ),
    )
    exp_cw = explain_diff(synthetic)
    assert exp_cw.total_a == Decimal("300")
    assert exp_cw.total_b == Decimal("350")
    assert exp_cw.missing_in_a_sum == Decimal("50")
    assert exp_cw.is_fully_explained is True


@pytest.mark.unit
def test_mitm_signed_negatives_zero_filter_exponent_trap_and_limits() -> None:
    """MITM filters 0 VND, handles Decimal('1000') & negatives, respects max_items/states/clock."""
    # Positive exponent trap: Decimal("1000").normalize() has exponent +3
    # Zero items filtered out; negative downward adjustment included
    cands = [
        ("A-000001", "zero#1", Decimal("0")),
        ("A-000002", "zero#2", Decimal("0")),
        ("A-000003", "pos#1", Decimal("1000")),
        ("A-000004", "pos#2", Decimal("2000")),
        ("A-000005", "neg#1", Decimal("-500")),
    ]
    res = find_subset_sum_mitm(cands, Decimal("1500"), max_suggestions=5)
    assert res.truncated is False
    assert res.candidate_count == 3  # both zero rows filtered!
    assert len(res.suggestions) == 1
    sug = res.suggestions[0]
    assert sug.refs == ("neg#1", "pos#2")
    assert sug.sum_vnd == Decimal("1500")
    assert sug.is_suggestion_only is True
    assert sug.disclaimer_vi == "Gợi ý, không phải kết luận"

    # Zero target returns immediately without truncation
    assert find_subset_sum_mitm(cands, Decimal("0")).suggestions == ()

    # Fractional decimals scaled cleanly to signed int
    frac = find_subset_sum_mitm(
        [("A-000001", "f1", Decimal("10.25")), ("A-000002", "f2", Decimal("-2.75"))],
        Decimal("7.50"),
    )
    assert len(frac.suggestions) == 1
    assert frac.suggestions[0].sum_vnd == Decimal("7.50")

    # max_items = 34 hard cap (35 non-zero items -> truncated immediately)
    too_many = [(f"A-{i:06d}", f"r{i:02d}", Decimal(i * 1000)) for i in range(1, 36)]
    res_items = find_subset_sum_mitm(too_many, Decimal("10000"))
    assert res_items.truncated is True
    assert res_items.truncated_reason == "max_items"

    # max_half_states cap triggers deterministically
    cands_10 = [(f"A-{i:06d}", f"r{i:02d}", Decimal(i * 100)) for i in range(1, 11)]
    res_states = find_subset_sum_mitm(cands_10, Decimal("500"), max_half_states=8)
    assert res_states.truncated is True
    assert res_states.truncated_reason == "max_half_states"

    # Injectable integer clock_ns triggers deterministic timeout
    ticks = iter([0, 5_000_000_000, 10_000_000_000])
    res_timeout = find_subset_sum_mitm(
        cands_10,
        Decimal("500"),
        timeout_ms=1,
        clock_ns=lambda: next(ticks, 10_000_000_000),
    )
    assert res_timeout.truncated is True
    assert res_timeout.truncated_reason == "timeout"

    # declared_diff parameter overrides default total_diff target
    res_decl = reconcile_rows(
        [
            Row(source_id="a", ref="a#1", amount=Decimal("1000")),
            Row(source_id="a", ref="a#2", amount=Decimal("2000")),
        ],
        [],
    )
    exp_decl = explain_diff(res_decl, declared_diff=Decimal("2000"))
    assert exp_decl.mitm.target_vnd == Decimal("2000")
    assert exp_decl.mitm.suggestions[0].refs == ("a#2",)


@pytest.mark.unit
def test_explain_diff_branch_coverage_fx_groups_and_mitm_edge_cases() -> None:
    """Cover non-finite MITM error, right-half/probe timeout, FX pairs/groups, company fallbacks."""
    # Non-finite Decimal rejected cleanly
    with pytest.raises(ValueError, match="Non-finite"):
        find_subset_sum_mitm([("A-1", "r1", Decimal("NaN"))], Decimal("10"))

    # max_half_states=0 triggers immediate cap
    res_zero_cap = find_subset_sum_mitm(
        [("A-1", "r1", Decimal("100")), ("A-2", "r2", Decimal("200"))],
        Decimal("100"),
        max_half_states=0,
    )
    assert res_zero_cap.truncated is True
    assert res_zero_cap.truncated_reason == "max_half_states"

    # Right-half timeout (first 5 ticks < deadline, then exceeds)
    cands_6 = [(f"A-{i:06d}", f"r{i}", Decimal(i * 100)) for i in range(1, 7)]
    t_right = iter([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5_000_000_000])
    res_tr = find_subset_sum_mitm(
        cands_6,
        Decimal("300"),
        timeout_ms=1,
        clock_ns=lambda: next(t_right, 5_000_000_000),
    )
    assert res_tr.truncated is True
    assert res_tr.truncated_reason == "timeout"

    # Right-half max_half_states (left has 1 item -> 2 states; right has 2 items -> 4 states > 3)
    res_rmax = find_subset_sum_mitm(
        [
            ("A-1", "r1", Decimal("100")),
            ("A-2", "r2", Decimal("200")),
            ("A-3", "r3", Decimal("300")),
        ],
        Decimal("300"),
        max_half_states=3,
    )
    assert res_rmax.truncated is True
    assert res_rmax.truncated_reason == "max_half_states"

    # More than max_keep_per_sum colliding sums in left half
    res_keep = find_subset_sum_mitm(
        [
            ("A-1", "a", Decimal("100")),
            ("A-2", "b", Decimal("100")),
            ("A-3", "c", Decimal("100")),
            ("A-4", "d", Decimal("100")),
        ],
        Decimal("200"),
        max_suggestions=2,
    )
    assert len(res_keep.suggestions) == 2

    # Company identity fallbacks (name_core, name, fallback_name, UNKNOWN)
    # + unconverted FX on paired rows, single-sided rows, and group fallback
    fx_res = ReconResult(
        rows_a=(
            Row(source_id="a", ref="a_nc", name_core="core_only", amount=Decimal("100")),
            Row(source_id="a", ref="a_nm", name="Raw Name Only", amount=Decimal("200")),
            Row(source_id="a", ref="a_unk", amount=Decimal("300")),
            Row(
                source_id="a",
                ref="a_fx",
                name="FX A",
                amount=Decimal("50"),
                currency="USD",
                group_id="gA",
            ),
            Row(
                source_id="a",
                ref="a_fx2",
                name="FX A2",
                amount=Decimal("60"),
                currency="USD",
                group_id="gA",
            ),
            Row(source_id="a", ref="a_dup", name="Dup A", amount=Decimal("400")),
        ),
        rows_b=(
            Row(source_id="b", ref="b_fx", name="FX B", amount=Decimal("70"), currency="EUR"),
            Row(source_id="b", ref="b_dup", name="Dup B", amount=Decimal("500")),
            Row(source_id="b", ref="b_vnd", name="VND B", amount=Decimal("600")),
        ),
        group_matches=(
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_AMOUNT_MISMATCH,
                level="group",
                a_ref="gA",
                b_ref="gMissing",
                a_group_id="gA",
                b_group_id="gMissing",
                a_amount=Decimal("110"),
                b_amount=Decimal("20"),
                a_currency="USD",
                b_currency="EUR",
                a_member_refs=("a_fx", "a_fx2"),
                b_member_refs=("b_missing_1", "b_missing_2"),
            ),
        ),
        row_matches=(
            # Pair with unconverted USD on A and convertible VND on B
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_AMOUNT_MISMATCH,
                a_ref="a_fx",
                b_ref="b_vnd",
            ),
            # Pair with unconverted EUR on B and convertible VND on A
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_AMOUNT_MISMATCH,
                a_ref="a_nc",
                b_ref="b_fx",
            ),
            # Single-sided missing with name / fallback / unknown
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_MISSING_IN_B,
                a_ref="a_nm",
                a_amount=Decimal("200"),
            ),
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_MISSING_IN_B,
                a_ref="a_unk",
                a_name="Fallback Co",
                a_amount=Decimal("300"),
            ),
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_MISSING_IN_B,
                a_ref="a_ghost",
                a_amount=Decimal("10"),
            ),
            # Duplicates on both sides
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_DUPLICATE,
                a_ref="a_dup",
                a_amount=Decimal("400"),
            ),
            MatchResult(
                tier=MatchTier.RED,
                reason_code=ReasonCode.R_RED_DUPLICATE,
                b_ref="b_dup",
                b_amount=Decimal("500"),
            ),
        ),
    )
    exp = explain_diff(fx_res)
    assert "USD" in exp.unconverted_fx
    assert "EUR" in exp.unconverted_fx
    assert exp.duplicate_in_a_sum == Decimal("400")
    assert exp.duplicate_in_b_sum == Decimal("500")
    assert any(c.company_key == "Fallback Co" for c in exp.missing_by_company)
    assert any(c.company_key == "UNKNOWN" for c in exp.missing_by_company)
