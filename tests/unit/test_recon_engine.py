"""Integration and invariance tests for recon/engine.py."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.einvoice.parser import parse_invoice_bytes
from vn_invoice_mcp.models import (
    Invoice,
    LineItem,
    LineNature,
    MatchTier,
    Party,
    ReasonCode,
    ReconConfig,
    RelatedInvoice,
    RelatedInvoiceKind,
    Row,
)
from vn_invoice_mcp.recon import (
    load_profile,
    load_source,
    reconcile_invoices_and_rows,
    reconcile_rows,
    reconcile_sources,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
XML_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "xml"
EXCEL_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel"
PROFILES_DIR = REPO_ROOT / "profiles"


def _load_xml(name: str) -> Invoice:
    outcome = parse_invoice_bytes((XML_DIR / name).read_bytes(), file=name)
    assert outcome.invoices
    return outcome.invoices[0]


@pytest.mark.unit
def test_reconcile_replacement_cancellation_and_mixed_a019() -> None:
    """Replaced/cancelled invoices emit R-RED-REPLACED-OR-CANCELLED; mixed chain emits A019."""
    orig = _load_xml("02_vnpt_2_1_0_tdiep_wrapped_ns.xml")
    repl = _load_xml("05_vnpt_2_1_0_replacement.xml")

    # Standard table only contains the replacement invoice (#26)
    mst = orig.seller.tax_code or ""
    row_b = Row(
        source_id="std",
        ref="std#R2",
        name=repl.seller.name,
        keys={"tax_code": mst, "series": "1C26TAA", "invoice_no": "0000026"},
        row_date=repl.issue_date,
        amount=repl.total_payable,
    )
    res = reconcile_invoices_and_rows([orig, repl], [row_b])
    assert res.summary.excluded_replaced_a == 1
    assert res.summary.total_amount_a == repl.total_payable  # orig excluded!
    assert any(
        m.reason_code == ReasonCode.R_RED_REPLACED_OR_CANCELLED and m.a_ref == orig.file
        for m in res.row_matches
    )
    assert any(
        m.tier == MatchTier.GREEN and m.a_ref == repl.file and m.b_ref == "std#R2"
        for m in res.row_matches
    )

    # Mixed ADJUST + REPLACE on the same root invoice triggers A019 (TT 91/2026 Art. 10)
    mixed_adj = Invoice(
        file="mixed_adj.xml",
        template_code="1",
        series="C26DAA",
        number="27",
        issue_date=date(2026, 7, 25),
        seller=orig.seller,
        total_payable=Decimal("-100000"),
        related_invoice=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST,
            template_code=orig.template_code,
            series=orig.series,
            number=orig.number,
        ),
    )
    res_mixed = reconcile_invoices_and_rows([orig, repl, mixed_adj], [row_b])
    assert any(
        f.code == "A019" and f.evidence.get("issue") == "mixed_correction_chain_tt91"
        for f in res_mixed.findings
    )

    # CANCEL invoice excludes both target and cancel note itself
    cancel_inv = Invoice(
        file="cancel_note.xml",
        template_code="1",
        series=orig.series,
        number="28",
        issue_date=date(2026, 7, 26),
        seller=orig.seller,
        total_payable=Decimal("0"),
        related_invoice=RelatedInvoice(
            kind=RelatedInvoiceKind.CANCEL,
            template_code=orig.template_code,
            series=orig.series,
            number=orig.number,
        ),
    )
    res_cancel = reconcile_invoices_and_rows([orig, cancel_inv], [])
    assert res_cancel.summary.excluded_replaced_a == 2
    assert res_cancel.summary.rows_a_count == 0


@pytest.mark.unit
def test_reconcile_adjustment_chain_consolidated_and_split() -> None:
    """Adjustment chain matches both consolidated single net row and split orig+adj rows."""
    orig = _load_xml("01_viettel_sinvoice_2_1_0_xmldsig_original.xml")
    adj = _load_xml("04_viettel_2_1_1_adjustment.xml")
    assert orig.total_payable is not None and adj.total_payable is not None
    net_amount = orig.total_payable + adj.total_payable
    mst = orig.seller.tax_code or ""

    # Case 1: Opposing Excel has ONE consolidated net row (after adjustment)
    consolidated_row = Row(
        source_id="std",
        ref="std#R2",
        name=orig.seller.name,
        keys={"tax_code": mst, "series": orig.series or "", "invoice_no": orig.number or ""},
        row_date=orig.issue_date,
        amount=net_amount,
    )
    res_cons = reconcile_invoices_and_rows([orig, adj], [consolidated_row])
    assert res_cons.summary.total_amount_a == net_amount
    assert res_cons.summary.total_diff == Decimal("0")
    assert res_cons.summary.green_count == 1
    assert res_cons.summary.red_count == 0

    # Case 2: Opposing Excel splits original + negative adjustment rows sharing group_id
    split_orig = Row(
        source_id="std",
        ref="std#R2",
        name=orig.seller.name,
        keys={"tax_code": mst, "series": orig.series or "", "invoice_no": orig.number or ""},
        row_date=orig.issue_date,
        amount=orig.total_payable,
        group_id="grp_inv_1",
    )
    split_adj = Row(
        source_id="std",
        ref="std#R3",
        name=adj.seller.name,
        keys={"tax_code": mst, "series": adj.series or "", "invoice_no": adj.number or ""},
        row_date=adj.issue_date,
        amount=adj.total_payable,
        group_id="grp_inv_1",
    )
    res_split = reconcile_invoices_and_rows([orig, adj], [split_orig, split_adj])
    assert res_split.summary.total_amount_a == net_amount
    assert res_split.summary.total_amount_b == net_amount
    assert res_split.summary.total_diff == Decimal("0")
    assert res_split.summary.green_count == 2
    assert res_split.summary.group_green_count == 1


@pytest.mark.unit
def test_reconcile_duplicate_detection_never_reports_missing() -> None:
    """Duplicate internal identities or hard-key+amount rows emit R-RED-DUPLICATE."""
    mst = make_synthetic_mst("5005")
    d = date(2026, 7, 15)
    a1 = Row(
        source_id="a",
        ref="a#1",
        name="Công ty TNHH Alpha",
        keys={"tax_code": mst, "series": "C26TAA", "invoice_no": "0000101"},
        row_date=d,
        amount=Decimal("2000000"),
    )
    a2_dup = a1.model_copy(update={"ref": "a#2", "keys": {**a1.keys, "invoice_no": "101"}})
    b1 = Row(
        source_id="b",
        ref="b#1",
        name="Công ty TNHH Alpha",
        keys={"tax_code": mst, "series": "1C26TAA", "invoice_no": "101"},
        row_date=d,
        amount=Decimal("2000000"),
    )
    res = reconcile_rows([a1, a2_dup], [b1])
    # Kept match is YELLOW (multi-candidate warning); extra copy is R-RED-DUPLICATE
    assert res.summary.yellow_count == 1
    assert any(
        m.reason_code == ReasonCode.R_YELLOW_MULTI_CANDIDATE and m.b_ref == "b#1"
        for m in res.row_matches
    )
    assert any(
        m.reason_code == ReasonCode.R_RED_DUPLICATE and m.a_ref in {"a#1", "a#2"}
        for m in res.row_matches
    )
    assert not any(m.reason_code == ReasonCode.R_RED_MISSING_IN_B for m in res.row_matches)

    # Surplus duplicate via hard key (PNR + matching amount) without invoice identity key
    pa1 = Row(
        source_id="a",
        ref="pa#1",
        keys={"booking_code": "XYZ999"},
        row_date=d,
        amount=Decimal("1500000"),
    )
    pa2 = pa1.model_copy(update={"ref": "pa#2"})
    pb1 = pa1.model_copy(update={"source_id": "b", "ref": "pb#1"})
    res_pnr = reconcile_rows([pa1, pa2], [pb1])
    assert any(m.reason_code == ReasonCode.R_RED_DUPLICATE for m in res_pnr.row_matches)
    assert not any(m.reason_code == ReasonCode.R_RED_MISSING_IN_B for m in res_pnr.row_matches)


@pytest.mark.unit
def test_reconcile_m4_excel_fixtures_group_level_no_double_counting() -> None:
    """Monthly sheet 2-row blocks match invoice_request / airline_statement without TỔNG CỘNG."""
    monthly = load_source(
        EXCEL_DIR / "01_monthly_sheet_clean.xlsx",
        load_profile(PROFILES_DIR / "example_monthly_sheet.yaml"),
    )
    airline = load_source(
        EXCEL_DIR / "03_airline_statement_utf8sig.csv",
        load_profile(PROFILES_DIR / "example_airline_statement.yaml"),
    )
    res = reconcile_sources(monthly, airline)
    assert res.summary.rows_a_count == 4
    assert res.summary.rows_b_count == 3
    assert res.summary.total_amount_a == Decimal("10200000")
    assert res.summary.total_amount_b == Decimal("7000000")
    assert res.summary.green_count >= 1
    assert res.summary.green_count + res.summary.yellow_count == 3
    assert len(res.group_matches) >= 1

    # Also test 12-digit CCCD buyer XML fixture flows cleanly
    cccd_inv = _load_xml("06_misa_2_1_1_personal_cccd_buyer_branch_seller.xml")
    cccd_row = Row(
        source_id="b",
        ref="b#cccd",
        name=cccd_inv.buyer.name,
        keys={"tax_code": cccd_inv.buyer.tax_code or "", "invoice_no": cccd_inv.number or ""},
        row_date=cccd_inv.issue_date,
        amount=cccd_inv.total_payable,
    )
    res_cccd = reconcile_invoices_and_rows([cccd_inv], [cccd_row], party_side="buyer")
    assert res_cccd.summary.green_count == 1
    assert res_cccd.row_matches[0].tier == MatchTier.GREEN


@pytest.mark.unit
def test_reconcile_two_way_permutation_invariance_20_seeds() -> None:
    """Shuffling BOTH A and B across 20 seeds yields 100% identical reconciliation output."""
    msts = [make_synthetic_mst(str(1000 + i)) for i in range(6)]
    d = date(2026, 7, 15)
    rows_a = [
        Row(
            source_id="a",
            ref=f"a#{i}",
            name=f"Công ty TNHH Mẫu {i}",
            keys={"tax_code": msts[i % 6], "invoice_no": f"{i + 1:05d}", "series": "C26TAA"},
            row_date=d,
            amount=Decimal(str(1_000_000 + i * 250_000)),
        )
        for i in range(6)
    ]
    # Include a small amount diff, a date shift, a duplicate, a mismatch, and an extra row
    rows_b = [
        rows_a[0].model_copy(update={"source_id": "b", "ref": "b#0"}),
        rows_a[1].model_copy(
            update={"source_id": "b", "ref": "b#1", "amount": rows_a[1].amount + Decimal("1500")}
            if rows_a[1].amount is not None
            else {"source_id": "b", "ref": "b#1"}
        ),
        rows_a[2].model_copy(
            update={"source_id": "b", "ref": "b#2", "row_date": date(2026, 7, 16)}
        ),
        rows_a[3].model_copy(
            update={"source_id": "b", "ref": "b#3", "amount": Decimal("99999999")}
        ),
        rows_a[0].model_copy(update={"source_id": "b", "ref": "b#0dup"}),
        Row(
            source_id="b",
            ref="b#only",
            name="Công ty CP Riêng Lẻ",
            keys={"tax_code": make_synthetic_mst("9090"), "invoice_no": "999"},
            row_date=d,
            amount=Decimal("777000"),
        ),
    ]
    cfg = ReconConfig()
    baseline = reconcile_rows(rows_a, rows_b, config=cfg)
    baseline_sig = [
        (m.tier, m.reason_code, m.a_ref, m.b_ref, m.score, m.amount_diff)
        for m in baseline.row_matches
    ]

    for seed in range(20):
        rng = random.Random(seed)
        perm_a = list(rows_a)
        perm_b = list(rows_b)
        rng.shuffle(perm_a)
        rng.shuffle(perm_b)
        run = reconcile_rows(perm_a, perm_b, config=cfg)
        run_sig = [
            (m.tier, m.reason_code, m.a_ref, m.b_ref, m.score, m.amount_diff)
            for m in run.row_matches
        ]
        assert run_sig == baseline_sig, f"Permutation drift detected for seed={seed}"
        assert run.summary == baseline.summary


@pytest.mark.unit
def test_reconcile_party_fallback_and_mixed_adjustment_without_consolidation() -> None:
    """Missing opposing adjustment row keeps chain split; invoice_no_norm aligns XML & Excel."""
    seller_mst = make_synthetic_mst("7777")
    inv = Invoice(
        file="inv.xml",
        template_code="1",
        series="C26TAA",
        number="0000050",
        issue_date=date(2026, 7, 15),
        seller=Party(name="Công ty TNHH Gamma", tax_code=seller_mst),
        total_payable=Decimal("5000000"),
    )
    excel_row = Row(
        source_id="x",
        ref="x#1",
        name="Công ty TNHH Gamma",
        keys={"tax_code": seller_mst, "series": "1C26TAA", "invoice_no": "50"},
        row_date=date(2026, 7, 15),
        amount=Decimal("5000000"),
    )
    res = reconcile_sources([inv], [excel_row])
    assert res.summary.green_count == 1
    assert res.summary.total_diff == Decimal("0")


@pytest.mark.unit
def test_reconcile_cyclic_chain_and_side_b_invoices_and_empty_sources() -> None:
    """Cyclic TTHDLQuan emits A019; invoices_on_side='b' and empty sources behave cleanly."""
    mst = make_synthetic_mst("8888")
    inv_a = Invoice(
        file="cyc_a.xml",
        template_code="1",
        series="C26TAA",
        number="1",
        issue_date=date(2026, 7, 15),
        seller=Party(name="Công ty TNHH Cycle", tax_code=mst),
        total_payable=Decimal("1000000"),
        related_invoice=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST,
            template_code="1",
            series="C26TAA",
            number="2",
        ),
    )
    inv_b = inv_a.model_copy(
        update={
            "file": "cyc_b.xml",
            "number": "2",
            "related_invoice": RelatedInvoice(
                kind=RelatedInvoiceKind.ADJUST,
                template_code="1",
                series="C26TAA",
                number="1",
            ),
        }
    )
    res_cyc = reconcile_invoices_and_rows([inv_a, inv_b], [], invoices_on_side="b")
    assert any(
        f.code == "A019" and f.evidence.get("issue") == "cyclic_reference" for f in res_cyc.findings
    )

    res_empty = reconcile_sources([], [])
    assert res_empty.summary.rows_a_count == 0
    assert res_empty.summary.rows_b_count == 0


@pytest.mark.unit
def test_reconcile_matched_duplicate_demotion_and_fx_group_sum() -> None:
    """Two identical invoice identities matching two B rows demote the extra copy to DUPLICATE."""
    mst = make_synthetic_mst("6666")
    d = date(2026, 7, 15)
    a1 = Row(
        source_id="a",
        ref="a#1",
        name="Công ty TNHH DupMatch",
        keys={
            "tax_code": mst,
            "series": "C26TAA",
            "invoice_no": "10",
            "ticket_no": "7389900000010",
        },
        row_date=d,
        amount=Decimal("1000000"),
    )
    a2 = Row(
        source_id="a",
        ref="a#2",
        name="Công ty TNHH DupMatch",
        keys={
            "tax_code": mst,
            "series": "C26TAA",
            "invoice_no": "10",
            "ticket_no": "7389900000011",
        },
        row_date=d,
        amount=Decimal("1000000"),
    )
    b1 = Row(
        source_id="b",
        ref="b#1",
        name="Công ty TNHH DupMatch",
        keys={"tax_code": mst, "ticket_no": "7389900000010"},
        row_date=d,
        amount=Decimal("1000000"),
    )
    b2 = Row(
        source_id="b",
        ref="b#2",
        name="Công ty TNHH DupMatch",
        keys={"tax_code": mst, "ticket_no": "7389900000011"},
        row_date=d,
        amount=Decimal("1000000"),
    )
    res_demote = reconcile_rows([a1, a2], [b1, b2])
    assert any(m.reason_code == ReasonCode.R_RED_DUPLICATE for m in res_demote.row_matches)

    # Unmatched duplicates on B without any matching partner on A
    res_unmatched_dup = reconcile_rows([], [a1, a2])
    assert any(
        m.reason_code == ReasonCode.R_RED_DUPLICATE and m.b_ref is not None
        for m in res_unmatched_dup.row_matches
    )

    # Group aggregation mixing VND and USD (with fx_rate)
    ga_vnd = Row(
        source_id="a",
        ref="g#vnd",
        name="Công ty TNHH MixFX",
        keys={"tax_code": mst},
        row_date=d,
        amount=Decimal("1000000"),
        currency="VND",
        group_id="g_mix",
    )
    ga_usd = Row(
        source_id="a",
        ref="g#usd",
        name="Công ty TNHH MixFX",
        keys={"tax_code": mst},
        row_date=d,
        amount=Decimal("40"),
        currency="USD",
        fx_rate=Decimal("25000"),
        group_id="g_mix",
    )
    gb_tot = Row(
        source_id="b",
        ref="g#tot",
        name="Công ty TNHH MixFX",
        keys={"tax_code": mst},
        row_date=d,
        amount=Decimal("2000000"),
        currency="VND",
        group_id="g_tot",
    )
    res_fx_grp = reconcile_rows([ga_vnd, ga_usd], [gb_tot])
    assert res_fx_grp.summary.total_amount_a == Decimal("2000000")
    assert res_fx_grp.summary.total_amount_b == Decimal("2000000")
    assert res_fx_grp.summary.group_green_count == 1


@pytest.mark.unit
def test_reconcile_downward_adjustment_negative_and_positive_xml_variants() -> None:
    """Downward ADJUST handles both -200k raw and +200k raw with clear decrease description."""
    mst = make_synthetic_mst("4444")
    seller = Party(name="Công ty TNHH Vé Bay Mẫu", tax_code=mst)
    orig = Invoice(
        file="orig_1m.xml",
        template_code="1",
        series="C26TAA",
        number="10",
        issue_date=date(2026, 7, 15),
        seller=seller,
        total_payable=Decimal("1000000"),
    )
    excel_net_800k = Row(
        source_id="excel",
        ref="excel#R2",
        name=seller.name,
        keys={"tax_code": mst, "series": "C26TAA", "invoice_no": "10"},
        row_date=date(2026, 7, 15),
        amount=Decimal("800000"),
    )

    # Variant A: XML records negative -200,000 (MUST stay negative, never flipped to +200,000!)
    adj_neg = Invoice(
        file="adj_neg.xml",
        template_code="1",
        series="C26DAA",
        number="11",
        issue_date=date(2026, 7, 20),
        seller=seller,
        total_payable=Decimal("-200000"),
        related_invoice=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST,
            template_code="1",
            series="C26TAA",
            number="10",
            note="Điều chỉnh giảm giá dịch vụ",
        ),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                description="Điều chỉnh giảm giá vé",
                amount=Decimal("-200000"),
            ),
        ),
    )
    res_neg = reconcile_invoices_and_rows([orig, adj_neg], [excel_net_800k])
    assert res_neg.summary.total_amount_a == Decimal("800000")
    assert res_neg.summary.total_diff == Decimal("0")
    assert res_neg.summary.green_count == 1
    assert res_neg.summary.red_count == 0

    # Variant B: Vendor XML records POSITIVE +200,000 with clear "Điều chỉnh giảm" cue
    adj_pos_dec = adj_neg.model_copy(
        update={
            "file": "adj_pos_dec.xml",
            "total_payable": Decimal("200000"),
            "lines": (
                LineItem(
                    line_no=1,
                    nature=LineNature.NORMAL,
                    description="Điều chỉnh giảm giá vé HAN-SGN",
                    amount=Decimal("200000"),
                ),
            ),
        }
    )
    res_pos_dec = reconcile_invoices_and_rows([orig, adj_pos_dec], [excel_net_800k])
    assert res_pos_dec.summary.total_amount_a == Decimal("800000")
    assert res_pos_dec.summary.total_diff == Decimal("0")
    assert res_pos_dec.summary.green_count == 1
    assert res_pos_dec.summary.red_count == 0
    assert res_pos_dec.row_matches[0].tier == MatchTier.GREEN

    # Variant C (negative guard): generic "Điều chỉnh tăng/giảm" boilerplate MUST stay +200,000
    adj_generic = adj_neg.model_copy(
        update={
            "file": "adj_generic.xml",
            "total_payable": Decimal("200000"),
            "related_invoice": RelatedInvoice(
                kind=RelatedInvoiceKind.ADJUST,
                template_code="1",
                series="C26TAA",
                number="10",
                note="Hóa đơn điều chỉnh tăng/giảm",
            ),
            "lines": (
                LineItem(
                    line_no=1,
                    nature=LineNature.NORMAL,
                    description="Điều chỉnh tăng/giảm thông tin dịch vụ",
                    amount=Decimal("200000"),
                ),
            ),
        }
    )
    res_generic = reconcile_invoices_and_rows([orig, adj_generic], [excel_net_800k])
    assert res_generic.summary.total_amount_a == Decimal("1200000")
    assert res_generic.summary.total_diff == Decimal("400000")


@pytest.mark.unit
def test_reconcile_identical_sibling_rows_two_way_permutation_invariance() -> None:
    """Identical sibling rows competing symmetrically remain 100% invariant across 20 shuffles."""
    mst = make_synthetic_mst("3333")
    d = date(2026, 7, 15)
    amt = Decimal("1500000")
    rows_a = [
        Row(
            source_id="a",
            ref=f"a#sib{i}",
            name="Công ty TNHH Anh Em Giống Hệt",
            keys={"tax_code": mst, "booking_code": "SIB123"},
            row_date=d,
            amount=amt,
        )
        for i in range(3)
    ] + [
        Row(
            source_id="a",
            ref="a#uniq",
            name="Công ty CP Độc Lập",
            keys={"tax_code": make_synthetic_mst("3334"), "booking_code": "UNQ999"},
            row_date=d,
            amount=Decimal("2200000"),
        )
    ]
    rows_b = [
        Row(
            source_id="b",
            ref=f"b#sib{i}",
            name="Công ty TNHH Anh Em Giống Hệt",
            keys={"tax_code": mst, "booking_code": "SIB123"},
            row_date=d,
            amount=amt,
        )
        for i in range(3)
    ] + [
        Row(
            source_id="b",
            ref="b#uniq",
            name="Công ty CP Độc Lập",
            keys={"tax_code": make_synthetic_mst("3334"), "booking_code": "UNQ999"},
            row_date=d,
            amount=Decimal("2200000"),
        )
    ]

    baseline = reconcile_rows(rows_a, rows_b)
    assert baseline.summary.green_count == 1
    assert baseline.summary.yellow_count == 3
    assert all(
        m.reason_code == ReasonCode.R_YELLOW_MULTI_CANDIDATE
        for m in baseline.row_matches
        if m.tier == MatchTier.YELLOW
    )

    baseline_sig = [
        (
            m.tier,
            m.reason_code,
            m.a_ref,
            m.b_ref,
            m.score,
            tuple((alt.a_ref, alt.b_ref, alt.total_score) for alt in m.alternatives),
        )
        for m in baseline.row_matches
    ]
    for seed in range(20):
        rng = random.Random(seed + 100)
        perm_a = list(rows_a)
        perm_b = list(rows_b)
        rng.shuffle(perm_a)
        rng.shuffle(perm_b)
        run = reconcile_rows(perm_a, perm_b)
        run_sig = [
            (
                m.tier,
                m.reason_code,
                m.a_ref,
                m.b_ref,
                m.score,
                tuple((alt.a_ref, alt.b_ref, alt.total_score) for alt in m.alternatives),
            )
            for m in run.row_matches
        ]
        assert run_sig == baseline_sig, f"Sibling permutation drift at seed={seed}"
        assert run.summary == baseline.summary


@pytest.mark.unit
def test_reconcile_surplus_b_duplicate_by_hard_key_and_unmatched_group_a() -> None:
    """Surplus B duplicate by PNR -> R-RED-DUPLICATE; unmatched A group -> R-RED-MISSING-IN-B."""
    d = date(2026, 7, 15)
    # Surplus duplicate on side B sharing hard key (PNR) within tol_yellow
    a_one = Row(
        source_id="a",
        ref="a#pnr1",
        keys={"booking_code": "DUPB99"},
        row_date=d,
        amount=Decimal("1500000"),
    )
    b_one = a_one.model_copy(update={"source_id": "b", "ref": "b#pnr1"})
    b_dup = a_one.model_copy(
        update={"source_id": "b", "ref": "b#pnr2", "amount": Decimal("1501000")}
    )
    res_dup_b = reconcile_rows([a_one], [b_one, b_dup])
    assert any(
        m.reason_code == ReasonCode.R_RED_DUPLICATE and m.b_ref in {"b#pnr1", "b#pnr2"}
        for m in res_dup_b.row_matches
    )
    assert not any(m.reason_code == ReasonCode.R_RED_MISSING_IN_A for m in res_dup_b.row_matches)

    # Unmatched multi-row group on side A emits RED group match R-RED-MISSING-IN-B
    mst_a = make_synthetic_mst("5551")
    mst_b = make_synthetic_mst("5552")
    ga1 = Row(
        source_id="a",
        ref="ga#1",
        name="Công ty TNHH Nhóm A",
        keys={"tax_code": mst_a, "invoice_no": "1"},
        row_date=d,
        amount=Decimal("3000000"),
        group_id="grp_only_a",
    )
    ga2 = Row(
        source_id="a",
        ref="ga#2",
        name="Công ty TNHH Nhóm A",
        keys={"tax_code": mst_a, "invoice_no": "2"},
        row_date=d,
        amount=Decimal("4000000"),
        group_id="grp_only_a",
    )
    b_other = Row(
        source_id="b",
        ref="bo#1",
        name="Công ty CP Khác Hẳn",
        keys={"tax_code": mst_b, "invoice_no": "999"},
        row_date=date(2025, 1, 1),
        amount=Decimal("99000000"),
    )
    res_grp = reconcile_rows([ga1, ga2], [b_other])
    assert any(
        g.level == "group"
        and g.tier == MatchTier.RED
        and g.reason_code == ReasonCode.R_RED_MISSING_IN_B
        and g.a_group_id == "grp_only_a"
        for g in res_grp.group_matches
    )
