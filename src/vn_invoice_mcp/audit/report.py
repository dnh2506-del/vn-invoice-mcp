"""Deterministic 4-format audit report exporters (`xlsx`, `json`, `md`, `csv`).

All spreadsheet string cells pass through `sanitize_spreadsheet_cell()` to neutralize
formula injection (`=`, `+`, `-`, `@`, `\\t`, `\\r`) while preserving valid pure signed
numbers (`D013`). Numeric totals in Excel are written as `int` or `Decimal` (zero `float`).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from vn_invoice_mcp import __version__
from vn_invoice_mcp.audit.engine import AuditResult, InvoiceAuditEntry
from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.core.money import sanitize_spreadsheet_cell
from vn_invoice_mcp.models.finding import Finding

ReportFormat = Literal["xlsx", "json", "md", "csv"]
SUPPORTED_REPORT_FORMATS: frozenset[str] = frozenset({"xlsx", "json", "md", "csv"})

_FIXED_WORKBOOK_TS = datetime(2026, 1, 1, 0, 0, 0)

_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=13, color="1F4E78")
_FONT_SECTION = Font(bold=True, size=11, color="1F4E78")

_STATUS_STYLES: dict[str, tuple[PatternFill, Font]] = {
    "PASS": (
        PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid"),
        Font(bold=True, color="006100"),
    ),
    "INFO": (
        PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid"),
        Font(bold=True, color="1F4E78"),
    ),
    "WARN": (
        PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid"),
        Font(bold=True, color="9C5700"),
    ),
    "ERROR": (
        PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid"),
        Font(bold=True, color="9C0006"),
    ),
}

_MONEY_FMT_VND = "#,##0"
_MONEY_FMT_FX = "#,##0.00"


def _dec_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == Decimal("0"):
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _excel_numeric(value: Decimal | None) -> int | Decimal | None:
    """Convert Decimal to int (when integral) or Decimal for openpyxl without using float."""
    if value is None:
        return None
    if value == value.to_integral_value():
        return int(value)
    return value


def _display_path(raw: str, base_dir: Path | None) -> str:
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


def _finding_to_dict(finding: Finding, *, base_dir: Path | None) -> dict[str, Any]:
    return {
        "code": finding.code,
        "severity": finding.severity.value,
        "source_ref": _display_path(finding.source_ref, base_dir),
        "actual": finding.evidence.get("actual", ""),
        "expected": finding.evidence.get("expected", ""),
        "message_vi": finding.message_vi,
        "message_en": finding.message_en,
        "fix_hint_vi": finding.fix_hint_vi,
        "fix_hint_en": finding.fix_hint_en,
        "evidence": dict(sorted(finding.evidence.items())),
    }


def _entry_to_dict(entry: InvoiceAuditEntry, *, base_dir: Path | None) -> dict[str, Any]:
    inv = entry.invoice
    return {
        "file": _display_path(inv.file, base_dir),
        "vendor_flavor": inv.vendor_flavor,
        "schema_version": inv.schema_version,
        "template_code": inv.template_code,
        "series": inv.series,
        "number": inv.number,
        "issue_date": inv.issue_date.isoformat() if inv.issue_date else None,
        "currency": inv.currency,
        "fx_rate": _dec_str(inv.fx_rate),
        "seller_tax_code": inv.seller.tax_code,
        "seller_name": inv.seller.name,
        "buyer_tax_code": inv.buyer.tax_code,
        "buyer_name": inv.buyer.name,
        "total_before_tax": _dec_str(inv.total_before_tax),
        "total_tax": _dec_str(inv.total_tax),
        "total_discount": _dec_str(inv.total_discount),
        "total_payable": _dec_str(inv.total_payable),
        "is_replaced": entry.is_replaced,
        "status": entry.status,
        "error_count": entry.error_count,
        "warn_count": entry.warn_count,
        "info_count": entry.info_count,
        "content_hash": inv.content_hash,
        "findings": [_finding_to_dict(f, base_dir=base_dir) for f in entry.findings],
    }


def render_audit_json(
    result: AuditResult,
    *,
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> str:
    """Render deterministic, machine-readable JSON for `AuditResult` (no float)."""
    tol = result.config.tolerance
    payload: dict[str, Any] = {
        "tool_version": __version__,
        "generated_at": generated_at,
        "summary": {
            "total_invoices": result.summary.total_invoices,
            "clean_invoices": result.summary.clean_invoices,
            "invoices_with_errors": result.summary.invoices_with_errors,
            "invoices_with_warnings": result.summary.invoices_with_warnings,
            "replaced_invoices_count": result.summary.replaced_invoices_count,
            "failed_files_count": result.summary.failed_files_count,
            "error_count": result.summary.error_count,
            "warn_count": result.summary.warn_count,
            "info_count": result.summary.info_count,
            "by_code": result.summary.by_code,
            "by_vendor": result.summary.by_vendor,
            "by_schema_version": result.summary.by_schema_version,
            "total_before_tax_vnd": _dec_str(result.summary.total_before_tax_vnd),
            "total_tax_vnd": _dec_str(result.summary.total_tax_vnd),
            "total_payable_vnd": _dec_str(result.summary.total_payable_vnd),
        },
        "tolerance": {
            "line_amount_vnd": _dec_str(tol.line_amount_vnd),
            "sum_rounding_per_line_vnd": _dec_str(tol.sum_rounding_per_line_vnd),
            "tax_per_rate_vnd": _dec_str(tol.tax_per_rate_vnd),
            "total_payable_vnd": _dec_str(tol.total_payable_vnd),
            "strict_mode": tol.strict_mode,
            "fx_decimals": tol.fx_decimals,
        },
        "replaced_keys": ["|".join(key) for key in result.replaced_keys],
        "failed_files": [_display_path(f, base_dir) for f in result.failed_files],
        "entries": [_entry_to_dict(e, base_dir=base_dir) for e in result.entries],
        "findings": [_finding_to_dict(f, base_dir=base_dir) for f in result.findings],
    }
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_audit_markdown(
    result: AuditResult,
    *,
    lang: Literal["vi", "en"] = "vi",
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> str:
    """Render a deterministic Markdown audit summary and findings report (`vi` or `en`)."""
    s = result.summary
    tol = result.config.tolerance
    lines: list[str] = []

    if lang == "vi":
        lines.append("# Báo cáo kiểm toán hóa đơn điện tử")
        lines.append("")
        if generated_at:
            lines.append(f"- Thời điểm tạo: `{generated_at}`")
        lines.append(f"- Phiên bản công cụ: `{__version__}`")
        lines.append("")
        lines.append("## Tổng quan")
        lines.append("")
        lines.append("| Chỉ tiêu | Giá trị |")
        lines.append("| --- | ---: |")
        lines.append(f"| Tổng số hóa đơn | {s.total_invoices} |")
        lines.append(f"| Hóa đơn sạch (PASS) | {s.clean_invoices} |")
        lines.append(f"| Hóa đơn có lỗi (ERROR) | {s.invoices_with_errors} |")
        lines.append(f"| Hóa đơn có cảnh báo (WARN) | {s.invoices_with_warnings} |")
        lines.append(f"| Hóa đơn gốc bị thay thế | {s.replaced_invoices_count} |")
        lines.append(f"| File không đọc được | {s.failed_files_count} |")
        lines.append(f"| Tổng lỗi ERROR | {s.error_count} |")
        lines.append(f"| Tổng cảnh báo WARN | {s.warn_count} |")
        lines.append(f"| Tổng thông tin INFO | {s.info_count} |")
        lines.append(f"| Tổng trước thuế (VND, hiệu lực) | {_dec_str(s.total_before_tax_vnd)} |")
        lines.append(f"| Tổng thuế GTGT (VND, hiệu lực) | {_dec_str(s.total_tax_vnd)} |")
        lines.append(f"| Tổng thanh toán (VND, hiệu lực) | {_dec_str(s.total_payable_vnd)} |")
    else:
        lines.append("# E-Invoice Audit Report")
        lines.append("")
        if generated_at:
            lines.append(f"- Generated at: `{generated_at}`")
        lines.append(f"- Tool version: `{__version__}`")
        lines.append("")
        lines.append("## Summary")
        lines.append("")
        lines.append("| Metric | Value |")
        lines.append("| --- | ---: |")
        lines.append(f"| Total invoices | {s.total_invoices} |")
        lines.append(f"| Clean invoices (PASS) | {s.clean_invoices} |")
        lines.append(f"| Invoices with ERROR | {s.invoices_with_errors} |")
        lines.append(f"| Invoices with WARN | {s.invoices_with_warnings} |")
        lines.append(f"| Replaced root invoices | {s.replaced_invoices_count} |")
        lines.append(f"| Failed files | {s.failed_files_count} |")
        lines.append(f"| ERROR findings | {s.error_count} |")
        lines.append(f"| WARN findings | {s.warn_count} |")
        lines.append(f"| INFO findings | {s.info_count} |")
        lines.append(f"| Active total before tax (VND) | {_dec_str(s.total_before_tax_vnd)} |")
        lines.append(f"| Active total VAT (VND) | {_dec_str(s.total_tax_vnd)} |")
        lines.append(f"| Active total payable (VND) | {_dec_str(s.total_payable_vnd)} |")

    lines.append("")
    lines.append("## Dung sai áp dụng" if lang == "vi" else "## Configured Tolerances")
    lines.append("")
    lines.append("| Parameter | Value |")
    lines.append("| --- | ---: |")
    lines.append(f"| line_amount_vnd | {_dec_str(tol.line_amount_vnd)} |")
    lines.append(f"| sum_rounding_per_line_vnd | {_dec_str(tol.sum_rounding_per_line_vnd)} |")
    lines.append(f"| tax_per_rate_vnd | {_dec_str(tol.tax_per_rate_vnd)} |")
    lines.append(f"| total_payable_vnd | {_dec_str(tol.total_payable_vnd)} |")
    lines.append(f"| strict_mode | {tol.strict_mode} |")
    lines.append(f"| fx_decimals | {tol.fx_decimals} |")

    if s.by_code:
        lines.append("")
        lines.append("## Thống kê theo mã" if lang == "vi" else "## Findings by Code")
        lines.append("")
        lines.append("| Code | Count |")
        lines.append("| --- | ---: |")
        for code, count in s.by_code.items():
            lines.append(f"| {code} | {count} |")

    if s.by_vendor:
        lines.append("")
        lines.append("## Thống kê theo nhà cung cấp" if lang == "vi" else "## Invoices by Vendor")
        lines.append("")
        lines.append("| Vendor | Count |")
        lines.append("| --- | ---: |")
        for vendor, count in s.by_vendor.items():
            lines.append(f"| {_md_escape(vendor)} | {count} |")

    lines.append("")
    lines.append("## Chi tiết phát hiện" if lang == "vi" else "## Findings Detail")
    lines.append("")
    if not result.findings:
        lines.append("Không có phát hiện nào." if lang == "vi" else "No findings recorded.")
    else:
        lines.append("| Severity | Code | Source Ref | Actual | Expected | Message | Fix Hint |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for f in result.findings:
            msg = f.message_vi if lang == "vi" else f.message_en
            hint = f.fix_hint_vi if lang == "vi" else f.fix_hint_en
            ref = _display_path(f.source_ref, base_dir)
            actual = f.evidence.get("actual", "")
            expected = f.evidence.get("expected", "")
            lines.append(
                f"| {f.severity.value} | {f.code} | {_md_escape(ref)} | "
                f"{_md_escape(actual)} | {_md_escape(expected)} | "
                f"{_md_escape(msg)} | {_md_escape(hint)} |"
            )

    if result.failed_files:
        lines.append("")
        lines.append("## File không đọc được" if lang == "vi" else "## Failed Files")
        lines.append("")
        for failed in result.failed_files:
            lines.append(f"- `{_display_path(failed, base_dir)}`")

    lines.append("")
    return "\n".join(lines)


def render_audit_csv(
    result: AuditResult,
    *,
    base_dir: Path | None = None,
) -> str:
    """Render deterministic CSV of audit findings with `D013` formula-injection protection."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "severity",
            "code",
            "source_ref",
            "actual",
            "expected",
            "message_vi",
            "message_en",
            "fix_hint_vi",
            "fix_hint_en",
            "evidence_json",
        ]
    )
    for finding in result.findings:
        evidence_json = json.dumps(
            dict(sorted(finding.evidence.items())), ensure_ascii=False, sort_keys=True
        )
        writer.writerow(
            [
                sanitize_spreadsheet_cell(finding.severity.value),
                sanitize_spreadsheet_cell(finding.code),
                sanitize_spreadsheet_cell(_display_path(finding.source_ref, base_dir)),
                sanitize_spreadsheet_cell(
                    finding.evidence.get("actual", ""), allow_signed_number=True
                ),
                sanitize_spreadsheet_cell(
                    finding.evidence.get("expected", ""), allow_signed_number=True
                ),
                sanitize_spreadsheet_cell(finding.message_vi),
                sanitize_spreadsheet_cell(finding.message_en),
                sanitize_spreadsheet_cell(finding.fix_hint_vi),
                sanitize_spreadsheet_cell(finding.fix_hint_en),
                sanitize_spreadsheet_cell(evidence_json),
            ]
        )
    return buf.getvalue()


