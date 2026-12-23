"""Input VAT reconciliation schedule exporter (``vat-schedule``) — advisory only.

Key rules (NĐ 181/2025/NĐ-CP):
- Default non-cash payment review threshold: ``Decimal("5000000")`` (configurable override).
- Compares ``>= non_cash_threshold_vnd`` on VAT-inclusive ``total_payable``.
- Aggregates invoices sharing the same normalized seller MST on the same ``issue_date``.
- Marks ``"Cần kiểm tra chứng từ thanh toán không dùng tiền mặt"`` ONLY — never declares
  whether an invoice is tax-deductible or non-deductible.
- Never generates fake HTKK XML.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import ValidationError

from vn_invoice_mcp.bank.three_way import ThreeWayResult
from vn_invoice_mcp.core.ids import normalize_tax_code
from vn_invoice_mcp.core.money import money_context, money_sum, sanitize_spreadsheet_cell
from vn_invoice_mcp.exporters.misa_fast import map_tax_rate_code
from vn_invoice_mcp.exporters.models import ExportConfig, ExportResult, build_exporter_finding
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice
from vn_invoice_mcp.shadow.manifest import save_workbook_deterministic

_ZERO = Decimal("0")
_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FILL_WARN = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=12, color="1F4E78")
_FONT_BOLD = Font(bold=True)
_MONEY_FMT = "#,##0"


def _q(sheet_name: str) -> str:
    return "'" + sheet_name.replace("'", "''") + "'"


def _excel_num(val: Decimal) -> int | Decimal:
    return int(val) if val == val.to_integral_value() else val


def _style_header(ws: Worksheet, headers: Sequence[str], row_idx: int = 1) -> None:
    for c_idx, title in enumerate(headers, start=1):
        cell = ws.cell(row=row_idx, column=c_idx, value=title)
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
            v = ws.cell(row=r_idx, column=c_idx).value
            if v is not None:
                text = str(v)
                if text.startswith("="):
                    continue
                max_len = max(max_len, min(len(text) + 4, 48))
        ws.column_dimensions[letter].width = max_len


def _build_payment_lookup(
    three_way_result: ThreeWayResult | None,
    payment_status_map: Mapping[str, str] | None,
) -> dict[str, str]:
    lookup: dict[str, str] = {}
    if three_way_result is not None:
        for m in three_way_result.matches:
            status_label = f"{m.status.value}:{m.reason_code.value}"
            for inv_no in m.invoice_nos:
                norm_no = inv_no.strip().lstrip("0") or "0"
                lookup[norm_no] = status_label
    if payment_status_map is not None:
        for k, v in payment_status_map.items():
            lookup[k.strip().lstrip("0") or "0"] = v
    return lookup


def _invoice_tax_group(inv: Invoice) -> str:
    if inv.tax_breakdown:
        code, _, _ = map_tax_rate_code(inv.tax_breakdown[0].rate_raw, inv.tax_breakdown[0].rate)
        return sanitize_spreadsheet_cell(code or "UNKNOWN")
    if inv.lines:
        code, _, _ = map_tax_rate_code(
            inv.lines[0].tax_rate_raw, inv.lines[0].tax_rate, inv.lines[0].tax_category
        )
        return sanitize_spreadsheet_cell(code or "UNKNOWN")
    return "KCT"


def load_three_way_result_json(
    path: str | Path,
) -> tuple[ThreeWayResult | None, Finding | None]:
    """Strictly load a ``ThreeWayResult`` JSON emitted by ``vninv recon-3way``.

    Pops the optional ``created_at`` envelope key added by ``report_3way._write_json``
    before validating with ``ThreeWayResult.model_validate``. Returns an
    ``EXP007_INVALID_BANK_RECON_JSON`` finding on any read/schema error.
    """
    src = Path(path)
    label = src.name
    try:
        raw_text = src.read_text(encoding="utf-8-sig")
        payload = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return (
            None,
            build_exporter_finding(
                "EXP007_INVALID_BANK_RECON_JSON",
                evidence={"file": label},
                source_ref=label,
            ),
        )
    if not isinstance(payload, dict) or "matches" not in payload or "summary" not in payload:
        return (
            None,
            build_exporter_finding(
                "EXP007_INVALID_BANK_RECON_JSON",
                evidence={"file": label},
                source_ref=label,
            ),
        )
    cleaned = dict(payload)
    cleaned.pop("created_at", None)
    try:
        parsed = ThreeWayResult.model_validate(cleaned)
    except ValidationError:
        return (
            None,
            build_exporter_finding(
                "EXP007_INVALID_BANK_RECON_JSON",
                evidence={"file": label},
                source_ref=label,
            ),
        )
    return parsed, None


def export_vat_schedule_xlsx(
    invoices: Sequence[Invoice],
    out_path: str | Path | None = None,
    *,
    config: ExportConfig | None = None,
    three_way_result: ThreeWayResult | None = None,
    payment_status_map: Mapping[str, str] | None = None,
) -> ExportResult:
    """Export an advisory input VAT reconciliation workbook (zero fake HTKK XML)."""
    cfg = config if config is not None else ExportConfig()
    threshold = cfg.non_cash_threshold_vnd
    pay_lookup = _build_payment_lookup(three_way_result, payment_status_map)
    findings: list[Finding] = []

    if not invoices:
        findings.append(build_exporter_finding("EXP001_EMPTY_INVOICE_LIST"))

    sorted_invs = sorted(
        invoices,
        key=lambda inv: (
            inv.issue_date or date.min,
            normalize_tax_code(inv.seller.tax_code or ""),
            inv.series or "",
            inv.number or "",
            inv.content_hash,
        ),
    )

    # Same-seller, same-day VAT-inclusive aggregation for non-cash threshold check.
    day_seller_totals: dict[tuple[str, date], Decimal] = defaultdict(lambda: _ZERO)
    day_seller_counts: dict[tuple[str, date], int] = defaultdict(int)
    for inv in sorted_invs:
        mst_norm = normalize_tax_code(inv.seller.tax_code or "")
        before = inv.total_before_tax if inv.total_before_tax is not None else _ZERO
        tax = inv.total_tax if inv.total_tax is not None else _ZERO
        payable = inv.total_payable if inv.total_payable is not None else (before + tax)
        if inv.issue_date is None:
            findings.append(
                build_exporter_finding(
                    "EXP004_MISSING_ISSUE_DATE",
                    evidence={"invoice": inv.number or ""},
                    source_ref=inv.file,
                )
            )
            continue
        key = (mst_norm, inv.issue_date)
        with money_context():
            day_seller_totals[key] += payable
        day_seller_counts[key] += 1

    wb = openpyxl.Workbook()
    wb.calculation.fullCalcOnLoad = True

    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Tong_Hop_GTGT"
    ws_list = wb.create_sheet("Bang_Ke_Dau_Vao")
    ws_nc = wb.create_sheet("Kiem_Tra_TTKDTM")

    list_headers = (
        "Ngày hóa đơn",
        "Mẫu số",
        "Ký hiệu",
        "Số hóa đơn",
        "MST người bán",
        "Tên người bán",
        "Nhóm thuế suất",
        "Doanh số chưa thuế (VND)",
        "Thuế GTGT (VND)",
        "Tổng thanh toán (VND)",
        "Cộng dồn cùng NCC/ngày (VND)",
        "Trạng thái thanh toán NH",
        "Cờ kiểm tra TTKDTM",
    )
    _style_header(ws_list, list_headers)

    nc_headers = (
        "Ngày hóa đơn",
        "MST người bán",
        "Tên người bán",
        "Số lượng HĐ trong ngày",
        "Tổng thanh toán cộng dồn (VND)",
        "Ngưỡng áp dụng (VND)",
        "Trạng thái rà soát",
    )
    _style_header(ws_nc, nc_headers)

    tot_before = _ZERO
    tot_tax = _ZERO
    tot_pay = _ZERO
    flagged_count = 0

    for r_idx, inv in enumerate(sorted_invs, start=2):
        mst_raw = inv.seller.tax_code or ""
        mst_norm = normalize_tax_code(mst_raw)
        before = inv.total_before_tax if inv.total_before_tax is not None else _ZERO
        tax = inv.total_tax if inv.total_tax is not None else _ZERO
        payable = inv.total_payable if inv.total_payable is not None else (before + tax)
        t_grp = _invoice_tax_group(inv)
        agg_total = day_seller_totals[(mst_norm, inv.issue_date)] if inv.issue_date else payable
        needs_review = agg_total >= threshold
        if needs_review:
            flagged_count += 1
            flag_text = "Cần kiểm tra chứng từ thanh toán không dùng tiền mặt"
            findings.append(
                build_exporter_finding(
                    "EXP005_NON_CASH_REVIEW_REQUIRED",
                    evidence={
                        "invoice": inv.number or "",
                        "agg_total_vnd": str(agg_total),
                        "threshold_vnd": str(threshold),
                    },
                    source_ref=inv.file,
                )
            )
        else:
            flag_text = "Dưới ngưỡng TTKDTM"

        norm_no = (inv.number or "").strip().lstrip("0") or "0"
        pay_status = pay_lookup.get(norm_no, "Chưa có dữ liệu NH")

        vals: list[object] = [
            inv.issue_date.strftime("%d/%m/%Y") if inv.issue_date else "",
            sanitize_spreadsheet_cell(inv.template_code or ""),
            sanitize_spreadsheet_cell(inv.series or ""),
            sanitize_spreadsheet_cell(inv.number or ""),
            sanitize_spreadsheet_cell(mst_raw),
            sanitize_spreadsheet_cell(inv.seller.name or ""),
            t_grp,
            _excel_num(before),
            _excel_num(tax),
            _excel_num(payable),
            _excel_num(agg_total),
            sanitize_spreadsheet_cell(pay_status),
            flag_text,
        ]
        for c_idx, v in enumerate(vals, start=1):
            cell = ws_list.cell(row=r_idx, column=c_idx, value=v)
            if c_idx in (1, 2, 3, 4, 5, 7):
                cell.number_format = "@"
            elif c_idx in (8, 9, 10, 11):
                cell.number_format = _MONEY_FMT
            if c_idx == 13 and needs_review:
                cell.fill = _FILL_WARN

        with money_context():
            tot_before += before
            tot_tax += tax
            tot_pay += payable

    ws_list.freeze_panes = "A2"
    _autosize(ws_list, len(list_headers))

    # Kiem_Tra_TTKDTM sheet (unique seller+day pairs >= threshold)
    nc_row = 2
    seller_name_by_key: dict[tuple[str, date], str] = {}
    for inv in sorted_invs:
        if inv.issue_date is not None:
            k = (normalize_tax_code(inv.seller.tax_code or ""), inv.issue_date)
            seller_name_by_key.setdefault(k, inv.seller.name or "")
    for (mst_norm, issue_d), agg_val in sorted(day_seller_totals.items()):
        if agg_val < threshold:
            continue
        vals_nc: list[object] = [
            issue_d.strftime("%d/%m/%Y"),
            sanitize_spreadsheet_cell(mst_norm),
            sanitize_spreadsheet_cell(seller_name_by_key.get((mst_norm, issue_d), "")),
            day_seller_counts[(mst_norm, issue_d)],
            _excel_num(agg_val),
            _excel_num(threshold),
            "Cần kiểm tra chứng từ thanh toán không dùng tiền mặt",
        ]
        for c_idx, v in enumerate(vals_nc, start=1):
            cell = ws_nc.cell(row=nc_row, column=c_idx, value=v)
            if c_idx in (1, 2):
                cell.number_format = "@"
            elif c_idx in (5, 6):
                cell.number_format = _MONEY_FMT
            elif c_idx == 7:
                cell.fill = _FILL_WARN
        nc_row += 1
    ws_nc.freeze_panes = "A2"
    _autosize(ws_nc, len(nc_headers))

    # Tong_Hop_GTGT with live single-quoted formulas & advisory disclaimer
    ws_sum["A1"] = "BẢNG KÊ ĐỐI CHIẾU THUẾ GTGT ĐẦU VÀO (THAM KHẢO - KHÔNG PHẢI XML HTKK)"
    ws_sum["A1"].font = _FONT_TITLE
    ws_sum["A1"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
    ws_sum["A2"] = "Ngưỡng TTKDTM (VND)"
    ws_sum["B2"] = _excel_num(threshold)
    ws_sum["B2"].number_format = _MONEY_FMT
    ws_sum["A3"] = "Ghi chú pháp lý"
    ws_sum["B3"] = (
        "Chỉ đánh dấu 'Cần kiểm tra' theo ngưỡng cộng dồn cùng người bán, cùng ngày "
        "(NĐ 181/2025/NĐ-CP); không tự kết luận được/không được khấu trừ thuế."
    )
    ws_sum["B3"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
    _style_header(ws_sum, ("Nhóm thuế suất", "Số HĐ", "Chưa thuế (VND)", "Thuế GTGT (VND)"), 5)
    lst_q = _q("Bang_Ke_Dau_Vao")
    tax_groups = sorted({_invoice_tax_group(inv) for inv in sorted_invs}) or ["10%"]
    row_ptr = 6
    for tg in tax_groups:
        ws_sum.cell(row=row_ptr, column=1, value=tg).number_format = "@"
        ws_sum.cell(row=row_ptr, column=2, value=f"=COUNTIF({lst_q}!G2:G100000,A{row_ptr})")
        c_b = ws_sum.cell(
            row=row_ptr, column=3, value=f"=SUMIF({lst_q}!G2:G100000,A{row_ptr},{lst_q}!H2:H100000)"
        )
        c_t = ws_sum.cell(
            row=row_ptr, column=4, value=f"=SUMIF({lst_q}!G2:G100000,A{row_ptr},{lst_q}!I2:I100000)"
        )
        c_b.number_format = _MONEY_FMT
        c_t.number_format = _MONEY_FMT
        row_ptr += 1

    ws_sum.cell(row=row_ptr, column=1, value="Tổng cộng").font = _FONT_BOLD
    ws_sum.cell(row=row_ptr, column=2, value=f"=SUM(B6:B{row_ptr - 1})").font = _FONT_BOLD
    cb_tot = ws_sum.cell(row=row_ptr, column=3, value=f"=SUM(C6:C{row_ptr - 1})")
    ct_tot = ws_sum.cell(row=row_ptr, column=4, value=f"=SUM(D6:D{row_ptr - 1})")
    cb_tot.font = _FONT_BOLD
    ct_tot.font = _FONT_BOLD
    cb_tot.number_format = _MONEY_FMT
    ct_tot.number_format = _MONEY_FMT
    _autosize(ws_sum, 4, skip_cells=frozenset({(1, 1), (3, 2)}))

    resolved: Path | None = Path(out_path) if out_path is not None else None
    if resolved is not None:
        save_workbook_deterministic(wb, resolved)

    return ExportResult(
        out_path=resolved,
        target="vat_schedule",
        granularity="invoice",
        verification_status=cfg.verification_status,
        invoice_count=len(sorted_invs),
        row_count=len(sorted_invs),
        flagged_non_cash_count=flagged_count,
        total_before_tax_vnd=money_sum([tot_before]),
        total_tax_vnd=money_sum([tot_tax]),
        total_payable_vnd=money_sum([tot_pay]),
        findings=tuple(findings),
        metadata={
            "non_cash_threshold_vnd": str(threshold),
            "verification_status": cfg.verification_status,
        },
    )


__all__ = ["export_vat_schedule_xlsx", "load_three_way_result_json"]
