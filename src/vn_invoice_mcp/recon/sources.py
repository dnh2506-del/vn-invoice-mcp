"""Fault-tolerant Excel (.xlsx/.xlsm/.xls) and CSV readers plus profile-driven Row extraction.

Key invariants:
- Zero Python ``float`` usage: any binary real returned by ``openpyxl`` or ``python-calamine`` is
  normalized at a single I/O boundary via ``Decimal(str(raw))`` inside ``money_context()``.
- Ghost 1-million blank rows/columns are trimmed via sparse cell dictionaries without scanning
  empty worksheet ranges.
- Uncalculated formulas (``=`` with cached value ``None``) emit ``S001_UNCALCULATED_FORMULA``
  (ERROR) with exact cell coordinates and are NEVER treated as ``0``.
- Excel formula error literals (``#REF!``, ``#DIV/0!``, etc.) emit ``S005_EXCEL_FORMULA_ERROR``.
- Merged cells fill down only into group/ID/date columns by default and NEVER duplicate
  numeric money/quantity values.
- Total rows (``TỔNG CỘNG``, etc.) close invoice blocks without entering ``rows``, while
  excluding corporate names such as ``Tổng Công Ty ...``.
"""

from __future__ import annotations

import csv
import importlib
import io
import numbers
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import CALENDAR_MAC_1904
from pydantic import BaseModel, ConfigDict, Field
from rapidfuzz import fuzz

from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.core.ids import TaxIdKind, normalize_tax_code, validate_tax_id
from vn_invoice_mcp.core.money import money_context, money_sum, parse_decimal
from vn_invoice_mcp.core.text import norm_code, normalize_text, split_company_name
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal
from vn_invoice_mcp.models.profile import ColumnSpec, ColumnType, SourceProfile
from vn_invoice_mcp.models.recon import Row

DEFAULT_MAX_SPREADSHEET_BYTES = 50 * 1024 * 1024

_EXCEL_ERROR_TOKENS: frozenset[str] = frozenset(
    {
        "#REF!",
        "#DIV/0!",
        "#VALUE!",
        "#NAME?",
        "#N/A",
        "#NUM!",
        "#NULL!",
        "#SPILL!",
        "#CALC!",
        "#GETTING_DATA",
    }
)

_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".xlsx", ".xlsm", ".csv", ".xls"})

_MST_FIELDS: frozenset[str] = frozenset(
    {"tax_code", "mst", "seller_tax_code", "buyer_tax_code", "company_tax_code"}
)
_CCCD_FIELDS: frozenset[str] = frozenset({"cccd", "personal_id"})
_ID_FIELDS: frozenset[str] = (
    _MST_FIELDS
    | _CCCD_FIELDS
    | frozenset(
        {
            "invoice_no",
            "series",
            "template_code",
            "ticket_no",
            "booking_code",
            "request_no",
        }
    )
)
_NAME_FIELDS: tuple[str, ...] = ("company", "customer", "buyer_name", "seller_name", "passenger")
_KEY_FIELDS: frozenset[str] = _ID_FIELDS | frozenset({"airline", "itinerary"})
_GROUP_ID_DATE_FIELDS: frozenset[str] = (
    _ID_FIELDS
    | frozenset(_NAME_FIELDS)
    | frozenset({"date", "invoice_date", "flight_date", "request_date", "group_id", "currency"})
)
_DATE_FIELD_PREFERENCE: tuple[str, ...] = (
    "date",
    "invoice_date",
    "flight_date",
    "request_date",
)
_AMOUNT_FIELD_PREFERENCE: tuple[str, ...] = (
    "amount",
    "total_payable",
    "total_amount",
    "fare",
    "price",
    "total_before_tax",
)

_TRAILING_DOT_ZERO_RE = re.compile(r"^(\d+)\.0+$")
_PURE_DIGITS_RE = re.compile(r"^\d+$")

MergedRange = tuple[int, int, int, int]  # 1-based (min_row, min_col, max_row, max_col)


class BlockSummary(BaseModel):
    """Summary of an ``invoice_block`` terminated by a total row or EOF."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    group_id: str
    row_refs: tuple[str, ...]
    row_count: int
    detail_sum: StrictDecimal
    declared_total: OptionalStrictDecimal = None
    total_row_ref: str | None = None
    total_label: str | None = None
    matches_declared: bool | None = None


class TotalRowRecord(BaseModel):
    """Metadata for a detected total/summary row excluded from detail ``Row`` output."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str
    row_index: int
    label: str
    amount: OptionalStrictDecimal = None
    group_id: str | None = None
    is_grand_total: bool = False


class SheetGrid(BaseModel):
    """Normalized in-memory representation of a single worksheet or CSV table."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    name: str
    index: int
    rows: tuple[tuple[Any, ...], ...]
    merged_ranges: tuple[MergedRange, ...] = ()
    formula_cells: dict[tuple[int, int], str] = Field(default_factory=dict)
    uncalculated_formula_cells: dict[tuple[int, int], str] = Field(default_factory=dict)
    error_cells: dict[tuple[int, int], str] = Field(default_factory=dict)
    trimmed_blank_rows: int = 0
    trimmed_blank_cols: int = 0
    excel_1904: bool = False


class WorkbookData(BaseModel):
    """Loaded spreadsheet/CSV workbook with zero-based/structured sheet grids and read findings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    file_format: Literal["xlsx", "xlsm", "csv", "xls", "unknown"]
    sheets: tuple[SheetGrid, ...] = ()
    findings: tuple[Finding, ...] = ()
    encoding_used: str | None = None
    csv_delimiter: str | None = None


