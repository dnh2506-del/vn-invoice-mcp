"""Deterministic 4-format 3-way reconciliation reports (xlsx, csv, json, md).

Key invariants:
- Zero Python ``float`` literals or names.
- All Excel sheet references in formulas use single quotes (e.g. ``'Xanh'!``, ``'Đỏ'!``,
  ``'Phí ngân hàng'!``, ``'Ngược chiều & Lãi'!``).
- Every text cell passes through ``shorten_report_paths()`` and ``sanitize_spreadsheet_cell()``.
- CSV uses ``utf-8-sig`` (UTF-8 with BOM) for seamless Excel Vietnamese display.
"""

from __future__ import annotations

import csv
import io
import json
import unicodedata
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from vn_invoice_mcp.bank.three_way import (
    BankSideItem,
    ThreeWayMatch,
    ThreeWayResult,
    ThreeWayStatus,
)
from vn_invoice_mcp.core.money import sanitize_spreadsheet_cell
from vn_invoice_mcp.recon.report_xlsx import _shorten_json_tree, shorten_report_paths
from vn_invoice_mcp.shadow.manifest import save_workbook_deterministic

ThreeWayReportFormat = Literal["xlsx", "json", "md", "csv"]
SUPPORTED_3WAY_FORMATS: frozenset[str] = frozenset({"xlsx", "json", "md", "csv"})

THREE_WAY_OUTPUT_FILENAMES: dict[str, str] = {
    "xlsx": "three_way_report.xlsx",
    "json": "three_way_report.json",
    "md": "three_way_report.md",
    "csv": "three_way_report.csv",
}

_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=13, color="1F4E78")
_FONT_BOLD = Font(bold=True)
_MONEY_FMT = "#,##0"

_STATUS_FILLS: dict[ThreeWayStatus, PatternFill] = {
    ThreeWayStatus.GREEN: PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid"),
    ThreeWayStatus.YELLOW: PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid"),
    ThreeWayStatus.RED: PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid"),
}

_MATCH_HEADERS: tuple[str, ...] = (
    "Mã đối soát",
    "Trạng thái",
    "Nhóm",
    "Mã lý do",
    "Số HĐ",
    "Đối tác",
    "Tiền phải trả (VND)",
    "Tiền sao kê (VND)",
    "Chênh lệch (VND)",
    "Lệch ngày",
    "Mã tham chiếu NH",
    "Nội dung sao kê",
    "Giải thích",
)

_SIDE_HEADERS: tuple[str, ...] = (
    "Mã GD",
    "Ngày GD",
    "Chiều",
    "Phân loại",
    "Số tiền (VND)",
    "Mã tham chiếu",
    "Nội dung",
    "Tham chiếu nguồn",
)


def _q(sheet_name: str) -> str:
    return "'" + sheet_name.replace("'", "''") + "'"


def _safe_text(raw: str | None) -> str:
    if not raw:
        return ""
    return sanitize_spreadsheet_cell(shorten_report_paths(raw))


def _excel_num(val: Decimal) -> int | Decimal:
    return int(val) if val == val.to_integral_value() else val


def _style_header_row(ws: Worksheet, headers: Sequence[str], row_idx: int = 1) -> None:
    for c_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=row_idx, column=c_idx, value=text)
        cell.fill = _FILL_HEADER
        cell.font = _FONT_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _autosize(ws: Worksheet, col_count: int) -> None:
    for c_idx in range(1, col_count + 1):
        letter = get_column_letter(c_idx)
        max_len = 12
        for r_idx in range(1, min(ws.max_row + 1, 200)):
            val = ws.cell(row=r_idx, column=c_idx).value
            if val is not None:
                text = str(val)
                if text.startswith("="):
                    continue
                max_len = max(max_len, min(len(text) + 4, 48))
        ws.column_dimensions[letter].width = max_len


