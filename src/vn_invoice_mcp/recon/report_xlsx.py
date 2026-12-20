"""Deterministic 4-format reconciliation reports (`xlsx`, `json`, `md`, `csv`) & `apply_review`.

Key invariants:
- ZERO Python ``float`` literals, names, annotations, or ``int / int`` divisions anywhere.
- Internal sheet-quoting helper ``q(name)`` used for every Excel formula and ``DataValidation``
  (never ``openpyxl.utils.quote_sheetname``).
- ``wb.calculation.fullCalcOnLoad = True`` with live ``COUNTIFS``/``SUMIFS``/``IF``/``SUM``
  formulas referencing ``Xanh``, ``Vàng``, ``Đỏ`` filtering ``"Tính vào tổng hiệu lực" = "Có"``.
- Review dropdown lives in hidden column ``'Nhật ký'!$Z$2:$Z$4`` with ``formula1`` having NO
  leading ``=``. ``'Nhật ký'`` ``auto_filter`` and column widths stay strictly in ``A..E``.
- ``apply_review()`` enforces SHA-256 hash matching, ZIP/size safety, ``wb.close()`` in
  ``finally``, and synchronous fixed-point resolution for ``Sửa tay`` chains & swaps.
"""

from __future__ import annotations

import csv
import io
import json
import numbers
import re
import warnings
import zipfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import ValidationError

from vn_invoice_mcp import __version__
from vn_invoice_mcp.core.errors import ConfigurationError, build_finding, format_message
from vn_invoice_mcp.core.money import money_context, sanitize_spreadsheet_cell
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.recon import (
    MatchResult,
    MatchTier,
    ReasonCode,
    ReconResult,
    ReconSummary,
    Row,
)
from vn_invoice_mcp.recon.explain_diff import DiffExplanation, explain_diff
from vn_invoice_mcp.recon.row_ids import (
    RowIdMap,
    build_row_id_map,
    compute_result_input_hash,
    format_group_row_ids,
    get_group_member_refs,
    is_active_two_sided_group,
    normalize_row_id,
    resolve_match_ids,
    strip_spreadsheet_escape,
    to_effective_vnd,
)

ReportFormat = Literal["xlsx", "json", "md", "csv"]
SUPPORTED_REPORT_FORMATS: frozenset[str] = frozenset({"xlsx", "json", "md", "csv"})

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_FIXED_WORKBOOK_TS = datetime(2026, 1, 1, 0, 0, 0)
_DEFAULT_CREATED_AT = "N/A (deterministic)"
_STATE_TOKEN_KEY = "state_token"
_KEYWORDS_PREFIX = "vn-invoice-mcp"
_FX_COL_LETTERS: tuple[str, ...] = ("Q", "R", "S", "T")
_MAX_REVIEW_FILE_BYTES = 50 * 1024 * 1024
_MAX_REVIEW_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
_MAX_REVIEW_ZIP_ENTRIES = 2_000
_INPUT_HASH_LABEL = "SHA-256 đầu vào"

_MONEY_FMT_VND = "#,##0"
_MONEY_FMT_FX = "#,##0.00"
_PCT_FMT = "0.00%"
_SCORE_FMT = "0.00"

_FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_FONT_HEADER = Font(bold=True, color="FFFFFF")
_FONT_TITLE = Font(bold=True, size=13, color="1F4E78")
_FONT_SECTION = Font(bold=True, size=11, color="1F4E78")
_FONT_BOLD = Font(bold=True)

_TIER_STYLES: dict[MatchTier, tuple[PatternFill, Font]] = {
    MatchTier.GREEN: (
        PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid"),
        Font(color="006100"),
    ),
    MatchTier.YELLOW: (
        PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid"),
        Font(color="9C5700"),
    ),
    MatchTier.RED: (
        PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid"),
        Font(color="9C0006"),
    ),
}

_SHEET_SUMMARY = "Tổng hợp"
_SHEET_GREEN = "Xanh"
_SHEET_YELLOW = "Vàng"
_SHEET_RED = "Đỏ"
_SHEET_AUDIT = "Audit hóa đơn"
_SHEET_LOG = "Nhật ký"

_REVIEW_CHOICES: tuple[str, str, str] = ("Chấp nhận", "Từ chối", "Sửa tay")

_BASE_HEADERS: tuple[str, ...] = (
    "Match ID",
    "Cấp",
    "Row ID A",
    "Row ID B",
    "A-ref",
    "B-ref",
    "Tên A",
    "Tên B",
    "MST / CCCD",
    "Số hóa đơn / Khóa",
    "Ngày A",
    "Ngày B",
    "Δ ngày",
    "Tiền A (VND hiệu lực)",
    "Tiền B (VND hiệu lực)",
    "Δ",
    "Tiền tệ gốc A",
    "Tiền gốc A",
    "Tiền tệ gốc B",
    "Tiền gốc B",
    "Điểm",
    "Mã lý do",
    "Duyệt tay",
    "Tính vào tổng hiệu lực",
    "Bằng chứng / Ghi chú",
)
_YELLOW_EXTRA_HEADERS: tuple[str, ...] = ("Ứng viên thay thế",)
_REVIEW_HEADERS: tuple[str, ...] = ("Quyết định", "Ref sửa tay", "Ghi chú duyệt")
_LOG_HEADERS: tuple[str, ...] = ("Loại", "Mã", "Tham chiếu", "Chi tiết (VI)", "Chi tiết (EN)")
_AUDIT_HEADERS: tuple[str, ...] = (
    "Mức độ",
    "Mã",
    "Tham chiếu nguồn",
    "Thông báo (VI)",
    "Thông báo (EN)",
    "Bằng chứng (JSON)",
)


def q(name: str) -> str:
    """Quote an Excel worksheet name safely using single quotes."""
    return "'" + name.replace("'", "''") + "'"


def _excel_numeric(value: Decimal | None) -> int | Decimal | None:
    if value is None:
        return None
    if value == value.to_integral_value():
        return int(value)
    return value


def _dec_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == _ZERO:
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _safe_str(value: str | None, *, allow_signed_number: bool = False) -> str:
    if not value:
        return ""
    return sanitize_spreadsheet_cell(value, allow_signed_number=allow_signed_number)


_ABS_FILE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\[^\\/\r\n]+\\[^\\/\r\n]+[\\/]|//[^\\/\r\n]+/[^\\/\r\n]+/|"
    r"(?:(?<=^)|(?<=[\s\"'=;,({\[]))/)"
    r"(?:[^\\/\r\n\"'<>|*?#!:]+[\\/])*"
    r"([^\\/\r\n\"'<>|*?#!:]+?\.(?:xml|xlsx|xlsm|xls|csv|zip))",
    re.IGNORECASE,
)
_ZIP_INNER_PATH_RE = re.compile(
    r"(!/)(?:[^\\/\r\n\"'<>|*?#!:]+[\\/])+"
    r"([^\\/\r\n\"'<>|*?#!:]+?\.(?:xml|xlsx|xlsm|xls|csv|zip))",
    re.IGNORECASE,
)


def shorten_report_paths(raw: str | None) -> str:
    """Shorten absolute/UNC/nested-ZIP file paths to basenames anchored on known extensions."""
    if not raw:
        return ""
    cleaned = _ABS_FILE_PATH_RE.sub(r"\1", raw)
    return _ZIP_INNER_PATH_RE.sub(r"\1\2", cleaned)


def _shorten_json_tree(obj: Any) -> Any:
    if isinstance(obj, str):
        return shorten_report_paths(obj)
    if isinstance(obj, list):
        return [_shorten_json_tree(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _shorten_json_tree(v) for k, v in obj.items()}
    return obj


def _load_review_workbook(path: Path) -> openpyxl.Workbook:
    """Load workbook while suppressing only openpyxl's Data Validation extension UserWarning."""
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*Data Validation extension.*",
            category=UserWarning,
        )
        return openpyxl.load_workbook(path, data_only=False, read_only=False, keep_links=False)


def _cell_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return _dec_str(value) or "0"
    if isinstance(value, numbers.Real):
        with money_context():
            dec = Decimal(str(value))
            return _dec_str(dec) or "0"
    return str(value)


def _style_header_row(ws: Worksheet, row_idx: int, col_count: int) -> None:
    for col_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.fill = _FILL_HEADER
        cell.font = _FONT_HEADER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _auto_fit_columns(
    ws: Worksheet,
    *,
    max_col: int,
    min_width: int = 10,
    max_width: int = 48,
) -> None:
    """Auto-fit columns strictly within `1..max_col` using integer arithmetic only."""
    for col_idx in range(1, max_col + 1):
        longest = min_width
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            text = str(val)
            if text.startswith("="):
                continue
            # Add +4 extra padding on header row so AutoFilter arrow never overlaps text.
            pad = 7 if row_idx == 1 else 3
            candidate = len(text) + pad
            if candidate > max_width:
                longest = max_width
                break
            if candidate > longest:
                longest = candidate
        ws.column_dimensions[get_column_letter(col_idx)].width = longest


def _upsert_keyword_token(existing: str | None, key: str, value: str) -> str:
    """Insert or replace `key=value` inside semicolon-delimited workbook keywords."""
    raw_parts = [part.strip() for part in (existing or "").split(";") if part.strip()]
    prefix = f"{key}="
    kept = [part for part in raw_parts if not part.startswith(prefix)]
    if not kept:
        kept.append(_KEYWORDS_PREFIX)
    kept.append(f"{prefix}{value}")
    return ";".join(kept)


def _extract_keyword_token(keywords: str | None, key: str) -> str:
    """Extract `value` for `key=value` from semicolon-delimited workbook keywords."""
    prefix = f"{key}="
    for part in (keywords or "").split(";"):
        cleaned = part.strip()
        if cleaned.startswith(prefix):
            return cleaned[len(prefix) :].strip()
    return ""


def _primary_key_display(row_a: Row | None, row_b: Row | None) -> tuple[str, str]:
    tax = (row_a.tax_code_root if row_a else None) or (row_b.tax_code_root if row_b else None) or ""
    key_ref = ""
    for r in (row_a, row_b):
        if r is None:
            continue
        if r.invoice_no_norm:
            key_ref = f"{r.symbol_norm or ''}/{r.invoice_no_norm}".lstrip("/")
            break
        if r.keys.get("ticket_no"):
            key_ref = r.keys["ticket_no"]
            break
        if r.keys.get("booking_code"):
            key_ref = r.keys["booking_code"]
            break
    return tax, key_ref


