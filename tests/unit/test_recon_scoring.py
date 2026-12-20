"""Unit tests for recon/scoring.py covering Hard Gates, currency safety, and all reason codes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import MatchTier, ReasonCode, ReconConfig, Row
from vn_invoice_mcp.recon.normalize import normalize_row
from vn_invoice_mcp.recon.scoring import score_pair


@pytest.mark.unit
def test_hard_gate_amount_diff_never_green_even_with_hard_key() -> None:
    """Even a 1 VND mismatch with 100% hard key can NEVER be GREEN; >5000 VND is RED."""
    mst = make_synthetic_mst("1001")
    base = normalize_row(
        Row(
            source_id="a",
            ref="a1",
            name="Công ty TNHH Sao Mai",
            keys={"tax_code": mst, "invoice_no": "0000101", "series": "1C26TAA"},
            row_date=date(2026, 7, 15),
            amount=Decimal("1000000"),
        )
    )
    exact = normalize_row(
        Row(
            source_id="b",
            ref="b0",
            name="Công ty TNHH Sao Mai",
            keys={"tax_code": mst, "invoice_no": "101", "series": "C26TAA"},
            row_date=date(2026, 7, 15),
            amount=Decimal("1000000"),
        )
    )
    s_exact = score_pair(base, exact)
    assert s_exact.tier == MatchTier.GREEN
    assert s_exact.reason_code == ReasonCode.R_GREEN_KEY
    assert s_exact.candidate.total_score == Decimal("100.00")

    # 1 VND off -> YELLOW (NEVER GREEN)
    off_1 = exact.model_copy(update={"ref": "b1", "amount": Decimal("1000001")})
    s_off_1 = score_pair(base, off_1)
    assert s_off_1.tier == MatchTier.YELLOW
    assert s_off_1.reason_code == ReasonCode.R_YELLOW_AMOUNT_SMALL
    assert s_off_1.candidate.amount_diff == Decimal("-1")

    # 5000 VND off (at cap) -> YELLOW (still <= tol_yellow)
    off_5000 = exact.model_copy(update={"ref": "b5k", "amount": Decimal("1005000")})
    s_off_5k = score_pair(base, off_5000)
    assert s_off_5k.tier == MatchTier.YELLOW
    assert s_off_5k.reason_code == ReasonCode.R_YELLOW_AMOUNT_SMALL

    # 5001 VND off (> flat 5000 VND cap per D010, even on a 100M VND invoice!) -> RED
    huge_a = base.model_copy(update={"amount": Decimal("100000000")})
    huge_b = exact.model_copy(update={"amount": Decimal("100005001")})
    s_huge = score_pair(huge_a, huge_b)
    assert s_huge.tier == MatchTier.RED
    assert s_huge.reason_code == ReasonCode.R_RED_AMOUNT_MISMATCH
    assert s_huge.candidate.amount_diff == Decimal("-5001")


@pytest.mark.unit
def test_hard_gate_date_shift_and_legal_form_and_name_tax_green() -> None:
    """Date shift -> YELLOW; legal_form diff -> YELLOW; name>=0.97+same MST -> R-GREEN-NAME-TAX."""
    mst = make_synthetic_mst("2002")
    ra = normalize_row(
        Row(
            source_id="a",
            ref="a1",
            name="Công ty TNHH Thương Mại Ánh Dương",
            keys={"tax_code": mst},
            row_date=date(2026, 7, 15),
            amount=Decimal("2500000"),
        )
    )
    rb_exact = normalize_row(
        Row(
            source_id="b",
            ref="b1",
            name="Cty TNHH Thuong Mai Anh Duong",
            keys={"tax_code": mst},
            row_date=date(2026, 7, 15),
            amount=Decimal("2500000"),
        )
    )
    s_name_tax = score_pair(ra, rb_exact)
    assert s_name_tax.tier == MatchTier.GREEN
    assert s_name_tax.reason_code == ReasonCode.R_GREEN_NAME_TAX

    # Date shift by 1 day (<= date_tol_days=3) -> YELLOW (R-YELLOW-DATE-SHIFT)
    rb_date = rb_exact.model_copy(update={"row_date": date(2026, 7, 16)})
    s_date = score_pair(ra, rb_date)
    assert s_date.tier == MatchTier.YELLOW
    assert s_date.reason_code == ReasonCode.R_YELLOW_DATE_SHIFT
    assert s_date.candidate.date_diff_days == -1

    # Differing legal form (TNHH vs CP) -> NEVER GREEN -> R-YELLOW-LEGAL-FORM
    rb_cp = normalize_row(
        Row(
            source_id="b",
            ref="b_cp",
            name="Công ty CP Thương Mại Ánh Dương",
            keys={"tax_code": mst},
            row_date=date(2026, 7, 15),
            amount=Decimal("2500000"),
        )
    )
    s_cp = score_pair(ra, rb_cp)
    assert s_cp.tier == MatchTier.YELLOW
    assert s_cp.reason_code == ReasonCode.R_YELLOW_LEGAL_FORM
    assert s_cp.candidate.legal_form_diff is True


@pytest.mark.unit
def test_currency_safety_fx_conversion_and_missing_rate() -> None:
    """FX vs VND converts via Decimal ROUND_HALF_UP; missing fx_rate is ALWAYS RED."""
    mst = make_synthetic_mst("3003")
    a_usd = normalize_row(
        Row(
            source_id="a",
            ref="u1",
            name="Công ty TNHH Global",
            keys={"tax_code": mst, "booking_code": "ABC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("100.50"),
            currency="USD",
            fx_rate=Decimal("25000"),
        )
    )
    b_vnd_exact = normalize_row(
        Row(
            source_id="b",
            ref="v1",
            name="Công ty TNHH Global",
            keys={"tax_code": mst, "booking_code": "ABC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("2512500"),
            currency="VND",
        )
    )
    s_ok = score_pair(a_usd, b_vnd_exact)
    assert s_ok.tier == MatchTier.GREEN
    assert s_ok.candidate.compared_currency == "VND"

    # Missing fx_rate -> currency_mismatch -> ALWAYS RED
    a_usd_norate = a_usd.model_copy(update={"fx_rate": None})
    s_miss = score_pair(a_usd_norate, b_vnd_exact)
    assert s_miss.tier == MatchTier.RED
    assert s_miss.reason_code == ReasonCode.R_RED_AMOUNT_MISMATCH
    assert s_miss.candidate.currency_mismatch is True
    assert s_miss.candidate.amount_diff is None

    # USD vs EUR with both fx_rates -> converts both to VND
    b_eur = normalize_row(
        Row(
            source_id="b",
            ref="e1",
            name="Công ty TNHH Global",
            keys={"tax_code": mst, "booking_code": "ABC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("93.0556"),
            currency="EUR",
            fx_rate=Decimal("27000"),
        )
    )
    s_cross = score_pair(a_usd, b_eur)
    assert s_cross.candidate.currency_mismatch is False
    assert s_cross.candidate.compared_currency == "VND"

    # Same currency USD vs USD without fx_rate uses 1 USD unit tolerance (never 5000 VND!)
    b_usd_off = a_usd_norate.model_copy(update={"ref": "u2", "amount": Decimal("105.00")})
    s_usd_off = score_pair(a_usd_norate, b_usd_off)
    assert s_usd_off.tier == MatchTier.RED
    assert s_usd_off.reason_code == ReasonCode.R_RED_AMOUNT_MISMATCH


@pytest.mark.unit
def test_fuzzy_name_fuzzy_key_low_score_and_no_name_renormalization() -> None:
    """No-name PNR match scores 100; fuzzy O/0 never hard-keys; low score -> R-RED-LOW-SCORE."""
    # Travel-agency invoice_request without passenger name still scores 100 on exact PNR+amt+date
    a_req = normalize_row(
        Row(
            source_id="a",
            ref="req1",
            keys={"booking_code": "ABC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("2500000"),
        )
    )
    b_stmt = normalize_row(
        Row(
            source_id="b",
            ref="st1",
            name="NGUYỄN VĂN MẪU",
            keys={"booking_code": "ABC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("2500000"),
        )
    )
    s_req = score_pair(a_req, b_stmt)
    assert s_req.tier == MatchTier.GREEN
    assert s_req.candidate.total_score == Decimal("100.00")

    # Fuzzy O/0 PNR without MST -> never used_hard_key, never GREEN
    a_o = normalize_row(
        Row(
            source_id="a",
            ref="ao",
            name="Công ty TNHH Hoàng Gia",
            keys={"booking_code": "OBC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("1000000"),
        )
    )
    b_0 = normalize_row(
        Row(
            source_id="b",
            ref="b0",
            name="Công ty TNHH Hoàng Gia",
            keys={"booking_code": "0BC123"},
            row_date=date(2026, 7, 15),
            amount=Decimal("1000000"),
        )
    )
    s_fuz = score_pair(a_o, b_0)
    assert s_fuz.candidate.used_hard_key is False
    assert s_fuz.tier == MatchTier.YELLOW
    assert s_fuz.reason_code == ReasonCode.R_YELLOW_NAME_FUZZY

    # Very different names + shifted date + no key -> RED R-RED-LOW-SCORE
    a_lo = normalize_row(
        Row(
            source_id="a",
            ref="lo1",
            name="Alpha Logistics",
            row_date=date(2026, 7, 1),
            amount=Decimal("1000000"),
        )
    )
    b_lo = normalize_row(
        Row(
            source_id="b",
            ref="lo2",
            name="Zeta Construction",
            row_date=date(2026, 7, 4),
            amount=Decimal("1004000"),
        )
    )
    s_lo = score_pair(a_lo, b_lo, ReconConfig())
    assert s_lo.tier == MatchTier.RED
    assert s_lo.reason_code == ReasonCode.R_RED_LOW_SCORE


@pytest.mark.unit
def test_scoring_branch_coverage_fx_b_and_fuzzy_invoice_and_missing_fields() -> None:
    """Cover VND-vs-FX(b), same-FX rate on B, fuzzy invoice O/0, missing amount/date, low PNR."""
    mst = make_synthetic_mst("4004")
    d = date(2026, 7, 15)

    # cur_a == "VND" and row_b == "USD" with row_b.fx_rate > 0
    a_vnd = normalize_row(
        Row(
            source_id="a",
            ref="av",
            name="Công ty TNHH Delta",
            keys={"tax_code": mst, "booking_code": "DLT123"},
            row_date=d,
            amount=Decimal("2512500"),
            currency="VND",
        )
    )
    b_usd = normalize_row(
        Row(
            source_id="b",
            ref="bu",
            name="Công ty TNHH Delta",
            keys={"tax_code": mst, "booking_code": "DLT123"},
            row_date=d,
            amount=Decimal("100.50"),
            currency="USD",
            fx_rate=Decimal("25000"),
        )
    )
    s_vnd_usd = score_pair(a_vnd, b_usd)
    assert s_vnd_usd.tier == MatchTier.GREEN
    assert s_vnd_usd.candidate.compared_currency == "VND"
    assert s_vnd_usd.candidate.amount_diff == Decimal("0")

    # Same FX currency where only row_b has fx_rate > 0
    a_usd_no_fx = normalize_row(
        Row(
            source_id="a",
            ref="au1",
            name="Công ty TNHH Delta",
            keys={"tax_code": mst, "booking_code": "FXB123"},
            row_date=d,
            amount=Decimal("100.00"),
            currency="USD",
        )
    )
    b_usd_fx = normalize_row(
        Row(
            source_id="b",
            ref="bu1",
            name="Công ty TNHH Delta",
            keys={"tax_code": mst, "booking_code": "FXB123"},
            row_date=d,
            amount=Decimal("100.10"),
            currency="USD",
            fx_rate=Decimal("25000"),
        )
    )
    s_same_fx = score_pair(a_usd_no_fx, b_usd_fx)
    assert s_same_fx.tier == MatchTier.YELLOW
    assert s_same_fx.candidate.compared_currency == "USD"
    assert s_same_fx.candidate.evidence["diff_vnd"] == "2500"

    # Fuzzy invoice_no OCR confusion (O vs 0) with SAME MST
    a_inv_fuz_tax = normalize_row(
        Row(
            source_id="a",
            ref="it1",
            name="Công ty TNHH Delta",
            keys={"tax_code": mst, "series": "C26TAA", "invoice_no": "1O23"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    b_inv_fuz_tax = normalize_row(
        Row(
            source_id="b",
            ref="it2",
            name="Công ty TNHH Delta",
            keys={"tax_code": mst, "series": "C26TAA", "invoice_no": "1023"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    s_fuz_tax = score_pair(a_inv_fuz_tax, b_inv_fuz_tax)
    assert s_fuz_tax.candidate.matched_key_kind == "fuzzy_key"
    assert s_fuz_tax.candidate.key_score == Decimal("0.9")
    assert s_fuz_tax.same_tax_root is True
    assert s_fuz_tax.candidate.used_hard_key is False

    # Fuzzy invoice_no OCR confusion (O vs 0) with SAME symbol and NO MST
    a_inv_fuz_sym = normalize_row(
        Row(
            source_id="a",
            ref="is1",
            name="Công ty TNHH Delta",
            keys={"series": "C26TAA", "invoice_no": "1O23"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    b_inv_fuz_sym = normalize_row(
        Row(
            source_id="b",
            ref="is2",
            name="Công ty TNHH Delta",
            keys={"series": "C26TAA", "invoice_no": "1023"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    s_fuz_sym = score_pair(a_inv_fuz_sym, b_inv_fuz_sym)
    assert s_fuz_sym.candidate.matched_key_kind == "fuzzy_key"
    assert s_fuz_sym.candidate.key_score == Decimal("0.9")
    assert s_fuz_sym.same_tax_root is False

    # Exact symbol_invoice hard key without tax_code_root
    a_sym_hard = normalize_row(
        Row(
            source_id="a",
            ref="sh1",
            name="Công ty TNHH Delta",
            keys={"series": "C26TAA", "invoice_no": "500"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    b_sym_hard = a_sym_hard.model_copy(update={"source_id": "b", "ref": "sh2"})
    s_sym_hard = score_pair(a_sym_hard, b_sym_hard)
    assert s_sym_hard.tier == MatchTier.GREEN
    assert s_sym_hard.candidate.matched_key_kind == "symbol_invoice"

    # Fuzzy ticket O/0 + multi ticket_nos key_set
    a_tk = normalize_row(
        Row(
            source_id="a",
            ref="tk1",
            keys={"ticket_no": "738O000000001", "ticket_nos": "738O000000001|7380000000002"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    b_tk = normalize_row(
        Row(
            source_id="b",
            ref="tk2",
            keys={"ticket_no": "7380000000001"},
            row_date=d,
            amount=Decimal("1000000"),
        )
    )
    s_tk = score_pair(a_tk, b_tk)
    assert s_tk.candidate.matched_key_kind == "fuzzy_key"

    # Missing amount & missing date & low-confidence PNR (pass Row directly to preserve 0.70 conf)
    a_miss = Row(
        source_id="a",
        ref="m1",
        keys={"booking_code": "LOW123"},
        key_confidences={"booking_code": Decimal("0.70")},
        amount=None,
        row_date=None,
    )
    b_miss = Row(
        source_id="b",
        ref="m2",
        keys={"booking_code": "LOW123"},
        key_confidences={"booking_code": Decimal("0.70")},
        amount=Decimal("1000000"),
        row_date=d,
    )
    s_miss = score_pair(a_miss, b_miss)
    assert s_miss.tier == MatchTier.RED
    assert s_miss.reason_code == ReasonCode.R_RED_AMOUNT_MISMATCH
    assert s_miss.candidate.used_hard_key is False
    assert s_miss.candidate.date_diff_days is None
