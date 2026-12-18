"""Unit tests for recon/sources.py across Excel/CSV formats, defects, and edge cases."""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import (
    ColumnSpec,
    ColumnType,
    HeaderDetectConfig,
    RowRulesConfig,
    SourceProfile,
    SourceRole,
)
from vn_invoice_mcp.recon import load_profile, load_source, read_spreadsheet

REPO_ROOT = Path(__file__).resolve().parents[2]
PROFILES_DIR = REPO_ROOT / "profiles"
EXCEL_FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel"


@pytest.mark.unit
def test_monthly_sheet_blocks_merged_cells_ghost_trimming_and_tong_cong_ty() -> None:
    """Monthly sheet trims ghost cells, splits blocks on TỔNG CỘNG, keeps Tổng Công Ty."""
    profile = load_profile(PROFILES_DIR / "example_monthly_sheet.yaml")
    fixture = EXCEL_FIXTURES_DIR / "01_monthly_sheet_clean.xlsx"

    wb_data = read_spreadsheet(fixture)
    data_sheet = wb_data.sheets[1]
    assert data_sheet.name == "Thang_07_2026"
    assert data_sheet.trimmed_blank_rows >= 4900
    assert data_sheet.trimmed_blank_cols >= 30

    res = load_source(fixture, profile)
    assert res.sheet_name == "Thang_07_2026"
    assert res.header_row == 5
    assert len(res.rows) == 4
    assert len(res.blocks) == 2
    assert len(res.total_rows) == 3  # 2 block totals + 1 grand total
    assert res.total_rows[-1].is_grand_total is True

    # Block 1 merged customer & flight_date filled down to row 7; company "Tổng Công Ty" preserved!
    r0, r1 = res.rows[0], res.rows[1]
    assert r0.name == "Tổng Công Ty Hàng Không Mẫu"
    assert r1.name == "Tổng Công Ty Hàng Không Mẫu"
    assert r0.row_date == dt.date(2026, 7, 15)
    assert r1.row_date == dt.date(2026, 7, 15)
    assert r0.raw["customer"] == "NGUYỄN VĂN MẪU"
    assert r1.raw["customer"] == "NGUYỄN VĂN MẪU"
    assert r0.amount == Decimal("2500000")
    assert r1.amount == Decimal("2700000")
    assert r0.group_id == r1.group_id == res.blocks[0].group_id
    assert res.blocks[0].detail_sum == Decimal("5200000")
    assert res.blocks[0].declared_total == Decimal("5200000")
    assert res.blocks[0].matches_declared is True

    # Block 2
    assert res.blocks[1].detail_sum == Decimal("5000000")
    assert res.blocks[1].declared_total == Decimal("5000000")
    assert res.blocks[1].matches_declared is True
    assert not any(
        f.code in ("S001_UNCALCULATED_FORMULA", "S008_BLOCK_TOTAL_MISMATCH") for f in res.findings
    )


@pytest.mark.unit
def test_standard_table_numeric_id_coercion_and_missing_quantity_d011() -> None:
    """Standard table flags S006 for numeric MST/SHDon and S004 for legacy 2022 missing quantity."""
    profile = load_profile(PROFILES_DIR / "example_standard_table.yaml")
    res = load_source(EXCEL_FIXTURES_DIR / "02_standard_table_clean.xlsx", profile)

    assert len(res.rows) == 3
    row2 = res.rows[1]
    # Numeric SHDon 123 and numeric MST stored as int -> raw kept, S006 emitted
    assert row2.keys["invoice_no"] == "123"
    assert row2.raw["invoice_no"] == "123"
    assert row2.amount == Decimal("5000000")
    assert "quantity" not in row2.keys  # never inferred as 1!

    s006_fields = {
        f.evidence.get("field") for f in res.findings if f.code == "S006_NUMERIC_ID_COERCED"
    }
    assert "invoice_no" in s006_fields
    assert "tax_code" in s006_fields

    s004_fields = {
        f.evidence.get("field") for f in res.findings if f.code == "S004_MISSING_DATA_EXPLICIT"
    }
    assert "quantity" in s004_fields