@dataclass(frozen=True, slots=True)
class _DisplayRow:
    tier: MatchTier
    match_id: str
    level: str
    row_id_a: str
    row_id_b: str
    a_ref: str
    b_ref: str
    a_name: str
    b_name: str
    tax_id: str
    key_display: str
    date_a: str
    date_b: str
    date_diff: int | None
    eff_a: Decimal | None
    eff_b: Decimal | None
    delta: Decimal | None
    cur_a: str
    raw_a: Decimal | None
    cur_b: str
    raw_b: Decimal | None
    score: Decimal
    reason_code: str
    manual_override: bool
    include_in_total: bool
    evidence_note: str
    alternatives_text: str


def _format_alternatives(
    match: MatchResult,
    id_map: RowIdMap,
) -> str:
    if not match.alternatives:
        return ""
    parts: list[str] = []
    for alt in match.alternatives:
        ra = id_map.a_ref_to_id.get(alt.a_ref, alt.a_ref)
        rb = id_map.b_ref_to_id.get(alt.b_ref, alt.b_ref)
        parts.append(f"{ra}<->{rb} ({_dec_str(alt.total_score) or '0'})")
    return "; ".join(parts)


def _evidence_summary(match: MatchResult, extra_note: str = "") -> str:
    parts: list[str] = []
    if match.review_note:
        parts.append(f"note={match.review_note}")
    if extra_note:
        parts.append(extra_note)
    for k in sorted(match.evidence):
        if k in ("member_refs_a", "member_refs_b"):
            continue
        parts.append(f"{k}={shorten_report_paths(match.evidence[k])}")
    return "; ".join(parts)


def _build_display_rows(result: ReconResult) -> list[_DisplayRow]:
    id_map = build_row_id_map(result)
    row_mids, grp_mids = resolve_match_ids(result)
    rows_a_by_ref: dict[str, Row] = {r.ref: r for r in result.rows_a}
    rows_b_by_ref: dict[str, Row] = {r.ref: r for r in result.rows_b}

    covered_a: set[str] = set()
    covered_b: set[str] = set()
    display_rows: list[_DisplayRow] = []

    # Step 1: Active two-sided group matches
    for g_idx, g in enumerate(result.group_matches):
        if not is_active_two_sided_group(g, result.row_matches):
            continue
        gid = grp_mids[g_idx]
        members_a = get_group_member_refs(g, "a")
        members_b = get_group_member_refs(g, "b")
        covered_a.update(members_a)
        covered_b.update(members_b)

        conv_a = True
        sum_a = _ZERO
        if members_a and all(ref in rows_a_by_ref for ref in members_a):
            with money_context():
                for ref in members_a:
                    ra = rows_a_by_ref[ref]
                    eff = to_effective_vnd(ra.amount, ra.currency, ra.fx_rate)
                    if ra.amount is not None and eff is None:
                        conv_a = False
                    elif eff is not None:
                        sum_a += eff
        else:
            eff_ga = to_effective_vnd(g.a_amount, g.a_currency or g.currency, g.a_fx_rate)
            if g.a_amount is not None and eff_ga is None:
                conv_a = False
            elif eff_ga is not None:
                sum_a = eff_ga

        conv_b = True
        sum_b = _ZERO
        if members_b and all(ref in rows_b_by_ref for ref in members_b):
            with money_context():
                for ref in members_b:
                    rb = rows_b_by_ref[ref]
                    eff_b = to_effective_vnd(rb.amount, rb.currency, rb.fx_rate)
                    if rb.amount is not None and eff_b is None:
                        conv_b = False
                    elif eff_b is not None:
                        sum_b += eff_b
        else:
            eff_gb = to_effective_vnd(g.b_amount, g.b_currency or g.currency, g.b_fx_rate)
            if g.b_amount is not None and eff_gb is None:
                conv_b = False
            elif eff_gb is not None:
                sum_b = eff_gb

        include = conv_a and conv_b
        rep_a = rows_a_by_ref.get(members_a[0]) if members_a else None
        rep_b = rows_b_by_ref.get(members_b[0]) if members_b else None
        tax_id, key_disp = _primary_key_display(rep_a, rep_b)
        with money_context():
            delta_g = (sum_a - sum_b) if include else None
        extra_note = "" if include else "unconverted_fx"
        display_rows.append(
            _DisplayRow(
                tier=g.tier,
                match_id=gid,
                level="group",
                row_id_a=format_group_row_ids(members_a, id_map.a_ref_to_id),
                row_id_b=format_group_row_ids(members_b, id_map.b_ref_to_id),
                a_ref=shorten_report_paths(g.a_ref),
                b_ref=shorten_report_paths(g.b_ref),
                a_name=g.a_name or "",
                b_name=g.b_name or "",
                tax_id=tax_id,
                key_display=key_disp,
                date_a=rep_a.row_date.isoformat() if rep_a and rep_a.row_date else "",
                date_b=rep_b.row_date.isoformat() if rep_b and rep_b.row_date else "",
                date_diff=g.date_diff_days,
                eff_a=sum_a if conv_a else None,
                eff_b=sum_b if conv_b else None,
                delta=delta_g,
                cur_a=(g.a_currency or g.currency or "VND").upper(),
                raw_a=g.a_amount,
                cur_b=(g.b_currency or g.currency or "VND").upper(),
                raw_b=g.b_amount,
                score=g.score,
                reason_code=g.reason_code.value,
                manual_override=g.manual_override,
                include_in_total=include,
                evidence_note=_evidence_summary(g, extra_note),
                alternatives_text=_format_alternatives(g, id_map),
            )
        )

    # Step 2: Row-level matches (member rows inside active 2-sided groups stay visible with "Không")
    for r_idx, m in enumerate(result.row_matches):
        mid = row_mids[r_idx]
        ra_opt: Row | None = rows_a_by_ref.get(m.a_ref) if m.a_ref else None
        rb_opt: Row | None = rows_b_by_ref.get(m.b_ref) if m.b_ref else None
        rid_a = id_map.a_ref_to_id.get(m.a_ref, m.a_ref) if m.a_ref else ""
        rid_b = id_map.b_ref_to_id.get(m.b_ref, m.b_ref) if m.b_ref else ""
        tax_id, key_disp = _primary_key_display(ra_opt, rb_opt)

        raw_a = ra_opt.amount if ra_opt is not None else m.a_amount
        cur_a = (
            (ra_opt.currency if ra_opt is not None else (m.a_currency or m.currency))
            if m.a_ref
            else ""
        ).upper()
        fx_a = ra_opt.fx_rate if ra_opt is not None else m.a_fx_rate
        raw_b = rb_opt.amount if rb_opt is not None else m.b_amount
        cur_b = (
            (rb_opt.currency if rb_opt is not None else (m.b_currency or m.currency))
            if m.b_ref
            else ""
        ).upper()
        fx_b = rb_opt.fx_rate if rb_opt is not None else m.b_fx_rate

        eff_a_full = to_effective_vnd(raw_a, cur_a, fx_a) if m.a_ref else None
        eff_b_full = to_effective_vnd(raw_b, cur_b, fx_b) if m.b_ref else None
        a_unconv = bool(m.a_ref and raw_a is not None and eff_a_full is None)
        b_unconv = bool(m.b_ref and raw_b is not None and eff_b_full is None)

        include = True
        extra_note = ""
        disp_eff_a = eff_a_full
        disp_eff_b = eff_b_full
        delta: Decimal | None = None

        if m.reason_code == ReasonCode.R_RED_REPLACED_OR_CANCELLED:
            include = False
            extra_note = "excluded_replaced_or_cancelled"
        elif m.a_ref and m.b_ref:
            a_cov = m.a_ref in covered_a
            b_cov = m.b_ref in covered_b
            if a_cov and b_cov:
                include = False
                extra_note = "counted_in_group_match"
            elif a_cov and not b_cov:
                disp_eff_a = None
                if b_unconv:
                    include = False
                    extra_note = "unconverted_fx; a_in_group"
                else:
                    amt_b = eff_b_full if eff_b_full is not None else _ZERO
                    delta = -amt_b
                    extra_note = "a_counted_in_group"
            elif b_cov and not a_cov:
                disp_eff_b = None
                if a_unconv:
                    include = False
                    extra_note = "unconverted_fx; b_in_group"
                else:
                    amt_a = eff_a_full if eff_a_full is not None else _ZERO
                    delta = amt_a
                    extra_note = "b_counted_in_group"
            elif a_unconv or b_unconv:
                include = False
                extra_note = "unconverted_fx"
            else:
                amt_a = eff_a_full if eff_a_full is not None else _ZERO
                amt_b = eff_b_full if eff_b_full is not None else _ZERO
                with money_context():
                    delta = amt_a - amt_b
        elif m.a_ref:
            if m.a_ref in covered_a:
                include = False
                extra_note = "counted_in_group_match"
            elif a_unconv:
                include = False
                extra_note = "unconverted_fx"
            else:
                amt_a = eff_a_full if eff_a_full is not None else _ZERO
                delta = amt_a
        elif m.b_ref:
            if m.b_ref in covered_b:
                include = False
                extra_note = "counted_in_group_match"
            elif b_unconv:
                include = False
                extra_note = "unconverted_fx"
            else:
                amt_b = eff_b_full if eff_b_full is not None else _ZERO
                delta = -amt_b

        display_rows.append(
            _DisplayRow(
                tier=m.tier,
                match_id=mid,
                level="row",
                row_id_a=rid_a,
                row_id_b=rid_b,
                a_ref=shorten_report_paths(m.a_ref),
                b_ref=shorten_report_paths(m.b_ref),
                a_name=m.a_name or "",
                b_name=m.b_name or "",
                tax_id=tax_id,
                key_display=key_disp,
                date_a=ra_opt.row_date.isoformat() if ra_opt and ra_opt.row_date else "",
                date_b=rb_opt.row_date.isoformat() if rb_opt and rb_opt.row_date else "",
                date_diff=m.date_diff_days,
                eff_a=disp_eff_a if not a_unconv else None,
                eff_b=disp_eff_b if not b_unconv else None,
                delta=delta,
                cur_a=cur_a,
                raw_a=raw_a,
                cur_b=cur_b,
                raw_b=raw_b,
                score=m.score,
                reason_code=m.reason_code.value,
                manual_override=m.manual_override,
                include_in_total=include,
                evidence_note=_evidence_summary(m, extra_note),
                alternatives_text=_format_alternatives(m, id_map),
            )
        )

    return display_rows