class SourceLoadResult(BaseModel):
    """Complete result of extracting normalized reconciliation ``Row`` items from a source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    file_path: str
    profile_name: str
    sheet_name: str | None = None
    header_row: int | None = None
    column_map: dict[str, str] = Field(default_factory=dict)
    rows: tuple[Row, ...] = ()
    blocks: tuple[BlockSummary, ...] = ()
    total_rows: tuple[TotalRowRecord, ...] = ()
    findings: tuple[Finding, ...] = ()
    rows_skipped: int = 0


def _cell_ref(file_label: str, sheet_name: str, row_idx: int, col_idx: int) -> str:
    return f"{file_label}#{sheet_name}!{get_column_letter(col_idx)}{row_idx}"


def _row_ref(file_label: str, sheet_name: str, row_idx: int) -> str:
    return f"{file_label}#{sheet_name}!R{row_idx}"


def _is_blank_cell(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    return False


def _cell_to_decimal(
    raw: Any,
    *,
    locale_hint: Literal["vi", "en", "xml"],
    source_ref: str,
) -> tuple[Decimal | None, tuple[Finding, ...]]:
    """Single Decimal I/O boundary normalizing raw values without exposing binary floats."""
    if raw is None:
        return None, ()
    if isinstance(raw, bool):
        finding = build_finding(
            "P005_AMBIGUOUS_NUMBER",
            severity=Severity.ERROR,
            evidence={"raw": str(raw), "reason": "boolean value in numeric column"},
            source_ref=source_ref,
            message_vi=f"Không thể phân tích giá trị boolean '{raw}' thành số.",
            message_en=f"Cannot parse boolean value '{raw}' as a number.",
        )
        return None, (finding,)
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            finding = build_finding(
                "P005_AMBIGUOUS_NUMBER",
                severity=Severity.ERROR,
                evidence={"raw": str(raw), "reason": "non-finite Decimal"},
                source_ref=source_ref,
            )
            return None, (finding,)
        return raw, ()
    if isinstance(raw, int):
        return Decimal(raw), ()
    if isinstance(raw, numbers.Real):
        try:
            with money_context():
                dec = Decimal(str(raw))
        except InvalidOperation:
            finding = build_finding(
                "P005_AMBIGUOUS_NUMBER",
                severity=Severity.ERROR,
                evidence={"raw": str(raw), "reason": "invalid real number"},
                source_ref=source_ref,
                message_vi=f"Không thể chuyển đổi số '{raw}' sang Decimal.",
                message_en=f"Cannot convert numeric value '{raw}' to Decimal.",
            )
            return None, (finding,)
        if not dec.is_finite():
            finding = build_finding(
                "P005_AMBIGUOUS_NUMBER",
                severity=Severity.ERROR,
                evidence={"raw": str(raw), "reason": "non-finite numeric value"},
                source_ref=source_ref,
                message_vi=f"Giá trị số không hữu hạn '{raw}'.",
                message_en=f"Non-finite numeric value '{raw}'.",
            )
            return None, (finding,)
        if dec == dec.to_integral_value():
            with money_context():
                return dec.quantize(Decimal("1")), ()
        return dec, ()
    if isinstance(raw, str):
        parsed = parse_decimal(raw, locale_hint=locale_hint, source_ref=source_ref)
        return parsed.value, parsed.findings
    finding = build_finding(
        "P005_AMBIGUOUS_NUMBER",
        severity=Severity.ERROR,
        evidence={"raw": str(raw), "type": type(raw).__name__},
        source_ref=source_ref,
        message_vi=f"Kiểu dữ liệu không hợp lệ cho cột số ({type(raw).__name__}).",
        message_en=f"Unsupported value type for numeric column ({type(raw).__name__}).",
    )
    return None, (finding,)


def _normalize_excel_cell_value(value: Any) -> Any:
    """Convert raw openpyxl/calamine binary real values at the reader boundary into Decimal."""
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Real) and not isinstance(value, (int, Decimal)):
        with money_context():
            dec = Decimal(str(value))
            if dec.is_finite() and dec == dec.to_integral_value():
                return dec.quantize(Decimal("1"))
            return dec if dec.is_finite() else None
    return value


def _extract_formula_text(value: Any) -> str | None:
    if isinstance(value, str) and value.startswith("="):
        return value
    inner_text = getattr(value, "text", None)
    if isinstance(inner_text, str) and inner_text.startswith("="):
        return inner_text
    return None


def _extract_excel_error(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip().upper()
        if stripped in _EXCEL_ERROR_TOKENS:
            return stripped
    return None


def _trim_sparse_grid(
    populated: dict[tuple[int, int], Any],
    reported_max_row: int,
    reported_max_col: int,
    merged_ranges: Sequence[MergedRange],
    formula_cells: dict[tuple[int, int], str],
    uncalc_cells: dict[tuple[int, int], str],
    error_cells: dict[tuple[int, int], str],
) -> tuple[
    tuple[tuple[Any, ...], ...],
    tuple[MergedRange, ...],
    dict[tuple[int, int], str],
    dict[tuple[int, int], str],
    dict[tuple[int, int], str],
    int,
    int,
]:
    if not populated:
        return (
            (),
            (),
            {},
            {},
            {},
            max(0, reported_max_row),
            max(0, reported_max_col),
        )

    eff_max_row = max(r for r, _ in populated)
    eff_max_col = max(c for _, c in populated)
    trimmed_rows = max(0, reported_max_row - eff_max_row)
    trimmed_cols = max(0, reported_max_col - eff_max_col)

    grid_rows: list[tuple[Any, ...]] = []
    for r in range(1, eff_max_row + 1):
        row_vals = [populated.get((r, c)) for c in range(1, eff_max_col + 1)]
        grid_rows.append(tuple(row_vals))

    bounded_merged: list[MergedRange] = []
    for min_r, min_c, max_r, max_c in merged_ranges:
        if min_r > eff_max_row or min_c > eff_max_col:
            continue
        bounded_merged.append((min_r, min_c, min(max_r, eff_max_row), min(max_c, eff_max_col)))

    bounded_formulas = {
        coord: text
        for coord, text in formula_cells.items()
        if coord[0] <= eff_max_row and coord[1] <= eff_max_col
    }
    bounded_uncalc = {
        coord: text
        for coord, text in uncalc_cells.items()
        if coord[0] <= eff_max_row and coord[1] <= eff_max_col
    }
    bounded_errors = {
        coord: code
        for coord, code in error_cells.items()
        if coord[0] <= eff_max_row and coord[1] <= eff_max_col
    }

    return (
        tuple(grid_rows),
        tuple(bounded_merged),
        bounded_formulas,
        bounded_uncalc,
        bounded_errors,
        trimmed_rows,
        trimmed_cols,
    )


def _read_xlsx(path: Path) -> WorkbookData:
    ext = path.suffix.lower()
    fmt: Literal["xlsx", "xlsm"] = "xlsm" if ext == ".xlsm" else "xlsx"
    wb_formula: Any = None
    wb_cached: Any = None
    try:
        wb_formula = openpyxl.load_workbook(
            path, data_only=False, read_only=False, keep_links=False
        )
        wb_cached = openpyxl.load_workbook(path, data_only=True, read_only=False, keep_links=False)
        excel_1904 = bool(getattr(wb_formula, "epoch", None) == CALENDAR_MAC_1904)
        sheets: list[SheetGrid] = []

        for idx, sheet_name in enumerate(wb_formula.sheetnames):
            ws_f = wb_formula[sheet_name]
            ws_c = wb_cached[sheet_name] if sheet_name in wb_cached.sheetnames else ws_f

            f_cells: dict[tuple[int, int], Any] = getattr(ws_f, "_cells", {})
            c_cells: dict[tuple[int, int], Any] = getattr(ws_c, "_cells", {})
            all_coords = set(f_cells.keys()) | set(c_cells.keys())

            populated: dict[tuple[int, int], Any] = {}
            formula_cells: dict[tuple[int, int], str] = {}
            uncalc_cells: dict[tuple[int, int], str] = {}
            error_cells: dict[tuple[int, int], str] = {}

            for coord in sorted(all_coords):
                f_cell = f_cells.get(coord)
                c_cell = c_cells.get(coord)
                f_val = f_cell.value if f_cell is not None else None
                c_val = c_cell.value if c_cell is not None else None

                formula_text = _extract_formula_text(f_val)
                err_code = _extract_excel_error(c_val) or (
                    _extract_excel_error(f_val) if formula_text is None else None
                )

                if formula_text is not None:
                    formula_cells[coord] = formula_text
                    if err_code is not None:
                        error_cells[coord] = err_code
                        populated[coord] = None
                    elif c_val is None:
                        uncalc_cells[coord] = formula_text
                        populated[coord] = None
                    else:
                        populated[coord] = _normalize_excel_cell_value(c_val)
                elif err_code is not None:
                    error_cells[coord] = err_code
                    populated[coord] = None
                elif not _is_blank_cell(c_val):
                    populated[coord] = _normalize_excel_cell_value(c_val)
                elif not _is_blank_cell(f_val):
                    populated[coord] = _normalize_excel_cell_value(f_val)

            raw_merged: list[MergedRange] = []
            for mrange in ws_f.merged_cells.ranges:
                raw_merged.append(
                    (
                        int(mrange.min_row),
                        int(mrange.min_col),
                        int(mrange.max_row),
                        int(mrange.max_col),
                    )
                )

            (
                grid_rows,
                bounded_merged,
                bounded_formulas,
                bounded_uncalc,
                bounded_errors,
                trimmed_rows,
                trimmed_cols,
            ) = _trim_sparse_grid(
                populated,
                int(ws_f.max_row or 0),
                int(ws_f.max_column or 0),
                raw_merged,
                formula_cells,
                uncalc_cells,
                error_cells,
            )

            sheets.append(
                SheetGrid(
                    name=sheet_name,
                    index=idx,
                    rows=grid_rows,
                    merged_ranges=bounded_merged,
                    formula_cells=bounded_formulas,
                    uncalculated_formula_cells=bounded_uncalc,
                    error_cells=bounded_errors,
                    trimmed_blank_rows=trimmed_rows,
                    trimmed_blank_cols=trimmed_cols,
                    excel_1904=excel_1904,
                )
            )

        return WorkbookData(file_path=str(path), file_format=fmt, sheets=tuple(sheets))
    except Exception as exc:
        finding = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": str(path), "error": str(exc)},
            source_ref=str(path),
        )
        return WorkbookData(file_path=str(path), file_format=fmt, findings=(finding,))
    finally:
        if wb_formula is not None:
            wb_formula.close()
        if wb_cached is not None:
            wb_cached.close()


def _decode_csv_bytes(raw: bytes, source_ref: str) -> tuple[str | None, str | None, Finding | None]:
    """Decode CSV bytes deterministically across utf-8-sig, utf-8, utf-16, and cp1258."""
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig", None
        except UnicodeDecodeError:
            pass
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16", None
        except UnicodeDecodeError:
            pass

    if b"\x00" not in raw:
        try:
            return raw.decode("utf-8"), "utf-8", None
        except UnicodeDecodeError:
            pass
    elif len(raw) % 2 == 0:
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                text = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            if any(delim in text for delim in (",", ";", "\t", "\n")):
                finding = build_finding(
                    "P007_ENCODING_GUESSED",
                    evidence={"encoding": enc},
                    source_ref=source_ref,
                )
                return text, enc, finding

    try:
        text = unicodedata.normalize("NFC", raw.decode("cp1258"))
        finding = build_finding(
            "P007_ENCODING_GUESSED",
            evidence={"encoding": "cp1258"},
            source_ref=source_ref,
        )
        return text, "cp1258", finding
    except UnicodeDecodeError as exc:
        err = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": source_ref, "error": f"CSV decode failed: {exc}"},
            source_ref=source_ref,
        )
        return None, None, err


def _detect_csv_delimiter(text: str) -> str:
    sample_lines = [line for line in text.splitlines() if line.strip()][:30]
    if not sample_lines:
        return ","
    sample_text = "\n".join(sample_lines)
    best_delim = ","
    best_score = (-1, -1, -1)
    for delim in (",", ";", "\t"):
        parsed = list(csv.reader(io.StringIO(sample_text), delimiter=delim))
        widths = [len(row) for row in parsed if row]
        if not widths:
            continue
        ge2 = sum(1 for w in widths if w >= 2)
        mode_width, mode_count = Counter(widths).most_common(1)[0]
        score = (ge2, mode_count, mode_width)
        if score > best_score:
            best_score = score
            best_delim = delim
    return best_delim


def _read_csv(path: Path, max_bytes: int) -> WorkbookData:
    try:
        size = path.stat().st_size
        if size > max_bytes:
            finding = build_finding(
                "P009_FILE_READ_ERROR",
                evidence={"path": str(path), "error": f"file size {size} exceeds {max_bytes}"},
                source_ref=str(path),
            )
            return WorkbookData(file_path=str(path), file_format="csv", findings=(finding,))
        raw = path.read_bytes()
    except OSError as exc:
        finding = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": str(path), "error": str(exc)},
            source_ref=str(path),
        )
        return WorkbookData(file_path=str(path), file_format="csv", findings=(finding,))

    text, encoding_used, enc_finding = _decode_csv_bytes(raw, str(path))
    findings: list[Finding] = [enc_finding] if enc_finding is not None else []
    if text is None:
        return WorkbookData(
            file_path=str(path),
            file_format="csv",
            findings=tuple(findings),
        )

    delimiter = _detect_csv_delimiter(text)
    parsed_rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))

    populated: dict[tuple[int, int], Any] = {}
    error_cells: dict[tuple[int, int], str] = {}
    max_raw_col = 0
    for r_idx, row_vals in enumerate(parsed_rows, start=1):
        max_raw_col = max(max_raw_col, len(row_vals))
        for c_idx, val in enumerate(row_vals, start=1):
            err_code = _extract_excel_error(val)
            if err_code is not None:
                error_cells[(r_idx, c_idx)] = err_code
                populated[(r_idx, c_idx)] = None
            elif not _is_blank_cell(val):
                populated[(r_idx, c_idx)] = val.strip()

    (
        grid_rows,
        _,
        _,
        _,
        bounded_errors,
        trimmed_rows,
        trimmed_cols,
    ) = _trim_sparse_grid(
        populated,
        len(parsed_rows),
        max_raw_col,
        (),
        {},
        {},
        error_cells,
    )
    sheet = SheetGrid(
        name=path.stem or "csv",
        index=0,
        rows=grid_rows,
        error_cells=bounded_errors,
        trimmed_blank_rows=trimmed_rows,
        trimmed_blank_cols=trimmed_cols,
    )
    return WorkbookData(
        file_path=str(path),
        file_format="csv",
        sheets=(sheet,),
        findings=tuple(findings),
        encoding_used=encoding_used,
        csv_delimiter=delimiter,
    )


def _load_calamine_module() -> Any | None:
    try:
        return importlib.import_module("python_calamine")
    except ImportError:
        return None


def _read_xls(path: Path) -> WorkbookData:
    calamine = _load_calamine_module()
    if calamine is None:
        finding = build_finding(
            "S007_UNSUPPORTED_FORMAT",
            evidence={"path": str(path), "extension": ".xls", "dependency": "python-calamine"},
            source_ref=str(path),
            message_vi=(
                "Không thể đọc file .xls vì gói python-calamine chưa được cài đặt trong môi trường."
            ),
            message_en=(
                "Cannot read .xls workbook because python-calamine is not installed in environment."
            ),
        )
        return WorkbookData(file_path=str(path), file_format="xls", findings=(finding,))

    wb: Any = None
    try:
        wb = calamine.CalamineWorkbook.from_path(str(path))
        props = getattr(wb, "workbook_properties", None)
        excel_1904 = bool(getattr(props, "date1904", False))
        sheets: list[SheetGrid] = []

        for idx, sheet_name in enumerate(wb.sheet_names):
            cs = wb.get_sheet_by_name(sheet_name)
            raw_rows = cs.to_python(skip_empty_area=False)
            populated: dict[tuple[int, int], Any] = {}
            error_cells: dict[tuple[int, int], str] = {}
            max_raw_col = 0

            for r_idx, row_vals in enumerate(raw_rows, start=1):
                max_raw_col = max(max_raw_col, len(row_vals))
                for c_idx, val in enumerate(row_vals, start=1):
                    err_code = _extract_excel_error(val)
                    if err_code is not None:
                        error_cells[(r_idx, c_idx)] = err_code
                        populated[(r_idx, c_idx)] = None
                    elif not _is_blank_cell(val):
                        populated[(r_idx, c_idx)] = _normalize_excel_cell_value(val)

            raw_merged: list[MergedRange] = []
            for mrange in getattr(cs, "merged_cell_ranges", ()) or ():
                (r1, c1), (r2, c2) = mrange
                raw_merged.append((int(r1) + 1, int(c1) + 1, int(r2) + 1, int(c2) + 1))

            (
                grid_rows,
                bounded_merged,
                _,
                _,
                bounded_errors,
                trimmed_rows,
                trimmed_cols,
            ) = _trim_sparse_grid(
                populated,
                len(raw_rows),
                max_raw_col,
                raw_merged,
                {},
                {},
                error_cells,
            )
            sheets.append(
                SheetGrid(
                    name=sheet_name,
                    index=idx,
                    rows=grid_rows,
                    merged_ranges=bounded_merged,
                    error_cells=bounded_errors,
                    trimmed_blank_rows=trimmed_rows,
                    trimmed_blank_cols=trimmed_cols,
                    excel_1904=excel_1904,
                )
            )

        return WorkbookData(file_path=str(path), file_format="xls", sheets=tuple(sheets))
    except Exception as exc:
        finding = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": str(path), "error": str(exc)},
            source_ref=str(path),
        )
        return WorkbookData(file_path=str(path), file_format="xls", findings=(finding,))
    finally:
        if wb is not None and hasattr(wb, "close"):
            wb.close()


def read_spreadsheet(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_SPREADSHEET_BYTES,
) -> WorkbookData:
    """Read `.xlsx`, `.xlsm`, `.csv`, or `.xls` into a trimmed, fail-soft `WorkbookData`."""
    resolved = Path(path)
    ext = resolved.suffix.lower()
    if ext not in _SUPPORTED_EXTENSIONS:
        finding = build_finding(
            "S007_UNSUPPORTED_FORMAT",
            evidence={"path": str(resolved), "extension": ext or "<none>"},
            source_ref=str(resolved),
        )
        return WorkbookData(file_path=str(resolved), file_format="unknown", findings=(finding,))

    if not resolved.exists() or not resolved.is_file():
        finding = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": str(resolved), "error": "file does not exist"},
            source_ref=str(resolved),
        )
        fmt: Literal["xlsx", "xlsm", "csv", "xls", "unknown"] = (
            "csv"
            if ext == ".csv"
            else ("xls" if ext == ".xls" else ("xlsm" if ext == ".xlsm" else "xlsx"))
        )
        return WorkbookData(file_path=str(resolved), file_format=fmt, findings=(finding,))

    try:
        size = resolved.stat().st_size
    except OSError as exc:
        finding = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": str(resolved), "error": str(exc)},
            source_ref=str(resolved),
        )
        return WorkbookData(file_path=str(resolved), file_format="unknown", findings=(finding,))

    if size > max_bytes:
        finding = build_finding(
            "P009_FILE_READ_ERROR",
            evidence={"path": str(resolved), "error": f"file size {size} exceeds {max_bytes}"},
            source_ref=str(resolved),
        )
        return WorkbookData(file_path=str(resolved), file_format="unknown", findings=(finding,))

    if ext in (".xlsx", ".xlsm"):
        return _read_xlsx(resolved)
    if ext == ".csv":
        return _read_csv(resolved, max_bytes=max_bytes)
    return _read_xls(resolved)


def build_header_expanded_rows(
    grid: SheetGrid,
    max_rows: int,
) -> list[tuple[int, list[Any]]]:
    """Build 1-based rows up to ``max_rows`` with merged header cells expanded."""
    limit = min(max_rows, len(grid.rows))
    if limit == 0:
        return []
    merged_lookup: dict[tuple[int, int], Any] = {}
    for min_r, min_c, max_r, max_c in grid.merged_ranges:
        if min_r > limit:
            continue
        top_left = (
            grid.rows[min_r - 1][min_c - 1] if min_c - 1 < len(grid.rows[min_r - 1]) else None
        )
        if _is_blank_cell(top_left):
            continue
        for r in range(min_r, min(max_r, limit) + 1):
            for c in range(min_c, max_c + 1):
                merged_lookup[(r, c)] = top_left

    expanded: list[tuple[int, list[Any]]] = []
    for r_idx in range(1, limit + 1):
        src_row = grid.rows[r_idx - 1]
        row_list: list[Any] = []
        for c_idx in range(1, len(src_row) + 1):
            val = src_row[c_idx - 1]
            if _is_blank_cell(val) and (r_idx, c_idx) in merged_lookup:
                val = merged_lookup[(r_idx, c_idx)]
            row_list.append(val)
        expanded.append((r_idx, row_list))
    return expanded


def _match_header_row(
    grid: SheetGrid,
    columns: dict[str, ColumnSpec],
    *,
    scan_rows: int,
    min_match: int,
    pinned_row: int | None,
    fuzzy_threshold: Decimal = Decimal("90"),
) -> tuple[int | None, dict[str, int], dict[int, str], tuple[str, ...]]:
    """Detect the best header row (1-based) and 1-based column indices per logical field."""
    expanded = build_header_expanded_rows(grid, pinned_row if pinned_row is not None else scan_rows)
    if pinned_row is not None:
        expanded = [pair for pair in expanded if pair[0] == pinned_row]

    norm_synonyms: dict[str, tuple[str, ...]] = {
        field: tuple(norm for syn in spec.synonyms if (norm := normalize_text(syn)))
        for field, spec in columns.items()
    }

    best_score: tuple[int, int, Decimal, int] | None = None
    best_row: int | None = None
    best_map: dict[str, int] = {}

    for r_idx, row_vals in expanded:
        headers_norm = [
            (c_idx, normalize_text(str(val)))
            for c_idx, val in enumerate(row_vals, start=1)
            if not _is_blank_cell(val)
        ]
        if not headers_norm:
            continue

        candidates: list[tuple[int, Decimal, int, str, int]] = []
        for field_name, syns in norm_synonyms.items():
            for c_idx, h_norm in headers_norm:
                if not h_norm:
                    continue
                if h_norm in syns:
                    candidates.append((1, Decimal("100"), -c_idx, field_name, c_idx))
                    continue
                best_ratio = Decimal("0")
                for syn in syns:
                    with money_context():
                        score = Decimal(str(fuzz.ratio(h_norm, syn)))
                    if score > best_ratio:
                        best_ratio = score
                if best_ratio >= fuzzy_threshold:
                    candidates.append((0, best_ratio, -c_idx, field_name, c_idx))

        candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3]))
        used_fields: set[str] = set()
        used_cols: set[int] = set()
        assigned: dict[str, int] = {}
        total_conf = Decimal("0")

        for _, conf, _, field_name, c_idx in candidates:
            if field_name in used_fields or c_idx in used_cols:
                continue
            used_fields.add(field_name)
            used_cols.add(c_idx)
            assigned[field_name] = c_idx
            total_conf += conf

        req_matched = sum(1 for f, spec in columns.items() if spec.required and f in assigned)
        matched_count = len(assigned)
        score_key = (req_matched, matched_count, total_conf, -r_idx)
        if best_score is None or score_key > best_score:
            best_score = score_key
            best_row = r_idx
            best_map = assigned

    if best_row is None:
        return None, {}, {}, tuple(f for f, s in columns.items() if s.required)

    effective_min = 1 if pinned_row is not None else min_match
    if len(best_map) < effective_min and pinned_row is None:
        return None, {}, {}, tuple(f for f, s in columns.items() if s.required)

    missing_required = tuple(
        f for f, spec in columns.items() if spec.required and f not in best_map
    )
    header_row_vals = expanded[[r for r, _ in expanded].index(best_row)][1]
    col_letters = {
        c_idx: str(header_row_vals[c_idx - 1]).strip()
        for c_idx in best_map.values()
        if c_idx - 1 < len(header_row_vals) and not _is_blank_cell(header_row_vals[c_idx - 1])
    }
    return best_row, best_map, col_letters, missing_required


def _select_sheet_and_header(
    workbook: WorkbookData,
    profile: SourceProfile,
    file_label: str,
) -> tuple[
    SheetGrid | None,
    int | None,
    dict[str, int],
    tuple[str, ...],
    tuple[Finding, ...],
]:
    if not workbook.sheets:
        return None, None, {}, (), ()

    target_sheets: list[SheetGrid]
    if isinstance(profile.sheet, int):
        if 0 <= profile.sheet < len(workbook.sheets):
            target_sheets = [workbook.sheets[profile.sheet]]
        else:
            finding = build_finding(
                "P009_FILE_READ_ERROR",
                evidence={"sheet_index": str(profile.sheet), "count": str(len(workbook.sheets))},
                source_ref=file_label,
                message_vi=f"Không tìm thấy sheet chỉ số {profile.sheet} trong file.",
                message_en=f"Worksheet index {profile.sheet} does not exist in workbook.",
            )
            return None, None, {}, (), (finding,)
    elif profile.sheet != "auto":
        matched = [s for s in workbook.sheets if s.name == profile.sheet]
        if not matched:
            norm_target = normalize_text(profile.sheet)
            matched = [s for s in workbook.sheets if normalize_text(s.name) == norm_target]
        if not matched:
            finding = build_finding(
                "P009_FILE_READ_ERROR",
                evidence={
                    "sheet": profile.sheet,
                    "available": ", ".join(s.name for s in workbook.sheets),
                },
                source_ref=file_label,
                message_vi=f"Không tìm thấy sheet '{profile.sheet}' trong file.",
                message_en=f"Worksheet '{profile.sheet}' was not found in workbook.",
            )
            return None, None, {}, (), (finding,)
        target_sheets = matched
    else:
        target_sheets = list(workbook.sheets)

    best_choice: (
        tuple[tuple[int, int, int, int], SheetGrid, int, dict[str, int], tuple[str, ...]] | None
    ) = None
    for sheet in target_sheets:
        h_row, col_map, _, missing_req = _match_header_row(
            sheet,
            profile.columns,
            scan_rows=profile.header_detect.scan_rows,
            min_match=profile.header_detect.min_match,
            pinned_row=profile.row_rules.header_row,
        )
        if h_row is None:
            continue
        req_matched = sum(1 for f, s in profile.columns.items() if s.required and f in col_map)
        rank = (req_matched, len(col_map), len(sheet.rows), -sheet.index)
        if best_choice is None or rank > best_choice[0]:
            best_choice = (rank, sheet, h_row, col_map, missing_req)

    if best_choice is None:
        fallback_sheet = target_sheets[0]
        finding = build_finding(
            "S002_HEADER_NOT_FOUND",
            evidence={
                "sheet": fallback_sheet.name,
                "scan_rows": str(profile.header_detect.scan_rows),
                "min_match": str(profile.header_detect.min_match),
            },
            source_ref=f"{file_label}#{fallback_sheet.name}",
        )
        return fallback_sheet, None, {}, (), (finding,)

    _, chosen_sheet, h_row, col_map, missing_req = best_choice
    findings: list[Finding] = []
    for req_field in missing_req:
        findings.append(
            build_finding(
                "S003_MISSING_REQUIRED_COLUMN",
                evidence={"field": req_field, "sheet": chosen_sheet.name},
                source_ref=f"{file_label}#{chosen_sheet.name}!R{h_row}",
            )
        )
    return chosen_sheet, h_row, col_map, missing_req, tuple(findings)


def _is_merged_fillable_field(field_name: str, spec: ColumnSpec, profile: SourceProfile) -> bool:
    if spec.type in (ColumnType.MONEY, ColumnType.INT):
        return False
    if not profile.row_rules.fill_merged_group_columns_only:
        return True
    if field_name == profile.row_rules.group_column:
        return True
    if field_name in profile.row_rules.merged_fill_columns:
        return True
    return spec.type == ColumnType.DATE or field_name in _GROUP_ID_DATE_FIELDS


def _match_total_row(
    row_values: Sequence[Any],
    norm_markers: tuple[str, ...],
) -> str | None:
    """Return total marker label if row is a total row (excluding company names)."""
    for val in row_values:
        if _is_blank_cell(val) or not isinstance(val, str):
            continue
        norm = normalize_text(val)
        if not norm:
            continue
        if norm.startswith(("tong cong ty", "tong cty", "cong ty", "cty ")):
            continue
        for marker in norm_markers:
            if not marker:
                continue
            if norm == marker or norm.startswith(f"{marker} "):
                return val.strip()
    return None


def _coerce_identifier_cell(
    field_name: str,
    raw_val: Any,
    source_ref: str,
) -> tuple[str, str, tuple[Finding, ...]]:
    """Normalize an ID cell (MST/CCCD/SHDon/etc.) while preserving original representation."""
    findings: list[Finding] = []
    was_numeric = False

    if isinstance(raw_val, bool):
        raw_str = str(raw_val)
        return raw_str, raw_str, ()

    if isinstance(raw_val, int):
        raw_str = str(raw_val)
        digits = raw_str
        was_numeric = True
    elif isinstance(raw_val, Decimal):
        raw_str = format(raw_val, "f")
        if raw_val == raw_val.to_integral_value():
            digits = str(int(raw_val))
            was_numeric = True
        else:
            digits = raw_str
    elif isinstance(raw_val, numbers.Real):
        with money_context():
            dec = Decimal(str(raw_val))
        raw_str = format(dec, "f")
        if dec.is_finite() and dec == dec.to_integral_value():
            digits = str(int(dec))
            was_numeric = True
        else:
            digits = raw_str
    else:
        raw_str = str(raw_val).strip()
        dot_zero_match = _TRAILING_DOT_ZERO_RE.fullmatch(raw_str)
        if dot_zero_match is not None:
            digits = dot_zero_match.group(1)
            was_numeric = True
        else:
            digits = raw_str

    if field_name in _MST_FIELDS:
        cleaned = normalize_tax_code(digits)
        if cleaned.isdigit() and len(cleaned) == 9:
            candidate = f"0{cleaned}"
            validation = validate_tax_id(candidate)
            findings.append(
                build_finding(
                    "S006_NUMERIC_ID_COERCED",
                    evidence={
                        "field": field_name,
                        "raw": raw_str,
                        "normalized": candidate,
                        "checksum_valid": str(validation.valid).lower(),
                        "reason": "9-digit numeric MST padded with leading 0",
                    },
                    source_ref=source_ref,
                    field=field_name,
                )
            )
            return raw_str, candidate, tuple(findings)

        validation = validate_tax_id(cleaned)
        if was_numeric:
            findings.append(
                build_finding(
                    "S006_NUMERIC_ID_COERCED",
                    evidence={
                        "field": field_name,
                        "raw": raw_str,
                        "normalized": validation.normalized,
                        "checksum_valid": str(validation.valid).lower(),
                        "reason": "numeric MST stored without text formatting",
                    },
                    source_ref=source_ref,
                    field=field_name,
                )
            )
        return raw_str, validation.normalized, tuple(findings)

    if field_name in _CCCD_FIELDS:
        digits_only = "".join(ch for ch in digits if ch.isdigit())
        if len(digits_only) in (10, 11) and (was_numeric or _PURE_DIGITS_RE.fullmatch(digits)):
            padded = digits_only.zfill(12)
            validation = validate_tax_id(padded)
            if validation.kind == TaxIdKind.PERSONAL_CCCD_12:
                findings.append(
                    build_finding(
                        "S006_NUMERIC_ID_COERCED",
                        evidence={
                            "field": field_name,
                            "raw": raw_str,
                            "normalized": padded,
                            "checksum_valid": str(validation.valid).lower(),
                            "reason": "CCCD padded with leading zeros to 12 digits",
                        },
                        source_ref=source_ref,
                        field=field_name,
                    )
                )
                return raw_str, padded, tuple(findings)
        if was_numeric:
            findings.append(
                build_finding(
                    "S006_NUMERIC_ID_COERCED",
                    evidence={
                        "field": field_name,
                        "raw": raw_str,
                        "normalized": digits_only or digits,
                        "reason": "numeric CCCD cell converted to string",
                    },
                    source_ref=source_ref,
                    field=field_name,
                )
            )
        return raw_str, digits_only or digits, tuple(findings)

    normalized_id = norm_code(digits)
    if was_numeric:
        findings.append(
            build_finding(
                "S006_NUMERIC_ID_COERCED",
                evidence={
                    "field": field_name,
                    "raw": raw_str,
                    "normalized": normalized_id,
                    "reason": "numeric identifier cell coerced to text",
                },
                source_ref=source_ref,
                field=field_name,
            )
        )
    return raw_str, normalized_id, tuple(findings)


def _parse_date_cell(
    raw_val: Any,
    profile: SourceProfile,
    *,
    excel_1904: bool,
    source_ref: str,
) -> tuple[date | None, str, tuple[Finding, ...]]:
    if isinstance(raw_val, datetime):
        raw_str = raw_val.date().isoformat()
        res = parse_date(
            raw_val,
            formats=profile.date_formats,
            day_first=profile.day_first,
            excel_1904=excel_1904,
            warn_ambiguous=not profile.strict_date_format,
            source_ref=source_ref,
        )
        return res.value, raw_str, res.findings
    if isinstance(raw_val, date):
        return raw_val, raw_val.isoformat(), ()
    if isinstance(raw_val, bool):
        finding = build_finding(
            "P006_INVALID_DATE",
            evidence={"raw": str(raw_val), "reason": "boolean value in date column"},
            source_ref=source_ref,
        )
        return None, str(raw_val), (finding,)
    if isinstance(raw_val, (int, Decimal, numbers.Real)):
        with money_context():
            dec = raw_val if isinstance(raw_val, Decimal) else Decimal(str(raw_val))
        raw_str = format(dec, "f")
        if not dec.is_finite():
            finding = build_finding(
                "P006_INVALID_DATE",
                evidence={"raw": raw_str, "reason": "non-finite Excel date serial"},
                source_ref=source_ref,
            )
            return None, raw_str, (finding,)
        serial = int(dec)
        res = parse_date(
            serial,
            formats=profile.date_formats,
            day_first=profile.day_first,
            excel_1904=excel_1904,
            warn_ambiguous=not profile.strict_date_format,
            source_ref=source_ref,
        )
        return res.value, raw_str, res.findings

    raw_str = str(raw_val).strip()
    res = parse_date(
        raw_str,
        formats=profile.date_formats,
        day_first=profile.day_first,
        excel_1904=excel_1904,
        warn_ambiguous=not profile.strict_date_format,
        source_ref=source_ref,
    )
    return res.value, raw_str, res.findings


def _pick_amount_value(
    money_values: dict[str, Decimal],
) -> Decimal | None:
    for candidate in _AMOUNT_FIELD_PREFERENCE:
        if candidate in money_values:
            return money_values[candidate]
    if money_values:
        first_key = sorted(money_values)[0]
        return money_values[first_key]
    return None


def _pick_date_value(date_values: dict[str, date]) -> date | None:
    for candidate in _DATE_FIELD_PREFERENCE:
        if candidate in date_values:
            return date_values[candidate]
    if date_values:
        first_key = sorted(date_values)[0]
        return date_values[first_key]
    return None


def _pick_name_value(str_values: dict[str, str]) -> str | None:
    for candidate in _NAME_FIELDS:
        if candidate in str_values and str_values[candidate].strip():
            return str_values[candidate].strip()
    return None


def extract_rows_from_workbook(
    workbook: WorkbookData,
    profile: SourceProfile,
    *,
    source_id: str | None = None,
) -> SourceLoadResult:
    """Extract normalized ``Row`` records, invoice blocks, and explicit ``Finding``s."""
    file_path = workbook.file_path
    file_label = Path(file_path).name or file_path
    resolved_source_id = source_id or file_label
    findings: list[Finding] = list(workbook.findings)

    sheet, header_row, col_map, _, sel_findings = _select_sheet_and_header(
        workbook, profile, file_label
    )
    findings.extend(sel_findings)

    if sheet is None or header_row is None:
        return SourceLoadResult(
            source_id=resolved_source_id,
            file_path=file_path,
            profile_name=profile.name,
            sheet_name=sheet.name if sheet is not None else None,
            header_row=header_row,
            findings=tuple(findings),
        )

    # Precompute merged top-left lookups per coordinate
    merged_top_left: dict[tuple[int, int], tuple[int, int]] = {}
    for min_r, min_c, max_r, max_c in sheet.merged_ranges:
        for r in range(min_r, max_r + 1):
            for c in range(min_c, max_c + 1):
                merged_top_left[(r, c)] = (min_r, min_c)

    # Surface uncalculated formulas and Excel error cells in header or data area once at origin
    reported_coords: set[tuple[int, int]] = set()
    mapped_col_indices = set(col_map.values())
    for coord, formula_text in sorted(sheet.uncalculated_formula_cells.items()):
        r_idx, c_idx = coord
        if r_idx >= header_row and (c_idx in mapped_col_indices or r_idx == header_row):
            reported_coords.add(coord)
            findings.append(
                build_finding(
                    "S001_UNCALCULATED_FORMULA",
                    evidence={
                        "file": file_label,
                        "sheet": sheet.name,
                        "cell": f"{get_column_letter(c_idx)}{r_idx}",
                        "formula": formula_text,
                    },
                    source_ref=_cell_ref(file_label, sheet.name, r_idx, c_idx),
                )
            )
    for coord, err_code in sorted(sheet.error_cells.items()):
        r_idx, c_idx = coord
        if r_idx >= header_row and (c_idx in mapped_col_indices or r_idx == header_row):
            reported_coords.add(coord)
            findings.append(
                build_finding(
                    "S005_EXCEL_FORMULA_ERROR",
                    evidence={
                        "file": file_label,
                        "sheet": sheet.name,
                        "cell": f"{get_column_letter(c_idx)}{r_idx}",
                        "error_code": err_code,
                    },
                    source_ref=_cell_ref(file_label, sheet.name, r_idx, c_idx),
                    error_code=err_code,
                )
            )

    norm_markers = tuple(
        m for marker in profile.row_rules.total_row_markers if (m := normalize_text(marker))
    )

    rows_out: list[Row] = []
    blocks_out: list[BlockSummary] = []
    totals_out: list[TotalRowRecord] = []
    rows_skipped = 0

    block_idx = 1
    current_block_refs: list[str] = []
    current_block_amounts: list[Decimal] = []

    def _current_block_id() -> str:
        return f"{resolved_source_id}:block:{block_idx:04d}"

    def _finalize_block(
        *,
        declared_total: Decimal | None,
        total_row_ref: str | None,
        total_label: str | None,
    ) -> None:
        nonlocal block_idx, current_block_refs, current_block_amounts
        if not current_block_refs:
            return
        gid = _current_block_id()
        detail_sum = money_sum(current_block_amounts)
        matches: bool | None = None
        if declared_total is not None:
            matches = detail_sum == declared_total
            if not matches:
                findings.append(
                    build_finding(
                        "S008_BLOCK_TOTAL_MISMATCH",
                        evidence={
                            "group_id": gid,
                            "detail_sum": format(detail_sum, "f"),
                            "declared_total": format(declared_total, "f"),
                            "total_row_ref": total_row_ref or "",
                        },
                        source_ref=total_row_ref or f"{file_label}#{sheet.name}",
                    )
                )
        blocks_out.append(
            BlockSummary(
                group_id=gid,
                row_refs=tuple(current_block_refs),
                row_count=len(current_block_refs),
                detail_sum=detail_sum,
                declared_total=declared_total,
                total_row_ref=total_row_ref,
                total_label=total_label,
                matches_declared=matches,
            )
        )
        block_idx += 1
        current_block_refs = []
        current_block_amounts = []

    for r_idx in range(header_row + 1, len(sheet.rows) + 1):
        raw_row = sheet.rows[r_idx - 1]
        if profile.row_rules.skip_blank_rows and all(_is_blank_cell(v) for v in raw_row):
            rows_skipped += 1
            continue

        total_label = _match_total_row(raw_row, norm_markers)
        if total_label is not None:
            rows_skipped += 1
            r_ref = _row_ref(file_label, sheet.name, r_idx)
            declared_total: Decimal | None = None
            for cand_field in _AMOUNT_FIELD_PREFERENCE:
                if cand_field not in col_map:
                    continue
                c_idx = col_map[cand_field]
                c_val = raw_row[c_idx - 1] if c_idx - 1 < len(raw_row) else None
                if not _is_blank_cell(c_val):
                    parsed_tot, tot_findings = _cell_to_decimal(
                        c_val,
                        locale_hint=profile.number_locale,
                        source_ref=_cell_ref(file_label, sheet.name, r_idx, c_idx),
                    )
                    findings.extend(tot_findings)
                    declared_total = parsed_tot
                    break

            is_grand = profile.row_rules.group_by == "invoice_block" and not current_block_refs
            gid_for_total = (
                _current_block_id()
                if profile.row_rules.group_by == "invoice_block" and current_block_refs
                else None
            )
            totals_out.append(
                TotalRowRecord(
                    ref=r_ref,
                    row_index=r_idx,
                    label=total_label,
                    amount=declared_total,
                    group_id=gid_for_total,
                    is_grand_total=is_grand,
                )
            )
            if profile.row_rules.group_by == "invoice_block" and current_block_refs:
                _finalize_block(
                    declared_total=declared_total,
                    total_row_ref=r_ref,
                    total_label=total_label,
                )
            continue

        raw_dict: dict[str, str] = {}
        keys_dict: dict[str, str] = {}
        str_values: dict[str, str] = {}
        money_values: dict[str, Decimal] = {}
        date_values: dict[str, date] = {}
        has_any_mapped_value = False

        for field_name, c_idx in col_map.items():
            spec = profile.columns[field_name]
            cell_val = raw_row[c_idx - 1] if c_idx - 1 < len(raw_row) else None
            c_ref = _cell_ref(file_label, sheet.name, r_idx, c_idx)
            coord = (r_idx, c_idx)

            is_merged_sub = coord in merged_top_left and merged_top_left[coord] != coord
            if (
                _is_blank_cell(cell_val)
                and is_merged_sub
                and _is_merged_fillable_field(field_name, spec, profile)
            ):
                tl_r, tl_c = merged_top_left[coord]
                if tl_r > header_row and tl_r - 1 < len(sheet.rows):
                    tl_row = sheet.rows[tl_r - 1]
                    if tl_c - 1 < len(tl_row):
                        cell_val = tl_row[tl_c - 1]

            if _is_blank_cell(cell_val):
                # Avoid double-reporting when cell failed due to S001/S005
                if coord not in reported_coords and (spec.required or field_name == "quantity"):
                    findings.append(
                        build_finding(
                            "S004_MISSING_DATA_EXPLICIT",
                            evidence={
                                "field": field_name,
                                "cell": f"{get_column_letter(c_idx)}{r_idx}",
                                "sheet": sheet.name,
                            },
                            source_ref=c_ref,
                        )
                    )
                continue

            has_any_mapped_value = True

            if spec.type == ColumnType.MONEY:
                raw_dict[field_name] = (
                    format(cell_val, "f")
                    if isinstance(cell_val, Decimal)
                    else str(cell_val).strip()
                )
                dec_val, dec_findings = _cell_to_decimal(
                    cell_val,
                    locale_hint=profile.number_locale,
                    source_ref=c_ref,
                )
                findings.extend(dec_findings)
                if dec_val is not None:
                    money_values[field_name] = dec_val
            elif spec.type == ColumnType.INT:
                raw_dict[field_name] = (
                    format(cell_val, "f")
                    if isinstance(cell_val, Decimal)
                    else str(cell_val).strip()
                )
                dec_val, dec_findings = _cell_to_decimal(
                    cell_val,
                    locale_hint=profile.number_locale,
                    source_ref=c_ref,
                )
                findings.extend(dec_findings)
                if dec_val is not None:
                    if dec_val != dec_val.to_integral_value():
                        findings.append(
                            build_finding(
                                "P005_AMBIGUOUS_NUMBER",
                                severity=Severity.WARN,
                                evidence={
                                    "field": field_name,
                                    "raw": raw_dict[field_name],
                                    "reason": "non-integer value in integer column",
                                },
                                source_ref=c_ref,
                            )
                        )
                    else:
                        keys_dict[field_name] = str(int(dec_val))
            elif spec.type == ColumnType.DATE:
                parsed_d, raw_str, date_findings = _parse_date_cell(
                    cell_val,
                    profile,
                    excel_1904=sheet.excel_1904,
                    source_ref=c_ref,
                )
                raw_dict[field_name] = raw_str
                findings.extend(date_findings)
                if parsed_d is not None:
                    date_values[field_name] = parsed_d
            else:
                if field_name in _ID_FIELDS:
                    raw_str, norm_id, id_findings = _coerce_identifier_cell(
                        field_name, cell_val, c_ref
                    )
                    raw_dict[field_name] = raw_str
                    findings.extend(id_findings)
                    if norm_id:
                        keys_dict[field_name] = norm_id
                else:
                    raw_str = str(cell_val).strip()
                    raw_dict[field_name] = raw_str
                    str_values[field_name] = raw_str
                    if field_name in _KEY_FIELDS:
                        norm_k = norm_code(raw_str)
                        if norm_k:
                            keys_dict[field_name] = norm_k

        if not has_any_mapped_value:
            rows_skipped += 1
            continue

        row_name = _pick_name_value(str_values)
        name_core: str | None = None
        legal_form: str | None = None
        if row_name is not None:
            parts = split_company_name(row_name)
            name_core = parts.core_name or None
            legal_form = parts.legal_form

        row_amount = _pick_amount_value(money_values)
        row_date = _pick_date_value(date_values)
        r_ref = _row_ref(file_label, sheet.name, r_idx)

        group_id: str | None
        if profile.row_rules.group_by == "invoice_block":
            group_id = _current_block_id()
            current_block_refs.append(r_ref)
            if row_amount is not None:
                current_block_amounts.append(row_amount)
        elif profile.row_rules.group_by == "column":
            g_col = profile.row_rules.group_column
            g_val = (
                keys_dict.get(g_col or "")
                or str_values.get(g_col or "")
                or raw_dict.get(g_col or "")
            )
            group_id = norm_code(g_val) if g_val else None
        else:
            group_id = None

        rows_out.append(
            Row(
                source_id=resolved_source_id,
                source_role=profile.role,
                ref=r_ref,
                keys=keys_dict,
                name=row_name,
                name_core=name_core,
                legal_form=legal_form,
                row_date=row_date,
                amount=row_amount,
                currency=profile.currency,
                group_id=group_id,
                raw=raw_dict,
            )
        )

    if profile.row_rules.group_by == "invoice_block" and current_block_refs:
        _finalize_block(declared_total=None, total_row_ref=None, total_label=None)

    if not rows_out:
        findings.append(
            build_finding(
                "S004_MISSING_DATA_EXPLICIT",
                evidence={"sheet": sheet.name, "reason": "no data rows extracted after header"},
                source_ref=f"{file_label}#{sheet.name}",
            )
        )

    column_map_letters = {field: get_column_letter(c_idx) for field, c_idx in col_map.items()}
    return SourceLoadResult(
        source_id=resolved_source_id,
        file_path=file_path,
        profile_name=profile.name,
        sheet_name=sheet.name,
        header_row=header_row,
        column_map=column_map_letters,
        rows=tuple(rows_out),
        blocks=tuple(blocks_out),
        total_rows=tuple(totals_out),
        findings=tuple(findings),
        rows_skipped=rows_skipped,
    )


def load_source(
    path: str | Path,
    profile: SourceProfile,
    *,
    source_id: str | None = None,
    max_bytes: int = DEFAULT_MAX_SPREADSHEET_BYTES,
) -> SourceLoadResult:
    """Read a spreadsheet/CSV file and extract normalized `Row` objects using `profile`."""
    workbook = read_spreadsheet(path, max_bytes=max_bytes)
    return extract_rows_from_workbook(workbook, profile, source_id=source_id)
