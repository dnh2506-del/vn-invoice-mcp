"""Tests for 4-format audit reports (xlsx/json/md/csv), formula safety, and `audit_paths`."""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.audit import (
    AuditConfig,
    audit_invoices,
    audit_paths,
    render_audit_markdown,
    write_audit_reports,
)
from vn_invoice_mcp.core.errors import ConfigurationError, build_finding
from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.core.numwords_vi import to_words
from vn_invoice_mcp.models.finding import Severity
from vn_invoice_mcp.models.invoice import Invoice, Party, SignatureInfo

FIXED_REF_DATE = date(2026, 12, 18)


@pytest.mark.unit
def test_write_audit_reports_all_4_formats_and_roundtrip_xlsx_csv(
    valid_dir: Path,
    defect_dir: Path,
    tmp_path: Path,
) -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    result = audit_paths([valid_dir, defect_dir / "no_invoice_root.xml"], config=cfg)
    assert result.summary.total_invoices >= 15
    assert result.summary.failed_files_count == 1

    written = write_audit_reports(
        result,
        tmp_path / "out",
        formats=("xlsx", "json", "md", "csv"),
        lang="vi",
        include_lines=True,
        base_dir=valid_dir.parent,
        generated_at="2026-12-18T12:00:00Z",
    )
    assert set(written) == {"xlsx", "json", "md", "csv"}

    # JSON roundtrip
    json_payload = json.loads(written["json"].read_text(encoding="utf-8"))
    assert json_payload["summary"]["total_invoices"] == result.summary.total_invoices
    assert json_payload["generated_at"] == "2026-12-18T12:00:00Z"

    # Markdown (vi and en)
    md_vi = written["md"].read_text(encoding="utf-8")
    assert "Báo cáo kiểm toán hóa đơn điện tử" in md_vi
    assert "no_invoice_root.xml" in md_vi
    md_en = render_audit_markdown(result, lang="en", base_dir=valid_dir.parent)
    assert "E-Invoice Audit Report" in md_en

    # CSV BOM check (utf-8-sig)
    csv_bytes = written["csv"].read_bytes()
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    assert rows[0][0] == "severity"
    assert len(rows) == 1 + len(result.findings)

    # XLSX structural, formula, numeric type, freeze/filter, and color checks
    wb = openpyxl.load_workbook(written["xlsx"], data_only=False)
    assert wb.sheetnames == [
        "Tổng quan",
        "Hóa đơn",
        "Chi tiết lỗi",
        "Dòng hàng",
        "File không đọc được",
    ]

    ws_sum = wb["Tổng quan"]
    formulas = [ws_sum.cell(row=r, column=2).value for r in range(6, 18)]
    assert any(isinstance(v, str) and v.startswith("=COUNTA('Hóa đơn'") for v in formulas)
    assert any(isinstance(v, str) and v.startswith("=SUMIFS('Hóa đơn'") for v in formulas)
    assert any(isinstance(v, str) and v.startswith("=COUNTIF('Chi tiết lỗi'") for v in formulas)

    ws_inv = wb["Hóa đơn"]
    assert ws_inv.freeze_panes == "A2"
    assert ws_inv.auto_filter.ref is not None
    payables = [ws_inv.cell(row=r, column=14).value for r in range(2, ws_inv.max_row + 1)]
    assert -330000 in payables
    neg_row = payables.index(-330000) + 2
    assert ws_inv.cell(row=neg_row, column=14).data_type == "n"
    assert ws_inv.cell(row=2, column=16).fill.start_color.rgb is not None

    ws_find = wb["Chi tiết lỗi"]
    assert ws_find.freeze_panes == "A2"
    assert ws_find.auto_filter.ref is not None

    ws_failed = wb["File không đọc được"]
    assert ws_failed.max_row >= 2


@pytest.mark.security
def test_report_formula_injection_protection_and_d013_signed_numbers(tmp_path: Path) -> None:
    malicious_inv = Invoice(
        file='=HYPERLINK("http://evil.invalid","click").xml',
        template_code="1",
        series="C26TAA",
        number="1",
        issue_date=date(2026, 7, 15),
        currency="VND",
        fx_rate=Decimal("1"),
        seller=Party(name="=cmd|'/C calc'!A0", tax_code=make_synthetic_mst("1001")),
        buyer=Party(name="@SUM(1+1)*cmd|' /C calc'!A0"),
        total_before_tax=Decimal("-330000"),
        total_tax=Decimal("-33000"),
        total_payable=Decimal("-363000"),
        total_payable_words=to_words(-363000),
        signature=SignatureInfo(
            present_seller=True, structurally_valid=True, reference_uri_ok=True
        ),
        parse_issues=(
            build_finding(
                "A001",
                severity=Severity.ERROR,
                evidence={"actual": "-12500.50", "expected": "+1000"},
                source_ref="=cmd|'/C calc'!A0",
                message_vi='=HYPERLINK("http://evil","bad")',
                message_en="+1+1",
            ),
        ),
    )
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    result = audit_invoices([malicious_inv], config=cfg)

    written = write_audit_reports(result, tmp_path, formats=("xlsx", "csv"))

    # CSV must preserve pure signed numeric strings (-12500.50, +1000) and neutralize formulas
    csv_text = written["csv"].read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(csv_text)))
    a001_row = next(r for r in rows[1:] if r[1] == "A001")
    assert a001_row[2].startswith("'=")  # source_ref neutralized
    assert a001_row[3] == "-12500.50"  # pure signed negative preserved (D013)
    assert a001_row[4] == "+1000"  # pure signed positive preserved (D013)
    assert a001_row[5].startswith("'=")  # message_vi neutralized
    assert a001_row[6].startswith("'+")  # message_en neutralized

    # XLSX must also neutralize string formulas while keeping real negative numbers
    wb = openpyxl.load_workbook(written["xlsx"], data_only=False)
    ws_inv = wb["Hóa đơn"]
    assert str(ws_inv["A2"].value).startswith("'=")
    assert ws_inv["N2"].value == -363000
    assert ws_inv["N2"].data_type == "n"

    ws_find = wb["Chi tiết lỗi"]
    find_rows = list(ws_find.iter_rows(min_row=2, values_only=True))
    a001_xlsx = next(r for r in find_rows if r[1] == "A001")
    assert str(a001_xlsx[2]).startswith("'=")
    assert str(a001_xlsx[5]).startswith("'=")
    assert str(a001_xlsx[6]).startswith("'+")


@pytest.mark.unit
def test_empty_audit_result_and_invalid_format_handling(tmp_path: Path) -> None:
    empty_res = audit_invoices([], config=AuditConfig(reference_date=FIXED_REF_DATE))
    written = write_audit_reports(empty_res, tmp_path, formats=("xlsx", "json", "md", "csv"))
    wb = openpyxl.load_workbook(written["xlsx"], data_only=False)
    assert wb["Tổng quan"]["B6"].value == 0

    with pytest.raises(ConfigurationError):
        write_audit_reports(empty_res, tmp_path, formats=("pdf",))