def _write_tier_sheet(
    ws: Worksheet,
    tier: MatchTier,
    rows: Sequence[_DisplayRow],
    *,
    review_sheet: bool,
    log_sheet_name: str,
    hide_fx_cols: bool = False,
) -> None:
    headers = list(_BASE_HEADERS)
    if tier == MatchTier.YELLOW:
        headers.extend(_YELLOW_EXTRA_HEADERS)
        if review_sheet:
            headers.extend(_REVIEW_HEADERS)

    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    fill, font = _TIER_STYLES[tier]
    for dr in rows:
        values: list[Any] = [
            _safe_str(dr.match_id),
            _safe_str(dr.level),
            _safe_str(dr.row_id_a),
            _safe_str(dr.row_id_b),
            _safe_str(dr.a_ref),
            _safe_str(dr.b_ref),
            _safe_str(dr.a_name),
            _safe_str(dr.b_name),
            _safe_str(dr.tax_id),
            _safe_str(dr.key_display),
            _safe_str(dr.date_a),
            _safe_str(dr.date_b),
            dr.date_diff,
            _excel_numeric(dr.eff_a),
            _excel_numeric(dr.eff_b),
            _excel_numeric(dr.delta),
            _safe_str(dr.cur_a),
            _excel_numeric(dr.raw_a),
            _safe_str(dr.cur_b),
            _excel_numeric(dr.raw_b),
            _excel_numeric(dr.score),
            _safe_str(dr.reason_code),
            "Có" if dr.manual_override else "Không",
            "Có" if dr.include_in_total else "Không",
            _safe_str(dr.evidence_note),
        ]
        if tier == MatchTier.YELLOW:
            values.append(_safe_str(dr.alternatives_text))
            if review_sheet:
                values.extend(["", "", ""])
        ws.append(values)
        r_idx = ws.max_row

        for text_col in (1, 3, 4, 9, 10):
            ws.cell(row=r_idx, column=text_col).number_format = "@"
        for money_col in (14, 15, 16):
            cell = ws.cell(row=r_idx, column=money_col)
            if cell.value is not None:
                cell.number_format = _MONEY_FMT_VND
        if ws.cell(row=r_idx, column=18).value is not None:
            ws.cell(row=r_idx, column=18).number_format = (
                _MONEY_FMT_VND if dr.cur_a == "VND" else _MONEY_FMT_FX
            )
        if ws.cell(row=r_idx, column=20).value is not None:
            ws.cell(row=r_idx, column=20).number_format = (
                _MONEY_FMT_VND if dr.cur_b == "VND" else _MONEY_FMT_FX
            )
        ws.cell(row=r_idx, column=21).number_format = _SCORE_FMT

        # Apply tier styling to Match ID and Reason Code columns
        for styled_col in (1, 22):
            c = ws.cell(row=r_idx, column=styled_col)
            c.fill = fill
            c.font = font

        if tier == MatchTier.YELLOW and review_sheet:
            ws.cell(row=r_idx, column=28).number_format = "@"

    ws.freeze_panes = "A2"
    last_col = get_column_letter(len(headers))
    ws.auto_filter.ref = f"A1:{last_col}{max(ws.max_row, 1)}"
    _auto_fit_columns(ws, max_col=len(headers))

    for col_letter in _FX_COL_LETTERS:
        dim = ws.column_dimensions[col_letter]
        if hide_fx_cols:
            dim.hidden = True
            dim.outline_level = 1
        else:
            dim.hidden = False

    if tier == MatchTier.YELLOW and review_sheet and len(rows) > 0:
        end_row = 1 + len(rows)
        dv = DataValidation(
            type="list",
            formula1=f"{q(log_sheet_name)}!$Z$2:$Z$4",
            allow_blank=True,
        )
        dv.add(f"AA2:AA{end_row}")
        ws.add_data_validation(dv)


def _write_audit_sheet(
    ws: Worksheet,
    result: ReconResult,
    audit_findings: Sequence[Finding],
) -> None:
    ws.append(list(_AUDIT_HEADERS))
    _style_header_row(ws, 1, len(_AUDIT_HEADERS))

    combined: list[Finding] = list(audit_findings)
    seen = {(f.code, f.severity.value, f.source_ref, f.message_en) for f in combined}
    for f in result.findings:
        if f.code.startswith("A"):
            sig = (f.code, f.severity.value, f.source_ref, f.message_en)
            if sig not in seen:
                seen.add(sig)
                combined.append(f)

    combined.sort(key=lambda f: (f.code, f.severity.value, f.source_ref, f.message_en))
    for f in combined:
        ev_json = json.dumps(
            _shorten_json_tree(dict(sorted(f.evidence.items()))),
            ensure_ascii=False,
            sort_keys=True,
        )
        ws.append(
            [
                _safe_str(f.severity.value),
                _safe_str(f.code),
                _safe_str(shorten_report_paths(f.source_ref)),
                _safe_str(shorten_report_paths(f.message_vi)),
                _safe_str(shorten_report_paths(f.message_en)),
                _safe_str(ev_json),
            ]
        )

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(_AUDIT_HEADERS))}{max(ws.max_row, 1)}"
    _auto_fit_columns(ws, max_col=len(_AUDIT_HEADERS))


def _write_log_sheet(
    ws: Worksheet,
    result: ReconResult,
    *,
    review_sheet: bool,
    source_logs: Sequence[Mapping[str, str]] = (),
    state_token: str = "",
) -> None:
    ws.append(list(_LOG_HEADERS))
    _style_header_row(ws, 1, len(_LOG_HEADERS))

    for meta_key in sorted(result.source_metadata):
        safe_meta = shorten_report_paths(result.source_metadata[meta_key])
        ws.append(
            [
                "SOURCE",
                _safe_str(meta_key),
                "",
                _safe_str(safe_meta),
                _safe_str(safe_meta),
            ]
        )
    for log_entry in source_logs:
        ws.append(
            [
                _safe_str(log_entry.get("kind", "SOURCE")),
                _safe_str(log_entry.get("code", "")),
                _safe_str(shorten_report_paths(log_entry.get("ref", ""))),
                _safe_str(
                    shorten_report_paths(log_entry.get("detail_vi", log_entry.get("detail", "")))
                ),
                _safe_str(
                    shorten_report_paths(log_entry.get("detail_en", log_entry.get("detail", "")))
                ),
            ]
        )
    if result.summary.skipped_summary_a > 0:
        ws.append(
            [
                "SKIPPED",
                "SUMMARY_A",
                "A",
                f"Bỏ qua {result.summary.skipped_summary_a} dòng tổng cộng phía A.",
                f"Skipped {result.summary.skipped_summary_a} summary row(s) on side A.",
            ]
        )
    if result.summary.skipped_summary_b > 0:
        ws.append(
            [
                "SKIPPED",
                "SUMMARY_B",
                "B",
                f"Bỏ qua {result.summary.skipped_summary_b} dòng tổng cộng phía B.",
                f"Skipped {result.summary.skipped_summary_b} summary row(s) on side B.",
            ]
        )
    for entry in result.skipped_rows_log:
        ws.append(
            [
                _safe_str(entry.get("kind", "SKIPPED")),
                _safe_str(entry.get("code", "")),
                _safe_str(shorten_report_paths(entry.get("ref", ""))),
                _safe_str(shorten_report_paths(entry.get("reason_vi", entry.get("reason", "")))),
                _safe_str(shorten_report_paths(entry.get("reason_en", entry.get("reason", "")))),
            ]
        )
    for f in result.findings:
        ws.append(
            [
                _safe_str(f.severity.value),
                _safe_str(f.code),
                _safe_str(shorten_report_paths(f.source_ref)),
                _safe_str(shorten_report_paths(f.message_vi)),
                _safe_str(shorten_report_paths(f.message_en)),
            ]
        )

    ws.freeze_panes = "A2"
    table_max_row = max(ws.max_row, 1)
    ws.auto_filter.ref = f"A1:E{table_max_row}"
    _auto_fit_columns(ws, max_col=len(_LOG_HEADERS))

    if review_sheet:
        ws["Z1"] = "Danh sách quyết định"
        for offset, choice in enumerate(_REVIEW_CHOICES, start=2):
            ws.cell(row=offset, column=26, value=choice)
        if state_token:
            token_cell = ws["Z5"]
            token_cell.value = state_token
            token_cell.number_format = "@"
        ws.column_dimensions["Z"].hidden = True


