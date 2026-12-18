"""Deterministic Decimal-only money parsing, arithmetic, rounding, and cell sanitization."""

from __future__ import annotations

import re
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation, localcontext
from typing import Literal

from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.models.finding import Finding, Severity

MONEY_PRECISION = 40
MONEY_ROUNDING = ROUND_HALF_UP

_INVISIBLE_CHARS = ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00ad")
_SPACE_SEPARATORS = ("\u00a0", "\u202f", "\u2009")
_MINUS_VARIANTS = ("\u2212", "\u2013", "\u2014")
_PURE_SIGNED_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SPACE_GROUPED_RE = re.compile(r"^\d{1,3}(?: \d{3})+(?:[.,]\d+)?$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def money_context() -> AbstractContextManager[Context]:
    """Return a local Decimal context with prec=40 and ROUND_HALF_UP."""
    return localcontext(Context(prec=MONEY_PRECISION, rounding=MONEY_ROUNDING))


@dataclass(frozen=True, slots=True)
class ParseDecimalResult:
    """Result of parsing a raw numeric value without using binary floating-point."""

    value: Decimal | None
    ambiguous: bool = False
    findings: tuple[Finding, ...] = ()


def _clean_numeric_string(text: str) -> str:
    cleaned = text
    for ch in _INVISIBLE_CHARS:
        cleaned = cleaned.replace(ch, "")
    for ch in _SPACE_SEPARATORS:
        cleaned = cleaned.replace(ch, " ")
    for ch in _MINUS_VARIANTS:
        cleaned = cleaned.replace(ch, "-")
    return cleaned.strip()


def _parse_grouped_integer(parts: list[str]) -> str | None:
    if len(parts) < 2:
        return None
    head = parts[0]
    if not head or not head.isdigit() or len(head) > 3:
        return None
    for part in parts[1:]:
        if len(part) != 3 or not part.isdigit():
            return None
    return "".join(parts)


def _error_result(raw_text: str, source_ref: str, reason: str) -> ParseDecimalResult:
    finding = build_finding(
        "P005_AMBIGUOUS_NUMBER",
        severity=Severity.ERROR,
        evidence={"raw": raw_text, "reason": reason},
        source_ref=source_ref,
        message_vi=f"Không thể phân tích giá trị số '{raw_text}': {reason}.",
        message_en=f"Cannot parse numeric value '{raw_text}': {reason}.",
    )
    return ParseDecimalResult(value=None, ambiguous=False, findings=(finding,))


def parse_decimal(
    raw: str | int | Decimal | None,
    *,
    locale_hint: Literal["xml", "vi", "en"] = "xml",
    source_ref: str = "",
) -> ParseDecimalResult:
    """Parse a string, int, or Decimal into Decimal using strict locale rules.

    Rejects `bool` and floating-point objects with `TypeError`.
    """
    if isinstance(raw, bool):
        raise TypeError("bool is not a valid numeric input for parse_decimal")

    if raw is None:
        return ParseDecimalResult(value=None)

    if isinstance(raw, Decimal):
        if not raw.is_finite():
            return _error_result(str(raw), source_ref, "non-finite Decimal")
        return ParseDecimalResult(value=raw)

    if isinstance(raw, int):
        return ParseDecimalResult(value=Decimal(raw))

    if not isinstance(raw, str):
        raise TypeError(
            f"Unsupported numeric type {type(raw).__name__}; binary floating-point is forbidden"
        )

    cleaned = _clean_numeric_string(raw)
    if not cleaned:
        return ParseDecimalResult(value=None)

    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        inner = cleaned[1:-1].strip()
        if not inner or inner.startswith(("+", "-", "(")):
            return _error_result(raw, source_ref, "invalid parenthesized number")
        negative = True
        cleaned = inner
    elif cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:].strip()
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:].strip()

    if not cleaned:
        return _error_result(raw, source_ref, "empty numeric body")

    if " " in cleaned:
        if _SPACE_GROUPED_RE.fullmatch(cleaned):
            cleaned = cleaned.replace(" ", "")
        else:
            return _error_result(raw, source_ref, "unexpected internal whitespace")

    if not all(ch.isdigit() or ch in ".," for ch in cleaned):
        return _error_result(raw, source_ref, "unexpected non-numeric character")

    dot_count = cleaned.count(".")
    comma_count = cleaned.count(",")
    ambiguous = False
    findings: list[Finding] = []

    if dot_count == 0 and comma_count == 0:
        normalized = cleaned
    elif dot_count > 0 and comma_count > 0:
        last_dot = cleaned.rfind(".")
        last_comma = cleaned.rfind(",")
        dec_sep = "." if last_dot > last_comma else ","
        thou_sep = "," if dec_sep == "." else "."
        if cleaned.count(dec_sep) != 1:
            return _error_result(raw, source_ref, "multiple decimal separators")
        int_part, frac_part = cleaned.split(dec_sep)
        if not int_part or not frac_part or not frac_part.isdigit():
            return _error_result(raw, source_ref, "invalid decimal structure")
        if thou_sep in int_part:
            grouped = _parse_grouped_integer(int_part.split(thou_sep))
            if grouped is None:
                return _error_result(raw, source_ref, "invalid thousands grouping")
            int_part = grouped
        elif not int_part.isdigit():
            return _error_result(raw, source_ref, "invalid integer digits")
        normalized = f"{int_part}.{frac_part}"
    else:
        sep = "." if dot_count > 0 else ","
        count = dot_count if sep == "." else comma_count
        parts = cleaned.split(sep)
        if count >= 2:
            grouped = _parse_grouped_integer(parts)
            if grouped is None:
                return _error_result(raw, source_ref, "invalid repeated separator grouping")
            normalized = grouped
        else:
            left, right = parts
            if not left or not right or not left.isdigit() or not right.isdigit():
                return _error_result(raw, source_ref, "malformed single separator")
            if len(right) != 3 or left == "0" or len(left) > 3 or left.startswith("0"):
                normalized = f"{left}.{right}"
            else:
                ambiguous = True
                treat_as_thousands = (locale_hint == "vi" and sep == ".") or (
                    locale_hint in ("xml", "en") and sep == ","
                )
                normalized = f"{left}{right}" if treat_as_thousands else f"{left}.{right}"
                findings.append(
                    build_finding(
                        "P005_AMBIGUOUS_NUMBER",
                        severity=Severity.WARN,
                        evidence={
                            "raw": raw,
                            "locale_hint": locale_hint,
                            "interpreted_as": f"-{normalized}" if negative else normalized,
                        },
                        source_ref=source_ref,
                    )
                )

    signed_str = f"-{normalized}" if negative else normalized
    try:
        with money_context():
            value = Decimal(signed_str)
    except InvalidOperation:
        return _error_result(raw, source_ref, "Decimal conversion failed")

    return ParseDecimalResult(value=value, ambiguous=ambiguous, findings=tuple(findings))


