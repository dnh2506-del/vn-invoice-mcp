"""Deterministic date parsing for XML, Vietnamese strings, and Excel serial dates."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.models.finding import Finding, Severity

DEFAULT_DATE_FORMATS: tuple[str, ...] = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%Y-%m-%d",
    "%d/%m/%y",
    "%Y/%m/%d",
)

_DMY_PREFERRED_FORMATS: tuple[str, ...] = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d/%m/%y",
    "%d-%m-%y",
)

_MDY_PREFERRED_FORMATS: tuple[str, ...] = (
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%m/%d/%y",
    "%m-%d-%y",
)

_NUMERIC_SLASH_DASH_RE = re.compile(r"^(\d{1,2})([/-])(\d{1,2})\2(\d{2,4})$")
_ISO_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T\s].*)?$")
_EXCEL_1900_BASE = date(1899, 12, 30)
_EXCEL_1900_PRE_LEAP_BASE = date(1899, 12, 31)
_EXCEL_1904_BASE = date(1904, 1, 1)
_MAX_EXCEL_SERIAL = 2_958_465  # 9999-12-31


@dataclass(frozen=True, slots=True)
class DateParseResult:
    """Result of parsing a raw date value with optional ambiguity diagnostics."""

    value: date | None
    ambiguous: bool = False
    findings: tuple[Finding, ...] = ()


def _invalid_date_result(raw_text: str, source_ref: str, reason: str) -> DateParseResult:
    finding = build_finding(
        "P006_INVALID_DATE",
        severity=Severity.ERROR,
        evidence={"raw": raw_text, "reason": reason},
        source_ref=source_ref,
        message_vi=f"Không thể phân tích ngày '{raw_text}': {reason}.",
        message_en=f"Cannot parse date '{raw_text}': {reason}.",
    )
    return DateParseResult(value=None, ambiguous=False, findings=(finding,))


def _from_excel_serial(serial: int, *, excel_1904: bool) -> date | None:
    if serial < 1 or serial > _MAX_EXCEL_SERIAL:
        return None
    if excel_1904:
        return _EXCEL_1904_BASE + timedelta(days=serial)
    if serial < 60:
        return _EXCEL_1900_PRE_LEAP_BASE + timedelta(days=serial)
    return _EXCEL_1900_BASE + timedelta(days=serial)


def _ordered_formats(formats: tuple[str, ...], *, day_first: bool) -> tuple[str, ...]:
    preferred = _DMY_PREFERRED_FORMATS if day_first else _MDY_PREFERRED_FORMATS
    ordered: list[str] = []
    for fmt in preferred:
        if fmt not in ordered:
            ordered.append(fmt)
    for fmt in formats:
        if fmt not in ordered:
            ordered.append(fmt)
    return tuple(ordered)


def parse_date(
    raw: date | datetime | int | str | None,
    *,
    formats: tuple[str, ...] = DEFAULT_DATE_FORMATS,
    day_first: bool = True,
    excel_1904: bool = False,
    warn_ambiguous: bool = True,
    source_ref: str = "",
) -> DateParseResult:
    """Parse a date/datetime/Excel-serial/string into `date`, reporting ambiguity cleanly."""
    if isinstance(raw, bool):
        raise TypeError("bool is not a valid date input")

    if raw is None:
        return DateParseResult(value=None)

    if isinstance(raw, datetime):
        return DateParseResult(value=raw.date())

    if isinstance(raw, date):
        return DateParseResult(value=raw)

    if isinstance(raw, int):
        converted = _from_excel_serial(raw, excel_1904=excel_1904)
        if converted is None:
            return _invalid_date_result(str(raw), source_ref, "Excel serial out of range")
        return DateParseResult(value=converted)

    if not isinstance(raw, str):
        raise TypeError(f"Unsupported date type {type(raw).__name__}")

    cleaned = raw.strip()
    if not cleaned:
        return DateParseResult(value=None)

    if _ISO_PREFIX_RE.fullmatch(cleaned):
        iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        try:
            return DateParseResult(value=datetime.fromisoformat(iso_candidate).date())
        except ValueError:
            try:
                return DateParseResult(value=date.fromisoformat(cleaned[:10]))
            except ValueError:
                return _invalid_date_result(raw, source_ref, "invalid ISO date")

    ambiguous = False
    match = _NUMERIC_SLASH_DASH_RE.fullmatch(cleaned)
    if match is not None:
        first = int(match.group(1))
        second = int(match.group(3))
        if 1 <= first <= 12 and 1 <= second <= 12 and first != second:
            ambiguous = True

    candidate_formats = (
        _ordered_formats(formats, day_first=day_first) if match is not None else formats
    )

    parsed_date: date | None = None
    for fmt in candidate_formats:
        try:
            parsed_date = datetime.strptime(cleaned, fmt).date()
            break
        except ValueError:
            continue

    if parsed_date is None:
        return _invalid_date_result(raw, source_ref, "no configured format matched")

    findings: tuple[Finding, ...] = ()
    if ambiguous and warn_ambiguous:
        findings = (
            build_finding(
                "P010_AMBIGUOUS_DATE",
                severity=Severity.WARN,
                evidence={
                    "raw": raw,
                    "day_first": str(day_first).lower(),
                    "resolved": parsed_date.isoformat(),
                },
                source_ref=source_ref,
            ),
        )

    return DateParseResult(value=parsed_date, ambiguous=ambiguous, findings=findings)


def year_two_digits(value: date) -> str:
    """Return the two-digit year string (e.g. `26` for 2026)."""
    return f"{value.year % 100:02d}"
