"""Unit tests for 4-format 3-way reconciliation reports (`bank/report_3way.py`)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.bank import (
    BankDirection,
    BankStatement,
    BankTransaction,
    reconcile_three_way,
    write_three_way_reports,
)
from vn_invoice_mcp.models.recon import MatchResult, MatchTier, ReasonCode, ReconResult, Row


@pytest.mark.unit
def test_write_three_way_reports_4_formats_formulas_bom_and_injection(tmp_path: Path) -> None:
    """Writes xlsx/csv/json/md with live quoted formulas, UTF-8 BOM, and formula escaping."""
    d0 = date(2026, 3, 1)
    ra = Row(
        source_id="xml",
        ref="/abs/secret/dir/inv.xml",
        invoice_no_norm="101",
        tax_code_root="9901234569",
        name="=CMD('calc')",
        name_core="cmd",
        row_date=d0,
        amount=Decimal("1000000"),
        raw={"invoice_no": "000101"},
    )
    rb = Row(
        source_id="b",
        ref="/abs/secret/dir/ledger.xlsx#S1!R2",
        invoice_no_norm="101",
        tax_code_root="9901234569",
        name="=CMD('calc')",
        name_core="cmd",
        row_date=d0,
        amount=Decimal("1000000"),
        raw={"invoice_no": "000101"},
    )
    recon = ReconResult(
        row_matches=(
            MatchResult(
                tier=MatchTier.GREEN,
                reason_code=ReasonCode.R_GREEN_KEY,
                a_ref=ra.ref,
                b_ref=rb.ref,
            ),
        ),
        rows_a=(ra,),
        rows_b=(rb,),
    )
    stmt = BankStatement(
        file_path="/abs/secret/dir/bank.xlsx",
        file_format="xlsx",
        bank_code="VCB",
        transactions=(
            BankTransaction(
                tx_id="TX-1",
                source_ref="/abs/secret/dir/bank.xlsx!R2",
                row_index=2,
                tx_date=d0,
                direction=BankDirection.DEBIT,
                amount=Decimal("1000000"),
                memo="+SUM(1,1) TT HD 000101 /abs/secret/dir/doc.xml",
                tx_ref="@REF123",
            ),
            BankTransaction(
                tx_id="TX-2",
                source_ref="/abs/secret/dir/bank.xlsx!R3",
                row_index=3,
                tx_date=d0,
                direction=BankDirection.DEBIT,
                amount=Decimal("11000"),
                memo="PHI CHUYEN TIEN",
            ),
            BankTransaction(
                tx_id="TX-3",
                source_ref="/abs/secret/dir/bank.xlsx!R4",
                row_index=4,
                tx_date=d0,
                direction=BankDirection.CREDIT,
                amount=Decimal("50000"),
                memo="LAI TIEN GUI CUOI THANG",
            ),
        ),
    )
    res = reconcile_three_way(
        recon,
        stmt,
        source_paths={"xml": "/abs/secret/dir/xml", "bank": "/abs/secret/dir/bank.xlsx"},
    )
    out_dir = tmp_path / "reports"
    written = write_three_way_reports(res, out_dir, formats=("xlsx", "csv", "json", "md"))
    assert set(written.keys()) == {"xlsx", "csv", "json", "md"}

    # XLSX checks: 7 sheets, quoted live formulas, formula-injection escaped, shortened paths
    wb = openpyxl.load_workbook(written["xlsx"], data_only=False)
    try:
        assert wb.sheetnames == [
            "Tổng hợp",
            "Xanh",
            "Vàng",
            "Đỏ",
            "Phí ngân hàng",
            "Ngược chiều & Lãi",
            "Nhật ký",
        ]
        assert wb.calculation.fullCalcOnLoad is True
        ws_sum = wb["Tổng hợp"]
        assert "'Xanh'!" in str(ws_sum["B7"].value)
        assert "'Vàng'!" in str(ws_sum["B8"].value)
        assert "'Đỏ'!" in str(ws_sum["B9"].value)
        assert "'Phí ngân hàng'!" in str(ws_sum["B10"].value)
        assert "'Ngược chiều & Lãi'!" in str(ws_sum["B11"].value)
        ws_g = wb["Xanh"]
        assert str(ws_g["F2"].value).startswith("'=")
        assert str(ws_g["K2"].value).startswith("'@")
        assert str(ws_g["L2"].value).startswith("'+")
        assert "/abs/secret/dir" not in str(ws_g["L2"].value)
    finally:
        wb.close()

    # CSV checks: UTF-8 BOM, sanitized formulas, shortened paths
    csv_bytes = written["csv"].read_bytes()
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "'=CMD('calc')" in csv_text
    assert "/abs/secret/dir" not in csv_text
    assert "BANK_FEE" in csv_text
    assert "OPPOSITE_FLOW" in csv_text

    # JSON & MD checks: shortened paths
    json_text = written["json"].read_text(encoding="utf-8")
    assert "/abs/secret/dir" not in json_text
    parsed_json = json.loads(json_text)
    assert parsed_json["summary"]["green_count"] == 1
    assert parsed_json["summary"]["bank_fee_count"] == 1
    assert parsed_json["summary"]["opposite_flow_count"] == 1

    md_text = written["md"].read_text(encoding="utf-8")
    assert "/abs/secret/dir" not in md_text
    assert "TW_GREEN_EXACT" in md_text
    assert "Ngược chiều" in md_text

    with pytest.raises(ValueError, match="Unsupported 3-way"):
        write_three_way_reports(res, out_dir, formats=("pdf",))