def _write_match_sheet(
    ws: Worksheet,
    items: Sequence[ThreeWayMatch],
    status: ThreeWayStatus,
) -> None:
    _style_header_row(ws, _MATCH_HEADERS)
    fill = _STATUS_FILLS[status]
    for r_idx, m in enumerate(items, start=2):
        row_vals: list[object] = [
            m.match_id,
            m.status.value,
            m.group_label,
            m.reason_code.value,
            _safe_text(", ".join(m.invoice_nos)),
            _safe_text(m.counterparty_name),
            _excel_num(m.expected_amount_vnd),
            _excel_num(m.paid_amount_vnd),
            _excel_num(m.diff_vnd),
            m.date_diff_days if m.date_diff_days is not None else "",
            _safe_text(", ".join(m.tx_refs)),
            _safe_text(m.memo),
            _safe_text(m.reason_detail),
        ]
        for c_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            if c_idx == 2:
                cell.fill = fill
            if c_idx in (7, 8, 9):
                cell.number_format = _MONEY_FMT
    if items:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(_MATCH_HEADERS))}{len(items) + 1}"
    ws.freeze_panes = "A2"
    _autosize(ws, len(_MATCH_HEADERS))


def _write_side_sheet(ws: Worksheet, items: Sequence[BankSideItem]) -> None:
    _style_header_row(ws, _SIDE_HEADERS)
    for r_idx, item in enumerate(items, start=2):
        row_vals: list[object] = [
            item.tx_id,
            item.tx_date.isoformat(),
            item.direction.value,
            item.kind,
            _excel_num(item.amount_vnd),
            _safe_text(item.tx_ref),
            _safe_text(item.memo),
            _safe_text(item.source_ref),
        ]
        for c_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            if c_idx == 5:
                cell.number_format = _MONEY_FMT
    if items:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(_SIDE_HEADERS))}{len(items) + 1}"
    ws.freeze_panes = "A2"
    _autosize(ws, len(_SIDE_HEADERS))


def _write_xlsx(result: ThreeWayResult, path: Path, *, created_at: str) -> None:
    wb = openpyxl.Workbook()
    wb.calculation.fullCalcOnLoad = True

    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Tổng hợp"
    ws_green = wb.create_sheet("Xanh")
    ws_yellow = wb.create_sheet("Vàng")
    ws_red = wb.create_sheet("Đỏ")
    ws_fees = wb.create_sheet("Phí ngân hàng")
    ws_opp = wb.create_sheet("Ngược chiều & Lãi")
    ws_log = wb.create_sheet("Nhật ký")

    greens = [m for m in result.matches if m.status == ThreeWayStatus.GREEN]
    yellows = [m for m in result.matches if m.status == ThreeWayStatus.YELLOW]
    reds = [m for m in result.matches if m.status == ThreeWayStatus.RED]

    _write_match_sheet(ws_green, greens, ThreeWayStatus.GREEN)
    _write_match_sheet(ws_yellow, yellows, ThreeWayStatus.YELLOW)
    _write_match_sheet(ws_red, reds, ThreeWayStatus.RED)
    _write_side_sheet(ws_fees, result.bank_fees)
    _write_side_sheet(ws_opp, result.opposite_flows)

    # Summary sheet with live cross-sheet formulas (single-quoted sheet names).
    ws_sum["A1"] = "BÁO CÁO ĐỐI SOÁT 3 CHIỀU (XML - CÔNG NỢ - NGÂN HÀNG)"
    ws_sum["A1"].font = _FONT_TITLE
    ws_sum["A2"] = "Ngày tạo"
    ws_sum["B2"] = _safe_text(created_at)
    ws_sum["A3"] = "SHA-256 đầu vào"
    ws_sum["B3"] = result.input_hash
    ws_sum["A4"] = "Chiều dòng tiền (flow_mode)"
    ws_sum["B4"] = f"{result.summary.flow_mode.value} -> {result.summary.resolved_direction.value}"

    _style_header_row(
        ws_sum, ("Chỉ tiêu", "Số lượng", "Tiền phải trả (VND)", "Tiền sao kê (VND)"), 6
    )
    g_q, y_q, r_q = _q("Xanh"), _q("Vàng"), _q("Đỏ")
    f_q, o_q = _q("Phí ngân hàng"), _q("Ngược chiều & Lãi")
    summary_rows = [
        (
            "Xanh (Khớp 3 chiều)",
            f"=COUNTA({g_q}!A2:A100000)",
            f"=SUM({g_q}!G2:G100000)",
            f"=SUM({g_q}!H2:H100000)",
        ),
        (
            "Vàng (Cần kiểm tra)",
            f"=COUNTA({y_q}!A2:A100000)",
            f"=SUM({y_q}!G2:G100000)",
            f"=SUM({y_q}!H2:H100000)",
        ),
        (
            "Đỏ (CRITICAL_MISMATCH)",
            f"=COUNTA({r_q}!A2:A100000)",
            f"=SUM({r_q}!G2:G100000)",
            f"=SUM({r_q}!H2:H100000)",
        ),
        ("Phí ngân hàng (Tách riêng)", f"=COUNTA({f_q}!A2:A100000)", 0, f"=SUM({f_q}!E2:E100000)"),
        (
            "Ngược chiều / Lãi / Hoàn tiền",
            f"=COUNTA({o_q}!A2:A100000)",
            0,
            f"=SUM({o_q}!E2:E100000)",
        ),
    ]
    for offset, vals in enumerate(summary_rows, start=7):
        for c_idx, v in enumerate(vals, start=1):
            cell = ws_sum.cell(row=offset, column=c_idx, value=v)
            if c_idx in (3, 4):
                cell.number_format = _MONEY_FMT

    ws_sum.cell(row=12, column=1, value="Tổng Xanh + Vàng + Đỏ").font = _FONT_BOLD
    ws_sum.cell(row=12, column=2, value="=SUM(B7:B9)").font = _FONT_BOLD
    c_exp = ws_sum.cell(row=12, column=3, value="=SUM(C7:C9)")
    c_exp.font = _FONT_BOLD
    c_exp.number_format = _MONEY_FMT
    c_paid = ws_sum.cell(row=12, column=4, value="=SUM(D7:D9)")
    c_paid.font = _FONT_BOLD
    c_paid.number_format = _MONEY_FMT
    _autosize(ws_sum, 4)

    # Log sheet
    _style_header_row(ws_log, ("Loại", "Mã", "Mức độ", "Nguồn", "Nội dung"))
    log_row = 2
    for label, src_val in sorted(result.source_paths.items()):
        ws_log.cell(row=log_row, column=1, value="SOURCE")
        ws_log.cell(row=log_row, column=2, value=_safe_text(label))
        ws_log.cell(row=log_row, column=3, value="INFO")
        ws_log.cell(row=log_row, column=4, value=_safe_text(src_val))
        ws_log.cell(row=log_row, column=5, value=f"Nguồn {label}")
        log_row += 1
    for f in result.findings:
        ws_log.cell(row=log_row, column=1, value="FINDING")
        ws_log.cell(row=log_row, column=2, value=f.code)
        ws_log.cell(row=log_row, column=3, value=f.severity.value)
        ws_log.cell(row=log_row, column=4, value=_safe_text(f.source_ref))
        ws_log.cell(row=log_row, column=5, value=_safe_text(f.message_vi))
        log_row += 1
    _autosize(ws_log, 5)

    save_workbook_deterministic(wb, path)


