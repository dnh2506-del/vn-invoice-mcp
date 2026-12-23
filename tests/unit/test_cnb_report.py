"""Unit tests for 4-format C&B reconciliation reports (xlsx, csv, json, md)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.bank.loader import load_bank_statement
from vn_invoice_mcp.cnb.engine import reconcile_cnb
from vn_invoice_mcp.cnb.loader import (
    load_batch_payroll,
    load_c12_summary,
    load_d02_roster,
    load_payroll_sheet,
)
from vn_invoice_mcp.cnb.models import CnBConfig, PayrollRow
from vn_invoice_mcp.cnb.report_cnb import write_cnb_reports
from vn_invoice_mcp.shadow.gen_cnb import generate_shadow_cnb_bundle


@pytest.mark.unit
def test_cnb_reports_all_four_formats_formulas_sanitization_and_determinism(tmp_path: Path) -> None:
    """Verify 5-sheet XLSX, single-quoted formulas, injection guard, BOM CSV, JSON, MD."""
    bundle = generate_shadow_cnb_bundle(
        tmp_path / "shadow", period="2026-08", region=1, seed=42, include_anomalies=True
    )
    payroll = list(load_payroll_sheet(bundle.payroll_path).payroll_rows)
    # Inject a formula-injection payload in an employee name to verify sanitization
    payroll.append(
        PayrollRow(
            row_id="PR-INJ",
            source_ref=r"C:\Users\SecretPerson\payroll.xlsx!R99",
            row_index=99,
            emp_code="=1+1",
            full_name="=CMD('calc')",
            insurance_salary_vnd=Decimal("0"),
            net_pay_vnd=Decimal("0"),
        )
    )
    result = reconcile_cnb(
        payroll,
        config=CnBConfig(period="2026-08", region=1),
        c12_summary=load_c12_summary(bundle.c12_path).c12_summary,
        d02_rows=load_d02_roster(bundle.d02_path).d02_rows,
        batch_rows=load_batch_payroll(bundle.batch_payroll_path).batch_rows,
        bank_statement=load_bank_statement(bundle.bank_statement_path),
        source_paths={"payroll": r"C:\Users\SecretPerson\payroll.xlsx"},
    )

    out_a = tmp_path / "rep_a"
    out_b = tmp_path / "rep_b"
    written_a = write_cnb_reports(result, out_a, created_at="N/A (deterministic)")
    written_b = write_cnb_reports(result, out_b, created_at="N/A (deterministic)")

    assert set(written_a.keys()) == {"xlsx", "csv", "json", "md"}
    for fmt in ("xlsx", "csv", "json", "md"):
        assert written_a[fmt].read_bytes() == written_b[fmt].read_bytes()

    # Check XLSX structure, single-quoted formulas, and neutralized formula cell
    wb = openpyxl.load_workbook(written_a["xlsx"], data_only=False)
    try:
        assert wb.sheetnames == [
            "Tong_Hop",
            "Tang1_DonVi_BHXH",
            "Tang2_NhanSu_BHXH",
            "Chi_Luong_NganHang",
            "Canh_Bao",
        ]
        ws_sum = wb["Tong_Hop"]
        assert not ws_sum["A1"].alignment.wrap_text
        assert ws_sum["B1"].value is None
        assert not ws_sum["B4"].alignment.wrap_text
        assert ws_sum["B6"].value == "50,600,000 / 106,200,000"
        assert (ws_sum.column_dimensions["B"].width or 0) < 40
        assert str(ws_sum["B9"].value).startswith("=COUNTIF('Tang1_DonVi_BHXH'!")
        assert str(ws_sum["C10"].value).startswith("=COUNTIF('Tang2_NhanSu_BHXH'!")
        assert str(ws_sum["D11"].value).startswith("=COUNTIF('Chi_Luong_NganHang'!")
        assert str(ws_sum["B12"].value) == "=SUM(B9:B11)"

        for detail_sheet in (
            "Tang1_DonVi_BHXH",
            "Tang2_NhanSu_BHXH",
            "Chi_Luong_NganHang",
            "Canh_Bao",
        ):
            assert wb[detail_sheet].freeze_panes == "A2"

        ws_t2 = wb["Tang2_NhanSu_BHXH"]
        names_t2 = [
            str(ws_t2.cell(row=r, column=6).value or "") for r in range(2, ws_t2.max_row + 1)
        ]
        assert any(n.startswith("'=CMD") for n in names_t2)
    finally:
        wb.close()

    # Check CSV has UTF-8 BOM and neutralized injection
    csv_bytes = written_a["csv"].read_bytes()
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "'=CMD('calc')" in csv_text

    # Check JSON & MD shorten paths (no raw Windows user folder leaked)
    json_payload = json.loads(written_a["json"].read_text(encoding="utf-8"))
    assert "SecretPerson" not in json.dumps(json_payload)
    assert json_payload["source_paths"]["payroll"] == "payroll.xlsx"
    md_text = written_a["md"].read_text(encoding="utf-8")
    assert "Báo cáo đối soát C&B / BHXH kỳ 2026-08" in md_text
    assert "SecretPerson" not in md_text

    # Unsupported format raises ValueError
    with pytest.raises(ValueError, match="Unsupported C&B report format"):
        write_cnb_reports(result, tmp_path / "bad", formats=("pdf",))
