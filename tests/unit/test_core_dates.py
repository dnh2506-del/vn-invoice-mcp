"""Unit tests for `vn_invoice_mcp.core.dates`."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from vn_invoice_mcp.core.dates import parse_date, year_two_digits
from vn_invoice_mcp.models.finding import Severity


@pytest.mark.unit
def test_parse_date_native_and_iso() -> None:
    """parse_date supports None, date, datetime, ISO strings, and Vietnamese formats."""
    assert parse_date(None).value is None
    assert parse_date("   ").value is None
    assert parse_date(date(2026, 8, 27)).value == date(2026, 8, 27)
    assert parse_date(datetime(2026, 8, 27, 15, 30, 0)).value == date(2026, 8, 27)
    assert parse_date("2026-08-27").value == date(2026, 8, 27)
    assert parse_date("2026-08-27T10:15:00Z").value == date(2026, 8, 27)
    assert parse_date("27/08/2026").value == date(2026, 8, 27)
    assert parse_date("27-08-2026").value == date(2026, 8, 27)
    assert year_two_digits(date(2026, 8, 27)) == "26"


@pytest.mark.unit
def test_parse_date_excel_serials() -> None:
    """parse_date converts Excel 1900 and 1904 serial numbers accurately."""
    # Serial 1 in 1900 system = 1900-01-01; serial 46022 = 2025-12-31
    assert parse_date(1).value == date(1900, 1, 1)
    assert parse_date(46022).value == date(2025, 12, 31)
    assert parse_date(1, excel_1904=True).value == date(1904, 1, 2)
    invalid = parse_date(0)
    assert invalid.value is None
    assert invalid.findings[0].code == "P006_INVALID_DATE"


@pytest.mark.unit
def test_parse_date_ambiguous_day_month() -> None:
    """Ambiguous numeric dates like 03/04/2025 emit P010_AMBIGUOUS_DATE and respect day_first."""
    dmy = parse_date("03/04/2025", day_first=True, source_ref="sheet!B2")
    assert dmy.value == date(2025, 4, 3)
    assert dmy.ambiguous is True
    assert len(dmy.findings) == 1
    assert dmy.findings[0].code == "P010_AMBIGUOUS_DATE"
    assert dmy.findings[0].severity == Severity.WARN

    mdy = parse_date("03/04/2025", day_first=False, warn_ambiguous=False)
    assert mdy.value == date(2025, 3, 4)
    assert mdy.ambiguous is True
    assert mdy.findings == ()

    unambiguous = parse_date("05/05/2025")
    assert unambiguous.value == date(2025, 5, 5)
    assert unambiguous.ambiguous is False
    assert unambiguous.findings == ()


@pytest.mark.unit
def test_parse_date_errors() -> None:
    """Invalid strings produce P006_INVALID_DATE; bool and float raise TypeError."""
    bad = parse_date("not-a-date", source_ref="sheet!B9")
    assert bad.value is None
    assert bad.findings[0].code == "P006_INVALID_DATE"
    assert bad.findings[0].severity == Severity.ERROR

    bad_iso = parse_date("2026-13-45")
    assert bad_iso.value is None
    assert bad_iso.findings[0].code == "P006_INVALID_DATE"

    with pytest.raises(TypeError):
        parse_date(True)
    with pytest.raises(TypeError):
        parse_date(46022.5)  # type: ignore[arg-type]
