"""Unit tests for YAML profile loading/dumping, header detection, and `inspect_source`."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.models import ColumnSpec, ColumnType, SourceRole
from vn_invoice_mcp.recon import (
    DEFAULT_FIELD_CATALOG,
    SheetGrid,
    detect_header_row,
    dump_profile_yaml,
    inspect_source,
    load_profile,
    load_profile_from_yaml,
    load_source,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROFILES_DIR = REPO_ROOT / "profiles"
EXCEL_FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("profile_file", "expected_role"),
    [
        ("example_monthly_sheet.yaml", SourceRole.MONTHLY_SHEET),
        ("example_standard_table.yaml", SourceRole.STANDARD_TABLE),
        ("example_airline_statement.yaml", SourceRole.AIRLINE_STATEMENT),
        ("example_invoice_request.yaml", SourceRole.INVOICE_REQUEST),
    ],
)
def test_example_yaml_profiles_load_and_roundtrip(
    profile_file: str,
    expected_role: SourceRole,
) -> None:
    """All 4 example YAML profiles validate strictly and round-trip deterministically."""
    profile = load_profile(PROFILES_DIR / profile_file)
    assert profile.role == expected_role

    dumped = dump_profile_yaml(profile)
    reloaded = load_profile_from_yaml(dumped)
    assert reloaded == profile


@pytest.mark.unit
def test_load_profile_error_handling(tmp_path: Path) -> None:
    """Invalid YAML/schema and missing files raise ConfigurationError."""
    with pytest.raises(ConfigurationError, match="Cannot read profile file"):
        load_profile(tmp_path / "does_not_exist.yaml")

    with pytest.raises(ConfigurationError, match="Invalid YAML syntax"):
        load_profile_from_yaml("name: [unclosed")

    with pytest.raises(ConfigurationError, match="YAML mapping"):
        load_profile_from_yaml("- item1\n- item2\n")

    with pytest.raises(ConfigurationError, match="schema validation failed"):
        load_profile_from_yaml(
            """
name: bad_profile
columns:
  amount:
    synonyms: ["amount"]
    type: money
row_rules:
  group_by: column
"""
        )

    with pytest.raises(ConfigurationError, match="schema validation failed"):
        load_profile_from_yaml(
            """
name: extra_key_profile
unknown_top_level: true
columns:
  amount:
    synonyms: ["amount"]
