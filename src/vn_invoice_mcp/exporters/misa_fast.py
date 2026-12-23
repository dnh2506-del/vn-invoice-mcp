"""MISA (AMIS/SME) and Fast Accounting Excel import exporters (100% ``Decimal``).

All generated workbooks explicitly record ``verification_status: PENDING_REAL_SAMPLE``
in the ``Huong_Dan_Import`` sheet and result metadata. Zero Python binary floating-point.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from vn_invoice_mcp.core.money import money_context, money_sum, round_vnd, sanitize_spreadsheet_cell
from vn_invoice_mcp.exporters.models import ExportConfig, ExportResult, build_exporter_finding
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice, LineItem, LineNature, TaxCategory
from vn_invoice_mcp.shadow.manifest import save_workbook_deterministic

_ZERO = Decimal("0")
_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=12, color="1F4E78")
_MONEY_FMT = "#,##0"
_QTY_INT_FMT = "#,##0"
_QTY_DEC_FMT = "#,##0.####"
_KHAC_RE = re.compile(r"^KHAC[:\s]*(\d+(?:[.,]\d+)?)%?$", re.IGNORECASE)


def _excel_num(val: Decimal) -> int | Decimal:
    return int(val) if val == val.to_integral_value() else val


def _fmt_date(val: date | None) -> str:
    return val.strftime("%d/%m/%Y") if val is not None else ""


def _safe_str(raw: str | None) -> str:
    return sanitize_spreadsheet_cell(raw or "")


def map_tax_rate_code(
    rate_raw: str | None,
    tax_rate: Decimal | None = None,
    tax_category: TaxCategory = TaxCategory.UNKNOWN,
) -> tuple[str, Decimal | None, bool]:
    """Normalize a Vietnamese VAT rate into ``(code, numeric_rate_pct_or_none, recognized)``."""
    raw = (rate_raw or "").strip().upper()
    if tax_category == TaxCategory.KCT or raw == "KCT":
        return "KCT", None, True
    if tax_category == TaxCategory.KKKNT or raw == "KKKNT":
        return "KKKNT", None, True
    if tax_category == TaxCategory.KTPVDC or raw == "KTPVDC":
        return "KTPVDC", None, True

    khac_m = _KHAC_RE.fullmatch(raw)
    if khac_m is not None:
        num_txt = khac_m.group(1).replace(",", ".")
        with money_context():
            pct = Decimal(num_txt)
        return f"KHAC:{num_txt}%", pct, True

    if raw in ("0%", "0", "0.0%"):
        return "0%", Decimal("0"), True
    if raw in ("5%", "5", "5.0%"):
        return "5%", Decimal("5"), True
    if raw in ("8%", "8", "8.0%"):
        return "8%", Decimal("8"), True
    if raw in ("10%", "10", "10.0%"):
        return "10%", Decimal("10"), True

    if tax_rate is not None:
        with money_context():
            pct = tax_rate * Decimal("100") if _ZERO < abs(tax_rate) <= Decimal("1") else tax_rate
            pct_norm = pct.normalize()
            if pct_norm == Decimal("0"):
                return "0%", Decimal("0"), True
            if pct_norm == Decimal("5"):
                return "5%", Decimal("5"), True
            if pct_norm == Decimal("8"):
                return "8%", Decimal("8"), True
            if pct_norm == Decimal("10"):
                return "10%", Decimal("10"), True
            return f"KHAC:{pct_norm}%", pct_norm, True

    if not raw:
        return "", None, False
    return raw, None, False


def _line_tax_amount(line: LineItem, base_amt: Decimal, pct: Decimal | None) -> Decimal:
    if pct is None:
        return _ZERO
    with money_context():
        return round_vnd(base_amt * pct / Decimal("100"))


def _effective_line_amount(line: LineItem) -> Decimal:
    amt = line.amount if line.amount is not None else _ZERO
    if line.nature == LineNature.DISCOUNT and amt > _ZERO:
        return -amt
    return amt


def _style_header(ws: Worksheet, headers: Sequence[str]) -> None:
    for c_idx, title in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=c_idx, value=title)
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
                max_len = max(max_len, min(len(str(v)) + 4, 48))
        ws.column_dimensions[letter].width = max_len


def _write_guide_sheet(
    ws: Worksheet,
    target: Literal["misa", "fast"],
    cfg: ExportConfig,
    inv_count: int,
    row_count: int,
) -> None:
    ws["A1"] = f"HƯỚNG DẪN IMPORT {'MISA (AMIS/SME)' if target == 'misa' else 'FAST ACCOUNTING'}"
    ws["A1"].font = _FONT_TITLE
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
    rows: list[tuple[str, str | int]] = [
        ("Hệ thống đích", target.upper()),
        ("Độ chi tiết (granularity)", cfg.granularity),
        ("verification_status", cfg.verification_status),
        ("Định dạng ngày", "dd/MM/yyyy (dạng Text '@')"),
        ("Cột mã (MST/Số HĐ/Ký hiệu/Mẫu/Mã hàng/Mã thuế)", "Text ('@') bảo toàn số 0 đầu"),
        ("Số hóa đơn", inv_count),
        ("Số dòng dữ liệu", row_count),
        (
            "Lưu ý",
            "Template mặc định gắn PENDING_REAL_SAMPLE; vui lòng đối chiếu mapping cột "
            "trên phần mềm kế toán trước khi nhập chính thức.",
        ),
    ]
    for r_idx, (k, v) in enumerate(rows, start=3):
        ws.cell(row=r_idx, column=1, value=k).font = Font(bold=True)
        val_cell = ws.cell(row=r_idx, column=2, value=v)
        if isinstance(v, int):
            val_cell.number_format = _MONEY_FMT
        elif k == "Lưu ý":
            val_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
    _autosize(ws, 2, skip_cells=frozenset({(1, 1), (10, 2)}))


def _sort_invoices(invoices: Sequence[Invoice]) -> list[Invoice]:
    return sorted(
        invoices,
        key=lambda inv: (
            inv.issue_date or date.min,
            (inv.seller.tax_code or ""),
            (inv.series or ""),
            (inv.number or ""),
            inv.content_hash,
        ),
    )


def _collect_rows(
    invoices: Sequence[Invoice],
    granularity: Literal["line", "invoice"],
) -> tuple[list[dict[str, object]], list[Finding], Decimal, Decimal, Decimal]:
    rows: list[dict[str, object]] = []
    findings: list[Finding] = []
    tot_before = _ZERO
    tot_tax = _ZERO
    tot_pay = _ZERO

    if not invoices:
        findings.append(build_exporter_finding("EXP001_EMPTY_INVOICE_LIST"))
        return rows, findings, tot_before, tot_tax, tot_pay

    for inv in _sort_invoices(invoices):
        inv_date = _fmt_date(inv.issue_date)
        mst = _safe_str(inv.seller.tax_code)
        seller_name = _safe_str(inv.seller.name)
        tpl = _safe_str(inv.template_code)
        ser = _safe_str(inv.series)
        num = _safe_str(inv.number)
        curr = _safe_str((inv.currency or "VND").strip().upper())
        fx = inv.fx_rate if inv.fx_rate is not None else Decimal("1")
        has_neg = (inv.total_payable is not None and inv.total_payable < _ZERO) or (
            inv.total_before_tax is not None and inv.total_before_tax < _ZERO
        )

        if granularity == "invoice" or not inv.lines:
            before = inv.total_before_tax if inv.total_before_tax is not None else _ZERO
            tax = inv.total_tax if inv.total_tax is not None else _ZERO
            pay = inv.total_payable if inv.total_payable is not None else (before + tax)
            if inv.tax_breakdown:
                tb0 = inv.tax_breakdown[0]
                t_code, _, ok = map_tax_rate_code(tb0.rate_raw, tb0.rate)
            else:
                t_code, _, ok = "KCT", None, True
            if not ok and t_code:
                findings.append(
                    build_exporter_finding(
                        "EXP003_UNKNOWN_TAX_RATE",
                        evidence={"raw": t_code, "invoice": num},
                        source_ref=inv.file,
                    )
                )
            if has_neg:
                findings.append(
                    build_exporter_finding(
                        "EXP002_NEGATIVE_ADJUSTMENT",
                        evidence={"invoice": num},
                        source_ref=inv.file,
                    )
                )
            rows.append(
                {
                    "date": inv_date,
                    "template": tpl,
                    "series": ser,
                    "number": num,
                    "mst": mst,
                    "seller_name": seller_name,
                    "currency": curr,
                    "fx_rate": fx,
                    "item_code": "",
                    "description": _safe_str(f"Hóa đơn {ser}-{num}"),
                    "unit": "",
                    "quantity": Decimal("1"),
                    "unit_price": before,
                    "amount": before,
                    "tax_code": _safe_str(t_code),
                    "tax_amount": tax,
                    "total_payable": pay,
                    "note": _safe_str(inv.related_invoice.note if inv.related_invoice else ""),
                }
            )
            with money_context():
                tot_before += before
                tot_tax += tax
                tot_pay += pay
            continue

        inv_neg_logged = False
        for line in inv.lines:
            amt = _effective_line_amount(line)
            if amt < _ZERO and not inv_neg_logged:
                inv_neg_logged = True
                findings.append(
                    build_exporter_finding(
                        "EXP002_NEGATIVE_ADJUSTMENT",
                        evidence={"invoice": num},
                        source_ref=inv.file,
                    )
                )
            t_code, pct, ok = map_tax_rate_code(line.tax_rate_raw, line.tax_rate, line.tax_category)
            if not ok and t_code:
                findings.append(
                    build_exporter_finding(
                        "EXP003_UNKNOWN_TAX_RATE",
                        evidence={"raw": t_code, "invoice": num},
                        source_ref=inv.file,
                    )
                )
            tax_amt = _line_tax_amount(line, amt, pct)
            line_tot = amt + tax_amt
            qty = line.quantity if line.quantity is not None else Decimal("1")
            price = line.unit_price if line.unit_price is not None else amt
            rows.append(
                {
                    "date": inv_date,
                    "template": tpl,
                    "series": ser,
                    "number": num,
                    "mst": mst,
                    "seller_name": seller_name,
                    "currency": curr,
                    "fx_rate": fx,
                    "item_code": _safe_str(line.code),
                    "description": _safe_str(line.description),
                    "unit": _safe_str(line.unit),
                    "quantity": qty,
                    "unit_price": price,
                    "amount": amt,
                    "tax_code": _safe_str(t_code),
                    "tax_amount": tax_amt,
                    "total_payable": line_tot,
                    "note": line.nature.value,
                }
            )
            with money_context():
                tot_before += amt
                tot_tax += tax_amt
                tot_pay += line_tot

    return (
        rows,
        findings,
        money_sum([tot_before]),
        money_sum([tot_tax]),
        money_sum([tot_pay]),
    )


def export_accounting_xlsx(
    invoices: Sequence[Invoice],
    out_path: str | Path | None = None,
    *,
    config: ExportConfig | None = None,
) -> ExportResult:
    """Export normalized e-invoices into a MISA or Fast Accounting import ``.xlsx``."""
    cfg = config if config is not None else ExportConfig()

    rows, findings, tot_before, tot_tax, tot_pay = _collect_rows(invoices, cfg.granularity)
    resolved: Path | None = Path(out_path) if out_path is not None else None

    if resolved is not None:
        wb = openpyxl.Workbook()
        ws_data = wb.active
        assert ws_data is not None

        if cfg.target == "misa":
            ws_data.title = "MISA_Import"
            headers = (
                "Ngày hóa đơn",
                "Mẫu số HĐ",
                "Ký hiệu HĐ",
                "Số hóa đơn",
                "Mã số thuế NCC",
                "Tên nhà cung cấp",
                "Loại tiền",
                "Tỷ giá",
                "Mã hàng",
                "Diễn giải / Tên hàng",
                "ĐVT",
                "Số lượng",
                "Đơn giá",
                "Thành tiền",
                "Thuế suất GTGT",
                "Tiền thuế GTGT",
                "Tổng thanh toán",
                "Ghi chú",
            )
        else:
            ws_data.title = "FAST_Import"
            headers = (
                "Ngay_ct",
                "Mau_so",
                "Ky_hieu",
                "So_hd",
                "Ma_so_thue",
                "Ten_ncc",
                "Ma_nt",
                "Ty_gia",
                "Ma_vt",
                "Ten_vt_dien_giai",
                "Dvt",
                "So_luong",
                "Gia",
                "Tien",
                "Ma_thue",
                "Thue_gtgt",
                "Tong_tt",
                "Ghi_chu",
            )

        _style_header(ws_data, headers)
        text_cols = (1, 2, 3, 4, 5, 7, 9, 15)
        money_cols = (13, 14, 16, 17)
        qty_cols = (8, 12)
        keys = (
            "date",
            "template",
            "series",
            "number",
            "mst",
            "seller_name",
            "currency",
            "fx_rate",
            "item_code",
            "description",
            "unit",
            "quantity",
            "unit_price",
            "amount",
            "tax_code",
            "tax_amount",
            "total_payable",
            "note",
        )

        for r_idx, row_dict in enumerate(rows, start=2):
            for c_idx, key in enumerate(keys, start=1):
                raw_val = row_dict[key]
                cell_val: object = _excel_num(raw_val) if isinstance(raw_val, Decimal) else raw_val
                cell = ws_data.cell(row=r_idx, column=c_idx, value=cell_val)
                if c_idx in text_cols:
                    cell.number_format = "@"
                elif c_idx in money_cols:
                    cell.number_format = _MONEY_FMT
                elif c_idx in qty_cols:
                    cell.number_format = _QTY_INT_FMT if isinstance(cell_val, int) else _QTY_DEC_FMT

        ws_data.freeze_panes = "A2"
        _autosize(ws_data, len(headers))

        ws_guide = wb.create_sheet("Huong_Dan_Import")
        _write_guide_sheet(ws_guide, cfg.target, cfg, len(invoices), len(rows))
        save_workbook_deterministic(wb, resolved)

    return ExportResult(
        out_path=resolved,
        target=cfg.target,
        granularity=cfg.granularity,
        verification_status=cfg.verification_status,
        invoice_count=len(invoices),
        row_count=len(rows),
        total_before_tax_vnd=tot_before,
        total_tax_vnd=tot_tax,
        total_payable_vnd=tot_pay,
        findings=tuple(findings),
        metadata={
            "target": cfg.target,
            "granularity": cfg.granularity,
            "verification_status": cfg.verification_status,
        },
    )


def export_misa_xlsx(
    invoices: Sequence[Invoice],
    out_path: str | Path | None = None,
    *,
    granularity: Literal["line", "invoice"] = "line",
) -> ExportResult:
    """Export e-invoices into a MISA (AMIS/SME) import workbook."""
    return export_accounting_xlsx(
        invoices, out_path, config=ExportConfig(target="misa", granularity=granularity)
    )


def export_fast_xlsx(
    invoices: Sequence[Invoice],
    out_path: str | Path | None = None,
    *,
    granularity: Literal["line", "invoice"] = "line",
) -> ExportResult:
    """Export e-invoices into a Fast Accounting import workbook."""
    return export_accounting_xlsx(
        invoices, out_path, config=ExportConfig(target="fast", granularity=granularity)
    )


__all__ = [
    "export_accounting_xlsx",
    "export_fast_xlsx",
    "export_misa_xlsx",
    "map_tax_rate_code",
]