def _write_summary_sheet(
    ws: Worksheet,
    result: ReconResult,
    diff: DiffExplanation,
    *,
    green_rows: int,
    yellow_rows: int,
    red_rows: int,
    input_hash: str,
    review_sheet: bool,
    generated_at: str | None,
) -> None:
    ws["A1"] = "Báo cáo đối soát hóa đơn 3 màu (vn-invoice-mcp)"
    ws["A1"].font = _FONT_TITLE
    ws["A2"] = "Phiên bản"
    ws["B2"] = __version__
    ws["A3"] = _INPUT_HASH_LABEL
    hash_cell = ws["B3"]
    hash_cell.value = input_hash
    hash_cell.number_format = "@"
    ws["A4"] = "Thời điểm tạo"
    ws["B4"] = _safe_str(generated_at) if generated_at else ""
    ws["A5"] = "Chế độ review"
    ws["B5"] = "Có" if review_sheet else "Không"

    ws.cell(row=7, column=1, value="Màu")
    ws.cell(row=7, column=2, value="Số dòng hiệu lực")
    ws.cell(row=7, column=3, value="Tổng tiền A (VND)")
    ws.cell(row=7, column=4, value="Tổng tiền B (VND)")
    ws.cell(row=7, column=5, value="Chênh lệch Δ (VND)")
    _style_header_row(ws, 7, 5)

    tier_defs: tuple[tuple[int, str, str, int], ...] = (
        (8, "Xanh", _SHEET_GREEN, green_rows),
        (9, "Vàng", _SHEET_YELLOW, yellow_rows),
        (10, "Đỏ", _SHEET_RED, red_rows),
    )
    for r_idx, label, sheet_name, count in tier_defs:
        ws.cell(row=r_idx, column=1, value=label)
        if count > 0:
            end_r = 1 + count
            qs = q(sheet_name)
            ws.cell(
                row=r_idx,
                column=2,
                value=f'=COUNTIFS({qs}!$X$2:$X${end_r},"Có")',
            )
            ws.cell(
                row=r_idx,
                column=3,
                value=f'=SUMIFS({qs}!$N$2:$N${end_r},{qs}!$X$2:$X${end_r},"Có")',
            )
            ws.cell(
                row=r_idx,
                column=4,
                value=f'=SUMIFS({qs}!$O$2:$O${end_r},{qs}!$X$2:$X${end_r},"Có")',
            )
            ws.cell(
                row=r_idx,
                column=5,
                value=f'=SUMIFS({qs}!$P$2:$P${end_r},{qs}!$X$2:$X${end_r},"Có")',
            )
        else:
            for col in (2, 3, 4, 5):
                ws.cell(row=r_idx, column=col, value=0)
        ws.cell(row=r_idx, column=2).number_format = _MONEY_FMT_VND
        for col in (3, 4, 5):
            ws.cell(row=r_idx, column=col).number_format = _MONEY_FMT_VND

    ws.cell(row=11, column=1, value="Tổng cộng").font = _FONT_BOLD
    for col, col_let in ((2, "B"), (3, "C"), (4, "D"), (5, "E")):
        cell = ws.cell(row=11, column=col, value=f"=SUM({col_let}8:{col_let}10)")
        cell.font = _FONT_BOLD
        cell.number_format = _MONEY_FMT_VND

    ws.cell(row=12, column=1, value="Tỷ lệ khớp").font = _FONT_BOLD
    rate_cell = ws.cell(row=12, column=2, value="=IF(B11=0,0,B8/B11)")
    rate_cell.font = _FONT_BOLD
    rate_cell.number_format = _PCT_FMT

    # Explain-diff decomposition
    exp_start = 14
    ws.cell(
        row=exp_start, column=1, value="Giải thích chênh lệch (VND hiệu lực)"
    ).font = _FONT_SECTION
    ws.cell(row=exp_start + 1, column=1, value="Thành phần")
    ws.cell(row=exp_start + 1, column=2, value="Giá trị (VND)")
    ws.cell(row=exp_start + 1, column=3, value="Số mục")
    _style_header_row(ws, exp_start + 1, 3)

    exp_rows: list[tuple[str, Decimal, int | str]] = [
        ("Tổng A hiệu lực", diff.total_a, result.summary.rows_a_count),
        ("Tổng B hiệu lực", diff.total_b, result.summary.rows_b_count),
        ("Chênh lệch tổng (A - B)", diff.total_diff, "-"),
        ("Δ các cặp 1-1 hiệu lực", diff.pair_deltas_sum, len(diff.pair_deltas)),
        ("Δ các cụm nhóm G- hiệu lực", diff.group_deltas_sum, len(diff.group_deltas)),
        ("Thiếu ở B (+)", diff.missing_in_b_sum, len(diff.missing_in_b)),
        ("Trùng ở A (+)", diff.duplicate_in_a_sum, len(diff.duplicate_in_a)),
        ("Thiếu ở A (−)", -diff.missing_in_a_sum, len(diff.missing_in_a)),
        ("Trùng ở B (−)", -diff.duplicate_in_b_sum, len(diff.duplicate_in_b)),
        ("Tổng đã giải thích", diff.explained_diff, "-"),
        ("Phần dư chưa giải thích", diff.unexplained_residual, "-"),
    ]
    cur_r = exp_start + 2
    for label, val, cnt in exp_rows:
        ws.cell(row=cur_r, column=1, value=label)
        c_val = ws.cell(row=cur_r, column=2, value=_excel_numeric(val))
        c_val.number_format = _MONEY_FMT_VND
        c_cnt = ws.cell(row=cur_r, column=3, value=cnt)
        if cnt == "-":
            c_cnt.alignment = Alignment(horizontal="center")
        cur_r += 1
    ws.cell(row=cur_r, column=1, value="Đã giải thích đầy đủ")
    ws.cell(row=cur_r, column=2, value="Có" if diff.is_fully_explained else "Không")
    cur_r += 1
    ws.cell(row=cur_r, column=1, value="Hóa đơn thay thế/hủy đã loại trừ")
    ws.cell(row=cur_r, column=2, value=diff.excluded_replaced_count)
    cur_r += 2

    # Unconverted FX table
    if diff.unconverted_fx:
        ws.cell(row=cur_r, column=1, value="Ngoại tệ chưa có tỷ giá quy đổi").font = _FONT_SECTION
        cur_r += 1
        for col_i, h in enumerate(
            ("Tiền tệ", "Số dòng A", "Tổng gốc A", "Số dòng B", "Tổng gốc B"), start=1
        ):
            ws.cell(row=cur_r, column=col_i, value=h)
        _style_header_row(ws, cur_r, 5)
        cur_r += 1
        for cur_code, bucket in sorted(diff.unconverted_fx.items()):
            ws.cell(row=cur_r, column=1, value=_safe_str(cur_code))
            ws.cell(row=cur_r, column=2, value=bucket.count_a)
            ca = ws.cell(row=cur_r, column=3, value=_excel_numeric(bucket.sum_a))
            ca.number_format = _MONEY_FMT_FX
            ws.cell(row=cur_r, column=4, value=bucket.count_b)
            cb = ws.cell(row=cur_r, column=5, value=_excel_numeric(bucket.sum_b))
            cb.number_format = _MONEY_FMT_FX
            cur_r += 1
        cur_r += 1

    # Missing by company
    ws.cell(row=cur_r, column=1, value="Tìm công ty thiếu").font = _FONT_SECTION
    cur_r += 1
    for col_i, h in enumerate(
        ("Mã công ty", "Tên công ty", "Phía thiếu", "Số dòng", "Row IDs", "Tổng tiền (VND)"),
        start=1,
    ):
        ws.cell(row=cur_r, column=col_i, value=h)
    _style_header_row(ws, cur_r, 6)
    cur_r += 1
    for comp in diff.missing_by_company:
        ws.cell(
            row=cur_r, column=1, value=_safe_str(shorten_report_paths(comp.company_key))
        ).number_format = "@"
        ws.cell(row=cur_r, column=2, value=_safe_str(shorten_report_paths(comp.company_name)))
        side_label = "Thiếu ở B" if comp.missing_side == "missing_in_b" else "Thiếu ở A"
        ws.cell(row=cur_r, column=3, value=side_label)
        ws.cell(row=cur_r, column=4, value=comp.row_count)
        ws.cell(row=cur_r, column=5, value=_safe_str(";".join(comp.row_ids))).number_format = "@"
        ct = ws.cell(row=cur_r, column=6, value=_excel_numeric(comp.total_amount_vnd))
        ct.number_format = _MONEY_FMT_VND
        cur_r += 1
    cur_r += 1

    # MITM suggestions
    ws.cell(row=cur_r, column=1, value="Gợi ý tập con (MITM)").font = _FONT_SECTION
    ws.cell(row=cur_r, column=2, value="Gợi ý, không phải kết luận")
    cur_r += 1
    if diff.mitm.truncated:
        ws.cell(row=cur_r, column=1, value="Giới hạn MITM")
        ws.cell(
            row=cur_r,
            column=2,
            value=_safe_str(shorten_report_paths(diff.mitm.truncated_reason or "truncated")),
        )
        cur_r += 1
    for sug in diff.mitm.suggestions:
        ws.cell(row=cur_r, column=1, value=_safe_str(";".join(sug.row_ids))).number_format = "@"
        cs = ws.cell(row=cur_r, column=2, value=_excel_numeric(sug.sum_vnd))
        cs.number_format = _MONEY_FMT_VND
        ws.cell(row=cur_r, column=3, value=sug.disclaimer_vi)
        cur_r += 1
    cur_r += 1

    # Tolerance config (D010)
    cfg = result.config
    ws.cell(row=cur_r, column=1, value="Cấu hình dung sai (D010)").font = _FONT_SECTION
    cur_r += 1
    ws.cell(row=cur_r, column=1, value="Tham số")
    ws.cell(row=cur_r, column=2, value="Giá trị")
    _style_header_row(ws, cur_r, 2)
    cur_r += 1
    tol_items: tuple[tuple[str, Any], ...] = (
        ("tol_green_vnd", _excel_numeric(cfg.tol_green_vnd)),
        ("tol_yellow_vnd", _excel_numeric(cfg.tol_yellow_vnd)),
        ("date_tol_green_days", cfg.date_tol_green_days),
        ("date_tol_days", cfg.date_tol_days),
        ("green_min_score", _excel_numeric(cfg.green_min_score)),
        ("yellow_min_score", _excel_numeric(cfg.yellow_min_score)),
        ("multi_candidate_gap", _excel_numeric(cfg.multi_candidate_gap)),
    )
    for param, val in tol_items:
        ws.cell(row=cur_r, column=1, value=param)
        ws.cell(row=cur_r, column=2, value=val)
        cur_r += 1

    ws.freeze_panes = "A2"
    _auto_fit_columns(ws, max_col=6)


