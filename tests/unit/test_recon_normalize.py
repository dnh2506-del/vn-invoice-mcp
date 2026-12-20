"""Unit tests for recon/normalize.py covering MST/CCCD, SHDon, symbol_norm, and summary rows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import Invoice, LineItem, LineNature, Party, Row
from vn_invoice_mcp.recon import load_profile, load_source
from vn_invoice_mcp.recon.normalize import (
    canonical_row_key,
    detect_adjustment_direction,
    extract_template_from_symbol,
    is_summary_row,
    normalize_invoice,
    normalize_invoice_symbol,
    normalize_invoices,
    normalize_row,
    normalize_rows,
    normalize_source_result,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.unit
def test_tax_code_root_preserves_12_digit_cccd_and_truncates_branch_mst() -> None:
    """10/13-digit MST -> 10-digit root; 12-digit CCCD keeps ALL 12 digits intact."""
    mst10 = make_synthetic_mst("1001")
    mst13 = make_synthetic_mst("1001", branch="002")
    cccd12 = "096999000111"

    r10 = normalize_row(Row(source_id="a", ref="r10", keys={"tax_code": mst10}))
    r13 = normalize_row(Row(source_id="a", ref="r13", keys={"tax_code": mst13}))
    r13_nodash = normalize_row(
        Row(source_id="a", ref="r13b", keys={"tax_code": mst13.replace("-", "")})
    )
    rcccd = normalize_row(Row(source_id="a", ref="rcccd", keys={"tax_code": cccd12}))

    assert r10.tax_code_root == mst10
    assert r13.tax_code_root == mst10
    assert r13_nodash.tax_code_root == mst10
    assert rcccd.tax_code_root == cccd12
    assert len(rcccd.tax_code_root or "") == 12


@pytest.mark.unit
def test_invoice_no_norm_and_symbol_norm_consistency() -> None:
    """SHDon strips leading zeros while preserving '0'; symbol_norm handles template digit."""
    assert normalize_invoice_symbol("1C26TAA") == "C26TAA"
    assert normalize_invoice_symbol("1/C26TAA") == "C26TAA"
    assert normalize_invoice_symbol("C26TAA") == "C26TAA"
    assert normalize_invoice_symbol("7K26XAA") == "K26XAA"
    assert normalize_invoice_symbol("AA/20E") == "AA20E"
    assert normalize_invoice_symbol("  ") is None
    assert normalize_invoice_symbol(None) is None
    assert extract_template_from_symbol("1C26TAA") == "1"
    assert extract_template_from_symbol("7/K26XAA") == "7"
    assert extract_template_from_symbol("C26TAA") is None

    row = normalize_row(
        Row(
            source_id="a",
            ref="r1",
            keys={"invoice_no": "0000123", "series": "1/C26TAA"},
            raw={"invoice_no": "0000123", "series": "1/C26TAA"},
        )
    )
    assert row.invoice_no_norm == "123"
    assert row.symbol_norm == "C26TAA"
    assert row.keys["template_code"] == "1"
    # Raw value NEVER mutated
    assert row.raw["invoice_no"] == "0000123"
    assert row.raw["series"] == "1/C26TAA"

    all_zero = normalize_row(Row(source_id="a", ref="r0", keys={"invoice_no": "00000"}))
    assert all_zero.invoice_no_norm == "0"

    # Idempotence
    assert normalize_row(row) == row


@pytest.mark.unit
def test_summary_row_exclusion_preserves_tong_cong_ty() -> None:
    """TỔNG CỘNG / summary rows are excluded; companies named Tổng Công Ty are kept."""
    summary_flag = Row(source_id="a", ref="s1", name="Anything", is_summary=True)
    summary_raw = Row(source_id="a", ref="s2", raw={"__is_summary__": "true"})
    summary_marker = Row(source_id="a", ref="s3", name="TỔNG CỘNG", amount=Decimal("5200000"))
    corp_row = Row(
        source_id="a",
        ref="c1",
        name="Tổng Công Ty Hàng Không Mẫu",
        amount=Decimal("2500000"),
    )

    assert is_summary_row(summary_flag) is True
    assert is_summary_row(summary_raw) is True
    assert is_summary_row(summary_marker) is True
    assert is_summary_row(corp_row) is False

    kept, skipped = normalize_rows([summary_flag, summary_raw, summary_marker, corp_row])
    assert skipped == 3
    assert len(kept) == 1
    assert kept[0].ref == "c1"


@pytest.mark.unit
def test_normalize_source_result_excludes_total_rows_from_monthly_fixture() -> None:
    """M4 monthly_sheet fixture yields 4 detail rows and excludes all 3 TỔNG CỘNG rows."""
    profile = load_profile(REPO_ROOT / "profiles" / "example_monthly_sheet.yaml")
    src = load_source(
        REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel" / "01_monthly_sheet_clean.xlsx",
        profile,
    )
    assert len(src.total_rows) == 3
    rows = normalize_source_result(src)
    assert len(rows) == 4
    assert all(not is_summary_row(r) for r in rows)
    assert rows[0].keys["ticket_no"] == "7389900000001"
    assert rows[0].keys["booking_code"] == "ABC123"
    assert rows[0].key_confidences["booking_code"] == Decimal("1.00")


@pytest.mark.unit
def test_normalize_invoice_granularities_and_party_sides() -> None:
    """normalize_invoice supports invoice/line granularity, buyer CCCD, and multi-invoice files."""
    seller_mst = make_synthetic_mst("2002", branch="001")
    inv1 = Invoice(
        file="multi.xml",
        template_code="1",
        series="1C26TAA",
        number="0000010",
        issue_date=date(2026, 7, 15),
        currency="USD",
        fx_rate=Decimal("25000"),
        seller=Party(name="Công ty TNHH Alpha", tax_code=seller_mst),
        buyer=Party(name="Nguyễn Văn Mẫu", tax_code="096999000111"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                description="Vé VN215 HAN-SGN PNR: ABC123",
                amount=Decimal("100"),
                source_path="/HDon/DLHDon/NDHDon/DSHHDVu/HHDVu[1]",
            ),
            LineItem(
                line_no=2,
                nature=LineNature.NOTE,
                description="Ghi chú nội bộ",
                amount=Decimal("0"),
                source_path="/HDon/DLHDon/NDHDon/DSHHDVu/HHDVu[2]",
            ),
        ),
        total_payable=Decimal("100"),
    )
    inv2 = inv1.model_copy(update={"number": "0000011", "total_payable": Decimal("200")})

    # Buyer side preserves full 12-digit CCCD
    buyer_rows = normalize_invoice(inv1, party_side="buyer", granularity="invoice")
    assert len(buyer_rows) == 1
    assert buyer_rows[0].tax_code_root == "096999000111"
    assert buyer_rows[0].invoice_no_norm == "10"
    assert buyer_rows[0].symbol_norm == "C26TAA"
    assert buyer_rows[0].fx_rate == Decimal("25000")
    assert buyer_rows[0].keys["booking_code"] == "ABC123"

    # Line granularity drops zero-amount NOTE lines
    line_rows = normalize_invoice(inv1, party_side="seller", granularity="line")
    assert len(line_rows) == 1
    assert line_rows[0].tax_code_root == seller_mst[:10]
    assert line_rows[0].amount == Decimal("100")

    # Multi-invoice file gets permutation-invariant disambiguated refs
    batch = normalize_invoices([inv1, inv2])
    assert len(batch) == 2
    assert batch[0].ref == "multi.xml#C26TAA-10"
    assert batch[1].ref == "multi.xml#C26TAA-11"
    assert canonical_row_key(batch[0]) != canonical_row_key(batch[1])


@pytest.mark.unit
def test_detect_adjustment_direction_variants_and_boilerplate() -> None:
    """Negative amounts stay decrease; boilerplate tăng/giảm stays unknown; clear cues win."""
    assert detect_adjustment_direction([], amount=Decimal("-200000")) == "decrease"
    assert detect_adjustment_direction(["Điều chỉnh tăng"], amount=Decimal("-200000")) == "decrease"
    assert (
        detect_adjustment_direction(["Điều chỉnh giảm giá dịch vụ"], amount=Decimal("200000"))
        == "decrease"
    )
    assert (
        detect_adjustment_direction(["dieu chinh giam tien ve"], amount=Decimal("200000"))
        == "decrease"
    )
    assert (
        detect_adjustment_direction(["Điều chỉnh tăng/giảm hóa đơn"], amount=Decimal("200000"))
        == "unknown"
    )
    assert (
        detect_adjustment_direction(["Điều chỉnh tăng tiền hàng"], amount=Decimal("200000"))
        == "increase"
    )
    assert (
        detect_adjustment_direction(
            ["Điều chỉnh giảm giá", "Điều chỉnh tăng thuế"], amount=Decimal("200000")
        )
        == "unknown"
    )


@pytest.mark.unit
def test_normalize_branch_coverage_edge_cases() -> None:
    """Cover template prefix fallback, multi-PNR/ticket bundles, raw fx_rate, and empty Invoice."""
    # Whitespace/punctuation-only & boilerplate-only texts
    assert detect_adjustment_direction(["   ", "---", "Điều chỉnh tăng/giảm"]) == "unknown"

    # Template code prefix stripping fallback
    assert normalize_invoice_symbol("01C26TAA", template_code="01") == "C26TAA"

    # Non-summary row without keys
    plain = Row(source_id="a", ref="p1", name="Khách hàng lẻ", amount=Decimal("50000"))
    assert is_summary_row(plain) is False

    # Multiple PNRs and tickets extracted from a single row + raw ty_gia fx_rate
    multi = normalize_row(
        Row(
            source_id="a",
            ref="m1",
            keys={"booking_code": "CUSTOM"},
            raw={
                "description": "PNR: ABC123 Booking: XYZ789 Số vé: 738-9900000001 978-9900000002",
                "ty_gia": "25000",
            },
            currency="USD",
            amount=Decimal("100"),
        )
    )
    assert "booking_codes" in multi.keys
    assert "ticket_nos" in multi.keys
    assert multi.fx_rate == Decimal("25000")

    # Mapped PNR without confidence defaults to 1.00
    mapped_pnr = normalize_row(Row(source_id="a", ref="mp1", keys={"booking_code": "ZZZ999"}))
    assert mapped_pnr.key_confidences["booking_code"] == Decimal("1.00")

    # Minimal empty Invoice (missing seller/buyer/number/series/template/lines)
    empty_inv = Invoice(file="empty.xml")
    empty_rows = normalize_invoice(empty_inv)
    assert len(empty_rows) == 1
    assert empty_rows[0].tax_code_root is None
    assert empty_rows[0].invoice_no_norm is None

    # Line granularity with code and empty description
    inv_code = Invoice(
        file="code.xml",
        seller=Party(name="Công ty TNHH Code", tax_code=make_synthetic_mst("9191")),
        lines=(LineItem(line_no=1, nature=LineNature.NORMAL, code="ITEM1", amount=Decimal("100")),),
        total_payable=Decimal("100"),
    )
    line_rows = normalize_invoice(inv_code, granularity="line")
    assert len(line_rows) == 1
    assert line_rows[0].raw["line_code"] == "ITEM1"