def _safe_str(value: str | None, *, allow_signed_number: bool = False) -> str:
    if not value:
        return ""
    return sanitize_spreadsheet_cell(value, allow_signed_number=allow_signed_number)


def _style_header_row(ws: Worksheet, row_idx: int, col_count: int) -> None:
    for col_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.fill = _FILL_HEADER
        cell.font = _FONT_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _auto_fit_columns(ws: Worksheet, *, min_width: int = 10, max_width: int = 48) -> None:
    for col_idx in range(1, ws.max_column + 1):
        longest = min_width
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            text = str(val)
            if text.startswith("="):
                continue
            longest = max(longest, min(len(text) + 3, max_width))
        ws.column_dimensions[get_column_letter(col_idx)].width = longest


def _build_invoices_sheet(
    ws: Worksheet,
    result: AuditResult,
    *,
    base_dir: Path | None,
) -> None:
    headers = [
        "File",
        "Nhà cung cấp",
        "PBan",
        "KHMSHDon",
        "KHHDon",
        "SHDon",
        "NLap",
        "DVTTe",
        "TGia",
        "MST Bán",
        "MST Mua",
        "Trước thuế",
        "Tiền thuế",
        "Tổng thanh toán",
        "Bị thay thế",
        "Trạng thái",
        "ERROR",
        "WARN",
        "INFO",
    ]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    for entry in result.entries:
        inv = entry.invoice
        is_vnd = (inv.currency or "VND").strip().upper() == "VND"
        num_fmt = _MONEY_FMT_VND if is_vnd else _MONEY_FMT_FX
        row_values: list[Any] = [
            _safe_str(_display_path(inv.file, base_dir)),
            _safe_str(inv.vendor_flavor or "unknown"),
            _safe_str(inv.schema_version),
            _safe_str(inv.template_code),
            _safe_str(inv.series),
            _safe_str(inv.number),
            inv.issue_date.isoformat() if inv.issue_date else "",
            _safe_str(inv.currency or "VND"),
            _excel_numeric(inv.fx_rate),
            _safe_str(inv.seller.tax_code),
            _safe_str(inv.buyer.tax_code),
            _excel_numeric(inv.total_before_tax),
            _excel_numeric(inv.total_tax),
            _excel_numeric(inv.total_payable),
            "YES" if entry.is_replaced else "NO",
            entry.status,
            entry.error_count,
            entry.warn_count,
            entry.info_count,
        ]
        ws.append(row_values)
        row_idx = ws.max_row
        for money_col in (12, 13, 14):
            cell = ws.cell(row=row_idx, column=money_col)
            if cell.value is not None:
                cell.number_format = num_fmt
        status_cell = ws.cell(row=row_idx, column=16)
        fill, font = _STATUS_STYLES[entry.status]
        status_cell.fill = fill
        status_cell.font = font
        status_cell.alignment = Alignment(horizontal="center")

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
    _auto_fit_columns(ws)