@pytest.mark.unit
def test_airline_statement_csv_utf8sig_and_cp1258_and_invoice_request() -> None:
    """CSV utf-8-sig and cp1258 (with P007) and grouped invoice_request load cleanly."""
    airline_profile = load_profile(PROFILES_DIR / "example_airline_statement.yaml")

    res_utf8 = load_source(EXCEL_FIXTURES_DIR / "03_airline_statement_utf8sig.csv", airline_profile)
    assert len(res_utf8.rows) == 3
    assert res_utf8.rows[0].amount == Decimal("2500000")
    assert res_utf8.rows[0].row_date == dt.date(2026, 4, 3)  # day_first=True on 03/04/2026
    assert any(f.code == "P010_AMBIGUOUS_DATE" for f in res_utf8.findings)

    res_cp1258 = load_source(
        EXCEL_FIXTURES_DIR / "04_airline_statement_cp1258.csv", airline_profile
    )
    assert len(res_cp1258.rows) == 2
    assert res_cp1258.rows[0].raw["customer"] == "PHẠM MINH THỬ"
    assert res_cp1258.rows[0].amount == Decimal("3150000")
    assert any(
        f.code == "P007_ENCODING_GUESSED" and f.evidence.get("encoding") == "cp1258"
        for f in res_cp1258.findings
    )

    req_profile = load_profile(PROFILES_DIR / "example_invoice_request.yaml")
    res_req = load_source(EXCEL_FIXTURES_DIR / "05_invoice_request.xlsx", req_profile)
    assert len(res_req.rows) == 3
    assert res_req.rows[0].group_id == "PYC2026001"
    assert res_req.rows[1].group_id == "PYC2026001"
    assert res_req.rows[1].name == "Công ty TNHH Du Lịch Sao Mai"
    assert res_req.rows[1].row_date == dt.date(2026, 7, 15)
    assert res_req.rows[2].group_id == "PYC2026002"


@pytest.mark.unit
def test_edge_cases_s001_s005_merged_money_never_duplicated_and_s008() -> None:
    """Verify S001, S005 (#REF!/#DIV/0!), merged money non-duplication, P010, and S008."""
    profile = SourceProfile(
        name="edge_monthly",
        role=SourceRole.MONTHLY_SHEET,
        header_detect=HeaderDetectConfig(scan_rows=10, min_match=3),
        columns={
            "booking_code": ColumnSpec(synonyms=("mã đặt chỗ",), required=True),
            "flight_date": ColumnSpec(synonyms=("ngày bay",), type=ColumnType.DATE),
            "customer": ColumnSpec(synonyms=("tên khách",)),
            "amount": ColumnSpec(synonyms=("giá vé",), required=True, type=ColumnType.MONEY),
            "quantity": ColumnSpec(synonyms=("số lượng",), type=ColumnType.INT),
        },
        row_rules=RowRulesConfig(group_by="invoice_block"),
    )
    res = load_source(EXCEL_FIXTURES_DIR / "06_edge_cases_defects.xlsx", profile)
    assert res.header_row == 2
    assert len(res.rows) == 5

    # Row 1 (D4): uncalculated formula -> amount MUST be None (never 0!), S001 with cell D4
    assert res.rows[0].amount is None
    assert res.rows[0].row_date == dt.date(2026, 4, 3)
    s001 = [f for f in res.findings if f.code == "S001_UNCALCULATED_FORMULA"]
    assert len(s001) == 1
    assert s001[0].evidence["cell"] == "D4"

    # Row 2 (D5): #REF! -> amount is None, Excel serial 46218 -> 2026-07-15
    assert res.rows[1].amount is None
    assert res.rows[1].row_date == dt.date(2026, 7, 15)

    # Row 3 & Row 4 (merged D6:D7): top has 1500000, bottom stays None (never duplicated)
    assert res.rows[2].amount == Decimal("1500000")
    assert res.rows[3].amount is None

    # S005 errors for D5 (#REF!) and D9 (#DIV/0!)
    s005 = {
        f.evidence["cell"]: f.evidence["error_code"]
        for f in res.findings
        if f.code == "S005_EXCEL_FORMULA_ERROR"
    }
    assert s005 == {"D5": "#REF!", "D9": "#DIV/0!"}

    # S008 block total mismatch (1,500,000 vs 9,999,999)
    assert any(f.code == "S008_BLOCK_TOTAL_MISMATCH" for f in res.findings)
    assert any(f.code == "P010_AMBIGUOUS_DATE" for f in res.findings)
    # Row 4 merged empty amount -> explicit S004 missing data
    assert any(
        f.code == "S004_MISSING_DATA_EXPLICIT" and f.evidence.get("cell") == "D7"
        for f in res.findings
    )