"""
        )


@pytest.mark.unit
def test_detect_header_row_exact_fuzzy_merged_and_failure() -> None:
    """Header detection handles Vietnamese diacritics, rapidfuzz >= 90, merged headers, and miss."""
    grid = SheetGrid(
        name="Sheet1",
        index=0,
        rows=(
            ("BẢNG KÊ MẪU", None, None, None),
            ("Ma dat choo", "Ngày bay", "Giá vé", "Ghi chú"),  # fuzzy match (>= 90, < 100)
            ("ABC123", "15/07/2026", Decimal("2500000"), "ok"),
        ),
    )
    cols = {
        "booking_code": ColumnSpec(synonyms=("mã đặt chỗ", "pnr"), required=True),
        "flight_date": ColumnSpec(synonyms=("ngày bay",), type=ColumnType.DATE),
        "amount": ColumnSpec(synonyms=("giá vé",), required=True, type=ColumnType.MONEY),
        "note": ColumnSpec(synonyms=("ghi chú",)),
    }

    res = detect_header_row(grid, cols, scan_rows=10, min_match=3)
    assert res.header_row == 2
    assert res.matched_count == 4
    by_field = {m.logical_field: m for m in res.mappings}
    assert by_field["booking_code"].match_kind == "fuzzy"
    assert by_field["booking_code"].confidence >= Decimal("90")
    assert by_field["amount"].match_kind == "exact"
    assert by_field["amount"].confidence == Decimal("100")

    # Merged 2-row header expansion
    merged_grid = SheetGrid(
        name="MergedHeader",
        index=0,
        rows=(
            ("Mã đặt chỗ", "Ngày bay", "Giá vé"),
            (None, None, "Chi tiết"),
            ("PNR111", "16/07/2026", Decimal("1000000")),
        ),
        merged_ranges=((1, 1, 2, 1), (1, 2, 2, 2)),
    )
    res_merged = detect_header_row(merged_grid, cols, scan_rows=5, min_match=3)
    assert res_merged.header_row == 1
    assert res_merged.missing_required == ()

    # Below min_match -> header_row None
    no_match = detect_header_row(
        SheetGrid(name="Empty", index=0, rows=(("Foo", "Bar"),)),
        cols,
        min_match=3,
    )
    assert no_match.header_row is None
    assert set(no_match.missing_required) == {"booking_code", "amount"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fixture_name", "expected_role", "expected_sheet"),
    [
        ("01_monthly_sheet_clean.xlsx", SourceRole.MONTHLY_SHEET, "Thang_07_2026"),
        ("02_standard_table_clean.xlsx", SourceRole.STANDARD_TABLE, "BangChuan"),
        (
            "03_airline_statement_utf8sig.csv",
            SourceRole.AIRLINE_STATEMENT,
            "03_airline_statement_utf8sig",
        ),
        (
            "04_airline_statement_cp1258.csv",
            SourceRole.AIRLINE_STATEMENT,
            "04_airline_statement_cp1258",
        ),
        ("05_invoice_request.xlsx", SourceRole.INVOICE_REQUEST, "PhieuYeuCau"),
    ],
)
def test_inspect_source_across_all_four_roles_and_roundtrip_yaml(
    fixture_name: str,
    expected_role: SourceRole,
    expected_sheet: str,
) -> None:
    """inspect_source detects sheets/headers, emits valid YAML, and reloads rows cleanly."""
    fixture_path = EXCEL_FIXTURES_DIR / fixture_name
    result = inspect_source(fixture_path)

    assert result.selected_sheet == expected_sheet
    assert result.inferred_role == expected_role
    assert result.suggested_profile is not None
    assert result.suggested_yaml.strip()

    parsed_profile = load_profile_from_yaml(result.suggested_yaml)
    assert parsed_profile == result.suggested_profile

    loaded = load_source(fixture_path, parsed_profile)
    assert len(loaded.rows) >= 2


@pytest.mark.unit
def test_inspect_source_surfaces_s001_s005_p010_and_missing_headers(tmp_path: Path) -> None:
    """inspect_source exposes S001/S005/P010 warnings on defects and S002 when header not found."""
    defect_result = inspect_source(EXCEL_FIXTURES_DIR / "06_edge_cases_defects.xlsx")
    codes = {f.code for f in defect_result.findings}
    assert "S001_UNCALCULATED_FORMULA" in codes
    assert "S005_EXCEL_FORMULA_ERROR" in codes
    assert "P010_AMBIGUOUS_DATE" in codes

    # File with no recognizable headers -> S002_HEADER_NOT_FOUND
    bad_wb = openpyxl.Workbook()
    ws = bad_wb.active
    assert ws is not None
    ws["A1"] = "Cot_La_1"
    ws["B1"] = "Cot_La_2"
    ws["A2"] = "x"
    ws["B2"] = "y"
    bad_path = tmp_path / "no_headers.xlsx"
    bad_wb.save(bad_path)
    bad_wb.close()

    res_no_hdr = inspect_source(bad_path)
    assert any(f.code == "S002_HEADER_NOT_FOUND" for f in res_no_hdr.findings)

    # Non-existent file -> fail-soft P009_FILE_READ_ERROR
    res_missing = inspect_source(tmp_path / "missing.xlsx")
    assert res_missing.sheets == ()
    assert any(f.code == "P009_FILE_READ_ERROR" for f in res_missing.findings)
    assert DEFAULT_FIELD_CATALOG["amount"].type == ColumnType.MONEY

    # Explicit sheet selection by index and name, plus explicit profile override
    monthly_fixture = EXCEL_FIXTURES_DIR / "01_monthly_sheet_clean.xlsx"
    monthly_profile = load_profile(PROFILES_DIR / "example_monthly_sheet.yaml")
    by_idx = inspect_source(monthly_fixture, sheet=1, profile=monthly_profile)
    assert by_idx.selected_sheet == "Thang_07_2026"
    assert by_idx.suggested_profile == monthly_profile

    by_name = inspect_source(monthly_fixture, sheet="Thang_07_2026", role=SourceRole.MONTHLY_SHEET)
    assert by_name.selected_sheet == "Thang_07_2026"
    assert by_name.inferred_role == SourceRole.MONTHLY_SHEET