def build_recon_workbook(
    result: ReconResult,
    *,
    diff: DiffExplanation | None = None,
    review_sheet: bool = False,
    audit_findings: Sequence[Finding] = (),
    generated_at: str | None = None,
    created_at: str | None = None,
    source_logs: Sequence[Mapping[str, str]] = (),
) -> openpyxl.Workbook:
    """Build the 6-sheet Excel reconciliation workbook with live formulas & optional review UI."""
    resolved_diff = diff if diff is not None else explain_diff(result)
    input_hash = compute_result_input_hash(result)
    effective_created_at = (
        created_at
        if created_at is not None
        else (generated_at if generated_at is not None else _DEFAULT_CREATED_AT)
    )

    display_rows = _build_display_rows(result)
    green_rows = [r for r in display_rows if r.tier == MatchTier.GREEN]
    yellow_rows = [r for r in display_rows if r.tier == MatchTier.YELLOW]
    red_rows = [r for r in display_rows if r.tier == MatchTier.RED]
    all_vnd = not any(
        (r.cur_a and r.cur_a.strip().upper() != "VND")
        or (r.cur_b and r.cur_b.strip().upper() != "VND")
        for r in display_rows
    )

    wb = openpyxl.Workbook()
    wb.properties.created = _FIXED_WORKBOOK_TS
    wb.properties.modified = _FIXED_WORKBOOK_TS
    if review_sheet:
        wb.properties.keywords = _upsert_keyword_token(
            wb.properties.keywords,
            _STATE_TOKEN_KEY,
            input_hash,
        )
    wb.calculation.fullCalcOnLoad = True

    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = _SHEET_SUMMARY
    ws_green = wb.create_sheet(title=_SHEET_GREEN)
    ws_yellow = wb.create_sheet(title=_SHEET_YELLOW)
    ws_red = wb.create_sheet(title=_SHEET_RED)
    ws_audit = wb.create_sheet(title=_SHEET_AUDIT)
    ws_log = wb.create_sheet(title=_SHEET_LOG)

    _write_summary_sheet(
        ws_sum,
        result,
        resolved_diff,
        green_rows=len(green_rows),
        yellow_rows=len(yellow_rows),
        red_rows=len(red_rows),
        input_hash=input_hash,
        review_sheet=review_sheet,
        generated_at=effective_created_at,
    )
    _write_tier_sheet(
        ws_green,
        MatchTier.GREEN,
        green_rows,
        review_sheet=False,
        log_sheet_name=_SHEET_LOG,
        hide_fx_cols=all_vnd,
    )
    _write_tier_sheet(
        ws_yellow,
        MatchTier.YELLOW,
        yellow_rows,
        review_sheet=review_sheet,
        log_sheet_name=_SHEET_LOG,
        hide_fx_cols=all_vnd,
    )
    _write_tier_sheet(
        ws_red,
        MatchTier.RED,
        red_rows,
        review_sheet=False,
        log_sheet_name=_SHEET_LOG,
        hide_fx_cols=all_vnd,
    )
    _write_audit_sheet(ws_audit, result, audit_findings)
    _write_log_sheet(
        ws_log,
        result,
        review_sheet=review_sheet,
        source_logs=source_logs,
        state_token=input_hash,
    )
    return wb


def render_recon_json(
    result: ReconResult,
    *,
    diff: DiffExplanation | None = None,
    generated_at: str | None = None,
) -> str:
    """Render deterministic unsanitized JSON allowing lossless round-trip to `ReconResult`."""
    resolved_diff = diff if diff is not None else explain_diff(result)
    payload: dict[str, Any] = {
        "schema_version": "vninv-recon-v1",
        "tool_version": __version__,
        "generated_at": generated_at,
        "input_hash": compute_result_input_hash(result),
        "recon_result": _shorten_json_tree(result.model_dump(mode="json")),
        "explain_diff": _shorten_json_tree(resolved_diff.model_dump(mode="json")),
    }
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load_recon_json(json_text: str) -> ReconResult:
    """Deserialize JSON produced by `render_recon_json` back into an exact `ReconResult`."""
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"Invalid reconciliation JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigurationError("Reconciliation JSON must be an object.")
    raw_result = payload.get("recon_result", payload)
    try:
        return ReconResult.model_validate(raw_result)
    except ValidationError as exc:
        raise ConfigurationError(f"Reconciliation JSON schema invalid: {exc}") from exc


def read_recon_json(path: str | Path) -> ReconResult:
    """Read a JSON reconciliation report file back into a `ReconResult`."""
    return load_recon_json(Path(path).read_text(encoding="utf-8"))


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_recon_markdown(
    result: ReconResult,
    *,
    diff: DiffExplanation | None = None,
    generated_at: str | None = None,
) -> str:
    """Render deterministic Markdown reconciliation summary with escaped pipes/newlines."""
    resolved_diff = diff if diff is not None else explain_diff(result)
    display_rows = _build_display_rows(result)
    lines: list[str] = [
        "# Báo cáo đối soát hóa đơn 3 màu",
        "",
        f"- Phiên bản công cụ: `{__version__}`",
        f"- SHA-256 đầu vào: `{compute_result_input_hash(result)}`",
    ]
    if generated_at:
        lines.append(f"- Thời điểm tạo: `{_md_escape(generated_at)}`")
    lines.extend(
        [
            "",
            "## Tổng hợp",
            "",
            "| Chỉ tiêu | Giá trị |",
            "| --- | ---: |",
            f"| Tổng A hiệu lực (VND) | {_dec_str(resolved_diff.total_a)} |",
            f"| Tổng B hiệu lực (VND) | {_dec_str(resolved_diff.total_b)} |",
            f"| Chênh lệch (A - B) | {_dec_str(resolved_diff.total_diff)} |",
            f"| Đã giải thích | {_dec_str(resolved_diff.explained_diff)} |",
            f"| Phần dư chưa giải thích | {_dec_str(resolved_diff.unexplained_residual)} |",
            f"| Xanh | {result.summary.green_count} |",
            f"| Vàng | {result.summary.yellow_count} |",
            f"| Đỏ | {result.summary.red_count} |",
            "",
            "## Chi tiết đối soát",
            "",
            "| Match ID | Màu | Row ID A | Row ID B | Tên A | Tên B | Δ (VND) | Mã lý do |",
            "| --- | --- | --- | --- | --- | --- | ---: | --- |",
        ]
    )
    for dr in display_rows:
        delta_s = _dec_str(dr.delta) if dr.delta is not None else ""
        lines.append(
            f"| {_md_escape(dr.match_id)} | {dr.tier.value} | "
            f"{_md_escape(dr.row_id_a)} | {_md_escape(dr.row_id_b)} | "
            f"{_md_escape(shorten_report_paths(dr.a_name))} | "
            f"{_md_escape(shorten_report_paths(dr.b_name))} | "
            f"{delta_s} | {_md_escape(dr.reason_code)} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_recon_csv(result: ReconResult) -> str:
    """Render deterministic CSV with `D013` formula-injection safety (preserving `-50000`)."""
    display_rows = _build_display_rows(result)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "match_id",
            "tier",
            "level",
            "row_id_a",
            "row_id_b",
            "a_ref",
            "b_ref",
            "a_name",
            "b_name",
            "a_amount_vnd",
            "b_amount_vnd",
            "delta_vnd",
            "reason_code",
            "manual_override",
            "include_in_total",
        ]
    )
    for dr in display_rows:
        writer.writerow(
            [
                sanitize_spreadsheet_cell(dr.match_id),
                sanitize_spreadsheet_cell(dr.tier.value),
                sanitize_spreadsheet_cell(dr.level),
                sanitize_spreadsheet_cell(dr.row_id_a),
                sanitize_spreadsheet_cell(dr.row_id_b),
                sanitize_spreadsheet_cell(dr.a_ref),
                sanitize_spreadsheet_cell(dr.b_ref),
                sanitize_spreadsheet_cell(dr.a_name),
                sanitize_spreadsheet_cell(dr.b_name),
                sanitize_spreadsheet_cell(_dec_str(dr.eff_a) or "", allow_signed_number=True),
                sanitize_spreadsheet_cell(_dec_str(dr.eff_b) or "", allow_signed_number=True),
                sanitize_spreadsheet_cell(_dec_str(dr.delta) or "", allow_signed_number=True),
                sanitize_spreadsheet_cell(dr.reason_code),
                "true" if dr.manual_override else "false",
                "true" if dr.include_in_total else "false",
            ]
        )
    return buf.getvalue()


def write_recon_xlsx(
    result: ReconResult,
    path: str | Path,
    *,
    diff: DiffExplanation | None = None,
    review_sheet: bool = False,
    audit_findings: Sequence[Finding] = (),
    generated_at: str | None = None,
    created_at: str | None = None,
    source_logs: Sequence[Mapping[str, str]] = (),
) -> Path:
    """Write the 6-sheet Excel reconciliation workbook to `path`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    wb = build_recon_workbook(
        result,
        diff=diff,
        review_sheet=review_sheet,
        audit_findings=audit_findings,
        generated_at=generated_at,
        created_at=created_at,
        source_logs=source_logs,
    )
    try:
        wb.save(target)
    finally:
        wb.close()
    return target


def write_recon_json(
    result: ReconResult,
    path: str | Path,
    *,
    diff: DiffExplanation | None = None,
    generated_at: str | None = None,
) -> Path:
    """Write deterministic unsanitized JSON reconciliation report to `path`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        render_recon_json(result, diff=diff, generated_at=generated_at),
        encoding="utf-8",
    )
    return target


def write_recon_markdown(
    result: ReconResult,
    path: str | Path,
    *,
    diff: DiffExplanation | None = None,
    generated_at: str | None = None,
) -> Path:
    """Write deterministic Markdown reconciliation report to `path`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        render_recon_markdown(result, diff=diff, generated_at=generated_at),
        encoding="utf-8",
    )
    return target


def write_recon_csv(result: ReconResult, path: str | Path) -> Path:
    """Write UTF-8-with-BOM (`utf-8-sig`) CSV reconciliation report (`D013`)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_recon_csv(result), encoding="utf-8-sig")
    return target