def _write_csv(result: ThreeWayResult, path: Path) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(list(_MATCH_HEADERS))
    for m in result.matches:
        writer.writerow(
            [
                m.match_id,
                m.status.value,
                m.group_label,
                m.reason_code.value,
                _safe_text(", ".join(m.invoice_nos)),
                _safe_text(m.counterparty_name),
                str(m.expected_amount_vnd),
                str(m.paid_amount_vnd),
                str(m.diff_vnd),
                "" if m.date_diff_days is None else str(m.date_diff_days),
                _safe_text(", ".join(m.tx_refs)),
                _safe_text(m.memo),
                _safe_text(m.reason_detail),
            ]
        )
    for fee in result.bank_fees:
        writer.writerow(
            [
                fee.tx_id,
                "INFO",
                "BANK_FEE",
                fee.kind,
                "",
                _safe_text(fee.counterparty_name),
                "0",
                str(fee.amount_vnd),
                str(fee.amount_vnd),
                "",
                _safe_text(fee.tx_ref),
                _safe_text(fee.memo),
                _safe_text(fee.reason),
            ]
        )
    for opp in result.opposite_flows:
        writer.writerow(
            [
                opp.tx_id,
                "INFO",
                "OPPOSITE_FLOW",
                opp.kind,
                "",
                _safe_text(opp.counterparty_name),
                "0",
                str(opp.amount_vnd),
                str(opp.amount_vnd),
                "",
                _safe_text(opp.tx_ref),
                _safe_text(opp.memo),
                _safe_text(opp.reason),
            ]
        )
    path.write_text(
        unicodedata.normalize("NFC", buf.getvalue()), encoding="utf-8-sig", newline="\n"
    )