def _build_findings_sheet(
    ws: Worksheet,
    result: AuditResult,
    *,
    base_dir: Path | None,
) -> None:
    headers = [
        "Mức độ",
        "Mã",
        "Tham chiếu nguồn",
        "Giá trị thực tế",
        "Giá trị kỳ vọng",
        "Thông báo (VI)",
        "Thông báo (EN)",
        "Gợi ý sửa (VI)",
        "Gợi ý sửa (EN)",
        "Bằng chứng (JSON)",
    ]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    for finding in result.findings:
        evidence_json = json.dumps(
            dict(sorted(finding.evidence.items())), ensure_ascii=False, sort_keys=True
        )
        ws.append(
            [
                _safe_str(finding.severity.value),
                _safe_str(finding.code),
                _safe_str(_display_path(finding.source_ref, base_dir)),
                _safe_str(finding.evidence.get("actual", ""), allow_signed_number=True),
                _safe_str(finding.evidence.get("expected", ""), allow_signed_number=True),
                _safe_str(finding.message_vi),
                _safe_str(finding.message_en),
                _safe_str(finding.fix_hint_vi),
                _safe_str(finding.fix_hint_en),
                _safe_str(evidence_json),
            ]
        )
        row_idx = ws.max_row
        sev_cell = ws.cell(row=row_idx, column=1)
        fill, font = _STATUS_STYLES[finding.severity.value]
        sev_cell.fill = fill
        sev_cell.font = font
        sev_cell.alignment = Alignment(horizontal="center")

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
    _auto_fit_columns(ws)