@pytest.mark.unit
def test_mst_9_digit_leading_zero_and_cccd_recovery_and_strict_dates(tmp_path: Path) -> None:
    """9-digit Excel-truncated MSTs and 10/11-digit CCCDs restore leading zeros with S006."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["MST", "CCCD", "Số hóa đơn", "Ngày hóa đơn", "Số tiền"])
    # 9-digit MST missing leading 0 (make_synthetic_mst with prefix 09 -> drop leading 0)
    mst_with_0 = make_synthetic_mst("1234", prefix="09")
    truncated_mst = int(mst_with_0)  # 9 digits!
    ws.append([truncated_mst, 1095000123, "123.0", "03/04/2026", 1500000])
    # 1904 epoch test
    wb.epoch = openpyxl.utils.datetime.CALENDAR_MAC_1904
    ws.append([mst_with_0, "001095000123", "0000456", 10, 250000])

    xlsx_path = tmp_path / "mst_cccd.xlsx"
    wb.save(xlsx_path)
    wb.close()

    profile = SourceProfile(
        name="id_test",
        role=SourceRole.STANDARD_TABLE,
        columns={
            "tax_code": ColumnSpec(synonyms=("mst",), required=True),
            "cccd": ColumnSpec(synonyms=("cccd",)),
            "invoice_no": ColumnSpec(synonyms=("số hóa đơn",), required=True),
            "invoice_date": ColumnSpec(synonyms=("ngày hóa đơn",), type=ColumnType.DATE),
            "amount": ColumnSpec(synonyms=("số tiền",), required=True, type=ColumnType.MONEY),
        },
        row_rules=RowRulesConfig(group_by="none"),
        strict_date_format=True,  # suppresses P010
    )
    res = load_source(xlsx_path, profile)
    assert len(res.rows) == 2
    assert res.rows[0].keys["tax_code"] == mst_with_0
    assert res.rows[0].raw["tax_code"] == str(truncated_mst)
    assert res.rows[0].keys["cccd"] == "001095000123"
    assert res.rows[0].keys["invoice_no"] == "123"
    assert res.rows[0].raw["invoice_no"] == "123.0"
    assert res.rows[1].row_date == dt.date(1904, 1, 11)
    assert not any(f.code == "P010_AMBIGUOUS_DATE" for f in res.findings)
    assert sum(1 for f in res.findings if f.code == "S006_NUMERIC_ID_COERCED") >= 3


@pytest.mark.unit
def test_csv_utf16_tab_and_xlsm_and_binary_real_boundary(tmp_path: Path) -> None:
    """Supports UTF-16 CSV with tab delimiter, .xlsm, and exact Decimal conversion."""
    csv_path = tmp_path / "tab_utf16.csv"
    csv_text = "Mã đặt chỗ\tNgày bay\tGiá vé\nPNR001\t15/07/2026\t1,234,567.50\n"
    csv_path.write_bytes(csv_text.encode("utf-16"))

    profile = SourceProfile(
        name="csv_en",
        columns={
            "booking_code": ColumnSpec(synonyms=("mã đặt chỗ",), required=True),
            "flight_date": ColumnSpec(synonyms=("ngày bay",), type=ColumnType.DATE),
            "amount": ColumnSpec(synonyms=("giá vé",), required=True, type=ColumnType.MONEY),
        },
        row_rules=RowRulesConfig(group_by="none"),
        number_locale="en",
    )
    res_csv = load_source(csv_path, profile)
    assert len(res_csv.rows) == 1
    assert res_csv.rows[0].amount == Decimal("1234567.50")

    # BOM-less UTF-16LE CSV triggers P007
    csv_bomless = tmp_path / "bomless_utf16.csv"
    csv_bomless.write_bytes(csv_text.encode("utf-16-le"))
    res_bomless = load_source(csv_bomless, profile)
    assert len(res_bomless.rows) == 1
    assert any(f.code == "P007_ENCODING_GUESSED" for f in res_bomless.findings)

    # .xlsm workbook containing fractional numeric cell
    xlsm_path = tmp_path / "macro_book.xlsm"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Mã đặt chỗ", "Ngày bay", "Giá vé"])
    ws.append(["PNR999", dt.datetime(2026, 8, 1, 10, 30), Decimal("987654.25")])
    wb.save(xlsm_path)
    wb.close()

    res_xlsm = load_source(xlsm_path, profile)
    assert len(res_xlsm.rows) == 1
    assert res_xlsm.rows[0].amount == Decimal("987654.25")
    assert res_xlsm.rows[0].row_date == dt.date(2026, 8, 1)


@pytest.mark.unit
def test_xls_graceful_fallback_and_calamine_mock_and_fail_soft_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing calamine -> S007; corrupt xls -> P009; mocked calamine parses rows."""
    xls_path = tmp_path / "legacy.xls"
    xls_path.write_bytes(b"not a real BIFF8 xls")

    # Corrupt .xls with real python_calamine installed -> fail-soft P009_FILE_READ_ERROR
    wb_corrupt = read_spreadsheet(xls_path)
    assert wb_corrupt.file_format == "xls"
    assert any(f.code == "P009_FILE_READ_ERROR" for f in wb_corrupt.findings)

    # Simulate python_calamine missing -> graceful S007_UNSUPPORTED_FORMAT
    monkeypatch.setattr("vn_invoice_mcp.recon.sources._load_calamine_module", lambda: None)
    wb_missing_dep = read_spreadsheet(xls_path)
    assert any(f.code == "S007_UNSUPPORTED_FORMAT" for f in wb_missing_dep.findings)

    # Mock CalamineWorkbook to exercise full _read_xls happy path
    class _FakeSheet:
        merged_cell_ranges: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = (
            ((1, 0), (2, 0)),
        )

        def to_python(self, *, skip_empty_area: bool = True) -> list[list[object]]:
            assert skip_empty_area is False
            return [
                ["Mã đặt chỗ", "Ngày bay", "Giá vé"],
                ["XLS001", "15/07/2026", 1200000],
                [None, "16/07/2026", "#N/A"],
            ]

    class _FakeWorkbook:
        sheet_names: tuple[str, ...] = ("Main",)
        workbook_properties = type("Props", (), {"date1904": False})()

        def get_sheet_by_name(self, name: str) -> _FakeSheet:
            return _FakeSheet()

        def close(self) -> None:
            return None

    class _FakeCalamineModule:
        class CalamineWorkbook:
            @staticmethod
            def from_path(path: str) -> _FakeWorkbook:
                return _FakeWorkbook()

    monkeypatch.setattr(
        "vn_invoice_mcp.recon.sources._load_calamine_module",
        lambda: _FakeCalamineModule,
    )
    xls_profile = SourceProfile(
        name="xls_test",
        columns={
            "booking_code": ColumnSpec(synonyms=("mã đặt chỗ",), required=True),
            "flight_date": ColumnSpec(synonyms=("ngày bay",), type=ColumnType.DATE),
            "amount": ColumnSpec(synonyms=("giá vé",), required=True, type=ColumnType.MONEY),
        },
        row_rules=RowRulesConfig(group_by="none"),
    )
    res_xls = load_source(xls_path, xls_profile)
    assert len(res_xls.rows) == 2
    assert res_xls.rows[0].keys["booking_code"] == "XLS001"
    assert res_xls.rows[1].keys["booking_code"] == "XLS001"  # merged fill-down on ID col
    assert any(f.code == "S005_EXCEL_FORMULA_ERROR" for f in res_xls.findings)

    # Unsupported extension, missing file, bad sheet index, corrupt xlsx, deterministic repeat
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("hello", encoding="utf-8")
    assert any(f.code == "S007_UNSUPPORTED_FORMAT" for f in read_spreadsheet(txt_file).findings)
    assert any(
        f.code == "P009_FILE_READ_ERROR" for f in read_spreadsheet(tmp_path / "none.xlsx").findings
    )

    bad_xlsx = tmp_path / "corrupt.xlsx"
    with zipfile.ZipFile(io.BytesIO(), "w") as _:
        pass
    bad_xlsx.write_bytes(b"corrupt-zip")
    assert any(f.code == "P009_FILE_READ_ERROR" for f in read_spreadsheet(bad_xlsx).findings)

    bad_sheet_profile = xls_profile.model_copy(update={"sheet": "MissingSheet"})
    res_bad_sheet = load_source(
        EXCEL_FIXTURES_DIR / "01_monthly_sheet_clean.xlsx", bad_sheet_profile
    )
    assert any(f.code == "P009_FILE_READ_ERROR" for f in res_bad_sheet.findings)

    bad_idx_profile = xls_profile.model_copy(update={"sheet": 99})
    res_bad_idx = load_source(EXCEL_FIXTURES_DIR / "01_monthly_sheet_clean.xlsx", bad_idx_profile)
    assert any(f.code == "P009_FILE_READ_ERROR" for f in res_bad_idx.findings)

    # Determinism check
    monthly_prof = load_profile(PROFILES_DIR / "example_monthly_sheet.yaml")
    run1 = load_source(EXCEL_FIXTURES_DIR / "01_monthly_sheet_clean.xlsx", monthly_prof)
    run2 = load_source(EXCEL_FIXTURES_DIR / "01_monthly_sheet_clean.xlsx", monthly_prof)
    assert run1 == run2