def round_vnd(value: Decimal) -> Decimal:
    """Round a VND monetary Decimal to integer precision using ROUND_HALF_UP."""
    with money_context():
        return value.quantize(Decimal("1"), rounding=MONEY_ROUNDING)


def round_money(
    value: Decimal,
    *,
    currency: str = "VND",
    fx_decimals: int = 2,
) -> Decimal:
    """Round a monetary Decimal according to currency (0 decimals for VND, `fx_decimals` else)."""
    if fx_decimals < 0:
        raise ValueError("fx_decimals must be >= 0")
    if currency.strip().upper() == "VND":
        return round_vnd(value)
    quantum = Decimal(1).scaleb(-fx_decimals)
    with money_context():
        return value.quantize(quantum, rounding=MONEY_ROUNDING)


def money_add(a: Decimal, b: Decimal) -> Decimal:
    """Add two Decimal values inside the canonical money context."""
    with money_context():
        return a + b


def money_sub(a: Decimal, b: Decimal) -> Decimal:
    """Subtract two Decimal values inside the canonical money context."""
    with money_context():
        return a - b


def money_mul(a: Decimal, b: Decimal) -> Decimal:
    """Multiply two Decimal values inside the canonical money context."""
    with money_context():
        return a * b


def money_div(a: Decimal, b: Decimal) -> Decimal:
    """Divide two Decimal values inside the canonical money context."""
    with money_context():
        return a / b


def money_sum(values: Iterable[Decimal]) -> Decimal:
    """Sum an iterable of Decimal values inside the canonical money context."""
    with money_context():
        total = Decimal("0")
        for val in values:
            total += val
        return total


def money_abs_diff(a: Decimal, b: Decimal) -> Decimal:
    """Return `|a - b|` inside the canonical money context."""
    with money_context():
        return abs(a - b)


def is_pure_signed_number_str(text: str) -> bool:
    """Return True iff `text` (stripped) is a pure signed/unsigned number without formula ops."""
    stripped = text.strip()
    if not stripped:
        return False
    return _PURE_SIGNED_NUMBER_RE.fullmatch(stripped) is not None


def sanitize_spreadsheet_cell(value: str, *, allow_signed_number: bool = False) -> str:
    """Neutralize formula-injection prefixes while optionally keeping pure signed numbers."""
    if not value:
        return value
    if value[0] in _FORMULA_PREFIXES:
        if allow_signed_number and value[0] in ("+", "-") and is_pure_signed_number_str(value):
            return value
        return "'" + value
    return value