def _build_lines_sheet(
    ws: Worksheet,
    result: AuditResult,
    *,
    base_dir: Path | None,
) -> None:
    headers = [
        "File",
        "SHDon",
        "STT",
        "TChat",
        "Mã hàng",
        "Tên hàng hóa, dịch vụ",
        "ĐVT",
        "Số lượng",
        "Đơn giá",
        "Thành tiền",
        "Thuế suất",
        "XPath",
    ]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    for entry in result.entries:
        inv = entry.invoice
        is_vnd = (inv.currency or "VND").strip().upper() == "VND"
        num_fmt = _MONEY_FMT_VND if is_vnd else _MONEY_FMT_FX
        file_label = _safe_str(_display_path(inv.file, base_dir))
        for idx, line in enumerate(inv.lines, start=1):
            ws.append(
                [
                    file_label,
                    _safe_str(inv.number),
                    line.line_no if line.line_no is not None else idx,
                    _safe_str(line.nature.value),
                    _safe_str(line.code),
                    _safe_str(line.description),
                    _safe_str(line.unit),
                    _excel_numeric(line.quantity),
                    _excel_numeric(line.unit_price),
                    _excel_numeric(line.amount),
                    _safe_str(line.tax_rate_raw),
                    _safe_str(line.source_path),
                ]
            )
            row_idx = ws.max_row
            for col in (9, 10):
                cell = ws.cell(row=row_idx, column=col)
                if cell.value is not None:
                    cell.number_format = num_fmt

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
    _auto_fit_columns(ws)