@pytest.mark.unit
def test_sources_error_branches_array_formula_eof_block_and_oversized(tmp_path: Path) -> None:
    """Cover S003, empty data S004, P005/P006, ArrayFormula, EOF block, and max_bytes."""
    # Oversized rejection on xlsx and csv
    csv_small = tmp_path / "small.csv"
    csv_small.write_text("Mã đặt chỗ,Giá vé\nPNR1,100000\n", encoding="utf-8")
    assert any(
        f.code == "P009_FILE_READ_ERROR" for f in read_spreadsheet(csv_small, max_bytes=5).findings
    )

    # Comma-delimited CSV with #VALUE! and blank data after header
    csv_err = tmp_path / "comma_err.csv"
    csv_err.write_text(
        "Mã đặt chỗ,Ngày bay,Số lượng,Giá vé\n"
        "PNR1,invalid-date,1.5,abc\n"
        "PNR2,15/07/2026,1,#VALUE!\n",
        encoding="utf-8",
    )
    prof = SourceProfile(
        name="strict_req",
        columns={
            "booking_code": ColumnSpec(synonyms=("mã đặt chỗ",), required=True),
            "flight_date": ColumnSpec(synonyms=("ngày bay",), type=ColumnType.DATE),
            "quantity": ColumnSpec(synonyms=("số lượng",), type=ColumnType.INT),
            "amount": ColumnSpec(synonyms=("giá vé",), required=True, type=ColumnType.MONEY),
            "missing_req": ColumnSpec(synonyms=("cột bắt buộc thiếu",), required=True),
        },
        header_detect=HeaderDetectConfig(scan_rows=5, min_match=2),
        row_rules=RowRulesConfig(group_by="invoice_block", fill_merged_group_columns_only=False),
    )
    res_err = load_source(csv_err, prof)
    codes = {f.code for f in res_err.findings}
    assert "S003_MISSING_REQUIRED_COLUMN" in codes
    assert "P006_INVALID_DATE" in codes
    assert "P005_AMBIGUOUS_NUMBER" in codes
    assert "S005_EXCEL_FORMULA_ERROR" in codes
    # Invoice block without trailing TỔNG CỘNG still finalizes at EOF
    assert len(res_err.blocks) == 1
    assert res_err.blocks[0].declared_total is None

    # Header-only workbook -> S004 no data rows extracted
    hdr_only = tmp_path / "header_only.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Mã đặt chỗ", "Giá vé"])
    wb.save(hdr_only)
    wb.close()
    res_empty = load_source(
        hdr_only,
        prof.model_copy(
            update={
                "columns": {
                    "booking_code": ColumnSpec(synonyms=("mã đặt chỗ",), required=True),
                    "amount": ColumnSpec(
                        synonyms=("giá vé",), required=True, type=ColumnType.MONEY
                    ),
                }
            }
        ),
    )
    assert any(f.code == "S004_MISSING_DATA_EXPLICIT" for f in res_empty.findings)

    # ArrayFormula uncalculated -> S001 + boolean cell in date/money -> P006/P005
    arr_xlsx = tmp_path / "array_formula.xlsx"
    wb_arr = openpyxl.Workbook()
    ws_arr = wb_arr.active
    assert ws_arr is not None
    ws_arr.append(["Mã đặt chỗ", "Ngày bay", "Giá vé"])
    ws_arr.append(
        [
            "ARR1",
            True,
            openpyxl.worksheet.formula.ArrayFormula("C2:C2", "=SUM(1,2)"),
        ]
    )
    wb_arr.save(arr_xlsx)
    wb_arr.close()
    res_arr = load_source(
        arr_xlsx,
        SourceProfile(
            name="arr",
            columns={
                "booking_code": ColumnSpec(synonyms=("mã đặt chỗ",), required=True),
                "flight_date": ColumnSpec(synonyms=("ngày bay",), type=ColumnType.DATE),
                "amount": ColumnSpec(synonyms=("giá vé",), required=True, type=ColumnType.MONEY),
            },
            row_rules=RowRulesConfig(group_by="none"),
        ),
    )
    arr_codes = {f.code for f in res_arr.findings}
    assert "S001_UNCALCULATED_FORMULA" in arr_codes
    assert "P006_INVALID_DATE" in arr_codes
    assert res_arr.rows[0].amount is None