def _shorten_source_paths_map(source_paths: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in source_paths.items():
        shortened = shorten_report_paths(v)
        if "/" in shortened or "\\" in shortened:
            shortened = Path(shortened.replace("\\", "/")).name or shortened
        out[k] = shortened
    return out


def _write_json(result: ThreeWayResult, path: Path, *, created_at: str) -> None:
    payload: dict[str, Any] = result.model_dump(mode="json")
    payload["source_paths"] = _shorten_source_paths_map(result.source_paths)
    payload["created_at"] = created_at
    cleaned = _shorten_json_tree(payload)
    text = unicodedata.normalize(
        "NFC",
        json.dumps(cleaned, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
    )
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_markdown(result: ThreeWayResult, path: Path, *, created_at: str) -> None:
    s = result.summary
    lines: list[str] = [
        "# Báo cáo đối soát 3 chiều (XML - Công nợ - Sao kê Ngân hàng)",
        "",
        f"- **Ngày tạo:** {shorten_report_paths(created_at)}",
        f"- **SHA-256 đầu vào:** `{result.input_hash}`",
        f"- **Chiều dòng tiền:** `{s.flow_mode.value}` -> `{s.resolved_direction.value}`",
        (
            f"- **Xanh:** {s.green_count} | **Vàng:** {s.yellow_count} | "
            f"**Đỏ (CRITICAL_MISMATCH):** {s.red_count}"
        ),
        f"- **Phí ngân hàng:** {s.bank_fee_count} ({s.total_bank_fee_vnd} VND)",
        (
            f"- **Ngược chiều / Lãi / Hoàn tiền:** {s.opposite_flow_count} "
            f"({s.total_opposite_flow_vnd} VND)"
        ),
        "",
        "## Chi tiết đối soát",
        "",
        (
            "| Trạng thái | Mã lý do | Số HĐ | Phải trả (VND) | Sao kê (VND) | "
            "Chênh lệch | Giải thích |"
        ),
        "|---|---|---|---:|---:|---:|---|",
    ]
    for m in result.matches:
        inv_col = shorten_report_paths(", ".join(m.invoice_nos)) or "-"
        lines.append(
            f"| {m.status.value} | `{m.reason_code.value}` | {inv_col} | "
            f"{m.expected_amount_vnd} | {m.paid_amount_vnd} | {m.diff_vnd} | "
            f"{shorten_report_paths(m.reason_detail)} |"
        )
    if result.bank_fees or result.opposite_flows:
        lines.extend(["", "## Phí ngân hàng & Ngược chiều / Lãi", ""])
        for item in (*result.bank_fees, *result.opposite_flows):
            lines.append(
                f"- `{item.tx_id}` ({item.kind}, {item.tx_date.isoformat()}): "
                f"{item.amount_vnd} VND — {shorten_report_paths(item.memo)}"
            )
    path.write_text(
        unicodedata.normalize("NFC", "\n".join(lines) + "\n"), encoding="utf-8", newline="\n"
    )


def write_three_way_reports(
    result: ThreeWayResult,
    out_dir: str | Path,
    *,
    formats: Sequence[str] = ("xlsx", "json", "md", "csv"),
    created_at: str = "N/A (deterministic)",
) -> dict[str, Path]:
    """Write selected 3-way report formats deterministically into `out_dir`."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for fmt in formats:
        norm = fmt.strip().lower()
        if norm not in SUPPORTED_3WAY_FORMATS:
            raise ValueError(f"Unsupported 3-way report format: '{fmt}'")
        out_path = target_dir / THREE_WAY_OUTPUT_FILENAMES[norm]
        if norm == "xlsx":
            _write_xlsx(result, out_path, created_at=created_at)
        elif norm == "csv":
            _write_csv(result, out_path)
        elif norm == "json":
            _write_json(result, out_path, created_at=created_at)
        else:
            _write_markdown(result, out_path, created_at=created_at)
        written[norm] = out_path
    return written


__all__ = [
    "SUPPORTED_3WAY_FORMATS",
    "THREE_WAY_OUTPUT_FILENAMES",
    "ThreeWayReportFormat",
    "write_three_way_reports",
]
