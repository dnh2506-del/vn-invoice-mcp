"""Magic-byte multi-format bank statement loader (.xlsx, .csv, HTML-.xls, OLE2 detection).

Key invariants:
- Pure ``Decimal`` arithmetic with zero Python binary floating-point anywhere in this module.
- Magic-byte sniffing distinguishes ZIP/XLSX (``PK\\x03\\x04``), OLE2 legacy ``.xls`` or
  password-protected ``.xlsx`` (``D0 CF 11 E0``), HTML-disguised ``.xls``, and delimited CSV.
- Every decoded text string (headers, cells, memos) is normalized to Unicode NFC.
- Original raw memo strings are preserved without silent mutation.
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
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import lxml.etree as etree
import openpyxl
from openpyxl.utils import get_column_letter

from vn_invoice_mcp.bank.models import (
    BankDirection,
    BankProfile,
    BankStatement,
    BankTransaction,
    build_bank_finding,
)
from vn_invoice_mcp.bank.profiles import load_all_builtin_bank_profiles, load_bank_profile
from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.core.money import money_context, money_sum
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.models.finding import Finding

DEFAULT_MAX_STATEMENT_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_STATEMENT_ROWS = 100_000
DEFAULT_MAX_STATEMENT_CELLS = 2_000_000

_XLSX_MAGIC = b"PK\x03\x04"
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UTF8_BOM = b"\xef\xbb\xbf"

_INVISIBLE_CHARS = ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00ad")
_SPACE_VARIANTS = ("\u00a0", "\u202f", "\u2009", "\t", "\r", "\n")
_MINUS_VARIANTS = ("\u2212", "\u2013", "\u2014")
_DASH_ONLY_TOKENS = frozenset({"", "-", "–", "—", "--", "---"})

_CURRENCY_STRIP_RE = re.compile(r"(?i)(?:^|\s*)(?:vnd|vnđ|usd|eur|đ|₫)(?:\s*|$)")
_SPACE_GROUPED_RE = re.compile(r"^\d{1,3}(?: \d{3})+(?:[.,]\d+)?$")
_MULTI_SPACE_RE = re.compile(r"\s+")
_ACCOUNT_META_RE = re.compile(
    r"(?i)(?:số\s+tài\s+khoản|so\s+tai\s+khoan|stk|account\s*(?:no|number)?)"
    r"[\s:=#-]{1,6}([A-Za-z0-9][A-Za-z0-9\- ]{5,24})"
)
_HTML_SNIFF_TOKENS = ("<html", "<table", "<!doctype")

_ALIAS_FIELDS: tuple[str, ...] = (
    "date",
    "value_date",
    "tx_ref",
    "debit",
    "credit",
    "amount",
    "dc_indicator",
    "balance",
    "memo",
    "counterparty_name",
    "counterparty_account",
    "currency",
)


@dataclass(frozen=True, slots=True)
class _ParsedTable:
    file_format: Literal["xlsx", "csv", "html_xls"]
    rows: tuple[tuple[object, ...], ...]
    row_numbers: tuple[int, ...]
    merged_rows: frozenset[int]
    numeric_coords: frozenset[tuple[int, int]]
    encoding_used: str | None = None
    csv_delimiter: str | None = None
    findings: tuple[Finding, ...] = ()


@dataclass(frozen=True, slots=True)
class _HeaderMatch:
    profile: BankProfile
    header_grid_idx: int
    header_row_no: int
    column_map: dict[str, int]
    column_headers: dict[str, str]
    score: tuple[int, int, int, int]


def _nfc_clean(text: str) -> str:
    nfc = unicodedata.normalize("NFC", text)
    for ch in _INVISIBLE_CHARS:
        nfc = nfc.replace(ch, "")
    return nfc


def _normalize_cell_str(text: str) -> str:
    cleaned = _nfc_clean(text)
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def _is_blank_or_dash(raw: object) -> bool:
    if raw is None:
        return True
    if isinstance(raw, str):
        cleaned = _nfc_clean(raw).strip()
        return cleaned in _DASH_ONLY_TOKENS
    return False


def _validate_grouped_int(parts: list[str]) -> str | None:
    if len(parts) < 2:
        return None
    head = parts[0]
    if not head or not head.isdigit() or len(head) > 3:
        return None
    for part in parts[1:]:
        if len(part) != 3 or not part.isdigit():
            return None
    return "".join(parts)


def parse_bank_amount(raw: object) -> Decimal:
    """Parse a bank statement monetary value into ``Decimal`` strictly without ``float``."""
    if raw is None:
        raise ValueError("empty bank amount")
    if isinstance(raw, bool):
        raise ValueError("boolean value is not a valid bank amount")
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            raise ValueError(f"non-finite Decimal bank amount: {raw}")
        return Decimal("0") if raw == 0 else raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, numbers.Real):
        try:
            with money_context():
                dec = Decimal(str(raw))
                if not dec.is_finite():
                    raise ValueError(f"non-finite numeric bank amount: {raw}")
                if dec == 0:
                    return Decimal("0")
                if dec == dec.to_integral_value():
                    return dec.quantize(Decimal("1"))
                return dec
        except InvalidOperation as exc:
            raise ValueError(f"invalid numeric bank amount: {raw}") from exc
    if not isinstance(raw, str):
        raise ValueError(f"unsupported bank amount type: {type(raw).__name__}")

    cleaned = _nfc_clean(raw)
    for ch in _SPACE_VARIANTS:
        cleaned = cleaned.replace(ch, " ")
    for ch in _MINUS_VARIANTS:
        cleaned = cleaned.replace(ch, "-")
    cleaned = cleaned.strip()
    if not cleaned:
        raise ValueError("empty bank amount")

    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        inner = cleaned[1:-1].strip()
        if not inner or inner.startswith(("+", "-", "(")):
            raise ValueError(f"invalid parenthesized amount: {raw!r}")
        negative = True
        cleaned = inner

    cleaned = _CURRENCY_STRIP_RE.sub("", cleaned).strip()
    if cleaned.startswith("-"):
        if negative:
            raise ValueError(f"conflicting negative indicators: {raw!r}")
        negative = True
        cleaned = cleaned[1:].strip()
    elif cleaned.startswith("+"):
        if negative:
            raise ValueError(f"conflicting sign indicators: {raw!r}")
        cleaned = cleaned[1:].strip()

    cleaned = _CURRENCY_STRIP_RE.sub("", cleaned).strip()
    if not cleaned:
        raise ValueError(f"empty numeric body: {raw!r}")

    if " " in cleaned:
        if _SPACE_GROUPED_RE.fullmatch(cleaned):
            cleaned = cleaned.replace(" ", "")
        else:
            raise ValueError(f"unexpected whitespace in amount: {raw!r}")

    if not all(ch.isdigit() or ch in ".," for ch in cleaned):
        raise ValueError(f"unexpected non-numeric character in amount: {raw!r}")

    dot_count = cleaned.count(".")
    comma_count = cleaned.count(",")
    if dot_count == 0 and comma_count == 0:
        normalized = cleaned
    elif dot_count > 0 and comma_count > 0:
        last_dot = cleaned.rfind(".")
        last_comma = cleaned.rfind(",")
        dec_sep = "." if last_dot > last_comma else ","
        thou_sep = "," if dec_sep == "." else "."
        if cleaned.count(dec_sep) != 1:
            raise ValueError(f"multiple decimal separators in amount: {raw!r}")
        int_part, frac_part = cleaned.split(dec_sep)
        if not int_part or not frac_part or not frac_part.isdigit():
            raise ValueError(f"invalid decimal structure in amount: {raw!r}")
        if thou_sep in int_part:
            grouped = _validate_grouped_int(int_part.split(thou_sep))
            if grouped is None:
                raise ValueError(f"invalid thousands grouping in amount: {raw!r}")
            int_part = grouped
        elif not int_part.isdigit():
            raise ValueError(f"invalid integer digits in amount: {raw!r}")
        normalized = f"{int_part}.{frac_part}"
    else:
        sep = "." if dot_count > 0 else ","
        count = dot_count if sep == "." else comma_count
        parts = cleaned.split(sep)
        if count >= 2:
            grouped = _validate_grouped_int(parts)
            if grouped is None:
                raise ValueError(f"invalid repeated separator grouping in amount: {raw!r}")
            normalized = grouped
        else:
            left, right = parts
            if not left or not right or not left.isdigit() or not right.isdigit():
                raise ValueError(f"malformed separator in amount: {raw!r}")
            if len(right) == 3:
                if 1 <= len(left) <= 3 and not left.startswith("0"):
                    normalized = f"{left}{right}"
                else:
                    raise ValueError(f"ambiguous 3-digit separator in amount: {raw!r}")
            elif len(right) in (1, 2):
                normalized = f"{left}.{right}"
            else:
                raise ValueError(f"ambiguous fractional precision in amount: {raw!r}")

    signed_str = f"-{normalized}" if negative else normalized
    try:
        with money_context():
            result = Decimal(signed_str)
    except InvalidOperation as exc:
        raise ValueError(f"Decimal conversion failed for amount: {raw!r}") from exc
    return Decimal("0") if result == 0 else result


def _decode_text_bytes(
    raw_bytes: bytes,
    source_ref: str,
) -> tuple[str | None, str | None, tuple[Finding, ...]]:
    """Decode text bytes deterministically: utf-16 BOM -> utf-8-sig -> cp1258 fallback."""
    if raw_bytes.startswith(_UTF16_BOMS):
        try:
            return unicodedata.normalize("NFC", raw_bytes.decode("utf-16")), "utf-16", ()
        except UnicodeDecodeError as exc:
            return (
                None,
                None,
                (
                    build_bank_finding(
                        "B002_DECODE_FAILED",
                        evidence={"encoding": "utf-16", "error": str(exc)},
                        source_ref=source_ref,
                    ),
                ),
            )

    try:
        has_utf8_bom = raw_bytes.startswith(_UTF8_BOM)
        text = raw_bytes.decode("utf-8-sig")
        enc_label = "utf-8-sig" if has_utf8_bom else "utf-8"
        return unicodedata.normalize("NFC", text), enc_label, ()
    except UnicodeDecodeError:
        pass

    try:
        text = unicodedata.normalize("NFC", raw_bytes.decode("cp1258"))
        finding = build_bank_finding(
            "B008_ENCODING_FALLBACK",
            evidence={"encoding": "cp1258"},
            source_ref=source_ref,
        )
        return text, "cp1258", (finding,)
    except UnicodeDecodeError as exc:
        return (
            None,
            None,
            (
                build_bank_finding(
                    "B002_DECODE_FAILED",
                    evidence={"encoding": "cp1258", "error": str(exc)},
                    source_ref=source_ref,
                ),
            ),
        )


def _detect_csv_delimiter(text: str) -> str:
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


def _parse_xlsx_bytes(
    raw_bytes: bytes, source_ref: str
) -> tuple[_ParsedTable | None, Finding | None]:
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
            return None, build_bank_finding(
                "B003_EMPTY_OR_CORRUPT_FILE",
                evidence={"reason": "worksheet contains no cells"},
                source_ref=source_ref,
            )

        max_row = max(r for r, _ in cells_dict)
        max_col = max(c for _, c in cells_dict)
        numeric_coords: set[tuple[int, int]] = set()
        merged_rows: set[int] = set()
        for mrange in ws.merged_cells.ranges:
            if int(mrange.max_col) > int(mrange.min_col):
                for r_idx in range(int(mrange.min_row), int(mrange.max_row) + 1):
                    merged_rows.add(r_idx)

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
                data_type = getattr(cell, "data_type", None)
                if data_type == "n":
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
            _ParsedTable(
                file_format="xlsx",
                rows=tuple(rows),
                row_numbers=tuple(row_numbers),
                merged_rows=frozenset(merged_rows),
                numeric_coords=frozenset(numeric_coords),
            ),
            None,
        )
    except Exception as exc:
        return None, build_bank_finding(
            "B003_EMPTY_OR_CORRUPT_FILE",
            evidence={"error": f"{type(exc).__name__}: {exc}"},
            source_ref=source_ref,
        )
    finally:
        if wb is not None:
            wb.close()


def _parse_html_xls(
    text: str,
    encoding_used: str,
    findings: tuple[Finding, ...],
    *,
    source_ref: str = "",
    max_rows: int = DEFAULT_MAX_STATEMENT_ROWS,
    max_cells: int = DEFAULT_MAX_STATEMENT_CELLS,
) -> tuple[_ParsedTable | None, Finding | None]:
    wrapped = text if "<html" in text.lower() else f"<div>{text}</div>"
    parser = etree.HTMLParser(recover=True, encoding="utf-8")
    root = etree.fromstring(wrapped.encode("utf-8"), parser=parser)
    etree.strip_elements(root, "script", "style", "iframe", "link", "object", with_tail=False)
    rows: list[tuple[object, ...]] = []
    row_numbers: list[int] = []
    merged_rows: set[int] = set()

    row_no = 0
    cell_count = 0
    for tr in root.xpath("//tr"):
        if tr.xpath(".//table"):
            continue
        cells = tr.xpath("./th | ./td")
        if not cells:
            continue
        row_no += 1
        if row_no > max_rows:
            return None, build_bank_finding(
                "B003_EMPTY_OR_CORRUPT_FILE",
                evidence={"limit_exceeded": "max_rows", "max_rows": str(max_rows)},
                source_ref=source_ref,
            )
        cell_count += len(cells)
        if cell_count > max_cells:
            return None, build_bank_finding(
                "B003_EMPTY_OR_CORRUPT_FILE",
                evidence={"limit_exceeded": "max_cells", "max_cells": str(max_cells)},
                source_ref=source_ref,
            )
        row_vals: list[object] = []
        has_wide_colspan = False
        for cell in cells:
            raw_text = "".join(str(part) for part in cell.itertext())
            row_vals.append(_normalize_cell_str(raw_text))
            colspan_raw = str(cell.get("colspan") or "1").strip()
            if colspan_raw.isdigit() and int(colspan_raw) >= 2:
                has_wide_colspan = True
        if has_wide_colspan and len(cells) == 1:
            merged_rows.add(row_no)
        rows.append(tuple(row_vals))
        row_numbers.append(row_no)

    return (
        _ParsedTable(
            file_format="html_xls",
            rows=tuple(rows),
            row_numbers=tuple(row_numbers),
            merged_rows=frozenset(merged_rows),
            numeric_coords=frozenset(),
            encoding_used=encoding_used,
            findings=findings,
        ),
        None,
    )


def _parse_csv_text(
    text: str,
    encoding_used: str,
    findings: tuple[Finding, ...],
    *,
    source_ref: str = "",
    max_rows: int = DEFAULT_MAX_STATEMENT_ROWS,
    max_cells: int = DEFAULT_MAX_STATEMENT_CELLS,
) -> tuple[_ParsedTable | None, Finding | None]:
    delimiter = _detect_csv_delimiter(text)
    rows: list[tuple[object, ...]] = []
    row_numbers: list[int] = []
    cell_count = 0
    for idx, row_vals in enumerate(csv.reader(io.StringIO(text), delimiter=delimiter), start=1):
        if idx > max_rows:
            return None, build_bank_finding(
                "B003_EMPTY_OR_CORRUPT_FILE",
                evidence={"limit_exceeded": "max_rows", "max_rows": str(max_rows)},
                source_ref=source_ref,
            )
        cell_count += len(row_vals)
        if cell_count > max_cells:
            return None, build_bank_finding(
                "B003_EMPTY_OR_CORRUPT_FILE",
                evidence={"limit_exceeded": "max_cells", "max_cells": str(max_cells)},
                source_ref=source_ref,
            )
        rows.append(tuple(_nfc_clean(cell).strip() for cell in row_vals))
        row_numbers.append(idx)
    return (
        _ParsedTable(
            file_format="csv",
            rows=tuple(rows),
            row_numbers=tuple(row_numbers),
            merged_rows=frozenset(),
            numeric_coords=frozenset(),
            encoding_used=encoding_used,
            csv_delimiter=delimiter,
            findings=findings,
        ),
        None,
    )


def _match_profile_header(
    table: _ParsedTable,
    profile: BankProfile,
) -> _HeaderMatch | None:
    scan_limit = min(profile.header_scan_rows, 40, len(table.rows))
    alias_lookup: dict[str, tuple[str, ...]] = {}
    for field_name in _ALIAS_FIELDS:
        raw_aliases: tuple[str, ...] = getattr(profile.column_aliases, field_name)
        normed = tuple(norm for a in raw_aliases if (norm := normalize_text(a)))
        if normed:
            alias_lookup[field_name] = normed

    best: _HeaderMatch | None = None
    meta_lines: list[str] = []
    for grid_idx in range(scan_limit):
        row_no = table.row_numbers[grid_idx]
        row_vals = table.rows[grid_idx]
        row_text = normalize_text(" ".join(str(v) for v in row_vals if v is not None))
        if row_no in table.merged_rows:
            if row_text:
                meta_lines.append(row_text)
            continue

        headers: list[tuple[int, str, str]] = []
        for c_idx, val in enumerate(row_vals):
            if val is None or isinstance(val, bool):
                continue
            raw_h = _normalize_cell_str(str(val))
            if not raw_h:
                continue
            norm_h = normalize_text(raw_h)
            if norm_h:
                headers.append((c_idx, raw_h, norm_h))

        col_map: dict[str, int] = {}
        col_headers: dict[str, str] = {}
        used_cols: set[int] = set()
        for field_name, syns in alias_lookup.items():
            for c_idx, raw_h, norm_h in headers:
                if c_idx in used_cols:
                    continue
                if norm_h in syns:
                    col_map[field_name] = c_idx
                    col_headers[field_name] = raw_h
                    used_cols.add(c_idx)
                    break

        has_date = "date" in col_map
        has_money = ("debit" in col_map or "credit" in col_map) or ("amount" in col_map)
        has_desc = "memo" in col_map or "tx_ref" in col_map
        if len(col_map) >= profile.min_header_matches and has_date and has_money and has_desc:
            meta_blob = " ".join(meta_lines)
            hint_hit = int(any(normalize_text(h) in meta_blob for h in profile.bank_name_hints))
            has_both_dc = int("debit" in col_map and "credit" in col_map)
            score = (hint_hit, has_both_dc, len(col_map), -row_no)
            if best is None or score > best.score:
                best = _HeaderMatch(
                    profile=profile,
                    header_grid_idx=grid_idx,
                    header_row_no=row_no,
                    column_map=col_map,
                    column_headers=col_headers,
                    score=score,
                )

        if row_text:
            meta_lines.append(row_text)

    return best


def _extract_statement_account(table: _ParsedTable, header_grid_idx: int) -> str | None:
    for grid_idx in range(header_grid_idx):
        row_text = " ".join(str(v) for v in table.rows[grid_idx] if v is not None)
        nfc_text = _nfc_clean(row_text)
        match = _ACCOUNT_META_RE.search(nfc_text)
        if match is not None:
            candidate = match.group(1).strip().rstrip(".,;:")
            if sum(ch.isdigit() for ch in candidate) >= 6:
                return candidate
    return None


def _row_has_marker(row_vals: Sequence[object], markers: Sequence[str]) -> bool:
    combined = normalize_text(" ".join(str(v) for v in row_vals if v is not None))
    if not combined:
        return False
    return any(normalize_text(marker) in combined for marker in markers if marker.strip())


def _format_ref_value(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        with money_context():
            if raw == raw.to_integral_value():
                return str(raw.quantize(Decimal("1")))
            return str(raw)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return str(raw)
    text = _normalize_cell_str(str(raw))
    return text or None


def _parse_dc_indicator(raw: object, profile: BankProfile) -> BankDirection | None:
    if raw is None:
        return None
    text = _nfc_clean(str(raw)).strip()
    if not text:
        return None
    if text in ("-", "–", "—"):
        return BankDirection.DEBIT
    if text == "+":
        return BankDirection.CREDIT
    norm = normalize_text(text)
    debit_norms = {normalize_text(x) for x in profile.debit_indicators if normalize_text(x)}
    credit_norms = {normalize_text(x) for x in profile.credit_indicators if normalize_text(x)}
    if norm in debit_norms:
        return BankDirection.DEBIT
    if norm in credit_norms:
        return BankDirection.CREDIT
    return None


def _cell_at(row_vals: Sequence[object], col_idx: int | None) -> object:
    if col_idx is None or col_idx < 0 or col_idx >= len(row_vals):
        return None
    return row_vals[col_idx]


def _parse_tx_date(raw: object, profile: BankProfile, source_ref: str) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        return parse_date(raw, warn_ambiguous=False, source_ref=source_ref).value
    text = _normalize_cell_str(str(raw))
    if not text:
        return None
    res = parse_date(
        text,
        formats=profile.date_formats,
        day_first=profile.day_first,
        warn_ambiguous=False,
        source_ref=source_ref,
    )
    return res.value


def _resolve_movement(
    row_vals: Sequence[object],
    col_map: dict[str, int],
    profile: BankProfile,
    source_ref: str,
) -> tuple[BankDirection, Decimal, Decimal | None, Decimal | None, Finding | None] | None:
    """Resolve `(direction, magnitude, debit_amt, credit_amt, finding)` for a transaction row."""
    has_dual = "debit" in col_map or "credit" in col_map
    debit_raw = _cell_at(row_vals, col_map.get("debit"))
    credit_raw = _cell_at(row_vals, col_map.get("credit"))
    amount_raw = _cell_at(row_vals, col_map.get("amount"))

    if has_dual and (not _is_blank_or_dash(debit_raw) or not _is_blank_or_dash(credit_raw)):
        debit_val: Decimal | None = None
        credit_val: Decimal | None = None
        try:
            if not _is_blank_or_dash(debit_raw):
                parsed_d = parse_bank_amount(debit_raw)
                if parsed_d != 0:
                    debit_val = abs(parsed_d)
            if not _is_blank_or_dash(credit_raw):
                parsed_c = parse_bank_amount(credit_raw)
                if parsed_c != 0:
                    credit_val = abs(parsed_c)
        except ValueError as exc:
            finding = build_bank_finding(
                "B005_INVALID_AMOUNT",
                evidence={"reason": str(exc)},
                source_ref=source_ref,
            )
            return (BankDirection.AUTO, Decimal("0"), None, None, finding)

        if debit_val is not None and credit_val is not None:
            finding = build_bank_finding(
                "B005_INVALID_AMOUNT",
                evidence={"reason": "both debit and credit columns populated"},
                source_ref=source_ref,
            )
            return (BankDirection.AUTO, Decimal("0"), None, None, finding)
        if debit_val is not None:
            return (BankDirection.DEBIT, debit_val, debit_val, None, None)
        if credit_val is not None:
            return (BankDirection.CREDIT, credit_val, None, credit_val, None)
        return None

    if "amount" in col_map and not _is_blank_or_dash(amount_raw):
        try:
            amt = parse_bank_amount(amount_raw)
        except ValueError as exc:
            finding = build_bank_finding(
                "B005_INVALID_AMOUNT",
                evidence={"reason": str(exc)},
                source_ref=source_ref,
            )
            return (BankDirection.AUTO, Decimal("0"), None, None, finding)
        if amt == 0:
            return None
        dc_raw = _cell_at(row_vals, col_map.get("dc_indicator"))
        dc_dir = _parse_dc_indicator(dc_raw, profile)
        if dc_dir is None:
            dc_dir = BankDirection.DEBIT if amt < 0 else BankDirection.CREDIT
        mag = abs(amt)
        if dc_dir == BankDirection.DEBIT:
            return (BankDirection.DEBIT, mag, mag, None, None)
        return (BankDirection.CREDIT, mag, None, mag, None)

    return None


def _content_tx_hash(
    tx_date: date,
    direction: BankDirection,
    magnitude: Decimal,
    currency: str,
    tx_ref: str | None,
    memo: str,
    cp_acct: str | None,
    cp_name: str | None,
) -> str:
    payload = json.dumps(
        [
            tx_date.isoformat(),
            direction.value,
            str(magnitude.normalize()) if magnitude != 0 else "0",
            currency,
            (tx_ref or "").strip(),
            normalize_text(memo),
            (cp_acct or "").strip(),
            normalize_text(cp_name or ""),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def load_bank_statement(
    path: str | Path,
    *,
    bank: str | None = None,
    profile: BankProfile | None = None,
    max_bytes: int = DEFAULT_MAX_STATEMENT_BYTES,
    max_rows: int = DEFAULT_MAX_STATEMENT_ROWS,
    max_cells: int = DEFAULT_MAX_STATEMENT_CELLS,
) -> BankStatement:
    """Load and normalize a bank statement (``.xlsx``, ``.csv``, HTML-``.xls``) fail-soft."""
    resolved = Path(path)
    source_label = resolved.name or str(resolved)
    if not resolved.exists() or not resolved.is_file():
        return BankStatement(
            file_path=str(resolved),
            file_format="unknown",
            findings=(
                build_bank_finding(
                    "B003_EMPTY_OR_CORRUPT_FILE",
                    evidence={"error": "file not found"},
                    source_ref=source_label,
                ),
            ),
        )

    try:
        file_size = resolved.stat().st_size
        if file_size == 0 or file_size > max_bytes:
            return BankStatement(
                file_path=str(resolved),
                file_format="unknown",
                findings=(
                    build_bank_finding(
                        "B003_EMPTY_OR_CORRUPT_FILE",
                        evidence={"size": str(file_size), "max_bytes": str(max_bytes)},
                        source_ref=source_label,
                    ),
                ),
            )
        raw_bytes = resolved.read_bytes()
    except OSError as exc:
        return BankStatement(
            file_path=str(resolved),
            file_format="unknown",
            findings=(
                build_bank_finding(
                    "B003_EMPTY_OR_CORRUPT_FILE",
                    evidence={"error": str(exc)},
                    source_ref=source_label,
                ),
            ),
        )

    table: _ParsedTable | None
    if raw_bytes.startswith(_OLE2_MAGIC):
        return BankStatement(
            file_path=str(resolved),
            file_format="legacy_xls",
            findings=(
                build_bank_finding(
                    "B001_LEGACY_XLS_UNSUPPORTED",
                    evidence={"magic": "D0 CF 11 E0"},
                    source_ref=source_label,
                ),
            ),
        )

    if raw_bytes.startswith(_XLSX_MAGIC):
        table, xlsx_err = _parse_xlsx_bytes(raw_bytes, source_label)
        if table is None:
            return BankStatement(
                file_path=str(resolved),
                file_format="xlsx",
                findings=(xlsx_err,) if xlsx_err is not None else (),
            )
    else:
        text, enc_used, enc_findings = _decode_text_bytes(raw_bytes, source_label)
        if text is None or enc_used is None:
            return BankStatement(
                file_path=str(resolved),
                file_format="unknown",
                findings=enc_findings,
            )
        if not text.strip():
            return BankStatement(
                file_path=str(resolved),
                file_format="unknown",
                encoding_used=enc_used,
                findings=(
                    *enc_findings,
                    build_bank_finding(
                        "B003_EMPTY_OR_CORRUPT_FILE",
                        evidence={"error": "decoded statement text is empty"},
                        source_ref=source_label,
                    ),
                ),
            )
        prefix_lower = text.lstrip()[:512].lower()
        if any(token in prefix_lower for token in _HTML_SNIFF_TOKENS):
            table, parse_err = _parse_html_xls(
                text,
                enc_used,
                enc_findings,
                source_ref=source_label,
                max_rows=max_rows,
                max_cells=max_cells,
            )
            if table is None:
                return BankStatement(
                    file_path=str(resolved),
                    file_format="html_xls",
                    encoding_used=enc_used,
                    findings=(*enc_findings, *((parse_err,) if parse_err is not None else ())),
                )
        else:
            table, parse_err = _parse_csv_text(
                text,
                enc_used,
                enc_findings,
                source_ref=source_label,
                max_rows=max_rows,
                max_cells=max_cells,
            )
            if table is None:
                return BankStatement(
                    file_path=str(resolved),
                    file_format="csv",
                    encoding_used=enc_used,
                    findings=(*enc_findings, *((parse_err,) if parse_err is not None else ())),
                )

    candidates: list[BankProfile]
    if profile is not None:
        candidates = [profile]
    elif bank is not None:
        candidates = [load_bank_profile(bank)]
    else:
        builtins = load_all_builtin_bank_profiles()
        candidates = [builtins[k] for k in sorted(builtins)]

    best_header: _HeaderMatch | None = None
    for cand in candidates:
        hm = _match_profile_header(table, cand)
        if hm is not None and (best_header is None or hm.score > best_header.score):
            best_header = hm

    findings: list[Finding] = list(table.findings)
    if best_header is None:
        findings.append(
            build_bank_finding(
                "B004_HEADER_NOT_FOUND",
                evidence={
                    "format": table.file_format,
                    "rows_scanned": str(min(40, len(table.rows))),
                },
                source_ref=source_label,
            )
        )
        return BankStatement(
            file_path=str(resolved),
            file_format=table.file_format,
            encoding_used=table.encoding_used,
            csv_delimiter=table.csv_delimiter,
            findings=tuple(findings),
        )

    matched_prof = best_header.profile
    col_map = best_header.column_map
    account_number = _extract_statement_account(table, best_header.header_grid_idx)
    transactions: list[BankTransaction] = []
    debit_list: list[Decimal] = []
    credit_list: list[Decimal] = []
    tx_hash_counts: Counter[str] = Counter()
    rows_skipped = 0

    for grid_idx in range(best_header.header_grid_idx + 1, len(table.rows)):
        row_no = table.row_numbers[grid_idx]
        row_vals = table.rows[grid_idx]
        if all(_is_blank_or_dash(v) for v in row_vals):
            continue
        if row_no in table.merged_rows:
            rows_skipped += 1
            continue
        if _row_has_marker(row_vals, matched_prof.footer_markers):
            break
        if _row_has_marker(row_vals, matched_prof.opening_balance_markers):
            rows_skipped += 1
            continue

        row_ref = f"{source_label}!R{row_no}"
        tx_date = _parse_tx_date(_cell_at(row_vals, col_map.get("date")), matched_prof, row_ref)
        if tx_date is None:
            rows_skipped += 1
            findings.append(
                build_bank_finding(
                    "B006_INVALID_DATE",
                    evidence={"raw_date": str(_cell_at(row_vals, col_map.get("date")) or "")},
                    source_ref=row_ref,
                )
            )
            continue

        moved = _resolve_movement(row_vals, col_map, matched_prof, row_ref)
        if moved is None:
            rows_skipped += 1
            continue
        direction, magnitude, debit_amt, credit_amt, move_err = moved
        if move_err is not None:
            rows_skipped += 1
            findings.append(move_err)
            continue

        value_date = _parse_tx_date(
            _cell_at(row_vals, col_map.get("value_date")), matched_prof, row_ref
        )

        bal_raw = _cell_at(row_vals, col_map.get("balance"))
        balance_val: Decimal | None = None
        if not _is_blank_or_dash(bal_raw):
            try:
                balance_val = parse_bank_amount(bal_raw)
            except ValueError:
                balance_val = None

        memo_raw = _cell_at(row_vals, col_map.get("memo"))
        memo = _nfc_clean(str(memo_raw)).strip() if memo_raw is not None else ""

        tx_ref_col = col_map.get("tx_ref")
        tx_ref = _format_ref_value(_cell_at(row_vals, tx_ref_col))
        if tx_ref_col is not None and (row_no, tx_ref_col + 1) in table.numeric_coords:
            findings.append(
                build_bank_finding(
                    "B007_NUMERIC_REF_PRECISION_WARNING",
                    evidence={
                        "field": "tx_ref",
                        "cell": f"{get_column_letter(tx_ref_col + 1)}{row_no}",
                    },
                    source_ref=row_ref,
                )
            )

        acct_col = col_map.get("counterparty_account")
        cp_acct = _format_ref_value(_cell_at(row_vals, acct_col))
        if acct_col is not None and (row_no, acct_col + 1) in table.numeric_coords:
            findings.append(
                build_bank_finding(
                    "B007_NUMERIC_REF_PRECISION_WARNING",
                    evidence={
                        "field": "counterparty_account",
                        "cell": f"{get_column_letter(acct_col + 1)}{row_no}",
                    },
                    source_ref=row_ref,
                )
            )

        cp_name_raw = _cell_at(row_vals, col_map.get("counterparty_name"))
        cp_name = _normalize_cell_str(str(cp_name_raw)) if cp_name_raw is not None else None
        if cp_name == "":
            cp_name = None

        curr_raw = _cell_at(row_vals, col_map.get("currency"))
        currency = (
            _normalize_cell_str(str(curr_raw)).upper()
            if curr_raw is not None and str(curr_raw).strip()
            else matched_prof.currency
        )

        raw_cells = {
            fname: _nfc_clean(str(_cell_at(row_vals, c_idx)))
            for fname, c_idx in col_map.items()
            if _cell_at(row_vals, c_idx) is not None
        }
        tx_hash = _content_tx_hash(
            tx_date, direction, magnitude, currency, tx_ref, memo, cp_acct, cp_name
        )
        tx_hash_counts[tx_hash] += 1
        tx_id = f"TX-{tx_hash}-{tx_hash_counts[tx_hash]:02d}"
        transactions.append(
            BankTransaction(
                tx_id=tx_id,
                source_ref=row_ref,
                row_index=row_no,
                tx_date=tx_date,
                value_date=value_date,
                direction=direction,
                amount=magnitude,
                debit_amount=debit_amt,
                credit_amount=credit_amt,
                balance=balance_val,
                currency=currency,
                memo=memo,
                tx_ref=tx_ref,
                counterparty_name=cp_name,
                counterparty_account=cp_acct,
                raw_cells=raw_cells,
            )
        )
        if debit_amt is not None:
            debit_list.append(debit_amt)
        if credit_amt is not None:
            credit_list.append(credit_amt)

    return BankStatement(
        file_path=str(resolved),
        file_format=table.file_format,
        bank_code=matched_prof.bank_code,
        profile_name=f"{matched_prof.bank_code.lower()}.yaml",
        account_number=account_number,
        currency=matched_prof.currency,
        encoding_used=table.encoding_used,
        csv_delimiter=table.csv_delimiter,
        header_row=best_header.header_row_no,
        column_map=best_header.column_headers,
        transactions=tuple(transactions),
        total_debit=money_sum(debit_list),
        total_credit=money_sum(credit_list),
        findings=tuple(findings),
        rows_skipped=rows_skipped,
    )


__all__ = [
    "DEFAULT_MAX_STATEMENT_BYTES",
    "DEFAULT_MAX_STATEMENT_CELLS",
    "DEFAULT_MAX_STATEMENT_ROWS",
    "load_bank_statement",
    "parse_bank_amount",
]
