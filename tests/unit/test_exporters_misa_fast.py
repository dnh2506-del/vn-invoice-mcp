"""Unit tests for MISA (AMIS/SME) and Fast Accounting Excel import exporters."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.exporters.misa_fast import (
    export_accounting_xlsx,
    export_fast_xlsx,
    export_misa_xlsx,
    map_tax_rate_code,
)
from vn_invoice_mcp.models.invoice import (
    Invoice,
    LineItem,
    LineNature,
    Party,
    RelatedInvoice,
    RelatedInvoiceKind,
    TaxBreakdown,
    TaxCategory,
)


def _sample_invoices() -> list[Invoice]:
    inv1 = Invoice(
        file="inv1.xml",
        template_code="1",
        series="1C26TAA",
        number="000123",
        issue_date=date(2026, 8, 15),
        currency="VND",
        fx_rate=Decimal("1"),
        seller=Party(name="=SUM(1,2) Công ty Alpha", tax_code="9901234561"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                code="001SP",
                description="Dịch vụ phần mềm",
                unit="Gói",
                quantity=Decimal("2"),
                unit_price=Decimal("1000000"),
                amount=Decimal("2000000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("0.10"),
                tax_category=TaxCategory.RATE,
            ),
            LineItem(
                line_no=2,
                nature=LineNature.DISCOUNT,
                code="CK01",
                description="Chiết khấu thương mại",
                unit="Lần",
                quantity=Decimal("1"),
                unit_price=Decimal("200000"),
                amount=Decimal("200000"),
                tax_rate_raw="KTPVDC",
                tax_category=TaxCategory.KTPVDC,
            ),
        ),
        tax_breakdown=(
            TaxBreakdown(rate_raw="10%", rate=Decimal("0.10"), tax_amount=Decimal("200000")),
        ),
        total_before_tax=Decimal("1800000"),
        total_tax=Decimal("200000"),
        total_payable=Decimal("2000000"),
        content_hash="h1",
    )
    inv_adj = Invoice(
        file="inv_adj.xml",
        template_code="1",
        series="1C26TAA",
        number="000124",
        issue_date=date(2026, 8, 16),
        currency="VND",
        seller=Party(name="Công ty Beta", tax_code="9909998887"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                code="SP02",
                description="Điều chỉnh giảm",
                quantity=Decimal("1"),
                unit_price=Decimal("-500000"),
                amount=Decimal("-500000"),
                tax_rate_raw="WEIRD_TAX",
                tax_category=TaxCategory.UNKNOWN,
            ),
        ),
        total_before_tax=Decimal("-500000"),
        total_tax=Decimal("-50000"),
        total_payable=Decimal("-550000"),
        related_invoice=RelatedInvoice(kind=RelatedInvoiceKind.ADJUST, note="Giảm giá"),
        content_hash="h2",
    )
    inv_nolines = Invoice(
        file="inv_nolines.xml",
        template_code="2",
        series="2C26TBB",
        number="000005",
        issue_date=date(2026, 8, 17),
        seller=Party(name="Công ty Gamma", tax_code="9901234567"),
        total_before_tax=Decimal("1000000"),
        total_tax=Decimal("0"),
        total_payable=Decimal("1000000"),
        tax_breakdown=(TaxBreakdown(rate_raw="BADRATE"),),
        content_hash="h3",
    )
    return [inv1, inv_adj, inv_nolines]


@pytest.mark.unit
def test_map_tax_rate_code_all_variants() -> None:
    """Cover 0%, 5%, 8%, 10%, KCT, KKKNT, KTPVDC, KHAC:x%, Decimal tax_rate, and unknown."""
    assert map_tax_rate_code("0%") == ("0%", Decimal("0"), True)
    assert map_tax_rate_code("5%") == ("5%", Decimal("5"), True)
    assert map_tax_rate_code("8%") == ("8%", Decimal("8"), True)
    assert map_tax_rate_code("10%") == ("10%", Decimal("10"), True)
    assert map_tax_rate_code("KCT", None, TaxCategory.KCT) == ("KCT", None, True)
    assert map_tax_rate_code("KKKNT", None, TaxCategory.KKKNT) == ("KKKNT", None, True)
    assert map_tax_rate_code("KTPVDC", None, TaxCategory.KTPVDC) == ("KTPVDC", None, True)
    assert map_tax_rate_code("KHAC:3,5%") == ("KHAC:3.5%", Decimal("3.5"), True)
    assert map_tax_rate_code("", Decimal("0")) == ("0%", Decimal("0"), True)
    assert map_tax_rate_code("", Decimal("0.05")) == ("5%", Decimal("5"), True)
    assert map_tax_rate_code("", Decimal("0.08")) == ("8%", Decimal("8"), True)
    assert map_tax_rate_code("", Decimal("0.10")) == ("10%", Decimal("10"), True)
    assert map_tax_rate_code("", Decimal("0.035")) == ("KHAC:3.5%", Decimal("3.5"), True)
    assert map_tax_rate_code("", None) == ("", None, False)
    assert map_tax_rate_code("UNKNOWN_X", None) == ("UNKNOWN_X", None, False)


@pytest.mark.unit
def test_misa_and_fast_exporters_line_and_invoice_granularity(tmp_path: Path) -> None:
    """Verify MISA/Fast sheets, @ text codes, dd/MM/yyyy, negative signs, and zero float."""
    invs = _sample_invoices()

    # MISA line granularity
    misa_line_path = tmp_path / "misa_line.xlsx"
    res_m = export_misa_xlsx(invs, misa_line_path, granularity="line")
    assert res_m.target == "misa"
    assert res_m.verification_status == "PENDING_REAL_SAMPLE"
    assert res_m.invoice_count == 3
    assert res_m.row_count == 4
    codes = {f.code for f in res_m.findings}
    assert "EXP002_NEGATIVE_ADJUSTMENT" in codes
    assert "EXP003_UNKNOWN_TAX_RATE" in codes

    wb = openpyxl.load_workbook(misa_line_path, data_only=False)
    try:
        assert wb.sheetnames == ["MISA_Import", "Huong_Dan_Import"]
        ws = wb["MISA_Import"]
        # Row 2: inv1 line 1 (text format @ on code & date columns)
        assert ws.cell(row=2, column=1).value == "15/08/2026"
        assert ws.cell(row=2, column=1).number_format == "@"
        assert ws.cell(row=2, column=4).value == "000123"
        assert ws.cell(row=2, column=4).number_format == "@"
        assert ws.cell(row=2, column=5).value == "9901234561"
        assert ws.cell(row=2, column=5).number_format == "@"
        assert str(ws.cell(row=2, column=6).value).startswith("'=SUM(1,2)")
        assert ws.cell(row=2, column=9).value == "001SP"
        assert ws.cell(row=2, column=9).number_format == "@"
        assert ws.cell(row=2, column=15).value == "10%"
        assert ws.cell(row=2, column=15).number_format == "@"
        # Row 3: commercial discount converted to negative amount cleanly
        assert ws.cell(row=3, column=14).value == -200000
        assert ws.cell(row=3, column=15).value == "KTPVDC"
        # Row 4: downward adjustment preserves negative sign
        assert ws.cell(row=4, column=14).value == -500000
        # Guide sheet explicitly states PENDING_REAL_SAMPLE
        ws_g = wb["Huong_Dan_Import"]
        assert ws_g["B5"].value == "PENDING_REAL_SAMPLE"
    finally:
        wb.close()

    # FAST invoice granularity
    fast_inv_path = tmp_path / "fast_inv.xlsx"
    res_f = export_fast_xlsx(invs, fast_inv_path, granularity="invoice")
    assert res_f.target == "fast"
    assert res_f.row_count == 3
    assert res_f.total_payable_vnd == Decimal("2450000")
    wb_f = openpyxl.load_workbook(fast_inv_path, data_only=False)
    try:
        assert wb_f.sheetnames == ["FAST_Import", "Huong_Dan_Import"]
        assert wb_f["FAST_Import"].cell(row=3, column=17).value == -550000
    finally:
        wb_f.close()

    # Empty invoice list
    empty_path = tmp_path / "empty_misa.xlsx"
    res_e = export_accounting_xlsx([], empty_path)
    assert res_e.invoice_count == 0
    assert res_e.findings[0].code == "EXP001_EMPTY_INVOICE_LIST"


@pytest.mark.unit
def test_misa_and_fast_formula_injection_sanitization(tmp_path: Path) -> None:
    """Ensure untrusted `<DVTTe>` and fallback `<TSuat>` are sanitized against formula injection."""
    malicious_rate_1 = "=1+1"
    malicious_rate_2 = '10%"+HYPERLINK("http://evil","x")+"'
    malicious_currency = "=CMD|' /C calc'!A0"
    inv_line = Invoice(
        file="fi_line.xml",
        template_code="1",
        series="1C26TAA",
        number="000901",
        issue_date=date(2026, 8, 20),
        currency=malicious_currency,
        fx_rate=Decimal("1"),
        seller=Party(name="NCC Test", tax_code="9901234561"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                code="SP01",
                description="Item 1",
                quantity=Decimal("1"),
                unit_price=Decimal("1000000"),
                amount=Decimal("1000000"),
                tax_rate_raw=malicious_rate_1,
                tax_category=TaxCategory.UNKNOWN,
            ),
            LineItem(
                line_no=2,
                nature=LineNature.NORMAL,
                code="SP02",
                description="Item 2",
                quantity=Decimal("1"),
                unit_price=Decimal("2000000"),
                amount=Decimal("2000000"),
                tax_rate_raw=malicious_rate_2,
                tax_category=TaxCategory.UNKNOWN,
            ),
        ),
        tax_breakdown=(TaxBreakdown(rate_raw=malicious_rate_1),),
        total_before_tax=Decimal("3000000"),
        total_tax=Decimal("0"),
        total_payable=Decimal("3000000"),
        content_hash="fi1",
    )

    for target, fn, sheet_name in (
        ("misa", export_misa_xlsx, "MISA_Import"),
        ("fast", export_fast_xlsx, "FAST_Import"),
    ):
        for gran in ("line", "invoice"):
            out_path = tmp_path / f"{target}_{gran}_fi.xlsx"
            fn([inv_line], out_path, granularity=gran)
            wb = openpyxl.load_workbook(out_path, data_only=False)
            try:
                ws = wb[sheet_name]
                for row_idx in range(2, ws.max_row + 1):
                    curr_val = str(ws.cell(row=row_idx, column=7).value)
                    tax_val = str(ws.cell(row=row_idx, column=15).value)
                    assert curr_val.startswith("'=CMD|")
                    assert not curr_val.startswith("=")
                    assert not tax_val.startswith("=")
                assert str(ws.cell(row=2, column=15).value) == "'=1+1"
                if gran == "line":
                    assert str(ws.cell(row=3, column=15).value) == malicious_rate_2.upper()
            finally:
                wb.close()


@pytest.mark.unit
def test_misa_fast_excel_polish_qty_format_guide_ints_freeze_and_autosize(tmp_path: Path) -> None:
    """Verify integer vs decimal qty format (no trailing dot), int guide counts, freeze, title."""
    inv = Invoice(
        file="polish.xml",
        template_code="1",
        series="1C26TAA",
        number="000777",
        issue_date=date(2026, 8, 25),
        currency="USD",
        fx_rate=Decimal("25450.5"),
        seller=Party(name="NCC Polish", tax_code="9901234561"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                code="INT01",
                description="Hàng nguyên",
                unit="Cái",
                quantity=Decimal("2"),
                unit_price=Decimal("100"),
                amount=Decimal("200"),
                tax_rate_raw="10%",
                tax_rate=Decimal("0.10"),
                tax_category=TaxCategory.RATE,
            ),
            LineItem(
                line_no=2,
                nature=LineNature.NORMAL,
                code="DEC02",
                description="Hàng lẻ",
                unit="Kg",
                quantity=Decimal("1.25"),
                unit_price=Decimal("100"),
                amount=Decimal("125"),
                tax_rate_raw="10%",
                tax_rate=Decimal("0.10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
        total_before_tax=Decimal("325"),
        total_tax=Decimal("33"),
        total_payable=Decimal("358"),
        content_hash="pol1",
    )

    for fn, sheet_name, fname in (
        (export_misa_xlsx, "MISA_Import", "misa_polish.xlsx"),
        (export_fast_xlsx, "FAST_Import", "fast_polish.xlsx"),
    ):
        out_p = tmp_path / fname
        fn([inv], out_p, granularity="line")
        wb = openpyxl.load_workbook(out_p, data_only=False)
        try:
            ws = wb[sheet_name]
            assert ws.freeze_panes == "A2"
            # Integer quantity: int(2) with "#,##0" (no trailing dot)
            c_int = ws.cell(row=2, column=12)
            assert isinstance(c_int.value, int) and c_int.value == 2
            assert c_int.number_format == "#,##0"
            # Fractional quantity: numeric with "#,##0.####"
            c_dec = ws.cell(row=3, column=12)
            assert c_dec.number_format == "#,##0.####"
            # Fractional fx_rate: "#,##0.####"
            assert ws.cell(row=2, column=8).number_format == "#,##0.####"

            ws_g = wb["Huong_Dan_Import"]
            assert not ws_g["A1"].alignment.wrap_text
            assert ws_g["B1"].value is None
            assert isinstance(ws_g["B8"].value, int) and ws_g["B8"].value == 1
            assert ws_g["B8"].number_format == "#,##0"
            assert isinstance(ws_g["B9"].value, int) and ws_g["B9"].value == 2
            assert ws_g["B9"].number_format == "#,##0"
            assert not ws_g["B10"].alignment.wrap_text
            # Column B width is not bloated to 48 by the long Lưu ý note
            assert (ws_g.column_dimensions["B"].width or 0) < 40
        finally:
            wb.close()