def write_recon_reports(
    result: ReconResult,
    out_dir: str | Path,
    *,
    formats: Iterable[str] = ("xlsx", "json", "md", "csv"),
    review_sheet: bool = False,
    audit_findings: Sequence[Finding] = (),
    generated_at: str | None = None,
    created_at: str | None = None,
    source_logs: Sequence[Mapping[str, str]] = (),
) -> dict[str, Path]:
    """Write requested reconciliation report formats into `out_dir`."""
    target_dir = Path(out_dir)
    requested: Sequence[str] = tuple(fmt.strip().lower() for fmt in formats)
    for fmt in requested:
        if fmt not in SUPPORTED_REPORT_FORMATS:
            raise ConfigurationError(f"Unsupported recon report format: {fmt}")
    resolved_diff = explain_diff(result)
    written: dict[str, Path] = {}
    for fmt in requested:
        if fmt == "xlsx":
            written["xlsx"] = write_recon_xlsx(
                result,
                target_dir / "recon_report.xlsx",
                diff=resolved_diff,
                review_sheet=review_sheet,
                audit_findings=audit_findings,
                generated_at=generated_at,
                created_at=created_at,
                source_logs=source_logs,
            )
        elif fmt == "json":
            written["json"] = write_recon_json(
                result,
                target_dir / "recon.json",
                diff=resolved_diff,
                generated_at=generated_at,
            )
        elif fmt == "md":
            written["md"] = write_recon_markdown(
                result,
                target_dir / "recon.md",
                diff=resolved_diff,
                generated_at=generated_at,
            )
        elif fmt == "csv":
            written["csv"] = write_recon_csv(result, target_dir / "recon.csv")
    return written


def _validate_review_xlsx_zip(path: Path) -> str | None:
    if not path.is_file():
        return "file does not exist"
    try:
        size = path.stat().st_size
    except OSError as exc:
        return str(exc)
    if size > _MAX_REVIEW_FILE_BYTES:
        return f"file exceeds max size ({size} > {_MAX_REVIEW_FILE_BYTES})"
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_REVIEW_ZIP_ENTRIES:
                return f"too many zip entries ({len(infos)})"
            total_uncompressed = 0
            for info in infos:
                if "\x00" in info.filename or info.filename.startswith(("/", "\\")):
                    return f"unsafe zip path '{info.filename}'"
                if ".." in info.filename.replace("\\", "/").split("/"):
                    return f"zip path traversal '{info.filename}'"
                total_uncompressed += info.file_size
                if total_uncompressed > _MAX_REVIEW_UNCOMPRESSED_BYTES:
                    return "uncompressed zip size exceeds safety limit"
    except (zipfile.BadZipFile, OSError) as exc:
        return f"invalid xlsx zip archive ({exc})"
    return None


def _extract_input_hash_from_summary(ws: Worksheet) -> str:
    for row_idx in range(1, min(ws.max_row, 20) + 1):
        label = strip_spreadsheet_escape(_cell_to_text(ws.cell(row=row_idx, column=1).value))
        if normalize_text(label) == normalize_text(_INPUT_HASH_LABEL):
            return strip_spreadsheet_escape(_cell_to_text(ws.cell(row=row_idx, column=2).value))
    return ""


def extract_review_state_tokens(wb: openpyxl.Workbook) -> dict[str, str]:
    """Collect present `state_token` values from `Nhật ký!Z5`, keywords, and `Tổng hợp!B3`."""
    found: dict[str, str] = {}
    if _SHEET_LOG in wb.sheetnames:
        z5_val = strip_spreadsheet_escape(_cell_to_text(wb[_SHEET_LOG]["Z5"].value))
        if z5_val:
            found["z5"] = z5_val
    kw_val = _extract_keyword_token(wb.properties.keywords, _STATE_TOKEN_KEY)
    if kw_val:
        found["keywords"] = kw_val
    if _SHEET_SUMMARY in wb.sheetnames:
        b3_val = _extract_input_hash_from_summary(wb[_SHEET_SUMMARY])
        if b3_val:
            found["summary_b3"] = b3_val
    return found


def verify_review_tokens_against(
    wb: openpyxl.Workbook,
    expected_token: str,
) -> tuple[bool, dict[str, str], str]:
    """Verify every present token across (`Z5`, `keywords`, `B3`) matches `expected_token`."""
    found = extract_review_state_tokens(wb)
    if not found:
        return False, found, "missing_state_token"
    for source_name, token_val in sorted(found.items()):
        if token_val != expected_token:
            return False, found, f"state_token_mismatch:{source_name}"
    return True, found, ""


