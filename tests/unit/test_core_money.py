"""Unit tests for `vn_invoice_mcp.core.money` (Decimal-only arithmetic and formula guards)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from vn_invoice_mcp.core.money import (
    MONEY_PRECISION,
    is_pure_signed_number_str,
    money_abs_diff,
    money_add,
    money_context,
    money_div,
    money_mul,
    money_sub,
    money_sum,
    parse_decimal,
    round_money,
    round_vnd,
    sanitize_spreadsheet_cell,
)
from vn_invoice_mcp.models.finding import Severity


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw", "locale_hint", "expected", "ambiguous"),
    [
        ("1234567", "xml", Decimal("1234567"), False),
        ("1234567.50", "xml", Decimal("1234567.50"), False),
        ("1,234,567", "xml", Decimal("1234567"), False),
        ("1.234.567", "vi", Decimal("1234567"), False),
        ("1.234.567,50", "vi", Decimal("1234567.50"), False),
        ("1,234,567.50", "en", Decimal("1234567.50"), False),
        ("1 234 567", "vi", Decimal("1234567"), False),
        ("1\u00a0234\u202f567,25", "vi", Decimal("1234567.25"), False),
        ("\u221250000", "xml", Decimal("-50000"), False),
        ("(1.234.567)", "vi", Decimal("-1234567"), False),
        ("(1.500)", "vi", Decimal("-1500"), True),
        ("+12500.50", "xml", Decimal("12500.50"), False),
        ("0.500", "vi", Decimal("0.500"), False),
        ("1234.500", "vi", Decimal("1234.500"), False),
        ("01.500", "vi", Decimal("1.500"), False),
        ("1.500", "xml", Decimal("1.500"), True),
        ("1.500", "vi", Decimal("1500"), True),
        ("1,500", "en", Decimal("1500"), True),
        ("1,500", "vi", Decimal("1.500"), True),
    ],
)
def test_parse_decimal_valid_formats(
    raw: str,
    locale_hint: str,
    expected: Decimal,
    ambiguous: bool,
) -> None:
    """parse_decimal handles standard, Vietnamese, accounting, and ambiguous strings."""
    result = parse_decimal(raw, locale_hint=locale_hint, source_ref="test#A1")  # type: ignore[arg-type]
    assert result.value == expected
    assert result.ambiguous is ambiguous
    if ambiguous:
        assert len(result.findings) == 1
        assert result.findings[0].code == "P005_AMBIGUOUS_NUMBER"
        assert result.findings[0].severity == Severity.WARN
    else:
        assert result.findings == ()


@pytest.mark.unit
def test_parse_decimal_none_empty_int_decimal() -> None:
    """parse_decimal handles None, blank, int, and Decimal directly."""
    assert parse_decimal(None).value is None
    assert parse_decimal("   \u200b ").value is None
    assert parse_decimal(42).value == Decimal("42")
    assert parse_decimal(Decimal("10.25")).value == Decimal("10.25")


@pytest.mark.unit
@pytest.mark.parametrize("bad_input", [1.5, True, False, object()])
def test_parse_decimal_rejects_float_bool_and_unknown_types(bad_input: object) -> None:
    """parse_decimal raises TypeError on float, bool, and non-numeric types."""
    with pytest.raises(TypeError):
        parse_decimal(bad_input)  # type: ignore[arg-type]


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_str",
    [
        "abc",
        "12 34",
        "-(1000)",
        "()",
        "1.2.34",
        "1,234.56.7",
        "1.234,56,7",
        "1.",
        ".5",
        "-",
        "1,234,56",
    ],
)
def test_parse_decimal_invalid_strings_emit_error_finding(bad_str: str) -> None:
    """Malformed numeric strings produce None with an ERROR finding instead of crashing."""
    result = parse_decimal(bad_str, source_ref="test#bad")
    assert result.value is None
    assert len(result.findings) == 1
    assert result.findings[0].severity == Severity.ERROR


@pytest.mark.unit
def test_parse_decimal_non_finite_decimal() -> None:
    """Non-finite Decimal values (NaN/Infinity) return ERROR finding instead of crashing."""
    result = parse_decimal(Decimal("NaN"))
    assert result.value is None
    assert result.findings[0].severity == Severity.ERROR


@pytest.mark.unit
def test_money_context_and_arithmetic() -> None:
    """Money operations use prec=40 and ROUND_HALF_UP consistently."""
    with money_context() as ctx:
        assert ctx.prec == MONEY_PRECISION
    assert round_vnd(Decimal("100.5")) == Decimal("101")
    assert round_vnd(Decimal("100.4")) == Decimal("100")
    assert round_money(Decimal("12.345"), currency="USD", fx_decimals=2) == Decimal("12.35")
    assert round_money(Decimal("12.6"), currency="VND") == Decimal("13")
    with pytest.raises(ValueError):
        round_money(Decimal("1"), currency="USD", fx_decimals=-1)

    assert money_add(Decimal("10.1"), Decimal("20.2")) == Decimal("30.3")
    assert money_sub(Decimal("20.5"), Decimal("5.25")) == Decimal("15.25")
    assert money_mul(Decimal("3"), Decimal("100.5")) == Decimal("301.5")
    third = money_div(Decimal("1"), Decimal("3"))
    assert len(str(third).split(".")[1]) == MONEY_PRECISION
    assert money_div(Decimal("10"), Decimal("4")) == Decimal("2.5")
    assert money_sum([Decimal("1"), Decimal("2.5"), Decimal("-0.5")]) == Decimal("3.0")
    assert money_abs_diff(Decimal("10"), Decimal("15")) == Decimal("5")


@pytest.mark.unit
def test_sanitize_spreadsheet_cell_and_signed_numbers() -> None:
    """Formula payloads are neutralized while pure signed numbers can be preserved for CSV."""
    assert is_pure_signed_number_str("-50000") is True
    assert is_pure_signed_number_str("+1000") is True
    assert is_pure_signed_number_str("-12500.50") is True
    assert is_pure_signed_number_str("=1+2") is False
    assert is_pure_signed_number_str("-50000+CMD") is False
    assert is_pure_signed_number_str("") is False

    assert sanitize_spreadsheet_cell("") == ""
    assert sanitize_spreadsheet_cell("Normal text") == "Normal text"
    assert sanitize_spreadsheet_cell('=HYPERLINK("http://evil")') == '\'=HYPERLINK("http://evil")'
    assert sanitize_spreadsheet_cell("=cmd|'/C calc'!A0") == "'=cmd|'/C calc'!A0"
    assert sanitize_spreadsheet_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert sanitize_spreadsheet_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_spreadsheet_cell("\r+1") == "'\r+1"
    assert sanitize_spreadsheet_cell("-50000", allow_signed_number=False) == "'-50000"
    assert sanitize_spreadsheet_cell("-50000", allow_signed_number=True) == "-50000"
    assert sanitize_spreadsheet_cell("+1000", allow_signed_number=True) == "+1000"
    assert sanitize_spreadsheet_cell("-12500.50", allow_signed_number=True) == "-12500.50"
    assert sanitize_spreadsheet_cell("-1+cmd", allow_signed_number=True) == "'-1+cmd"
