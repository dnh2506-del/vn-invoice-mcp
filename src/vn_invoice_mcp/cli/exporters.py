"""Deterministic 4-format exporters (`xlsx`, `json`, `md`, `csv`) for `vninv parse`."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from vn_invoice_mcp import __version__
from vn_invoice_mcp.cli.exit_codes import CliUsageError
from vn_invoice_mcp.cli.messages import Lang, msg
from vn_invoice_mcp.core.money import sanitize_spreadsheet_cell
from vn_invoice_mcp.einvoice.loader import LoadReport
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice
from vn_invoice_mcp.shadow.manifest import save_workbook_deterministic

SUPPORTED_FORMATS: tuple[str, ...] = ("xlsx", "json", "md", "csv")

PARSE_OUTPUT_FILENAMES: dict[str, str] = {
    "xlsx": "parsed_invoices.xlsx",
    "json": "parsed_invoices.json",
    "md": "parsed_invoices.md",
    "csv": "parsed_invoices.csv",
}

AUDIT_OUTPUT_FILENAMES: dict[str, str] = {
    "xlsx": "audit_report.xlsx",
    "json": "audit.json",
    "md": "audit.md",
    "csv": "audit.csv",
}

RECON_OUTPUT_FILENAMES: dict[str, str] = {
    "xlsx": "recon_report.xlsx",
    "json": "recon.json",
    "md": "recon.md",
    "csv": "recon.csv",
}

_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=13, color="1F4E78")
_MONEY_FMT_VND = "#,##0"
_MONEY_FMT_FX = "#,##0.00"


def parse_formats(raw: str, *, lang: Lang = "vi") -> tuple[str, ...]:
    """Validate comma-separated `--format` list and preserve deduplicated order."""
    tokens = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not tokens:
        raise CliUsageError(msg("err_empty_format", lang))
    seen: list[str] = []
    for token in tokens:
        if token not in SUPPORTED_FORMATS:
            raise CliUsageError(msg("err_invalid_format", lang, fmt=token))
        if token not in seen:
            seen.append(token)
    return tuple(seen)


def _dec_str(value: Decimal | None) -> str:
    if value is None:
        return ""
    if value == Decimal("0"):
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _excel_numeric(value: Decimal | None) -> int | Decimal | None:
    if value is None:
        return None
    if value == value.to_integral_value():
        return int(value)
    return value


def _rel_display_path(raw: str, base_dir: Path | None) -> str:
    if not raw or base_dir is None:
        return raw
    norm_raw = raw.replace("\\", "/")
    candidates = (
        base_dir.resolve().as_posix().rstrip("/") + "/",
        base_dir.as_posix().rstrip("/") + "/",
    )
    for prefix in candidates:
        if norm_raw.startswith(prefix):
            return norm_raw[len(prefix) :]
    return norm_raw


def _sorted_invoices(report: LoadReport) -> tuple[Invoice, ...]:
    return tuple(
        sorted(
            report.invoices,
            key=lambda inv: (inv.file, inv.normalized_identity_key, inv.content_hash),
        )
    )


def _sorted_findings(report: LoadReport) -> tuple[Finding, ...]:
    all_items: list[Finding] = list(report.findings)
    for inv in _sorted_invoices(report):
        all_items.extend(inv.parse_issues)
    all_items.sort(key=lambda f: (f.code, f.severity.value, f.source_ref, f.message_en))
    return tuple(all_items)


def _invoice_to_dict(inv: Invoice, *, base_dir: Path | None) -> dict[str, Any]:
    return {
        "file": _rel_display_path(inv.file, base_dir),
        "vendor_flavor": inv.vendor_flavor,
        "schema_version": inv.schema_version,
        "template_code": inv.template_code,
        "series": inv.series,
        "number": inv.number,
        "issue_date": inv.issue_date.isoformat() if inv.issue_date else None,
        "currency": inv.currency,
        "fx_rate": _dec_str(inv.fx_rate) if inv.fx_rate is not None else None,
        "seller_tax_code": inv.seller.tax_code,
        "seller_name": inv.seller.name,
        "buyer_tax_code": inv.buyer.tax_code,
        "buyer_name": inv.buyer.name,
        "line_count": len(inv.lines),
        "total_before_tax": (
            _dec_str(inv.total_before_tax) if inv.total_before_tax is not None else None
        ),
        "total_tax": _dec_str(inv.total_tax) if inv.total_tax is not None else None,
        "total_payable": _dec_str(inv.total_payable) if inv.total_payable is not None else None,
        "signature_format": inv.signature.signature_format.value,
        "signature_structurally_valid": inv.signature.structurally_valid,
        "signature_crypto_verified": inv.signature.crypto_verified,
        "parse_issues_count": len(inv.parse_issues),
        "content_hash": inv.content_hash,
    }


def _finding_to_dict(finding: Finding, *, base_dir: Path | None) -> dict[str, Any]:
    return {
        "code": finding.code,
        "severity": finding.severity.value,
        "source_ref": _rel_display_path(finding.source_ref, base_dir),
        "message_vi": finding.message_vi,
        "message_en": finding.message_en,
        "evidence": dict(sorted(finding.evidence.items())),
    }


def render_parse_json(report: LoadReport, *, base_dir: Path | None = None) -> str:
    """Render deterministic JSON for `LoadReport` (zero `float`)."""
    invoices = _sorted_invoices(report)
    findings = _sorted_findings(report)
    payload: dict[str, Any] = {
        "schema_version": "vninv-parse-v1",
        "tool_version": __version__,
        "summary": {
            "files_seen": report.files_seen,
            "xml_files": report.xml_files,
            "skipped_non_xml": report.skipped_non_xml,
            "invoices_parsed": len(invoices),
            "failed_files_count": len(report.failed_files),
            "findings_count": len(findings),
        },
        "failed_files": sorted(_rel_display_path(p, base_dir) for p in report.failed_files),
        "invoices": [_invoice_to_dict(inv, base_dir=base_dir) for inv in invoices],
        "findings": [_finding_to_dict(f, base_dir=base_dir) for f in findings],
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_parse_markdown(report: LoadReport, *, base_dir: Path | None = None) -> str:
    """Render deterministic Vietnamese Markdown summary of parsed invoices."""
    invoices = _sorted_invoices(report)
    findings = _sorted_findings(report)
    lines: list[str] = [
        "# Báo cáo đọc hóa đơn điện tử",
        "",
        f"- Phiên bản công cụ: `{__version__}`",
        "",
        "## Tổng quan",
        "",
        "| Chỉ tiêu | Giá trị |",
        "| --- | ---: |",
        f"| Tổng số file quét | {report.files_seen} |",
        f"| Số file XML | {report.xml_files} |",
        f"| File không phải XML bỏ qua | {report.skipped_non_xml} |",
        f"| Số hóa đơn đã đọc | {len(invoices)} |",
        f"| Số file lỗi | {len(report.failed_files)} |",
        f"| Tổng phát hiện đọc/phân tích | {len(findings)} |",
        "",
        "## Danh sách hóa đơn",
        "",
        "| File | Vendor | PBan | Ký hiệu | Số HĐ | Ngày | Tiền tệ | Tổng thanh toán | Lỗi đọc |",
        "| --- | --- | --- | --- | --- | --- | --- | ---: | ---: |",
    ]
    for inv in invoices:
        rel_file = _rel_display_path(inv.file, base_dir)
        lines.append(
            f"| {_md_escape(rel_file)} | {_md_escape(inv.vendor_flavor or '')} | "
            f"{_md_escape(inv.schema_version or '')} | {_md_escape(inv.series or '')} | "
            f"{_md_escape(inv.number or '')} | "
            f"{inv.issue_date.isoformat() if inv.issue_date else ''} | "
            f"{_md_escape(inv.currency or '')} | {_dec_str(inv.total_payable)} | "
            f"{len(inv.parse_issues)} |"
        )
    if findings:
        lines.extend(
            [
                "",
                "## Lỗi đọc và phân tích",
                "",
                "| Mức độ | Mã | Tham chiếu | Thông báo |",
                "| --- | --- | --- | --- |",
            ]
        )
        for f in findings:
            rel_ref = _rel_display_path(f.source_ref, base_dir)
            lines.append(
                f"| {f.severity.value} | {_md_escape(f.code)} | "
                f"{_md_escape(rel_ref)} | {_md_escape(f.message_vi)} |"
            )
    lines.append("")
    return "\n".join(lines)


def render_parse_csv(report: LoadReport, *, base_dir: Path | None = None) -> str:
    """Render deterministic CSV with `D013` formula-injection safety."""
    invoices = _sorted_invoices(report)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "file",
            "vendor_flavor",
            "schema_version",
            "template_code",
            "series",
            "number",
            "issue_date",
            "currency",
            "seller_tax_code",
            "seller_name",
            "buyer_tax_code",
            "buyer_name",
            "line_count",
            "total_before_tax",
            "total_tax",
            "total_payable",
            "signature_format",
            "parse_issues_count",
        ]
    )
    for inv in invoices:
        writer.writerow(
            [
                sanitize_spreadsheet_cell(_rel_display_path(inv.file, base_dir)),
                sanitize_spreadsheet_cell(inv.vendor_flavor or ""),
                sanitize_spreadsheet_cell(inv.schema_version or ""),
                sanitize_spreadsheet_cell(inv.template_code or ""),
                sanitize_spreadsheet_cell(inv.series or ""),
                sanitize_spreadsheet_cell(inv.number or ""),
                inv.issue_date.isoformat() if inv.issue_date else "",
                sanitize_spreadsheet_cell(inv.currency or ""),
                sanitize_spreadsheet_cell(inv.seller.tax_code or ""),
                sanitize_spreadsheet_cell(inv.seller.name or ""),
                sanitize_spreadsheet_cell(inv.buyer.tax_code or ""),
                sanitize_spreadsheet_cell(inv.buyer.name or ""),
                str(len(inv.lines)),
                sanitize_spreadsheet_cell(_dec_str(inv.total_before_tax), allow_signed_number=True),
                sanitize_spreadsheet_cell(_dec_str(inv.total_tax), allow_signed_number=True),
                sanitize_spreadsheet_cell(_dec_str(inv.total_payable), allow_signed_number=True),
                sanitize_spreadsheet_cell(inv.signature.signature_format.value),
                str(len(inv.parse_issues)),
            ]
        )
    return buf.getvalue()


def _style_header(ws: Worksheet, row_idx: int, col_count: int) -> None:
    for col_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.fill = _FILL_HEADER
        cell.font = _FONT_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center")


def _auto_fit(ws: Worksheet, max_width: int = 44) -> None:
    for col_idx in range(1, ws.max_column + 1):
        longest = 10
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            width = min(max_width, len(str(val)) + 4)
            if width > longest:
                longest = width
        ws.column_dimensions[get_column_letter(col_idx)].width = longest


def write_parse_xlsx(report: LoadReport, path: Path, *, base_dir: Path | None = None) -> Path:
    """Write deterministic 3-sheet Excel workbook for parsed invoices (zero `float`)."""
    invoices = _sorted_invoices(report)
    findings = _sorted_findings(report)

    wb = openpyxl.Workbook()
    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Tổng quan"
    ws_sum["A1"] = "Báo cáo đọc hóa đơn điện tử (vn-invoice-mcp)"
    ws_sum["A1"].font = _FONT_TITLE
    ws_sum["A2"] = "Phiên bản"
    ws_sum["B2"] = __version__
    summary_rows: tuple[tuple[str, int], ...] = (
        ("Tổng số file quét", report.files_seen),
        ("Số file XML", report.xml_files),
        ("File không phải XML bỏ qua", report.skipped_non_xml),
        ("Số hóa đơn đã đọc", len(invoices)),
        ("Số file lỗi", len(report.failed_files)),
        ("Tổng phát hiện đọc/phân tích", len(findings)),
    )
    ws_sum.cell(row=4, column=1, value="Chỉ tiêu")
    ws_sum.cell(row=4, column=2, value="Giá trị")
    _style_header(ws_sum, 4, 2)
    for idx, (label, val) in enumerate(summary_rows, start=5):
        ws_sum.cell(row=idx, column=1, value=label)
        ws_sum.cell(row=idx, column=2, value=val)
    _auto_fit(ws_sum)

    ws_inv = wb.create_sheet(title="Hóa đơn")
    inv_headers = (
        "File",
        "Vendor",
        "PBan",
        "Mẫu số",
        "Ký hiệu",
        "Số HĐ",
        "Ngày lập",
        "Tiền tệ",
        "MST bán",
        "Tên người bán",
        "MST mua",
        "Tên người mua",
        "Số dòng",
        "Trước thuế",
        "Tiền thuế",
        "Tổng thanh toán",
        "Chữ ký",
        "Số lỗi đọc",
    )
    ws_inv.append(list(inv_headers))
    _style_header(ws_inv, 1, len(inv_headers))
    for inv in invoices:
        is_vnd = (inv.currency or "VND").strip().upper() == "VND"
        money_fmt = _MONEY_FMT_VND if is_vnd else _MONEY_FMT_FX
        ws_inv.append(
            [
                sanitize_spreadsheet_cell(_rel_display_path(inv.file, base_dir)),
                sanitize_spreadsheet_cell(inv.vendor_flavor or ""),
                sanitize_spreadsheet_cell(inv.schema_version or ""),
                sanitize_spreadsheet_cell(inv.template_code or ""),
                sanitize_spreadsheet_cell(inv.series or ""),
                sanitize_spreadsheet_cell(inv.number or ""),
                inv.issue_date.isoformat() if inv.issue_date else "",
                sanitize_spreadsheet_cell(inv.currency or ""),
                sanitize_spreadsheet_cell(inv.seller.tax_code or ""),
                sanitize_spreadsheet_cell(inv.seller.name or ""),
                sanitize_spreadsheet_cell(inv.buyer.tax_code or ""),
                sanitize_spreadsheet_cell(inv.buyer.name or ""),
                len(inv.lines),
                _excel_numeric(inv.total_before_tax),
                _excel_numeric(inv.total_tax),
                _excel_numeric(inv.total_payable),
                sanitize_spreadsheet_cell(inv.signature.signature_format.value),
                len(inv.parse_issues),
            ]
        )
        r_idx = ws_inv.max_row
        for text_col in (4, 5, 6, 9, 11):
            ws_inv.cell(row=r_idx, column=text_col).number_format = "@"
        for amt_col in (14, 15, 16):
            cell = ws_inv.cell(row=r_idx, column=amt_col)
            if cell.value is not None:
                cell.number_format = money_fmt
    ws_inv.freeze_panes = "A2"
    ws_inv.auto_filter.ref = f"A1:{get_column_letter(len(inv_headers))}{max(ws_inv.max_row, 1)}"
    _auto_fit(ws_inv)

    ws_err = wb.create_sheet(title="Lỗi đọc")
    err_headers = ("Mức độ", "Mã", "Tham chiếu", "Thông báo (VI)", "Thông báo (EN)")
    ws_err.append(list(err_headers))
    _style_header(ws_err, 1, len(err_headers))
    for f in findings:
        ws_err.append(
            [
                sanitize_spreadsheet_cell(f.severity.value),
                sanitize_spreadsheet_cell(f.code),
                sanitize_spreadsheet_cell(_rel_display_path(f.source_ref, base_dir)),
                sanitize_spreadsheet_cell(f.message_vi),
                sanitize_spreadsheet_cell(f.message_en),
            ]
        )
    ws_err.freeze_panes = "A2"
    ws_err.auto_filter.ref = f"A1:{get_column_letter(len(err_headers))}{max(ws_err.max_row, 1)}"
    _auto_fit(ws_err)

    save_workbook_deterministic(wb, path)
    return path


def write_parse_reports(
    report: LoadReport,
    out_dir: Path,
    *,
    formats: Sequence[str],
    base_dir: Path | None = None,
) -> dict[str, Path]:
    """Write requested parse report formats into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for fmt in formats:
        target = out_dir / PARSE_OUTPUT_FILENAMES[fmt]
        if fmt == "xlsx":
            written["xlsx"] = write_parse_xlsx(report, target, base_dir=base_dir)
        elif fmt == "json":
            target.write_text(
                render_parse_json(report, base_dir=base_dir),
                encoding="utf-8",
                newline="\n",
            )
            written["json"] = target
        elif fmt == "md":
            target.write_text(
                render_parse_markdown(report, base_dir=base_dir),
                encoding="utf-8",
                newline="\n",
            )
            written["md"] = target
        elif fmt == "csv":
            target.write_text(
                render_parse_csv(report, base_dir=base_dir),
                encoding="utf-8-sig",
                newline="\n",
            )
            written["csv"] = target
    return written


__all__ = [
    "AUDIT_OUTPUT_FILENAMES",
    "PARSE_OUTPUT_FILENAMES",
    "RECON_OUTPUT_FILENAMES",
    "SUPPORTED_FORMATS",
    "parse_formats",
    "render_parse_csv",
    "render_parse_json",
    "render_parse_markdown",
    "write_parse_reports",
    "write_parse_xlsx",
]