def verify_review_xlsx_state_token(
    xlsx_path: str | Path,
    expected_token: str,
) -> tuple[bool, str]:
    """Safely open a reviewed `.xlsx` and verify all present `state_token` locations match."""
    path = Path(xlsx_path)
    zip_err = _validate_review_xlsx_zip(path)
    if zip_err is not None:
        return False, zip_err
    wb: openpyxl.Workbook | None = None
    try:
        wb = _load_review_workbook(path)
        ok, _, reason = verify_review_tokens_against(wb, expected_token)
        return ok, reason
    except (OSError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        return False, str(exc)
    finally:
        if wb is not None:
            wb.close()


def _header_col_map(ws: Worksheet) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for col_idx in range(1, ws.max_column + 1):
        raw = strip_spreadsheet_escape(_cell_to_text(ws.cell(row=1, column=col_idx).value))
        norm = normalize_text(raw)
        if norm:
            col_map[norm] = col_idx
    return col_map


def _total_vnd_from_rows(rows: Sequence[Row]) -> Decimal:
    with money_context():
        total = _ZERO
        for r in rows:
            eff = to_effective_vnd(r.amount, r.currency, r.fx_rate)
            if eff is not None:
                total += eff
        return total


def _build_manual_green_pair(
    match_id: str,
    ra: Row,
    rb: Row,
    *,
    review_note: str,
    evidence: dict[str, str],
) -> MatchResult:
    eff_a = to_effective_vnd(ra.amount, ra.currency, ra.fx_rate)
    eff_b = to_effective_vnd(rb.amount, rb.currency, rb.fx_rate)
    with money_context():
        diff_amt: Decimal | None = (
            (eff_a - eff_b) if (eff_a is not None and eff_b is not None) else None
        )
    date_diff: int | None = None
    if ra.row_date is not None and rb.row_date is not None:
        date_diff = (ra.row_date - rb.row_date).days
    new_ev = dict(evidence)
    new_ev["manual_override"] = "true"
    return MatchResult(
        tier=MatchTier.GREEN,
        reason_code=ReasonCode.R_GREEN_KEY,
        reason_detail=format_message("R-GREEN-KEY", "vi"),
        a_ref=ra.ref,
        b_ref=rb.ref,
        a_name=ra.name,
        b_name=rb.name,
        a_amount=ra.amount,
        b_amount=rb.amount,
        amount_diff=diff_amt,
        date_diff_days=date_diff,
        score=_HUNDRED,
        evidence=new_ev,
        level="row",
        a_group_id=ra.group_id,
        b_group_id=rb.group_id,
        currency="VND" if diff_amt is not None else ra.currency,
        match_id=match_id,
        manual_override=True,
        review_note=review_note,
        a_currency=ra.currency,
        b_currency=rb.currency,
        a_fx_rate=ra.fx_rate,
        b_fx_rate=rb.fx_rate,
    )


def _single_missing_from_row(
    side: Literal["A", "B"],
    row: Row,
    *,
    match_id: str,
    review_note: str,
) -> MatchResult:
    reason = ReasonCode.R_RED_MISSING_IN_B if side == "A" else ReasonCode.R_RED_MISSING_IN_A
    return MatchResult(
        tier=MatchTier.RED,
        reason_code=reason,
        reason_detail=format_message(reason.value, "vi"),
        a_ref=row.ref if side == "A" else None,
        b_ref=row.ref if side == "B" else None,
        a_name=row.name if side == "A" else None,
        b_name=row.name if side == "B" else None,
        a_amount=row.amount if side == "A" else None,
        b_amount=row.amount if side == "B" else None,
        score=_ZERO,
        evidence={"source_ref": row.ref, "from_review": "true"},
        level="row",
        a_group_id=row.group_id if side == "A" else None,
        b_group_id=row.group_id if side == "B" else None,
        currency=row.currency,
        match_id=match_id,
        manual_override=True,
        review_note=review_note,
        a_currency=row.currency if side == "A" else None,
        b_currency=row.currency if side == "B" else None,
        a_fx_rate=row.fx_rate if side == "A" else None,
        b_fx_rate=row.fx_rate if side == "B" else None,
    )


@dataclass(frozen=True, slots=True)
class _ParsedDecision:
    match_id: str
    decision: Literal["accept", "reject", "manual_fix"]
    target_row_id_raw: str
    note: str


def apply_review(
    recon_result: ReconResult,
    reviewed_xlsx_path: str | Path,
) -> ReconResult:
    """Apply decisions from a reviewed `--review-sheet` workbook using fixed-point resolution."""
    path = Path(reviewed_xlsx_path)
    zip_err = _validate_review_xlsx_zip(path)
    if zip_err is not None:
        return recon_result.model_copy(
            update={
                "findings": (
                    *recon_result.findings,
                    build_finding(
                        "RV05_REVIEW_FILE_INVALID",
                        source_ref=str(path),
                        reason=zip_err,
                        evidence={"path": str(path), "reason": zip_err},
                    ),
                )
            }
        )

    expected_hash = compute_result_input_hash(recon_result)
    wb: openpyxl.Workbook | None = None
    try:
        wb = _load_review_workbook(path)
        tokens_ok, found_tokens, token_reason = verify_review_tokens_against(wb, expected_hash)
        if not tokens_ok:
            ev_tokens: dict[str, str] = {
                "expected_hash": expected_hash,
                "reason": token_reason,
                **{f"token_{k}": v for k, v in sorted(found_tokens.items())},
            }
            return recon_result.model_copy(
                update={
                    "findings": (
                        *recon_result.findings,
                        build_finding(
                            "RV01_REVIEW_HASH_MISMATCH",
                            source_ref=str(path),
                            evidence=ev_tokens,
                        ),
                    )
                }
            )

        if _SHEET_YELLOW not in wb.sheetnames:
            return recon_result

        ws_y = wb[_SHEET_YELLOW]
        hmap = _header_col_map(ws_y)
        col_mid = hmap.get("match id")
        col_dec = hmap.get("quyet dinh")
        col_ref = hmap.get("ref sua tay")
        col_note = hmap.get("ghi chu duyet")
        if col_mid is None or col_dec is None:
            return recon_result.model_copy(
                update={
                    "findings": (
                        *recon_result.findings,
                        build_finding(
                            "RV05_REVIEW_FILE_INVALID",
                            source_ref=str(path),
                            reason="missing Match ID or Quyết định column on Vàng sheet",
                        ),
                    )
                }
            )

        raw_entries: list[tuple[int, str, str, str, str]] = []
        for r_idx in range(2, ws_y.max_row + 1):
            mid = strip_spreadsheet_escape(
                _cell_to_text(ws_y.cell(row=r_idx, column=col_mid).value)
            )
            dec_raw = strip_spreadsheet_escape(
                _cell_to_text(ws_y.cell(row=r_idx, column=col_dec).value)
            )
            ref_raw = (
                strip_spreadsheet_escape(_cell_to_text(ws_y.cell(row=r_idx, column=col_ref).value))
                if col_ref is not None
                else ""
            )
            note_raw = (
                strip_spreadsheet_escape(_cell_to_text(ws_y.cell(row=r_idx, column=col_note).value))
                if col_note is not None
                else ""
            )
            if not mid and not dec_raw and not ref_raw and not note_raw:
                continue
            raw_entries.append((r_idx, mid, dec_raw, ref_raw, note_raw))
    except (OSError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        return recon_result.model_copy(
            update={
                "findings": (
                    *recon_result.findings,
                    build_finding(
                        "RV05_REVIEW_FILE_INVALID",
                        source_ref=str(path),
                        reason=str(exc),
                        evidence={"path": str(path), "reason": str(exc)},
                    ),
                )
            }
        )
    finally:
        if wb is not None:
            wb.close()

    # Build canonical lookup maps
    id_map = build_row_id_map(recon_result)
    row_mids, grp_mids = resolve_match_ids(recon_result)
    rows_a_by_ref: dict[str, Row] = {r.ref: r for r in recon_result.rows_a}
    rows_b_by_ref: dict[str, Row] = {r.ref: r for r in recon_result.rows_b}

    row_by_mid: dict[str, tuple[int, MatchResult]] = {
        row_mids[i]: (i, m) for i, m in enumerate(recon_result.row_matches)
    }
    grp_by_mid: dict[str, tuple[int, MatchResult]] = {
        grp_mids[i]: (i, g) for i, g in enumerate(recon_result.group_matches)
    }

    review_findings: list[Finding] = []
    mid_counts = Counter(mid for _, mid, _, _, _ in raw_entries if mid)
    decisions: dict[str, _ParsedDecision] = {}

    for r_idx, mid, dec_raw, ref_raw, note_raw in raw_entries:
        if not mid:
            review_findings.append(
                build_finding(
                    "RV03_REVIEW_INVALID_MATCH_ID",
                    source_ref=f"{path.name}#Vàng!R{r_idx}",
                    match_id="<empty>",
                    evidence={"row": str(r_idx)},
                )
            )
            continue
        if mid_counts[mid] > 1:
            review_findings.append(
                build_finding(
                    "RV03_REVIEW_INVALID_MATCH_ID",
                    source_ref=f"{path.name}#Vàng!A{r_idx}",
                    match_id=mid,
                    evidence={"reason": "duplicate_match_id"},
                )
            )
            continue
        in_row = mid in row_by_mid
        in_grp = mid in grp_by_mid
        if not in_row and not in_grp:
            review_findings.append(
                build_finding(
                    "RV03_REVIEW_INVALID_MATCH_ID",
                    source_ref=f"{path.name}#Vàng!A{r_idx}",
                    match_id=mid,
                    evidence={"reason": "unknown_match_id"},
                )
            )
            continue
        target_match = row_by_mid[mid][1] if in_row else grp_by_mid[mid][1]
        if target_match.tier != MatchTier.YELLOW:
            review_findings.append(
                build_finding(
                    "RV03_REVIEW_INVALID_MATCH_ID",
                    source_ref=f"{path.name}#Vàng!A{r_idx}",
                    match_id=mid,
                    evidence={"reason": f"tier_is_{target_match.tier.value}"},
                )
            )
            continue

        dec_norm = normalize_text(dec_raw)
        if not dec_norm:
            continue
        if dec_norm == "chap nhan":
            decisions[mid] = _ParsedDecision(mid, "accept", ref_raw, note_raw)
        elif dec_norm == "tu choi":
            decisions[mid] = _ParsedDecision(mid, "reject", ref_raw, note_raw)
        elif dec_norm == "sua tay":
            decisions[mid] = _ParsedDecision(mid, "manual_fix", ref_raw, note_raw)
        else:
            review_findings.append(
                build_finding(
                    "RV02_REVIEW_INVALID_DECISION",
                    source_ref=f"{path.name}#Vàng!AA{r_idx}",
                    decision=dec_raw,
                    evidence={"match_id": mid, "decision": dec_raw},
                )
            )

    # Identify protected refs: REPLACED/CANCELLED, DUPLICATE, active 2-sided G- members
    replaced_a: set[str] = set()
    replaced_b: set[str] = set()
    dup_a: set[str] = set()
    dup_b: set[str] = set()
    for m in recon_result.row_matches:
        if m.reason_code == ReasonCode.R_RED_REPLACED_OR_CANCELLED:
            if m.a_ref:
                replaced_a.add(m.a_ref)
            if m.b_ref:
                replaced_b.add(m.b_ref)
        elif m.reason_code == ReasonCode.R_RED_DUPLICATE:
            if m.a_ref:
                dup_a.add(m.a_ref)
            if m.b_ref:
                dup_b.add(m.b_ref)

    rejected_g_mids: set[str] = {
        mid for mid, dec in decisions.items() if mid in grp_by_mid and dec.decision == "reject"
    }
    accepted_g_mids: set[str] = {
        mid for mid, dec in decisions.items() if mid in grp_by_mid and dec.decision == "accept"
    }

    # Manual fix on group rows is NEVER supported
    active_fixes: dict[str, _ParsedDecision] = {}
    for mid in sorted(decisions):
        dec = decisions[mid]
        if dec.decision != "manual_fix":
            continue
        if mid in grp_by_mid:
            review_findings.append(
                build_finding(
                    "RV04_REVIEW_MANUAL_FIX_REJECTED",
                    source_ref=mid,
                    match_id=mid,
                    reason="group_row_not_supported",
                    evidence={"match_id": mid, "reason": "group_row_not_supported"},
                )
            )
            continue
        _, m = row_by_mid[mid]
        if not (m.a_ref and m.b_ref):
            review_findings.append(
                build_finding(
                    "RV04_REVIEW_MANUAL_FIX_REJECTED",
                    source_ref=mid,
                    match_id=mid,
                    reason="not_a_paired_yellow_row",
                    evidence={"match_id": mid, "reason": "not_a_paired_yellow_row"},
                )
            )
            continue
        active_fixes[mid] = dec

    # Active two-sided group members that remain locked (non-rejected)
    locked_group_a: set[str] = set()
    locked_group_b: set[str] = set()
    for g_idx, g in enumerate(recon_result.group_matches):
        gid = grp_mids[g_idx]
        if not is_active_two_sided_group(g, recon_result.row_matches):
            continue
        if gid in rejected_g_mids:
            continue
        locked_group_a.update(get_group_member_refs(g, "a"))
        locked_group_b.update(get_group_member_refs(g, "b"))

    # Synchronous fixed-point resolution for Sửa tay commands (order-independent!)
    while True:
        # Step 1: Identify pairs currently releasing their A/B rows (reject or active fix)
        releasing_mids: set[str] = set(active_fixes.keys())
        for mid, dec in decisions.items():
            if mid in row_by_mid and dec.decision == "reject":
                releasing_mids.add(mid)

        # Build held (locked) row sets for this iteration
        held_a: set[str] = set(locked_group_a)
        held_b: set[str] = set(locked_group_b)
        for r_idx, m in enumerate(recon_result.row_matches):
            mid = row_mids[r_idx]
            if not (m.a_ref and m.b_ref):
                continue
            if mid in releasing_mids:
                continue
            held_a.add(m.a_ref)
            held_b.add(m.b_ref)

        # Validate each active fix synchronously
        reject_reasons: dict[str, str] = {}
        target_claims: dict[tuple[str, str], list[str]] = {}
        parsed_targets: dict[str, tuple[str, str]] = {}

        for mid in sorted(active_fixes):
            dec = active_fixes[mid]
            if not dec.target_row_id_raw:
                reject_reasons[mid] = "empty_target_row_id"
                continue
            norm_rid = normalize_row_id(dec.target_row_id_raw)
            if norm_rid is None:
                reject_reasons[mid] = f"malformed_row_id:{dec.target_row_id_raw}"
                continue
            side = norm_rid[0]
            ref = (
                id_map.a_id_to_ref.get(norm_rid)
                if side == "A"
                else id_map.b_id_to_ref.get(norm_rid)
            )
            if ref is None:
                reject_reasons[mid] = f"unknown_row_id:{norm_rid}"
                continue
            if (side == "A" and ref in replaced_a) or (side == "B" and ref in replaced_b):
                reject_reasons[mid] = f"target_replaced_or_cancelled:{norm_rid}"
                continue
            if (side == "A" and ref in dup_a) or (side == "B" and ref in dup_b):
                reject_reasons[mid] = f"target_is_duplicate:{norm_rid}"
                continue
            if (side == "A" and ref in locked_group_a) or (side == "B" and ref in locked_group_b):
                reject_reasons[mid] = f"target_in_two_sided_group:{norm_rid}"
                continue
            if (side == "A" and ref in held_a) or (side == "B" and ref in held_b):
                reject_reasons[mid] = f"target_already_locked:{norm_rid}"
                continue
            key = (side, ref)
            target_claims.setdefault(key, []).append(mid)
            parsed_targets[mid] = key

        # Reject any target claimed by >= 2 competing Sửa tay commands
        for key, claimants in target_claims.items():
            if len(claimants) >= 2:
                rid_label = (
                    id_map.a_ref_to_id.get(key[1], key[1])
                    if key[0] == "A"
                    else id_map.b_ref_to_id.get(key[1], key[1])
                )
                for mid in claimants:
                    reject_reasons.setdefault(mid, f"competing_target:{rid_label}")

        # Self-swap or overwriting own anchor side check
        for mid, (t_side, t_ref) in parsed_targets.items():
            if mid in reject_reasons:
                continue
            _, m = row_by_mid[mid]
            # Replacing B with A's own ref doesn't make sense, or A's anchor with itself
            if (t_side == "B" and t_ref == m.b_ref) or (t_side == "A" and t_ref == m.a_ref):
                reject_reasons[mid] = "target_same_as_current_partner"

        if not reject_reasons:
            break

        for mid in sorted(reject_reasons):
            reason = reject_reasons[mid]
            review_findings.append(
                build_finding(
                    "RV04_REVIEW_MANUAL_FIX_REJECTED",
                    source_ref=mid,
                    match_id=mid,
                    reason=reason,
                    evidence={"match_id": mid, "reason": reason},
                )
            )
            del active_fixes[mid]

    # Step (b): Commit accepted, rejected, and converged fixed-point manual_fix operations.
    consumed_single_a: set[str] = set()
    consumed_single_b: set[str] = set()
    new_row_matches: list[MatchResult] = []
    new_group_matches: list[MatchResult] = []

    # First resolve final chosen target for each surviving manual fix
    fix_target_map: dict[str, tuple[str, str]] = {}
    for mid in sorted(active_fixes):
        norm_rid = normalize_row_id(active_fixes[mid].target_row_id_raw)
        assert norm_rid is not None
        side = norm_rid[0]
        ref = id_map.a_id_to_ref[norm_rid] if side == "A" else id_map.b_id_to_ref[norm_rid]
        fix_target_map[mid] = (side, ref)
        if side == "A":
            consumed_single_a.add(ref)
        else:
            consumed_single_b.add(ref)

    # Track which rows are kept in a newly committed manual pair (never emit them as abandoned!)
    paired_a_after: set[str] = set()
    paired_b_after: set[str] = set()
    for mid, (t_side, t_ref) in fix_target_map.items():
        _, m = row_by_mid[mid]
        assert m.a_ref is not None and m.b_ref is not None
        if t_side == "B":
            paired_a_after.add(m.a_ref)
            paired_b_after.add(t_ref)
        else:
            paired_a_after.add(t_ref)
            paired_b_after.add(m.b_ref)

    # Rejecting a 2-sided group dissolves its row matches into RED missing rows too
    group_dissolved_a: set[str] = set()
    group_dissolved_b: set[str] = set()
    for g_idx, g in enumerate(recon_result.group_matches):
        gid = grp_mids[g_idx]
        if gid in accepted_g_mids:
            new_group_matches.append(
                g.model_copy(
                    update={
                        "tier": MatchTier.GREEN,
                        "manual_override": True,
                        "review_note": decisions[gid].note,
                    }
                )
            )
        elif gid in rejected_g_mids:
            group_dissolved_a.update(get_group_member_refs(g, "a"))
            group_dissolved_b.update(get_group_member_refs(g, "b"))
            for ref_a in get_group_member_refs(g, "a"):
                if ref_a in rows_a_by_ref:
                    new_row_matches.append(
                        _single_missing_from_row(
                            "A",
                            rows_a_by_ref[ref_a],
                            match_id=f"{gid}-A",
                            review_note=decisions[gid].note,
                        )
                    )
            for ref_b in get_group_member_refs(g, "b"):
                if ref_b in rows_b_by_ref:
                    new_row_matches.append(
                        _single_missing_from_row(
                            "B",
                            rows_b_by_ref[ref_b],
                            match_id=f"{gid}-B",
                            review_note=decisions[gid].note,
                        )
                    )
        else:
            new_group_matches.append(g)

    # Build row matches preserving every non-dissolved source row exactly once per side
    abandoned_a: list[tuple[str, Row, str]] = []
    abandoned_b: list[tuple[str, Row, str]] = []

    for r_idx, m in enumerate(recon_result.row_matches):
        mid = row_mids[r_idx]
        # Skip row matches already dissolved by a rejected G- group
        if (m.a_ref and m.a_ref in group_dissolved_a) or (m.b_ref and m.b_ref in group_dissolved_b):
            if m.a_ref and m.b_ref:
                if m.a_ref not in group_dissolved_a and m.a_ref in rows_a_by_ref:
                    abandoned_a.append((mid, rows_a_by_ref[m.a_ref], ""))
                if m.b_ref not in group_dissolved_b and m.b_ref in rows_b_by_ref:
                    abandoned_b.append((mid, rows_b_by_ref[m.b_ref], ""))
            continue

        # Skip single-sided rows consumed as target of a manual fix
        if m.a_ref and not m.b_ref and m.a_ref in consumed_single_a:
            continue
        if m.b_ref and not m.a_ref and m.b_ref in consumed_single_b:
            continue

        if mid in active_fixes:
            dec = active_fixes[mid]
            t_side, t_ref = fix_target_map[mid]
            assert m.a_ref is not None and m.b_ref is not None
            if t_side == "B":
                ra = rows_a_by_ref[m.a_ref]
                rb_new = rows_b_by_ref[t_ref]
                new_row_matches.append(
                    _build_manual_green_pair(
                        mid, ra, rb_new, review_note=dec.note, evidence=m.evidence
                    )
                )
                if m.b_ref not in paired_b_after:
                    abandoned_b.append((mid, rows_b_by_ref[m.b_ref], dec.note))
            else:
                ra_new = rows_a_by_ref[t_ref]
                rb = rows_b_by_ref[m.b_ref]
                new_row_matches.append(
                    _build_manual_green_pair(
                        mid, ra_new, rb, review_note=dec.note, evidence=m.evidence
                    )
                )
                if m.a_ref not in paired_a_after:
                    abandoned_a.append((mid, rows_a_by_ref[m.a_ref], dec.note))
            continue

        dec_opt = decisions.get(mid)
        if dec_opt is not None and dec_opt.decision == "accept":
            new_row_matches.append(
                m.model_copy(
                    update={
                        "tier": MatchTier.GREEN,
                        "manual_override": True,
                        "review_note": dec_opt.note,
                    }
                )
            )
            continue

        if dec_opt is not None and dec_opt.decision == "reject":
            if m.a_ref and m.b_ref:
                if m.a_ref not in paired_a_after:
                    abandoned_a.append((mid, rows_a_by_ref[m.a_ref], dec_opt.note))
                if m.b_ref not in paired_b_after:
                    abandoned_b.append((mid, rows_b_by_ref[m.b_ref], dec_opt.note))
            else:
                new_row_matches.append(m)
            continue

        new_row_matches.append(m)

    for src_mid, ra_row, note in abandoned_a:
        new_row_matches.append(
            _single_missing_from_row("A", ra_row, match_id=f"{src_mid}-A", review_note=note)
        )
    for src_mid, rb_row, note in abandoned_b:
        new_row_matches.append(
            _single_missing_from_row("B", rb_row, match_id=f"{src_mid}-B", review_note=note)
        )

    tier_order = {MatchTier.GREEN: 0, MatchTier.YELLOW: 1, MatchTier.RED: 2}
    new_row_matches.sort(
        key=lambda m: (
            tier_order[m.tier],
            m.reason_code.value,
            -m.score,
            m.a_group_id or "",
            m.b_group_id or "",
            m.a_ref or "",
            m.b_ref or "",
            m.match_id or "",
        )
    )
    new_group_matches.sort(
        key=lambda g: (
            tier_order[g.tier],
            g.reason_code.value,
            -g.score,
            g.a_group_id or "",
            g.b_group_id or "",
            g.a_ref or "",
            g.b_ref or "",
            g.match_id or "",
        )
    )

    reassigned_rows = tuple(
        m.model_copy(update={"match_id": f"M-{idx:06d}"})
        for idx, m in enumerate(new_row_matches, start=1)
    )
    reassigned_groups = tuple(
        g.model_copy(update={"match_id": f"G-{idx:06d}"})
        for idx, g in enumerate(new_group_matches, start=1)
    )

    # Recompute effective totals excluding replaced/cancelled rows
    active_rows_a = [r for r in recon_result.rows_a if r.ref not in replaced_a]
    active_rows_b = [r for r in recon_result.rows_b if r.ref not in replaced_b]
    total_a = _total_vnd_from_rows(active_rows_a)
    total_b = _total_vnd_from_rows(active_rows_b)
    with money_context():
        total_diff = total_a - total_b

    all_findings = sorted(
        [*recon_result.findings, *review_findings],
        key=lambda f: (f.code, f.severity.value, f.source_ref, f.message_en),
    )
    new_summary = ReconSummary(
        rows_a_count=len(active_rows_a),
        rows_b_count=len(active_rows_b),
        skipped_summary_a=recon_result.summary.skipped_summary_a,
        skipped_summary_b=recon_result.summary.skipped_summary_b,
        excluded_replaced_a=len(replaced_a),
        excluded_replaced_b=len(replaced_b),
        green_count=sum(1 for m in reassigned_rows if m.tier == MatchTier.GREEN),
        yellow_count=sum(1 for m in reassigned_rows if m.tier == MatchTier.YELLOW),
        red_count=sum(1 for m in reassigned_rows if m.tier == MatchTier.RED),
        group_green_count=sum(1 for g in reassigned_groups if g.tier == MatchTier.GREEN),
        group_yellow_count=sum(1 for g in reassigned_groups if g.tier == MatchTier.YELLOW),
        group_red_count=sum(1 for g in reassigned_groups if g.tier == MatchTier.RED),
        total_amount_a=total_a,
        total_amount_b=total_b,
        total_diff=total_diff,
        candidate_pairs_evaluated=recon_result.summary.candidate_pairs_evaluated,
    )
    return ReconResult(
        row_matches=reassigned_rows,
        group_matches=reassigned_groups,
        findings=tuple(all_findings),
        summary=new_summary,
        config=recon_result.config,
        rows_a=recon_result.rows_a,
        rows_b=recon_result.rows_b,
        input_hash=expected_hash,
        skipped_rows_log=recon_result.skipped_rows_log,
        source_metadata=recon_result.source_metadata,
    )


__all__ = [
    "SUPPORTED_REPORT_FORMATS",
    "ReportFormat",
    "apply_review",
    "build_recon_workbook",
    "extract_review_state_tokens",
    "load_recon_json",
    "q",
    "read_recon_json",
    "render_recon_csv",
    "render_recon_json",
    "render_recon_markdown",
    "shorten_report_paths",
    "verify_review_tokens_against",
    "verify_review_xlsx_state_token",
    "write_recon_csv",
    "write_recon_json",
    "write_recon_markdown",
    "write_recon_reports",
    "write_recon_xlsx",
]
