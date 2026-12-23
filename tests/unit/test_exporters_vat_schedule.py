"""Unit tests for advisory input VAT schedule exporter (NĐ 181/2025/NĐ-CP threshold)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.bank.models import BankDirection
from vn_invoice_mcp.bank.three_way import (
    BankFlowMode,
    ThreeWayConfig,
    ThreeWayMatch,
    ThreeWayReasonCode,
    ThreeWayResult,
    ThreeWayStatus,
    ThreeWaySummary,
)
from vn_invoice_mcp.exporters.models import DEFAULT_NON_CASH_THRESHOLD_VND, ExportConfig
from vn_invoice_mcp.exporters.vat_schedule import export_vat_schedule_xlsx
from vn_invoice_mcp.models.invoice import Invoice, LineItem, Party, TaxBreakdown, TaxCategory


def _inv(
    num: str,
    seller_mst: str,
    issue_date: date | None,
    payable: int,
    *,
    tax_raw: str = "10%",
    with_breakdown: bool = True,
) -> Invoice:
    before = Decimal(payable)
    return Invoice(
        file=f"{num}.xml",
        template_code="1",
        series="1C26TAA",
        number=num,
        issue_date=issue_date,
        seller=Party(name=f"NCC {seller_mst}", tax_code=seller_mst),
        tax_breakdown=(TaxBreakdown(rate_raw=tax_raw),) if with_breakdown else (),
        lines=(
            ()
            if with_breakdown
            else (
                LineItem(
                    line_no=1,
                    description="Hàng hóa",
                    amount=before,
                    tax_rate_raw=tax_raw,
                    tax_category=TaxCategory.RATE,
                ),
            )
        ),
        total_before_tax=before,
        total_tax=Decimal("0"),
        total_payable=before,
        content_hash=num,
    )


@pytest.mark.unit
def test_vat_schedule_non_cash_boundaries_and_same_seller_same_day(tmp_path: Path) -> None:
    """Test 4_999_999 (ok), 5_000_000 (flagged), two 3_000_000 same seller+day (both flagged)."""
    assert Decimal("5000000") == DEFAULT_NON_CASH_THRESHOLD_VND
    invs = [
        _inv("000001", "9901010101", date(2026, 8, 1), 4_999_999),  # below threshold
        _inv("000002", "9902020202", date(2026, 8, 1), 5_000_000),  # exact boundary -> flagged
        _inv("000003", "9903030303", date(2026, 8, 2), 3_000_000),  # same seller+day sum=6M
        _inv("000004", "9903030303", date(2026, 8, 2), 3_000_000, with_breakdown=False),
        _inv("000005", "9903030303", date(2026, 8, 3), 3_000_000),  # different day -> ok
        _inv("000006", "9904040404", date(2026, 8, 2), 3_000_000),  # different seller -> ok
        _inv("000007", "9905050505", None, 2_000_000, with_breakdown=False),  # missing date
    ]
    tw = ThreeWayResult(
        matches=(
            ThreeWayMatch(
                match_id="TW-1",
                status=ThreeWayStatus.GREEN,
                reason_code=ThreeWayReasonCode.TW_GREEN_EXACT,
                reason_detail="ok",
                invoice_nos=("000002",),
            ),
        ),
        summary=ThreeWaySummary(
            flow_mode=BankFlowMode.PAYABLE,
            resolved_direction=BankDirection.DEBIT,
        ),
        config=ThreeWayConfig(),
    )

    out_a = tmp_path / "vat_a.xlsx"
    out_b = tmp_path / "vat_b.xlsx"
    res_a = export_vat_schedule_xlsx(
        invs,
        out_a,
        three_way_result=tw,
        payment_status_map={"000003": "MANUAL_VERIFIED"},
    )
    res_b = export_vat_schedule_xlsx(
        invs,
        out_b,
        three_way_result=tw,
        payment_status_map={"000003": "MANUAL_VERIFIED"},
    )
    assert out_a.read_bytes() == out_b.read_bytes()
    assert res_a.flagged_non_cash_count == 3  # 000002, 000003, 000004
    assert any(f.code == "EXP004_MISSING_ISSUE_DATE" for f in res_a.findings)
    assert any(f.code == "EXP005_NON_CASH_REVIEW_REQUIRED" for f in res_a.findings)
    assert res_b.metadata["non_cash_threshold_vnd"] == "5000000"

    wb = openpyxl.load_workbook(out_a, data_only=False)
    try:
        assert wb.sheetnames == ["Tong_Hop_GTGT", "Bang_Ke_Dau_Vao", "Kiem_Tra_TTKDTM"]
        ws_sum = wb["Tong_Hop_GTGT"]
        assert ws_sum["B2"].value == 5_000_000
        assert "không tự kết luận được/không được khấu trừ" in str(ws_sum["B3"].value)
        assert str(ws_sum["B6"].value).startswith("=COUNTIF('Bang_Ke_Dau_Vao'!")

        ws_list = wb["Bang_Ke_Dau_Vao"]
        by_num = {
            str(ws_list.cell(row=r, column=4).value): (
                str(ws_list.cell(row=r, column=12).value),
                str(ws_list.cell(row=r, column=13).value),
            )
            for r in range(2, ws_list.max_row + 1)
        }
        assert "Dưới ngưỡng" in by_num["000001"][1]
        assert "Cần kiểm tra" in by_num["000002"][1]
        assert by_num["000002"][0] == "GREEN:TW_GREEN_EXACT"
        assert "Cần kiểm tra" in by_num["000003"][1]
        assert by_num["000003"][0] == "MANUAL_VERIFIED"
        assert "Cần kiểm tra" in by_num["000004"][1]
        assert "Dưới ngưỡng" in by_num["000005"][1]
        assert "Dưới ngưỡng" in by_num["000006"][1]
        for _, flag in by_num.values():
            assert "Không được khấu trừ" not in flag
            assert "Được khấu trừ" not in flag
    finally:
        wb.close()

    # Override threshold to 20_000_000 -> 0 flagged; override to 0 -> all flagged
    res_high = export_vat_schedule_xlsx(
        invs,
        tmp_path / "vat_high.xlsx",
        config=ExportConfig(non_cash_threshold_vnd=Decimal("20000000")),
    )
    assert res_high.flagged_non_cash_count == 0

    res_zero = export_vat_schedule_xlsx(
        invs,
        tmp_path / "vat_zero.xlsx",
        config=ExportConfig(non_cash_threshold_vnd=Decimal("0")),
    )
    assert res_zero.flagged_non_cash_count == len(invs)

    # Empty invoice list
    res_empty = export_vat_schedule_xlsx([], tmp_path / "vat_empty.xlsx")
    assert res_empty.invoice_count == 0
    assert res_empty.findings[0].code == "EXP001_EMPTY_INVOICE_LIST"


@pytest.mark.unit
def test_vat_schedule_formula_injection_and_cell_ref_formulas(tmp_path: Path) -> None:
    """Ensure `<TSuat>` formula payloads are sanitized and `Tong_Hop_GTGT` uses `A{row}` refs."""
    payload_eq = "=1+1"
    payload_quote = '10%"+HYPERLINK("http://evil","x")+"'
    invs = [
        _inv("000101", "9901010101", date(2026, 8, 10), 1_000_000, tax_raw=payload_eq),
        _inv(
            "000102",
            "9902020202",
            date(2026, 8, 10),
            2_000_000,
            tax_raw=payload_eq,
            with_breakdown=False,
        ),
        _inv("000103", "9903030303", date(2026, 8, 11), 3_000_000, tax_raw=payload_quote),
    ]
    out_path = tmp_path / "vat_fi.xlsx"
    export_vat_schedule_xlsx(invs, out_path)

    wb = openpyxl.load_workbook(out_path, data_only=False)
    try:
        ws_list = wb["Bang_Ke_Dau_Vao"]
        list_groups = [
            str(ws_list.cell(row=r, column=7).value) for r in range(2, ws_list.max_row + 1)
        ]
        assert list_groups.count("'=1+1") == 2
        assert payload_quote.upper() in list_groups
        for val in list_groups:
            assert not val.startswith("=")

        ws_sum = wb["Tong_Hop_GTGT"]
        # Only 2 unique groups (rows 6 and 7), matching Bang_Ke_Dau_Vao!G 1-1 without duplicates
        sum_groups = [str(ws_sum.cell(row=r, column=1).value) for r in (6, 7)]
        assert sorted(sum_groups) == sorted(["'=1+1", payload_quote.upper()])
        assert ws_sum.cell(row=8, column=1).value == "Tổng cộng"

        for r in (6, 7):
            f_cnt = str(ws_sum.cell(row=r, column=2).value)
            f_before = str(ws_sum.cell(row=r, column=3).value)
            f_tax = str(ws_sum.cell(row=r, column=4).value)
            assert f_cnt == f"=COUNTIF('Bang_Ke_Dau_Vao'!G2:G100000,A{r})"
            assert (
                f_before
                == f"=SUMIF('Bang_Ke_Dau_Vao'!G2:G100000,A{r},'Bang_Ke_Dau_Vao'!H2:H100000)"
            )
            assert (
                f_tax == f"=SUMIF('Bang_Ke_Dau_Vao'!G2:G100000,A{r},'Bang_Ke_Dau_Vao'!I2:I100000)"
            )
            for formula in (f_cnt, f_before, f_tax):
                assert "HYPERLINK" not in formula
                assert payload_eq not in formula
                assert '"' not in formula

        # Excel polish: freeze_panes, non-wrapping title, compact column A/B widths
        assert ws_list.freeze_panes == "A2"
        assert wb["Kiem_Tra_TTKDTM"].freeze_panes == "A2"
        assert not ws_sum["A1"].alignment.wrap_text
        assert ws_sum["B1"].value is None
        assert not ws_sum["B3"].alignment.wrap_text
        assert (ws_sum.column_dimensions["B"].width or 0) <= 20
    finally:
        wb.close()