def _build_failed_sheet(
    ws: Worksheet,
    result: AuditResult,
    *,
    base_dir: Path | None,
) -> None:
    headers = ["File", "Mã lỗi", "Mức độ", "Thông báo (VI)", "Thông báo (EN)"]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    load_by_ref: dict[str, list[Finding]] = {}
    for finding in result.load_findings:
        load_by_ref.setdefault(finding.source_ref, []).append(finding)

    for failed in result.failed_files:
        items = load_by_ref.get(failed, [])
        if not items:
            ws.append([_safe_str(_display_path(failed, base_dir)), "", "", "", ""])
            continue
        for item in items:
            ws.append(
                [
                    _safe_str(_display_path(failed, base_dir)),
                    _safe_str(item.code),
                    _safe_str(item.severity.value),
                    _safe_str(item.message_vi),
                    _safe_str(item.message_en),
                ]
            )

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
    _auto_fit_columns(ws)


def _build_summary_sheet(
    ws: Worksheet,
    result: AuditResult,
    *,
    generated_at: str | None,
) -> None:
    ws["A1"] = "Báo cáo kiểm toán hóa đơn điện tử (vn-invoice-mcp)"
    ws["A1"].font = _FONT_TITLE
    ws["A2"] = "Phiên bản"
    ws["B2"] = __version__
    if generated_at:
        ws["A3"] = "Thời điểm tạo"
        ws["B3"] = _safe_str(generated_at)

    n_inv = len(result.entries)
    n_find = len(result.findings)
    inv_end = 1 + n_inv
    find_end = 1 + n_find

    ws["A5"] = "Chỉ tiêu tổng hợp"
    ws["B5"] = "Giá trị (công thức sống)"
    _style_header_row(ws, 5, 2)

    kpi_rows: list[tuple[str, Any, str | None]] = [
        (
            "Tổng số hóa đơn",
            f"=COUNTA('Hóa đơn'!A2:A{inv_end})" if n_inv > 0 else 0,
            "#,##0",
        ),
        (
            "Hóa đơn sạch (PASS)",
            f"=COUNTIF('Hóa đơn'!P2:P{inv_end},\"PASS\")" if n_inv > 0 else 0,
            "#,##0",
        ),
        (
            "Hóa đơn có lỗi (ERROR)",
            f"=COUNTIF('Hóa đơn'!P2:P{inv_end},\"ERROR\")" if n_inv > 0 else 0,
            "#,##0",
        ),
        (
            "Hóa đơn có cảnh báo (WARN)",
            f"=COUNTIF('Hóa đơn'!P2:P{inv_end},\"WARN\")" if n_inv > 0 else 0,
            "#,##0",
        ),
        (
            "Hóa đơn gốc bị thay thế",
            f"=COUNTIF('Hóa đơn'!O2:O{inv_end},\"YES\")" if n_inv > 0 else 0,
            "#,##0",
        ),
        (
            "File không đọc được",
            len(result.failed_files),
            "#,##0",
        ),
        (
            "Tổng lỗi ERROR (findings)",
            f"=COUNTIF('Chi tiết lỗi'!A2:A{find_end},\"ERROR\")" if n_find > 0 else 0,
            "#,##0",
        ),
        (
            "Tổng cảnh báo WARN (findings)",
            f"=COUNTIF('Chi tiết lỗi'!A2:A{find_end},\"WARN\")" if n_find > 0 else 0,
            "#,##0",
        ),
        (
            "Tổng thông tin INFO (findings)",
            f"=COUNTIF('Chi tiết lỗi'!A2:A{find_end},\"INFO\")" if n_find > 0 else 0,
            "#,##0",
        ),
        (
            "Tổng trước thuế VND (hiệu lực)",
            (
                f"=SUMIFS('Hóa đơn'!L2:L{inv_end},"
                f"'Hóa đơn'!H2:H{inv_end},\"VND\",'Hóa đơn'!O2:O{inv_end},\"NO\")"
                if n_inv > 0
                else 0
            ),
            _MONEY_FMT_VND,
        ),
        (
            "Tổng thuế GTGT VND (hiệu lực)",
            (
                f"=SUMIFS('Hóa đơn'!M2:M{inv_end},"
                f"'Hóa đơn'!H2:H{inv_end},\"VND\",'Hóa đơn'!O2:O{inv_end},\"NO\")"
                if n_inv > 0
                else 0
            ),
            _MONEY_FMT_VND,
        ),
        (
            "Tổng thanh toán VND (hiệu lực)",
            (
                f"=SUMIFS('Hóa đơn'!N2:N{inv_end},"
                f"'Hóa đơn'!H2:H{inv_end},\"VND\",'Hóa đơn'!O2:O{inv_end},\"NO\")"
                if n_inv > 0
                else 0
            ),
            _MONEY_FMT_VND,
        ),
    ]
    for offset, (label, formula_or_val, num_fmt) in enumerate(kpi_rows, start=6):
        ws.cell(row=offset, column=1, value=label)
        val_cell = ws.cell(row=offset, column=2, value=formula_or_val)
        if num_fmt is not None:
            val_cell.number_format = num_fmt

    tol = result.config.tolerance
    tol_start = 6 + len(kpi_rows) + 1
    ws.cell(row=tol_start, column=1, value="Cấu hình dung sai").font = _FONT_SECTION
    ws.cell(row=tol_start + 1, column=1, value="Tham số")
    ws.cell(row=tol_start + 1, column=2, value="Giá trị")
    _style_header_row(ws, tol_start + 1, 2)
    tol_rows: list[tuple[str, Any]] = [
        ("line_amount_vnd", _excel_numeric(tol.line_amount_vnd)),
        ("sum_rounding_per_line_vnd", _excel_numeric(tol.sum_rounding_per_line_vnd)),
        ("tax_per_rate_vnd", _excel_numeric(tol.tax_per_rate_vnd)),
        ("total_payable_vnd", _excel_numeric(tol.total_payable_vnd)),
        ("strict_mode", str(tol.strict_mode)),
        ("fx_decimals", tol.fx_decimals),
    ]
    for idx, (param, val) in enumerate(tol_rows, start=tol_start + 2):
        ws.cell(row=idx, column=1, value=param)
        ws.cell(row=idx, column=2, value=val)

    code_start = tol_start + 2 + len(tol_rows) + 1
    ws.cell(row=code_start, column=1, value="Thống kê theo mã").font = _FONT_SECTION
    ws.cell(row=code_start + 1, column=1, value="Mã")
    ws.cell(row=code_start + 1, column=2, value="Số lượng")
    _style_header_row(ws, code_start + 1, 2)
    for idx, code in enumerate(result.summary.by_code, start=code_start + 2):
        ws.cell(row=idx, column=1, value=_safe_str(code))
        formula = (
            f"=COUNTIF('Chi tiết lỗi'!B2:B{find_end}, A{idx})"
            if n_find > 0
            else result.summary.by_code[code]
        )
        ws.cell(row=idx, column=2, value=formula)

    vendor_start = code_start + 2 + max(len(result.summary.by_code), 1) + 1
    ws.cell(row=vendor_start, column=1, value="Thống kê theo nhà cung cấp").font = _FONT_SECTION
    ws.cell(row=vendor_start + 1, column=1, value="Nhà cung cấp")
    ws.cell(row=vendor_start + 1, column=2, value="Số hóa đơn")
    _style_header_row(ws, vendor_start + 1, 2)
    for idx, (vendor, count) in enumerate(result.summary.by_vendor.items(), start=vendor_start + 2):
        ws.cell(row=idx, column=1, value=_safe_str(vendor))
        ws.cell(row=idx, column=2, value=count)

    ws.freeze_panes = "A2"
    _auto_fit_columns(ws)


