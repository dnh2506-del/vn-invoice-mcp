"""Deterministic 4-format C&B reconciliation reports (xlsx, csv, json, md).

Key invariants:
- Zero Python ``float``.
- XLSX contains 5 sheets: ``Tong_Hop``, ``Tang1_DonVi_BHXH``, ``Tang2_NhanSu_BHXH``,
  ``Chi_Luong_NganHang``, ``Canh_Bao``.
- Live Excel formulas always wrap sheet names in single quotes.
- Every text cell passes through ``sanitize_spreadsheet_cell(shorten_report_paths(...))``.
- CSV uses ``utf-8-sig`` (UTF-8 with BOM).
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

from vn_invoice_mcp.cnb.engine import CnBReconciliationResult, CnBStatus
from vn_invoice_mcp.core.money import sanitize_spreadsheet_cell
from vn_invoice_mcp.recon.report_xlsx import _shorten_json_tree, shorten_report_paths
from vn_invoice_mcp.shadow.manifest import save_workbook_deterministic

CnBReportFormat = Literal["xlsx", "json", "md", "csv"]
SUPPORTED_CNB_FORMATS: frozenset[str] = frozenset({"xlsx", "json", "md", "csv"})

CNB_OUTPUT_FILENAMES: dict[str, str] = {
    "xlsx": "cnb_report.xlsx",
    "json": "cnb_report.json",
    "md": "cnb_report.md",
    "csv": "cnb_report.csv",
}

_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=13, color="1F4E78")
_FONT_BOLD = Font(bold=True)
_MONEY_FMT = "#,##0"

_STATUS_FILLS: dict[CnBStatus, PatternFill] = {
    CnBStatus.GREEN: PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid"),
    CnBStatus.YELLOW: PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid"),
    CnBStatus.RED: PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid"),
}


def _q(sheet_name: str) -> str:
    return "'" + sheet_name.replace("'", "''") + "'"


def _safe(raw: str | None) -> str:
    if not raw:
        return ""
    return sanitize_spreadsheet_cell(shorten_report_paths(raw))


def _num(val: Decimal) -> int | Decimal:
    return int(val) if val == val.to_integral_value() else val


def _fmt_vnd(val: Decimal) -> str:
    return f"{int(val):,}" if val == val.to_integral_value() else f"{val:,}"


def _header(ws: Worksheet, titles: Sequence[str], row_idx: int = 1) -> None:
    for c_idx, text in enumerate(titles, start=1):
        cell = ws.cell(row=row_idx, column=c_idx, value=text)
        cell.fill = _FILL_HEADER
        cell.font = _FONT_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _autosize(
    ws: Worksheet,
    col_count: int,
    *,
    skip_cells: frozenset[tuple[int, int]] = frozenset(),
) -> None:
    for c_idx in range(1, col_count + 1):
        letter = get_column_letter(c_idx)
        max_len = 12
        for r_idx in range(1, min(ws.max_row + 1, 200)):
            if (r_idx, c_idx) in skip_cells:
                continue
            val = ws.cell(row=r_idx, column=c_idx).value
            if val is not None:
                text = str(val)
                if text.startswith("="):
                    continue
                max_len = max(max_len, min(len(text) + 4, 48))
        ws.column_dimensions[letter].width = max_len


def _write_xlsx(result: CnBReconciliationResult, path: Path, *, created_at: str) -> None:
    wb = openpyxl.Workbook()
    wb.calculation.fullCalcOnLoad = True

    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Tong_Hop"
    ws_t1 = wb.create_sheet("Tang1_DonVi_BHXH")
    ws_t2 = wb.create_sheet("Tang2_NhanSu_BHXH")
    ws_pay = wb.create_sheet("Chi_Luong_NganHang")
    ws_warn = wb.create_sheet("Canh_Bao")

    # Tang1_DonVi_BHXH
    t1_headers = (
        "Mã kiểm tra",
        "Chỉ tiêu",
        "Trạng thái",
        "Mã lý do",
        "Kỳ vọng (VND)",
        "Thực tế (VND)",
        "Chênh lệch (VND)",
        "Giải thích",
    )
    _header(ws_t1, t1_headers)
    for r_idx, t1 in enumerate(result.tier1_checks, start=2):
        vals: list[object] = [
            t1.check_id,
            t1.metric,
            t1.status.value,
            t1.reason_code.value,
            _num(t1.expected_vnd),
            _num(t1.actual_vnd),
            _num(t1.diff_vnd),
            _safe(t1.detail),
        ]
        for c_idx, v in enumerate(vals, start=1):
            cell = ws_t1.cell(row=r_idx, column=c_idx, value=v)
            if c_idx == 3:
                cell.fill = _STATUS_FILLS[t1.status]
            if c_idx in (5, 6, 7):
                cell.number_format = _MONEY_FMT
    ws_t1.freeze_panes = "A2"
    _autosize(ws_t1, len(t1_headers))

    # Tang2_NhanSu_BHXH
    t2_headers = (
        "Mã mục",
        "Trạng thái",
        "Mã lý do",
        "Khóa khớp",
        "Mã NV",
        "Họ và tên",
        "Mã BHXH",
        "Nhóm",
        "Lương BL (VND)",
        "Lương D02 (VND)",
        "Chênh lệch (VND)",
        "Giải thích",
    )
    _header(ws_t2, t2_headers)
    for r_idx, t2 in enumerate(result.tier2_insurance, start=2):
        vals = [
            t2.item_id,
            t2.status.value,
            t2.reason_code.value,
            t2.match_key,
            _safe(t2.emp_code),
            _safe(t2.full_name),
            _safe(t2.bhxh_id),
            t2.insurance_group,
            _num(t2.payroll_ins_salary_vnd),
            _num(t2.d02_ins_salary_vnd),
            _num(t2.diff_vnd),
            _safe(t2.detail),
        ]
        for c_idx, v in enumerate(vals, start=1):
            cell = ws_t2.cell(row=r_idx, column=c_idx, value=v)
            if c_idx == 2:
                cell.fill = _STATUS_FILLS[t2.status]
            if c_idx in (5, 7):
                cell.number_format = "@"
            if c_idx in (9, 10, 11):
                cell.number_format = _MONEY_FMT
    ws_t2.freeze_panes = "A2"
    _autosize(ws_t2, len(t2_headers))

    # Chi_Luong_NganHang
    pay_headers = (
        "Mã mục",
        "Trạng thái",
        "Mã lý do",
        "Khóa khớp",
        "Mã NV",
        "Họ và tên",
        "STK",
        "Thực lĩnh (VND)",
        "Đã chi (VND)",
        "Chênh lệch (VND)",
        "Mã tham chiếu",
        "Giải thích",
    )
    _header(ws_pay, pay_headers)
    for r_idx, py in enumerate(result.payroll_payments, start=2):
        vals = [
            py.item_id,
            py.status.value,
            py.reason_code.value,
            py.match_key,
            _safe(py.emp_code),
            _safe(py.full_name),
            _safe(py.bank_account),
            _num(py.expected_net_vnd),
            _num(py.paid_amount_vnd),
            _num(py.diff_vnd),
            _safe(", ".join(py.tx_refs)),
            _safe(py.detail),
        ]
        for c_idx, v in enumerate(vals, start=1):
            cell = ws_pay.cell(row=r_idx, column=c_idx, value=v)
            if c_idx == 2:
                cell.fill = _STATUS_FILLS[py.status]
            if c_idx in (5, 7):
                cell.number_format = "@"
            if c_idx in (8, 9, 10):
                cell.number_format = _MONEY_FMT
    ws_pay.freeze_panes = "A2"
    _autosize(ws_pay, len(pay_headers))

    # Canh_Bao
    warn_headers = ("Loại", "Mã", "Mức độ", "Nguồn", "Nội dung")
    _header(ws_warn, warn_headers)
    w_row = 2
    for label, src_val in sorted(result.source_paths.items()):
        ws_warn.cell(row=w_row, column=1, value="SOURCE")
        ws_warn.cell(row=w_row, column=2, value=_safe(label))
        ws_warn.cell(row=w_row, column=3, value="INFO")
        ws_warn.cell(row=w_row, column=4, value=_safe(src_val))
        ws_warn.cell(row=w_row, column=5, value=f"Nguồn {label}")
        w_row += 1
    for f in result.findings:
        ws_warn.cell(row=w_row, column=1, value="FINDING")
        ws_warn.cell(row=w_row, column=2, value=f.code)
        ws_warn.cell(row=w_row, column=3, value=f.severity.value)
        ws_warn.cell(row=w_row, column=4, value=_safe(f.source_ref))
        ws_warn.cell(row=w_row, column=5, value=_safe(f.message_vi))
        w_row += 1
    ws_warn.freeze_panes = "A2"
    _autosize(ws_warn, len(warn_headers))

    # Tong_Hop (live formulas quoting sheet names)
    s = result.summary
    ws_sum["A1"] = "BÁO CÁO ĐỐI SOÁT C&B / BHXH 2 TẦNG"
    ws_sum["A1"].font = _FONT_TITLE
    ws_sum["A1"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
    ws_sum["A2"] = "Kỳ đối soát"
    ws_sum["B2"] = s.period
    ws_sum["A3"] = "Ngày tạo"
    ws_sum["B3"] = _safe(created_at)
    ws_sum["A4"] = "SHA-256 đầu vào"
    ws_sum["B4"] = result.input_hash
    ws_sum["B4"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
    ws_sum["A5"] = "Chế độ chi lương"
    ws_sum["B5"] = s.disbursement_mode
    ws_sum["A6"] = "Trần BHXH / BHTN (VND)"
    ws_sum["B6"] = f"{_fmt_vnd(s.bhxh_cap_vnd)} / {_fmt_vnd(s.bhtn_cap_vnd)}"

    _header(ws_sum, ("Nhóm kiểm tra", "Xanh", "Vàng", "Đỏ"), 8)
    t1_q = _q("Tang1_DonVi_BHXH")
    t2_q = _q("Tang2_NhanSu_BHXH")
    py_q = _q("Chi_Luong_NganHang")
    rows_sum = [
        (
            "Tầng 1 - Đơn vị & C12-TS",
            f'=COUNTIF({t1_q}!C2:C100000,"GREEN")',
            f'=COUNTIF({t1_q}!C2:C100000,"YELLOW")',
            f'=COUNTIF({t1_q}!C2:C100000,"RED")',
        ),
        (
            "Tầng 2 - Nhân sự & D02-LT",
            f'=COUNTIF({t2_q}!B2:B100000,"GREEN")',
            f'=COUNTIF({t2_q}!B2:B100000,"YELLOW")',
            f'=COUNTIF({t2_q}!B2:B100000,"RED")',
        ),
        (
            "Chi lương Ngân hàng",
            f'=COUNTIF({py_q}!B2:B100000,"GREEN")',
            f'=COUNTIF({py_q}!B2:B100000,"YELLOW")',
            f'=COUNTIF({py_q}!B2:B100000,"RED")',
        ),
    ]
    for offset, row_vals in enumerate(rows_sum, start=9):
        for c_idx, val in enumerate(row_vals, start=1):
            ws_sum.cell(row=offset, column=c_idx, value=val)
    ws_sum.cell(row=12, column=1, value="Tổng cộng").font = _FONT_BOLD
    for c_idx in (2, 3, 4):
        col_let = get_column_letter(c_idx)
        ws_sum.cell(row=12, column=c_idx, value=f"=SUM({col_let}9:{col_let}11)").font = _FONT_BOLD
    _autosize(ws_sum, 4, skip_cells=frozenset({(1, 1), (4, 2)}))

    save_workbook_deterministic(wb, path)


def _write_csv(result: CnBReconciliationResult, path: Path) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "Tier",
            "ItemID",
            "Status",
            "ReasonCode",
            "Employee",
            "ExpectedVND",
            "ActualVND",
            "DiffVND",
            "Detail",
        ]
    )
    for t1 in result.tier1_checks:
        writer.writerow(
            [
                "T1",
                t1.check_id,
                t1.status.value,
                t1.reason_code.value,
                _safe(t1.metric),
                str(t1.expected_vnd),
                str(t1.actual_vnd),
                str(t1.diff_vnd),
                _safe(t1.detail),
            ]
        )
    for t2 in result.tier2_insurance:
        writer.writerow(
            [
                "T2_BHXH",
                t2.item_id,
                t2.status.value,
                t2.reason_code.value,
                _safe(t2.full_name),
                str(t2.payroll_ins_salary_vnd),
                str(t2.d02_ins_salary_vnd),
                str(t2.diff_vnd),
                _safe(t2.detail),
            ]
        )
    for py in result.payroll_payments:
        writer.writerow(
            [
                "T2_PAY",
                py.item_id,
                py.status.value,
                py.reason_code.value,
                _safe(py.full_name),
                str(py.expected_net_vnd),
                str(py.paid_amount_vnd),
                str(py.diff_vnd),
                _safe(py.detail),
            ]
        )
    path.write_text(
        unicodedata.normalize("NFC", buf.getvalue()), encoding="utf-8-sig", newline="\n"
    )


def _write_json(result: CnBReconciliationResult, path: Path, *, created_at: str) -> None:
    payload: dict[str, Any] = result.model_dump(mode="json")
    payload["source_paths"] = {
        k: Path(shorten_report_paths(v).replace("\\", "/")).name or shorten_report_paths(v)
        for k, v in result.source_paths.items()
    }
    payload["created_at"] = created_at
    cleaned = _shorten_json_tree(payload)
    text = unicodedata.normalize(
        "NFC", json.dumps(cleaned, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    )
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_md(result: CnBReconciliationResult, path: Path, *, created_at: str) -> None:
    s = result.summary
    lines = [
        f"# Báo cáo đối soát C&B / BHXH kỳ {s.period}",
        "",
        f"- **Ngày tạo:** {shorten_report_paths(created_at)}",
        f"- **SHA-256 đầu vào:** `{result.input_hash}`",
        f"- **Vùng:** {s.region} | **Trần BHXH:** {s.bhxh_cap_vnd} VND | "
        f"**Trần BHTN:** {s.bhtn_cap_vnd} VND",
        f"- **Chế độ chi lương:** `{s.disbursement_mode}`",
        f"- **Xanh:** {s.green_count} | **Vàng:** {s.yellow_count} | **Đỏ:** {s.red_count}",
        "",
        "## Tầng 1 — Đơn vị & C12-TS",
        "",
        "| Trạng thái | Mã lý do | Chỉ tiêu | Kỳ vọng | Thực tế | Chênh lệch |",
        "|---|---|---|---:|---:|---:|",
    ]
    for t1 in result.tier1_checks:
        lines.append(
            f"| {t1.status.value} | `{t1.reason_code.value}` | {t1.metric} | "
            f"{t1.expected_vnd} | {t1.actual_vnd} | {t1.diff_vnd} |"
        )
    lines.extend(
        [
            "",
            "## Tầng 2 — Nhân sự & D02-LT",
            "",
            "| Trạng thái | Mã lý do | Nhân viên | Lương BL | Lương D02 | Chênh lệch |",
            "|---|---|---|---:|---:|---:|",
        ]
    )
    for t2 in result.tier2_insurance:
        lines.append(
            f"| {t2.status.value} | `{t2.reason_code.value}` | "
            f"{shorten_report_paths(t2.full_name)} | "
            f"{t2.payroll_ins_salary_vnd} | {t2.d02_ins_salary_vnd} | {t2.diff_vnd} |"
        )
    if result.payroll_payments:
        lines.extend(
            [
                "",
                "## Chi lương Ngân hàng",
                "",
                "| Trạng thái | Mã lý do | Nhân viên | Thực lĩnh | Đã chi | Chênh lệch |",
                "|---|---|---|---:|---:|---:|",
            ]
        )
        for py in result.payroll_payments:
            lines.append(
                f"| {py.status.value} | `{py.reason_code.value}` | "
                f"{shorten_report_paths(py.full_name)} | {py.expected_net_vnd} | "
                f"{py.paid_amount_vnd} | {py.diff_vnd} |"
            )
    path.write_text(
        unicodedata.normalize("NFC", "\n".join(lines) + "\n"), encoding="utf-8", newline="\n"
    )


def write_cnb_reports(
    result: CnBReconciliationResult,
    out_dir: str | Path,
    *,
    formats: Sequence[str] = ("xlsx", "json", "md", "csv"),
    created_at: str = "N/A (deterministic)",
) -> dict[str, Path]:
    """Write selected C&B reconciliation report formats deterministically into ``out_dir``."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for fmt in formats:
        norm = fmt.strip().lower()
        if norm not in SUPPORTED_CNB_FORMATS:
            raise ValueError(f"Unsupported C&B report format: '{fmt}'")
        out_path = target_dir / CNB_OUTPUT_FILENAMES[norm]
        if norm == "xlsx":
            _write_xlsx(result, out_path, created_at=created_at)
        elif norm == "csv":
            _write_csv(result, out_path)
        elif norm == "json":
            _write_json(result, out_path, created_at=created_at)
        else:
            _write_md(result, out_path, created_at=created_at)
        written[norm] = out_path
    return written


__all__ = [
    "CNB_OUTPUT_FILENAMES",
    "SUPPORTED_CNB_FORMATS",
    "CnBReportFormat",
    "write_cnb_reports",
]
