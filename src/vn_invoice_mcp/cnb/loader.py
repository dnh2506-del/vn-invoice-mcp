"""Multi-format C&B / BHXH loader (.xlsx and .csv) with zero binary floating-point.

Key invariants:
- Reuses ``parse_bank_amount`` from ``vn_invoice_mcp.bank.loader`` (pure ``Decimal``).
- Decodes CSV deterministically: ``utf-16`` BOM -> ``utf-8-sig`` -> ``cp1258`` + NFC.
- Restores dropped leading zeros on numeric Excel ``bhxh_id`` (10 digits) and ``cccd``
  (12 digits) via ``zfill(10)`` / ``zfill(12)`` while emitting
  ``CNB_NUMERIC_ID_PRECISION_OR_LEADING_ZERO`` warning.
- Supports both flat-table and Key-Value (``metric_row_aliases``) layouts for C12-TS.
- Content-derived canonical ``row_id`` values never depend on ``row_index``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import numbers
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import openpyxl
from openpyxl.utils import get_column_letter

from vn_invoice_mcp.bank.loader import parse_bank_amount
from vn_invoice_mcp.cnb.models import (
    BatchPayrollRow,
    C12Summary,
    CnBLoadResult,
    CnBProfile,
    CnBRole,
    D02Row,
    EmployeeInsuranceGroup,
    PayrollRow,
    build_cnb_finding,
)
from vn_invoice_mcp.cnb.profiles import load_cnb_profile
from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.core.money import money_context, round_vnd
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.models.finding import Finding, Severity

DEFAULT_MAX_CNB_BYTES = 50 * 1024 * 1024
_XLSX_MAGIC = b"PK\x03\x04"
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UTF8_BOM = b"\xef\xbb\xbf"
_INVISIBLE_CHARS = ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00ad")
_MULTI_SPACE_RE = re.compile(r"\s+")
_BLANK_TOKENS = frozenset({"", "-", "–", "—", "--"})
_PERIOD_IN_TEXT_RE = re.compile(r"\b(20\d{2})[-/](0[1-9]|1[0-2])\b")
_MMYYYY_RE = re.compile(r"\b(0[1-9]|1[0-2])[-/](20\d{2})\b")

_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class _RawTable:
    file_format: Literal["xlsx", "csv"]
    rows: tuple[tuple[object, ...], ...]
    row_numbers: tuple[int, ...]
    numeric_coords: frozenset[tuple[int, int]]
    encoding_used: str | None = None
    csv_delimiter: str | None = None
    findings: tuple[Finding, ...] = ()


def _nfc_clean(text: str) -> str:
    nfc = unicodedata.normalize("NFC", text)
    for ch in _INVISIBLE_CHARS:
        nfc = nfc.replace(ch, "")
    return nfc


def _clean_str(raw: object) -> str:
    if raw is None:
        return ""
    return _MULTI_SPACE_RE.sub(" ", _nfc_clean(str(raw))).strip()


def _is_blank(raw: object) -> bool:
    if raw is None:
        return True
    if isinstance(raw, str):
        return _clean_str(raw) in _BLANK_TOKENS
    return False


def _decode_csv_bytes(
    raw_bytes: bytes, source_ref: str
) -> tuple[str | None, str | None, tuple[Finding, ...]]:
    if raw_bytes.startswith(_UTF16_BOMS):
        try:
            return unicodedata.normalize("NFC", raw_bytes.decode("utf-16")), "utf-16", ()
        except UnicodeDecodeError as exc:
            return (
                None,
                None,
                (
                    build_cnb_finding(
                        "CNB003_DECODE_FAILED",
                        evidence={"encoding": "utf-16", "error": str(exc)},
                        source_ref=source_ref,
                    ),
                ),
            )
    try:
        has_bom = raw_bytes.startswith(_UTF8_BOM)
        return (
            unicodedata.normalize("NFC", raw_bytes.decode("utf-8-sig")),
            "utf-8-sig" if has_bom else "utf-8",
            (),
        )
    except UnicodeDecodeError:
        pass
    try:
        text = unicodedata.normalize("NFC", raw_bytes.decode("cp1258"))
        return (
            text,
            "cp1258",
            (
                build_cnb_finding(
                    "CNB004_ENCODING_FALLBACK",
                    evidence={"encoding": "cp1258"},
                    source_ref=source_ref,
                ),
            ),
        )
    except UnicodeDecodeError as exc:
        return (
            None,
            None,
            (
                build_cnb_finding(
                    "CNB003_DECODE_FAILED",
                    evidence={"encoding": "cp1258", "error": str(exc)},
                    source_ref=source_ref,
                ),
            ),
        )


def _detect_delimiter(text: str) -> str:
    sample_lines = [line for line in text.splitlines() if line.strip()][:30]
    if not sample_lines:
        return ","
    sample = "\n".join(sample_lines)
    best_delim = ","
    best_score = (-1, -1, -1)
    for delim in (",", ";", "\t"):
        parsed = list(csv.reader(io.StringIO(sample), delimiter=delim))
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


def _parse_xlsx(raw_bytes: bytes, source_ref: str) -> tuple[_RawTable | None, Finding | None]:
    wb: Any = None
    try:
        wb = openpyxl.load_workbook(
            io.BytesIO(raw_bytes),
            data_only=True,
            read_only=False,
            keep_links=False,
        )
        ws = wb[wb.sheetnames[0]]
        cells_dict: dict[tuple[int, int], Any] = getattr(ws, "_cells", {})
        if not cells_dict:
            return None, build_cnb_finding(
                "CNB002_EMPTY_OR_CORRUPT_FILE",
                evidence={"reason": "worksheet contains no cells"},
                source_ref=source_ref,
            )
        max_row = max(r for r, _ in cells_dict)
        max_col = max(c for _, c in cells_dict)
        numeric_coords: set[tuple[int, int]] = set()
        rows: list[tuple[object, ...]] = []
        row_numbers: list[int] = []
        for r_idx in range(1, max_row + 1):
            row_vals: list[object] = []
            for c_idx in range(1, max_col + 1):
                cell = cells_dict.get((r_idx, c_idx))
                if cell is None:
                    row_vals.append(None)
                    continue
                val = cell.value
                if getattr(cell, "data_type", None) == "n":
                    numeric_coords.add((r_idx, c_idx))
                if isinstance(val, str):
                    row_vals.append(_nfc_clean(val))
                elif isinstance(val, bool):
                    row_vals.append(val)
                elif isinstance(val, numbers.Real) and not isinstance(val, (int, Decimal)):
                    with money_context():
                        dec = Decimal(str(val))
                        if dec.is_finite() and dec == dec.to_integral_value():
                            row_vals.append(dec.quantize(Decimal("1")))
                        else:
                            row_vals.append(dec if dec.is_finite() else None)
                else:
                    row_vals.append(val)
            rows.append(tuple(row_vals))
            row_numbers.append(r_idx)
        return (
            _RawTable(
                file_format="xlsx",
                rows=tuple(rows),
                row_numbers=tuple(row_numbers),
                numeric_coords=frozenset(numeric_coords),
            ),
            None,
        )
    except Exception as exc:
        return None, build_cnb_finding(
            "CNB002_EMPTY_OR_CORRUPT_FILE",
            evidence={"error": f"{type(exc).__name__}: {exc}"},
            source_ref=source_ref,
        )
    finally:
        if wb is not None:
            wb.close()


def _read_table(
    path: Path, role: CnBRole, max_bytes: int
) -> tuple[_RawTable | None, CnBLoadResult | None]:
    source_label = path.name or str(path)
    if not path.exists() or not path.is_file():
        return None, CnBLoadResult(
            file_path=str(path),
            role=role,
            file_format="unknown",
            findings=(
                build_cnb_finding(
                    "CNB002_EMPTY_OR_CORRUPT_FILE",
                    evidence={"error": "file not found"},
                    source_ref=source_label,
                ),
            ),
        )
    try:
        size = path.stat().st_size
        if size == 0 or size > max_bytes:
            return None, CnBLoadResult(
                file_path=str(path),
                role=role,
                file_format="unknown",
                findings=(
                    build_cnb_finding(
                        "CNB002_EMPTY_OR_CORRUPT_FILE",
                        evidence={"size": str(size), "max_bytes": str(max_bytes)},
                        source_ref=source_label,
                    ),
                ),
            )
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return None, CnBLoadResult(
            file_path=str(path),
            role=role,
            file_format="unknown",
            findings=(
                build_cnb_finding(
                    "CNB002_EMPTY_OR_CORRUPT_FILE",
                    evidence={"error": str(exc)},
                    source_ref=source_label,
                ),
            ),
        )

    if raw_bytes.startswith(_OLE2_MAGIC):
        return None, CnBLoadResult(
            file_path=str(path),
            role=role,
            file_format="legacy_xls",
            findings=(
                build_cnb_finding(
                    "CNB009_LEGACY_XLS_UNSUPPORTED",
                    evidence={"magic": "D0 CF 11 E0"},
                    source_ref=source_label,
                ),
            ),
        )

    if raw_bytes.startswith(_XLSX_MAGIC):
        table, err = _parse_xlsx(raw_bytes, source_label)
        if table is None:
            return None, CnBLoadResult(
                file_path=str(path),
                role=role,
                file_format="xlsx",
                findings=(err,) if err is not None else (),
            )
        return table, None

    text, enc, enc_findings = _decode_csv_bytes(raw_bytes, source_label)
    if text is None or enc is None:
        return None, CnBLoadResult(
            file_path=str(path),
            role=role,
            file_format="unknown",
            findings=enc_findings,
        )
    delimiter = _detect_delimiter(text)
    rows = tuple(
        tuple(_nfc_clean(cell).strip() for cell in row)
        for row in csv.reader(io.StringIO(text), delimiter=delimiter)
    )
    row_numbers = tuple(range(1, len(rows) + 1))
    return (
        _RawTable(
            file_format="csv",
            rows=rows,
            row_numbers=row_numbers,
            numeric_coords=frozenset(),
            encoding_used=enc,
            csv_delimiter=delimiter,
            findings=enc_findings,
        ),
        None,
    )


def _cell_at(row_vals: Sequence[object], col_idx: int | None) -> object:
    if col_idx is None or col_idx < 0 or col_idx >= len(row_vals):
        return None
    return row_vals[col_idx]


def _find_header_row(
    table: _RawTable, profile: CnBProfile
) -> tuple[int, int, dict[str, int]] | None:
    scan_limit = min(profile.header_scan_rows, 40, len(table.rows))
    alias_lookup: dict[str, set[str]] = {}
    for field_name, aliases in profile.column_aliases.items():
        normed = {norm for a in aliases if (norm := normalize_text(a))}
        if normed:
            alias_lookup[field_name] = normed

    best: tuple[tuple[int, int], int, int, dict[str, int]] | None = None
    for grid_idx in range(scan_limit):
        row_vals = table.rows[grid_idx]
        row_no = table.row_numbers[grid_idx]
        col_map: dict[str, int] = {}
        used_cols: set[int] = set()
        for field_name, syns in alias_lookup.items():
            for c_idx, raw in enumerate(row_vals):
                if c_idx in used_cols or raw is None or isinstance(raw, bool):
                    continue
                norm_h = normalize_text(_clean_str(raw))
                if norm_h in syns:
                    col_map[field_name] = c_idx
                    used_cols.add(c_idx)
                    break
        if len(col_map) >= profile.min_header_matches:
            score = (len(col_map), -row_no)
            if best is None or score > best[0]:
                best = (score, grid_idx, row_no, col_map)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _has_footer(row_vals: Sequence[object], markers: Sequence[str]) -> bool:
    if not markers:
        return False
    combined = normalize_text(" ".join(_clean_str(v) for v in row_vals if v is not None))
    if not combined:
        return False
    return any(normalize_text(m) in combined for m in markers if m.strip())


def _normalize_id_cell(
    raw: object,
    *,
    is_numeric_cell: bool,
    target_len: int | None,
    field_name: str,
    cell_ref: str,
    source_ref: str,
    warnings: list[Finding],
) -> str | None:
    if _is_blank(raw):
        return None
    was_numeric = is_numeric_cell or (isinstance(raw, (int, Decimal)) and not isinstance(raw, bool))
    if isinstance(raw, Decimal):
        with money_context():
            text = str(raw.quantize(Decimal("1"))) if raw == raw.to_integral_value() else str(raw)
    else:
        text = _clean_str(raw)
    if not text:
        return None
    digits_only = re.sub(r"[\s.\-]+", "", text)
    if target_len is not None and was_numeric and digits_only.isdigit():
        if len(digits_only) < target_len:
            digits_only = digits_only.zfill(target_len)
        warnings.append(
            build_cnb_finding(
                "CNB_NUMERIC_ID_PRECISION_OR_LEADING_ZERO",
                evidence={"field": field_name, "cell": cell_ref, "target_len": str(target_len)},
                source_ref=source_ref,
            )
        )
        return digits_only
    if digits_only.isdigit() and target_len is not None:
        return digits_only
    return text


def _parse_money_opt(
    raw: object,
    *,
    field_name: str,
    source_ref: str,
    warnings: list[Finding],
) -> Decimal | None:
    if _is_blank(raw):
        return None
    try:
        return round_vnd(parse_bank_amount(raw))
    except ValueError as exc:
        warnings.append(
            build_cnb_finding(
                "CNB006_INVALID_AMOUNT",
                evidence={"field": field_name, "reason": str(exc)},
                source_ref=source_ref,
            )
        )
        return None


def _parse_date_opt(
    raw: object,
    profile: CnBProfile,
    *,
    field_name: str,
    source_ref: str,
    warnings: list[Finding],
) -> date | None:
    if _is_blank(raw):
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        res = parse_date(raw, warn_ambiguous=False, source_ref=source_ref)
        return res.value
    text = _clean_str(raw)
    res = parse_date(
        text,
        formats=profile.date_formats,
        day_first=profile.day_first,
        warn_ambiguous=False,
        source_ref=source_ref,
    )
    if res.value is None:
        warnings.append(
            build_cnb_finding(
                "CNB007_INVALID_DATE",
                evidence={"field": field_name, "raw": text},
                source_ref=source_ref,
            )
        )
    return res.value


def _parse_insurance_group(raw: object) -> EmployeeInsuranceGroup:
    norm = normalize_text(_clean_str(raw))
    if not norm:
        return EmployeeInsuranceGroup.VN_STANDARD
    if any(tok in norm for tok in ("foreign", "nuoc ngoai", "expat", "ldnn")):
        return EmployeeInsuranceGroup.FOREIGNER
    if any(tok in norm for tok in ("thai san", "maternity", "om dau", "sick", "nghi om")):
        return EmployeeInsuranceGroup.MATERNITY_OR_SICK
    if any(tok in norm for tok in ("exempt", "mien", "huu", "thu viec", "khong dong", "probation")):
        return EmployeeInsuranceGroup.EXEMPT
    return EmployeeInsuranceGroup.VN_STANDARD


def _canonical_row_id(prefix: str, parts: Sequence[str], seen: Counter[str]) -> str:
    payload = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    seen[digest] += 1
    return f"{prefix}-{digest}-{seen[digest]:02d}"


def _extract_period_token(text: str) -> str | None:
    m1 = _PERIOD_IN_TEXT_RE.search(text)
    if m1 is not None:
        return f"{m1.group(1)}-{m1.group(2)}"
    m2 = _MMYYYY_RE.search(text)
    if m2 is not None:
        return f"{m2.group(2)}-{m2.group(1)}"
    return None


def _resolve_id_field(
    row_vals: Sequence[object],
    col_map: dict[str, int],
    table: _RawTable,
    field_name: str,
    row_no: int,
    row_ref: str,
    target_len: int | None,
    warnings: list[Finding],
) -> str | None:
    c_idx = col_map.get(field_name)
    if c_idx is None:
        return None
    raw = _cell_at(row_vals, c_idx)
    return _normalize_id_cell(
        raw,
        is_numeric_cell=(row_no, c_idx + 1) in table.numeric_coords,
        target_len=target_len,
        field_name=field_name,
        cell_ref=f"{get_column_letter(c_idx + 1)}{row_no}",
        source_ref=row_ref,
        warnings=warnings,
    )


def load_payroll_sheet(
    path: str | Path,
    *,
    profile: CnBProfile | None = None,
    max_bytes: int = DEFAULT_MAX_CNB_BYTES,
) -> CnBLoadResult:
    """Load and normalize an employee payroll spreadsheet (``.xlsx`` or ``.csv``)."""
    resolved = Path(path)
    prof = profile if profile is not None else load_cnb_profile(CnBRole.PAYROLL_SHEET.value)
    table, err_res = _read_table(resolved, CnBRole.PAYROLL_SHEET, max_bytes)
    if table is None:
        assert err_res is not None
        return err_res

    findings = list(table.findings)
    warnings: list[Finding] = []
    hdr = _find_header_row(table, prof)
    if hdr is None:
        findings.append(
            build_cnb_finding("CNB005_HEADER_NOT_FOUND", source_ref=resolved.name or str(resolved))
        )
        return CnBLoadResult(
            file_path=str(resolved),
            role=CnBRole.PAYROLL_SHEET,
            file_format=table.file_format,
            encoding_used=table.encoding_used,
            csv_delimiter=table.csv_delimiter,
            findings=tuple(findings),
        )

    hdr_idx, _, col_map = hdr
    rows_out: list[PayrollRow] = []
    seen_ids: Counter[str] = Counter()
    skipped = 0
    for grid_idx in range(hdr_idx + 1, len(table.rows)):
        row_vals = table.rows[grid_idx]
        row_no = table.row_numbers[grid_idx]
        if all(_is_blank(v) for v in row_vals):
            continue
        if _has_footer(row_vals, prof.footer_markers):
            break
        row_ref = f"{resolved.name}!R{row_no}"
        full_name = _clean_str(_cell_at(row_vals, col_map.get("full_name")))
        emp_code = _resolve_id_field(
            row_vals, col_map, table, "emp_code", row_no, row_ref, None, warnings
        )
        bhxh_id = _resolve_id_field(
            row_vals, col_map, table, "bhxh_id", row_no, row_ref, 10, warnings
        )
        cccd = _resolve_id_field(row_vals, col_map, table, "cccd", row_no, row_ref, 12, warnings)
        bank_acct = _resolve_id_field(
            row_vals, col_map, table, "bank_account", row_no, row_ref, None, warnings
        )
        if not (full_name or emp_code or bhxh_id or cccd):
            skipped += 1
            continue

        ins_sal = (
            _parse_money_opt(
                _cell_at(row_vals, col_map.get("insurance_salary_vnd")),
                field_name="insurance_salary_vnd",
                source_ref=row_ref,
                warnings=warnings,
            )
            or _ZERO
        )
        gross = (
            _parse_money_opt(
                _cell_at(row_vals, col_map.get("gross_salary_vnd")),
                field_name="gross_salary_vnd",
                source_ref=row_ref,
                warnings=warnings,
            )
            or ins_sal
        )
        net_pay = (
            _parse_money_opt(
                _cell_at(row_vals, col_map.get("net_pay_vnd")),
                field_name="net_pay_vnd",
                source_ref=row_ref,
                warnings=warnings,
            )
            or _ZERO
        )
        emp_group = _parse_insurance_group(_cell_at(row_vals, col_map.get("insurance_group")))
        dept = _clean_str(_cell_at(row_vals, col_map.get("department"))) or None
        note = _clean_str(_cell_at(row_vals, col_map.get("note")))

        def _opt_m(
            fname: str, _rv: Sequence[object] = row_vals, _rr: str = row_ref
        ) -> Decimal | None:
            return _parse_money_opt(
                _cell_at(_rv, col_map.get(fname)),
                field_name=fname,
                source_ref=_rr,
                warnings=warnings,
            )

        row_id = _canonical_row_id(
            "PR",
            (
                bhxh_id or "",
                cccd or "",
                emp_code or "",
                bank_acct or "",
                normalize_text(full_name),
                str(ins_sal),
                str(net_pay),
            ),
            seen_ids,
        )
        rows_out.append(
            PayrollRow(
                row_id=row_id,
                source_ref=row_ref,
                row_index=row_no,
                emp_code=emp_code,
                full_name=full_name,
                bhxh_id=bhxh_id,
                cccd=cccd,
                bank_account=bank_acct,
                department=dept,
                insurance_group=emp_group,
                insurance_salary_vnd=ins_sal,
                gross_salary_vnd=gross,
                employee_bhxh_vnd=_opt_m("employee_bhxh_vnd"),
                employee_bhyt_vnd=_opt_m("employee_bhyt_vnd"),
                employee_bhtn_vnd=_opt_m("employee_bhtn_vnd"),
                employer_bhxh_vnd=_opt_m("employer_bhxh_vnd"),
                employer_bhyt_vnd=_opt_m("employer_bhyt_vnd"),
                employer_bhtn_vnd=_opt_m("employer_bhtn_vnd"),
                employee_total_ins_vnd=_opt_m("employee_total_ins_vnd"),
                employer_total_ins_vnd=_opt_m("employer_total_ins_vnd"),
                net_pay_vnd=net_pay,
                working_days=_opt_m("working_days"),
                unpaid_leave_days=_opt_m("unpaid_leave_days"),
                note=note,
            )
        )

    return CnBLoadResult(
        file_path=str(resolved),
        role=CnBRole.PAYROLL_SHEET,
        file_format=table.file_format,
        encoding_used=table.encoding_used,
        csv_delimiter=table.csv_delimiter,
        layout_used="flat_table",
        payroll_rows=tuple(rows_out),
        findings=tuple(findings),
        warnings=tuple(warnings),
        rows_skipped=skipped,
    )


def _parse_c12_key_value(
    table: _RawTable,
    prof: CnBProfile,
    source_label: str,
    warnings: list[Finding],
) -> C12Summary | None:
    metric_lookup: list[tuple[str, str]] = []
    for field_name, aliases in prof.metric_row_aliases.items():
        for alias in aliases:
            norm_a = normalize_text(alias)
            if norm_a:
                metric_lookup.append((norm_a, field_name))
    # Longest aliases first so specific labels (e.g. "phải đóng bhxh") beat shorter prefixes.
    metric_lookup.sort(key=lambda item: (-len(item[0]), item[1]))

    extracted: dict[str, object] = {}
    for grid_idx, row_vals in enumerate(table.rows):
        row_no = table.row_numbers[grid_idx]
        if all(_is_blank(v) for v in row_vals):
            continue
        non_empty = [(i, v) for i, v in enumerate(row_vals) if not _is_blank(v)]
        if not non_empty:
            continue
        label_idx, label_raw = non_empty[0]
        label_norm = normalize_text(_clean_str(label_raw))
        matched_field: str | None = None
        for alias_norm, fname in metric_lookup:
            if label_norm == alias_norm or alias_norm in label_norm:
                matched_field = fname
                break
        if matched_field is None or matched_field in extracted:
            continue
        val_raw: object = None
        for c_idx, cand in non_empty[1:]:
            if c_idx > label_idx:
                val_raw = cand
                break
        if val_raw is None:
            continue
        row_ref = f"{source_label}!R{row_no}"
        if matched_field == "period":
            txt = _clean_str(val_raw)
            extracted[matched_field] = _extract_period_token(txt) or txt
        elif matched_field == "unit_code":
            extracted[matched_field] = _clean_str(val_raw)
        elif matched_field == "participant_count":
            amt = _parse_money_opt(
                val_raw, field_name=matched_field, source_ref=row_ref, warnings=warnings
            )
            if amt is not None:
                extracted[matched_field] = int(amt)
        else:
            amt = _parse_money_opt(
                val_raw, field_name=matched_field, source_ref=row_ref, warnings=warnings
            )
            if amt is not None:
                extracted[matched_field] = amt

    if len(extracted) < 2:
        return None
    return _build_c12_summary(source_label, "key_value", extracted)


def _build_c12_summary(
    source_ref: str,
    layout_used: Literal["flat_table", "key_value"],
    data: dict[str, object],
) -> C12Summary:
    def _dec(k: str) -> Decimal:
        v = data.get(k)
        return v if isinstance(v, Decimal) else _ZERO

    def _opt_dec(k: str) -> Decimal | None:
        v = data.get(k)
        return v if isinstance(v, Decimal) else None

    p_cnt = data.get("participant_count")
    return C12Summary(
        source_ref=source_ref,
        layout_used=layout_used,
        period=str(data["period"]) if data.get("period") else None,
        unit_code=str(data["unit_code"]) if data.get("unit_code") else None,
        participant_count=p_cnt if isinstance(p_cnt, int) else 0,
        bhxh_salary_fund_vnd=_dec("bhxh_salary_fund_vnd"),
        bhtn_salary_fund_vnd=_dec("bhtn_salary_fund_vnd"),
        prior_balance_vnd=_dec("prior_balance_vnd"),
        period_due_total_vnd=_dec("period_due_total_vnd"),
        period_due_bhxh_vnd=_opt_dec("period_due_bhxh_vnd"),
        period_due_bhyt_vnd=_opt_dec("period_due_bhyt_vnd"),
        period_due_bhtn_vnd=_opt_dec("period_due_bhtn_vnd"),
        period_due_employer_vnd=_opt_dec("period_due_employer_vnd"),
        period_due_employee_vnd=_opt_dec("period_due_employee_vnd"),
        late_interest_vnd=_dec("late_interest_vnd"),
        paid_in_period_vnd=_dec("paid_in_period_vnd"),
        closing_balance_vnd=_dec("closing_balance_vnd"),
    )


def _parse_c12_flat_table(
    table: _RawTable,
    prof: CnBProfile,
    source_label: str,
    warnings: list[Finding],
) -> C12Summary | None:
    hdr = _find_header_row(table, prof)
    if hdr is None:
        return None
    hdr_idx, _, col_map = hdr
    for grid_idx in range(hdr_idx + 1, len(table.rows)):
        row_vals = table.rows[grid_idx]
        row_no = table.row_numbers[grid_idx]
        if all(_is_blank(v) for v in row_vals):
            continue
        if _has_footer(row_vals, prof.footer_markers):
            break
        row_ref = f"{source_label}!R{row_no}"
        extracted: dict[str, object] = {}
        for fname, c_idx in col_map.items():
            raw = _cell_at(row_vals, c_idx)
            if _is_blank(raw):
                continue
            if fname == "period":
                txt = _clean_str(raw)
                extracted[fname] = _extract_period_token(txt) or txt
            elif fname == "unit_code":
                extracted[fname] = _clean_str(raw)
            elif fname == "participant_count":
                amt = _parse_money_opt(raw, field_name=fname, source_ref=row_ref, warnings=warnings)
                if amt is not None:
                    extracted[fname] = int(amt)
            else:
                amt = _parse_money_opt(raw, field_name=fname, source_ref=row_ref, warnings=warnings)
                if amt is not None:
                    extracted[fname] = amt
        if extracted:
            return _build_c12_summary(row_ref, "flat_table", extracted)
    return None


def load_c12_summary(
    path: str | Path,
    *,
    profile: CnBProfile | None = None,
    max_bytes: int = DEFAULT_MAX_CNB_BYTES,
) -> CnBLoadResult:
    """Load BHXH C12-TS summary supporting both flat-table and Key-Value layouts."""
    resolved = Path(path)
    source_label = resolved.name or str(resolved)
    prof = profile if profile is not None else load_cnb_profile(CnBRole.C12_TS_SUMMARY.value)
    table, err_res = _read_table(resolved, CnBRole.C12_TS_SUMMARY, max_bytes)
    if table is None:
        assert err_res is not None
        return err_res

    findings = list(table.findings)
    warnings: list[Finding] = []
    summary: C12Summary | None = None

    if prof.layout_mode in ("key_value", "hybrid"):
        summary = _parse_c12_key_value(table, prof, source_label, warnings)
    if summary is None and prof.layout_mode in ("flat_table", "hybrid"):
        summary = _parse_c12_flat_table(table, prof, source_label, warnings)

    if summary is None:
        findings.append(build_cnb_finding("CNB005_HEADER_NOT_FOUND", source_ref=source_label))
        return CnBLoadResult(
            file_path=str(resolved),
            role=CnBRole.C12_TS_SUMMARY,
            file_format=table.file_format,
            encoding_used=table.encoding_used,
            csv_delimiter=table.csv_delimiter,
            findings=tuple(findings),
            warnings=tuple(warnings),
        )

    return CnBLoadResult(
        file_path=str(resolved),
        role=CnBRole.C12_TS_SUMMARY,
        file_format=table.file_format,
        encoding_used=table.encoding_used,
        csv_delimiter=table.csv_delimiter,
        layout_used=summary.layout_used,
        c12_summary=summary,
        findings=tuple(findings),
        warnings=tuple(warnings),
    )


def load_d02_roster(
    path: str | Path,
    *,
    profile: CnBProfile | None = None,
    max_bytes: int = DEFAULT_MAX_CNB_BYTES,
) -> CnBLoadResult:
    """Load and normalize a BHXH D02-LT employee roster / change sheet."""
    resolved = Path(path)
    prof = profile if profile is not None else load_cnb_profile(CnBRole.D02_LT_ROSTER.value)
    table, err_res = _read_table(resolved, CnBRole.D02_LT_ROSTER, max_bytes)
    if table is None:
        assert err_res is not None
        return err_res

    findings = list(table.findings)
    warnings: list[Finding] = []
    hdr = _find_header_row(table, prof)
    if hdr is None:
        findings.append(
            build_cnb_finding("CNB005_HEADER_NOT_FOUND", source_ref=resolved.name or str(resolved))
        )
        return CnBLoadResult(
            file_path=str(resolved),
            role=CnBRole.D02_LT_ROSTER,
            file_format=table.file_format,
            encoding_used=table.encoding_used,
            csv_delimiter=table.csv_delimiter,
            findings=tuple(findings),
        )

    hdr_idx, _, col_map = hdr
    rows_out: list[D02Row] = []
    seen_ids: Counter[str] = Counter()
    skipped = 0
    for grid_idx in range(hdr_idx + 1, len(table.rows)):
        row_vals = table.rows[grid_idx]
        row_no = table.row_numbers[grid_idx]
        if all(_is_blank(v) for v in row_vals):
            continue
        if _has_footer(row_vals, prof.footer_markers):
            break
        row_ref = f"{resolved.name}!R{row_no}"
        full_name = _clean_str(_cell_at(row_vals, col_map.get("full_name")))
        emp_code = _resolve_id_field(
            row_vals, col_map, table, "emp_code", row_no, row_ref, None, warnings
        )
        bhxh_id = _resolve_id_field(
            row_vals, col_map, table, "bhxh_id", row_no, row_ref, 10, warnings
        )
        cccd = _resolve_id_field(row_vals, col_map, table, "cccd", row_no, row_ref, 12, warnings)
        if not (full_name or emp_code or bhxh_id or cccd):
            skipped += 1
            continue
        ins_sal = (
            _parse_money_opt(
                _cell_at(row_vals, col_map.get("insurance_salary_vnd")),
                field_name="insurance_salary_vnd",
                source_ref=row_ref,
                warnings=warnings,
            )
            or _ZERO
        )
        status_code = _clean_str(_cell_at(row_vals, col_map.get("status_code"))).upper() or "ACTIVE"
        emp_group = _parse_insurance_group(_cell_at(row_vals, col_map.get("insurance_group")))
        eff_from = _parse_date_opt(
            _cell_at(row_vals, col_map.get("effective_from")),
            prof,
            field_name="effective_from",
            source_ref=row_ref,
            warnings=warnings,
        )
        eff_to = _parse_date_opt(
            _cell_at(row_vals, col_map.get("effective_to")),
            prof,
            field_name="effective_to",
            source_ref=row_ref,
            warnings=warnings,
        )
        note = _clean_str(_cell_at(row_vals, col_map.get("note")))
        row_id = _canonical_row_id(
            "D02",
            (bhxh_id or "", cccd or "", emp_code or "", normalize_text(full_name), status_code),
            seen_ids,
        )
        rows_out.append(
            D02Row(
                row_id=row_id,
                source_ref=row_ref,
                row_index=row_no,
                emp_code=emp_code,
                full_name=full_name,
                bhxh_id=bhxh_id,
                cccd=cccd,
                insurance_salary_vnd=ins_sal,
                status_code=status_code,
                insurance_group=emp_group,
                effective_from=eff_from,
                effective_to=eff_to,
                note=note,
            )
        )

    return CnBLoadResult(
        file_path=str(resolved),
        role=CnBRole.D02_LT_ROSTER,
        file_format=table.file_format,
        encoding_used=table.encoding_used,
        csv_delimiter=table.csv_delimiter,
        layout_used="flat_table",
        d02_rows=tuple(rows_out),
        findings=tuple(findings),
        warnings=tuple(warnings),
        rows_skipped=skipped,
    )


def load_batch_payroll(
    path: str | Path,
    *,
    profile: CnBProfile | None = None,
    max_bytes: int = DEFAULT_MAX_CNB_BYTES,
) -> CnBLoadResult:
    """Load and normalize a bank batch-payroll payment file (``.xlsx`` or ``.csv``)."""
    resolved = Path(path)
    prof = profile if profile is not None else load_cnb_profile(CnBRole.BATCH_PAYROLL.value)
    table, err_res = _read_table(resolved, CnBRole.BATCH_PAYROLL, max_bytes)
    if table is None:
        assert err_res is not None
        return err_res

    findings = list(table.findings)
    warnings: list[Finding] = []
    hdr = _find_header_row(table, prof)
    if hdr is None:
        findings.append(
            build_cnb_finding("CNB005_HEADER_NOT_FOUND", source_ref=resolved.name or str(resolved))
        )
        return CnBLoadResult(
            file_path=str(resolved),
            role=CnBRole.BATCH_PAYROLL,
            file_format=table.file_format,
            encoding_used=table.encoding_used,
            csv_delimiter=table.csv_delimiter,
            findings=tuple(findings),
        )

    hdr_idx, _, col_map = hdr
    rows_out: list[BatchPayrollRow] = []
    seen_ids: Counter[str] = Counter()
    skipped = 0
    for grid_idx in range(hdr_idx + 1, len(table.rows)):
        row_vals = table.rows[grid_idx]
        row_no = table.row_numbers[grid_idx]
        if all(_is_blank(v) for v in row_vals):
            continue
        if _has_footer(row_vals, prof.footer_markers):
            break
        row_ref = f"{resolved.name}!R{row_no}"
        amt = _parse_money_opt(
            _cell_at(row_vals, col_map.get("amount_vnd")),
            field_name="amount_vnd",
            source_ref=row_ref,
            warnings=warnings,
        )
        if amt is None or amt == _ZERO:
            skipped += 1
            findings.append(
                build_cnb_finding(
                    "CNB008_ROW_SKIPPED",
                    severity=Severity.WARN,
                    evidence={"reason": "missing_or_zero_amount"},
                    source_ref=row_ref,
                )
            )
            continue
        pay_date = _parse_date_opt(
            _cell_at(row_vals, col_map.get("payment_date")),
            prof,
            field_name="payment_date",
            source_ref=row_ref,
            warnings=warnings,
        )
        emp_code = _resolve_id_field(
            row_vals, col_map, table, "emp_code", row_no, row_ref, None, warnings
        )
        cccd = _resolve_id_field(row_vals, col_map, table, "cccd", row_no, row_ref, 12, warnings)
        bank_acct = _resolve_id_field(
            row_vals, col_map, table, "bank_account", row_no, row_ref, None, warnings
        )
        full_name = _clean_str(_cell_at(row_vals, col_map.get("full_name")))
        bank_name = _clean_str(_cell_at(row_vals, col_map.get("bank_name"))) or None
        tx_ref = _clean_str(_cell_at(row_vals, col_map.get("tx_ref"))) or None
        memo = _clean_str(_cell_at(row_vals, col_map.get("memo")))
        row_id = _canonical_row_id(
            "BP",
            (
                pay_date.isoformat() if pay_date else "",
                emp_code or "",
                cccd or "",
                bank_acct or "",
                normalize_text(full_name),
                str(amt),
                tx_ref or "",
            ),
            seen_ids,
        )
        rows_out.append(
            BatchPayrollRow(
                row_id=row_id,
                source_ref=row_ref,
                row_index=row_no,
                payment_date=pay_date,
                emp_code=emp_code,
                full_name=full_name,
                cccd=cccd,
                bank_account=bank_acct,
                bank_name=bank_name,
                amount_vnd=amt,
                tx_ref=tx_ref,
                memo=memo,
            )
        )

    return CnBLoadResult(
        file_path=str(resolved),
        role=CnBRole.BATCH_PAYROLL,
        file_format=table.file_format,
        encoding_used=table.encoding_used,
        csv_delimiter=table.csv_delimiter,
        layout_used="flat_table",
        batch_rows=tuple(rows_out),
        findings=tuple(findings),
        warnings=tuple(warnings),
        rows_skipped=skipped,
    )


__all__ = [
    "DEFAULT_MAX_CNB_BYTES",
    "load_batch_payroll",
    "load_c12_summary",
    "load_d02_roster",
    "load_payroll_sheet",
]