def build_audit_workbook(
    result: AuditResult,
    *,
    include_lines: bool = False,
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> openpyxl.Workbook:
    """Build an `openpyxl.Workbook` for `AuditResult` with live Excel summary formulas."""
    wb = openpyxl.Workbook()
    wb.properties.created = _FIXED_WORKBOOK_TS
    wb.properties.modified = _FIXED_WORKBOOK_TS

    summary_ws = wb.active
    assert summary_ws is not None
    summary_ws.title = "Tổng quan"

    invoices_ws = wb.create_sheet(title="Hóa đơn")
    findings_ws = wb.create_sheet(title="Chi tiết lỗi")
    if include_lines:
        lines_ws = wb.create_sheet(title="Dòng hàng")
        _build_lines_sheet(lines_ws, result, base_dir=base_dir)
    failed_ws = wb.create_sheet(title="File không đọc được")

    _build_summary_sheet(summary_ws, result, generated_at=generated_at)
    _build_invoices_sheet(invoices_ws, result, base_dir=base_dir)
    _build_findings_sheet(findings_ws, result, base_dir=base_dir)
    _build_failed_sheet(failed_ws, result, base_dir=base_dir)

    return wb


def write_audit_json(
    result: AuditResult,
    path: Path,
    *,
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> Path:
    """Write deterministic JSON audit report to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_audit_json(result, base_dir=base_dir, generated_at=generated_at),
        encoding="utf-8",
    )
    return path


def write_audit_markdown(
    result: AuditResult,
    path: Path,
    *,
    lang: Literal["vi", "en"] = "vi",
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> Path:
    """Write deterministic Markdown audit report to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_audit_markdown(result, lang=lang, base_dir=base_dir, generated_at=generated_at),
        encoding="utf-8",
    )
    return path


def write_audit_csv(
    result: AuditResult,
    path: Path,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Write UTF-8-with-BOM (`utf-8-sig`) CSV audit findings report to `path` (`D013`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_audit_csv(result, base_dir=base_dir), encoding="utf-8-sig")
    return path


def write_audit_xlsx(
    result: AuditResult,
    path: Path,
    *,
    include_lines: bool = False,
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> Path:
    """Write Excel `.xlsx` audit workbook with live formulas and color formatting to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = build_audit_workbook(
        result,
        include_lines=include_lines,
        base_dir=base_dir,
        generated_at=generated_at,
    )
    wb.save(path)
    return path


def write_audit_reports(
    result: AuditResult,
    out_dir: str | Path,
    *,
    formats: Iterable[str] = ("xlsx", "json", "md", "csv"),
    lang: Literal["vi", "en"] = "vi",
    include_lines: bool = False,
    base_dir: Path | None = None,
    generated_at: str | None = None,
) -> dict[str, Path]:
    """Write requested audit report formats into `out_dir` and return `{format: Path}`."""
    target_dir = Path(out_dir)
    requested: Sequence[str] = tuple(fmt.strip().lower() for fmt in formats)
    for fmt in requested:
        if fmt not in SUPPORTED_REPORT_FORMATS:
            raise ConfigurationError(f"Unsupported audit report format: {fmt}")

    written: dict[str, Path] = {}
    for fmt in requested:
        if fmt == "xlsx":
            written["xlsx"] = write_audit_xlsx(
                result,
                target_dir / "audit_report.xlsx",
                include_lines=include_lines,
                base_dir=base_dir,
                generated_at=generated_at,
            )
        elif fmt == "json":
            written["json"] = write_audit_json(
                result,
                target_dir / "audit.json",
                base_dir=base_dir,
                generated_at=generated_at,
            )
        elif fmt == "md":
            written["md"] = write_audit_markdown(
                result,
                target_dir / "audit.md",
                lang=lang,
                base_dir=base_dir,
                generated_at=generated_at,
            )
        elif fmt == "csv":
            written["csv"] = write_audit_csv(
                result,
                target_dir / "audit.csv",
                base_dir=base_dir,
            )
    return written


__all__ = [
    "SUPPORTED_REPORT_FORMATS",
    "ReportFormat",
    "build_audit_workbook",
    "render_audit_csv",
    "render_audit_json",
    "render_audit_markdown",
    "write_audit_csv",
    "write_audit_json",
    "write_audit_markdown",
    "write_audit_reports",
    "write_audit_xlsx",
]