@pytest.mark.unit
def test_boundary_decimal_id_and_csv_decode_edge_cases(tmp_path: Path) -> None:
    """Exercise Decimal boundary, ID coercion variants, boolean/NaN errors, and bad CSV bytes."""
    from fractions import Fraction

    from vn_invoice_mcp.recon.sources import (
        _cell_to_decimal,
        _coerce_identifier_cell,
        _decode_csv_bytes,
    )

    assert _cell_to_decimal(None, locale_hint="vi", source_ref="A1") == (None, ())
    val_bool, f_bool = _cell_to_decimal(True, locale_hint="vi", source_ref="A1")
    assert val_bool is None and f_bool[0].code == "P005_AMBIGUOUS_NUMBER"

    val_nan, f_nan = _cell_to_decimal(Decimal("NaN"), locale_hint="vi", source_ref="A2")
    assert val_nan is None and f_nan[0].code == "P005_AMBIGUOUS_NUMBER"

    val_int, _ = _cell_to_decimal(42, locale_hint="vi", source_ref="A3")
    assert val_int == Decimal("42")

    val_real, _ = _cell_to_decimal(float("125.0"), locale_hint="vi", source_ref="A4")
    assert val_real == Decimal("125")

    val_inf, f_inf = _cell_to_decimal(float("inf"), locale_hint="vi", source_ref="A5")
    assert val_inf is None and f_inf[0].code == "P005_AMBIGUOUS_NUMBER"

    val_frac, f_frac = _cell_to_decimal(Fraction(1, 2), locale_hint="vi", source_ref="A6")
    assert val_frac is None and f_frac[0].code == "P005_AMBIGUOUS_NUMBER"

    val_obj, f_obj = _cell_to_decimal(object(), locale_hint="vi", source_ref="A7")
    assert val_obj is None and f_obj[0].code == "P005_AMBIGUOUS_NUMBER"

    # ID coercion across bool, Decimal(.0 and fractional), binary real
    assert _coerce_identifier_cell("invoice_no", True, "B1")[1] == "True"
    raw_d, norm_d, f_d = _coerce_identifier_cell("invoice_no", Decimal("123.0"), "B2")
    assert raw_d == "123.0" and norm_d == "123" and f_d[0].code == "S006_NUMERIC_ID_COERCED"
    assert _coerce_identifier_cell("invoice_no", Decimal("12.34"), "B3")[1] == "1234"
    assert _coerce_identifier_cell("invoice_no", float("789.0"), "B4")[1] == "789"

    # Empty CSV and invalid cp1258 bytes (0x81 is unassigned in cp1258)
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("\n\n", encoding="utf-8")
    wb_empty = read_spreadsheet(empty_csv)
    assert wb_empty.sheets[0].rows == ()

    text_err, enc_err, f_decode = _decode_csv_bytes(b"\x81\x8d\x8f", "bad.csv")
    assert text_err is None and enc_err is None
    assert f_decode is not None and f_decode.code == "P009_FILE_READ_ERROR"
