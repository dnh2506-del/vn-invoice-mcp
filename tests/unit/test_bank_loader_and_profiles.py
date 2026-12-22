"""Unit tests for 5 bank YAML profiles, `parse_bank_amount`, and magic-byte loader."""

from __future__ import annotations

import importlib.resources
import numbers
import os
import unicodedata
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.bank import (
    BUILTIN_BANK_CODES,
    BUILTIN_BANK_PROFILE_FILENAMES,
    BankDirection,
    iter_builtin_bank_profile_yaml_texts,
    load_all_builtin_bank_profiles,
    load_bank_profile,
    load_bank_profile_from_yaml,
    load_bank_statement,
    parse_bank_amount,
)
from vn_invoice_mcp.core.errors import ConfigurationError


def _encode_cp1258(text: str) -> bytes:
    """Encode Vietnamese text to Windows-1258 (precomposed vowels + combining tone marks)."""
    tone_marks = {"\u0300", "\u0301", "\u0303", "\u0309", "\u0323"}
    out: list[str] = []
    for ch in text:
        nfd = unicodedata.normalize("NFD", ch)
        base_chars = [c for c in nfd if c not in tone_marks]
        tones = [c for c in nfd if c in tone_marks]
        out.append(unicodedata.normalize("NFC", "".join(base_chars)))
        out.extend(tones)
    return "".join(out).encode("cp1258")


class _FakeReal:
    """Minimal numeric object mimicking non-Decimal/non-int openpyxl Real without writing float."""

    def __init__(self, text: str) -> None:
        self._text = text

    def __str__(self) -> str:
        return self._text


@pytest.mark.unit
def test_builtin_bank_profiles_load_cwd_independent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All 5 built-in bank YAML profiles load cleanly independent of CWD and wheel layout."""
    orig_cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        items = iter_builtin_bank_profile_yaml_texts()
        assert {name for name, _ in items} == set(BUILTIN_BANK_PROFILE_FILENAMES)
        profiles = load_all_builtin_bank_profiles()
        assert set(profiles.keys()) == set(BUILTIN_BANK_CODES)
        for code in BUILTIN_BANK_CODES:
            prof = load_bank_profile(code.upper())
            assert prof.bank_code.lower() == code
            assert prof.verification_status == "PENDING_REAL_SAMPLE"
            assert prof.column_aliases.debit
            assert prof.column_aliases.credit
            assert prof.column_aliases.amount
            assert prof.column_aliases.dc_indicator
    finally:
        os.chdir(orig_cwd)

    # Simulate packaged wheel resources/profiles/bank/*.yaml
    fake_pkg = tmp_path / "fake_pkg"
    bank_dir = fake_pkg / "profiles" / "bank"
    bank_dir.mkdir(parents=True)
    (bank_dir / "vcb.yaml").write_text(
        "bank_code: VCB\nbank_name: VCB Packaged\ncolumn_aliases:\n  date: ['ngay']\n",
        encoding="utf-8",
    )
    (bank_dir / "ignore.txt").write_text("ignored", encoding="utf-8")
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: fake_pkg)
    packaged = iter_builtin_bank_profile_yaml_texts()
    assert [name for name, _ in packaged] == ["vcb.yaml"]

    # Empty packaged dir falls back to repo profiles/bank/
    empty_pkg = tmp_path / "empty_pkg"
    (empty_pkg / "profiles" / "bank").mkdir(parents=True)
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: empty_pkg)
    assert len(iter_builtin_bank_profile_yaml_texts()) == 5

    # Explicit YAML path + error branches
    custom_yaml = tmp_path / "custom.yaml"
    custom_yaml.write_text(
        "bank_code: CUSTOM\nbank_name: Custom Bank\ncolumn_aliases:\n  date: ['date']\n",
        encoding="utf-8",
    )
    assert load_bank_profile(custom_yaml).bank_code == "CUSTOM"

    with pytest.raises(ConfigurationError):
        load_bank_profile(tmp_path / "missing.yaml")
    with pytest.raises(ConfigurationError):
        load_bank_profile_from_yaml("bank_code: [broken")
    with pytest.raises(ConfigurationError):
        load_bank_profile_from_yaml("- not-a-dict\n")
    with pytest.raises(ConfigurationError):
        load_bank_profile_from_yaml("bank_code: X\n")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, Decimal("0")),
        (500000, Decimal("500000")),
        (-250000, Decimal("-250000")),
        (Decimal("123456.78"), Decimal("123456.78")),
        (Decimal("-0.0"), Decimal("0")),
        ("1,500,000.00", Decimal("1500000.00")),
        ("1.500.000,00", Decimal("1500000.00")),
        ("1.500.000", Decimal("1500000")),
        ("500.000", Decimal("500000")),
        ("500,000", Decimal("500000")),
        ("1500000.00", Decimal("1500000.00")),
        ("1500000,5", Decimal("1500000.5")),
        ("(500,000)", Decimal("-500000")),
        ("(1.250.000 VNĐ)", Decimal("-1250000")),
        ("-500,000 VND", Decimal("-500000")),
        ("+250.000 đ", Decimal("250000")),
        ("300.000 Đ", Decimal("300000")),
        ("1 500 000", Decimal("1500000")),
        ("\u2212100.000", Decimal("-100000")),
        ("0.50", Decimal("0.50")),
        ("0", Decimal("0")),
        ("-0", Decimal("0")),
    ],
)
def test_parse_bank_amount_valid_cases(raw: object, expected: Decimal) -> None:
    """`parse_bank_amount` handles Vietnamese/English/accounting formats strictly as Decimal."""
    assert parse_bank_amount(raw) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad",
    [
        None,
        True,
        False,
        "",
        "   ",
        "VND",
        "abc",
        "1.5000",
        "1,5000",
        "0.500",
        "1234.567",
        "1.23.456",
        "1,234.56.78",
        "1,23.456.00",
        "1,2a.00",
        "1..500",
        "(-500)",
        "(500)-",
        "12 34",
        Decimal("NaN"),
        Decimal("Infinity"),
        object(),
    ],
)
def test_parse_bank_amount_rejects_invalid_and_ambiguous(bad: object) -> None:
    """`parse_bank_amount` refuses booleans, non-finite values, and ambiguous formats."""
    with pytest.raises(ValueError):
        parse_bank_amount(bad)


@pytest.mark.unit
def test_parse_bank_amount_numbers_real_boundary() -> None:
    """Binary numeric values from openpyxl are converted through Decimal(str(raw))."""
    numbers.Real.register(_FakeReal)
    assert parse_bank_amount(_FakeReal("125000.0")) == Decimal("125000")
    assert parse_bank_amount(_FakeReal("125000.50")) == Decimal("125000.50")
    assert parse_bank_amount(_FakeReal("0.0")) == Decimal("0")
    with pytest.raises(ValueError):
        parse_bank_amount(_FakeReal("NaN"))
    with pytest.raises(ValueError):
        parse_bank_amount(_FakeReal("not-a-number"))


@pytest.mark.unit
def test_load_xlsx_header_row_15_merged_footer_and_numeric_ref_warning(tmp_path: Path) -> None:
    """XLSX loader detects header at row 15, skips merged/opening/footer, warns numeric STK."""
    path = tmp_path / "vcb_statement.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "SaoKe"

    ws.merge_cells("A1:G1")
    ws["A1"] = "SAO KÊ NGÂN HÀNG VIETCOMBANK"
    ws["A2"] = "STK: 99001234567890"
    ws.merge_cells("A14:G14")
    ws["A14"] = "Chi tiết phát sinh giao dịch"

    headers = [
        "Ngày giao dịch",
        "Số CT",
        "Phát sinh nợ",
        "Phát sinh có",
        "Số dư",
        "Nội dung chi tiết",
        "Tài khoản đối ứng",
    ]
    for c_idx, h in enumerate(headers, start=1):
        ws.cell(row=15, column=c_idx, value=h)

    # Opening balance row (must be skipped)
    ws.cell(row=16, column=1, value="01/03/2026")
    ws.cell(row=16, column=5, value=10000000)
    ws.cell(row=16, column=6, value="Số dư đầu kỳ")

    # Row 17: Debit with string account preserving leading zero + dash in credit
    ws.cell(row=17, column=1, value=date(2026, 3, 2))
    ws.cell(row=17, column=2, value="FT26061001")
    ws.cell(row=17, column=3, value="1.500.000")
    ws.cell(row=17, column=4, value="-")
    ws.cell(row=17, column=5, value=8500000)
    ws.cell(row=17, column=6, value="TT HD 000123 CONG TY MAU")
    c_acct_str = ws.cell(row=17, column=7, value="009912345678")
    c_acct_str.number_format = "@"

    # Row 18: Credit with numeric tx_ref & numeric account -> triggers B007 warning twice
    ws.cell(row=18, column=1, value="03/03/2026")
    ws.cell(row=18, column=2, value=12345)
    ws.cell(row=18, column=3, value="")
    ws.cell(row=18, column=4, value=2200000)
    ws.cell(row=18, column=5, value=10700000)
    ws.cell(row=18, column=6, value="Thu tiền bán hàng")
    ws.cell(row=18, column=7, value=9900112233)

    # Row 19: Merged banner row inside table (skipped)
    ws.merge_cells("A19:G19")
    ws.cell(row=19, column=1, value="Chuyển tiếp trang")

    # Row 20: Footer summary (must stop reading)
    ws.cell(row=20, column=1, value="Tổng cộng")
    ws.cell(row=20, column=3, value=1500000)
    ws.cell(row=20, column=4, value=2200000)

    # Row 21: After footer (must never be read)
    ws.cell(row=21, column=1, value="05/03/2026")
    ws.cell(row=21, column=3, value=999999)
    ws.cell(row=21, column=6, value="SHOULD NOT APPEAR")

    wb.save(path)
    wb.close()

    stmt = load_bank_statement(path)
    assert stmt.file_format == "xlsx"
    assert stmt.bank_code == "VCB"
    assert stmt.header_row == 15
    assert stmt.account_number == "99001234567890"
    assert len(stmt.transactions) == 2
    assert stmt.total_debit == Decimal("1500000")
    assert stmt.total_credit == Decimal("2200000")

    tx1, tx2 = stmt.transactions
    assert tx1.direction == BankDirection.DEBIT
    assert tx1.signed_amount == Decimal("-1500000")
    assert tx1.counterparty_account == "009912345678"
    assert tx2.direction == BankDirection.CREDIT
    assert tx2.signed_amount == Decimal("2200000")
    assert tx2.tx_ref == "12345"

    b007_fields = {
        f.evidence.get("field")
        for f in stmt.findings
        if f.code == "B007_NUMERIC_REF_PRECISION_WARNING"
    }
    assert b007_fields == {"tx_ref", "counterparty_account"}


@pytest.mark.unit
def test_load_single_column_model_dr_cr_and_signs(tmp_path: Path) -> None:
    """Single-column model maps DR/Nợ/negative -> DEBIT and CR/Có/positive -> CREDIT."""
    csv_path = tmp_path / "tcb_single.csv"
    lines = [
        "Ngân hàng Techcombank",
        "Ngày giao dịch;Số bút toán;Số tiền;D/C;Diễn giải",
        "01/03/2026;FT001;500,000;DR;Chi tien van chuyen",
        "02/03/2026;FT002;1,200,000;CR;Thu khach hang",
        "03/03/2026;FT003;300,000;Nợ;Phi quan ly",
        "04/03/2026;FT004;450,000;Có;Hoan tien",
        "05/03/2026;FT005;-200,000;;Dieu chinh giam",
        "06/03/2026;FT006;100,000;;Dieu chinh tang",
        "07/03/2026;FT007;0;;Khong phat sinh",
        "Số dư cuối kỳ;1,000,000;;;",
    ]
    csv_path.write_text("\n".join(lines), encoding="utf-8-sig")

    stmt = load_bank_statement(csv_path, bank="tcb")
    assert stmt.file_format == "csv"
    assert stmt.csv_delimiter == ";"
    assert stmt.bank_code == "TCB"
    assert [t.direction for t in stmt.transactions] == [
        BankDirection.DEBIT,
        BankDirection.CREDIT,
        BankDirection.DEBIT,
        BankDirection.CREDIT,
        BankDirection.DEBIT,
        BankDirection.CREDIT,
    ]
    assert stmt.total_debit == Decimal("1000000")
    assert stmt.total_credit == Decimal("1750000")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("encoding", "delimiter", "expect_fallback"),
    [
        ("utf-16", "\t", False),
        ("utf-8-sig", ",", False),
        ("cp1258", ";", True),
    ],
)
def test_load_csv_encodings_and_delimiters(
    tmp_path: Path,
    encoding: str,
    delimiter: str,
    expect_fallback: bool,
) -> None:
    """CSV loader handles utf-16/utf-8-sig/cp1258 with NFC normalization & delimiter sniffing."""
    csv_path = tmp_path / f"stmt_{encoding}.csv"
    header = delimiter.join(["Ngày giao dịch", "Phát sinh nợ", "Phát sinh có", "Nội dung"])
    row = delimiter.join(["10/03/2026", "500000", "", "Thanh toán đơn hàng đợt 1"])
    raw_text = f"{header}\n{row}\n"
    encoded = _encode_cp1258(raw_text) if encoding == "cp1258" else raw_text.encode(encoding)
    csv_path.write_bytes(encoded)

    stmt = load_bank_statement(csv_path)
    assert stmt.file_format == "csv"
    assert stmt.csv_delimiter == delimiter
    assert stmt.encoding_used == encoding
    assert len(stmt.transactions) == 1
    assert stmt.transactions[0].memo == unicodedata.normalize("NFC", "Thanh toán đơn hàng đợt 1")
    has_b008 = any(f.code == "B008_ENCODING_FALLBACK" for f in stmt.findings)
    assert has_b008 is expect_fallback


@pytest.mark.unit
def test_load_html_xls_vietnamese_no_meta_charset(tmp_path: Path) -> None:
    """HTML disguised as .xls parses Vietnamese diacritics without `<meta charset>`."""
    # Variant 1: bare <table> fragment (wrapped in <div> internally) with colspan banner
    frag_path = tmp_path / "mb_export.xls"
    html_frag = (
        "<table>"
        "<tr><td colspan='4'>Sao kê MB Bank - Đồng bộ đơn vị</td></tr>"
        "<tr><th>Ngày giao dịch</th><th>Tiền ra</th><th>Tiền vào</th><th>Nội dung</th></tr>"
        "<tr><td>12/03/2026</td><td>750.000</td><td></td><td>Đặt cọc HĐ 00045</td></tr>"
        "<tr><td>Tổng cộng</td><td>750.000</td><td>0</td><td></td></tr>"
        "</table>"
    )
    frag_path.write_bytes(html_frag.encode("utf-8"))
    stmt1 = load_bank_statement(frag_path)
    assert stmt1.file_format == "html_xls"
    assert stmt1.bank_code == "MB"
    assert len(stmt1.transactions) == 1
    assert stmt1.transactions[0].memo == "Đặt cọc HĐ 00045"
    assert stmt1.transactions[0].amount == Decimal("750000")

    # Variant 2: full <html> document with nested layout table
    full_path = tmp_path / "bidv_export.xls"
    html_full = (
        "<html><body><table><tr><td>"
        "<table><tr><th>Ngày giao dịch</th><th>Phát sinh nợ</th><th>Phát sinh có</th>"
        "<th>Mô tả giao dịch</th></tr>"
        "<tr><td>13/03/2026</td><td></td><td>1.250.000</td><td>Chuyển khoản đợt 2</td></tr>"
        "</table></td></tr></table></body></html>"
    )
    full_path.write_bytes(_encode_cp1258(html_full))
    stmt2 = load_bank_statement(full_path)
    assert stmt2.file_format == "html_xls"
    assert stmt2.bank_code == "BIDV"
    assert len(stmt2.transactions) == 1
    assert stmt2.transactions[0].memo == unicodedata.normalize("NFC", "Chuyển khoản đợt 2")
    assert any(f.code == "B008_ENCODING_FALLBACK" for f in stmt2.findings)


@pytest.mark.unit
def test_load_legacy_ole2_xls_returns_b001(tmp_path: Path) -> None:
    """Magic D0 CF 11 E0 returns B001 mentioning legacy .xls AND password-protected .xlsx."""
    ole_path = tmp_path / "legacy_or_encrypted.xls"
    ole_path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)

    stmt = load_bank_statement(ole_path)
    assert stmt.file_format == "legacy_xls"
    assert len(stmt.findings) == 1
    finding = stmt.findings[0]
    assert finding.code == "B001_LEGACY_XLS_UNSUPPORTED"
    assert ".xls" in finding.message_vi
    assert ".xlsx" in finding.message_vi
    assert "mật khẩu" in finding.message_vi.lower()
    assert "Save As" in finding.fix_hint_vi


@pytest.mark.unit
def test_load_bank_statement_fail_soft_error_branches(tmp_path: Path) -> None:
    """Fail-soft handling for missing/empty/corrupt/undecodable/invalid-row cases."""
    # Missing file
    assert (
        load_bank_statement(tmp_path / "nope.xlsx").findings[0].code == "B003_EMPTY_OR_CORRUPT_FILE"
    )

    # Empty file
    empty_file = tmp_path / "empty.csv"
    empty_file.write_bytes(b"")
    assert load_bank_statement(empty_file).findings[0].code == "B003_EMPTY_OR_CORRUPT_FILE"

    # Whitespace-only decoded text
    ws_file = tmp_path / "ws.csv"
    ws_file.write_text("   \n  ", encoding="utf-8")
    assert any(
        f.code == "B003_EMPTY_OR_CORRUPT_FILE" for f in load_bank_statement(ws_file).findings
    )

    # Corrupt ZIP/XLSX
    bad_xlsx = tmp_path / "bad.xlsx"
    bad_xlsx.write_bytes(b"PK\x03\x04corrupt")
    assert load_bank_statement(bad_xlsx).findings[0].code == "B003_EMPTY_OR_CORRUPT_FILE"

    # Empty worksheet XLSX
    empty_xlsx = tmp_path / "empty_ws.xlsx"
    wb = openpyxl.Workbook()
    wb.save(empty_xlsx)
    wb.close()
    assert load_bank_statement(empty_xlsx).findings[0].code == "B003_EMPTY_OR_CORRUPT_FILE"

    # Undecodable UTF-16 BOM
    bad_utf16 = tmp_path / "bad_u16.csv"
    bad_utf16.write_bytes(b"\xff\xfe\x00")
    assert load_bank_statement(bad_utf16).findings[0].code == "B002_DECODE_FAILED"

    # Header not found
    no_hdr = tmp_path / "no_hdr.csv"
    no_hdr.write_text("foo,bar,baz\n1,2,3\n", encoding="utf-8")
    assert any(f.code == "B004_HEADER_NOT_FOUND" for f in load_bank_statement(no_hdr).findings)

    # Row-level defects: bad date, ambiguous amount, both debit & credit filled, bad balance
    defects = tmp_path / "defects.csv"
    defects.write_text(
        "\n".join(
            [
                "Ngày giao dịch,Phát sinh nợ,Phát sinh có,Số dư,Nội dung,Ngày hiệu lực",
                "not-a-date,100000,,0,Bad date,",
                "01/03/2026,1.5000,,0,Ambiguous debit,",
                "02/03/2026,100000,200000,0,Both sides,",
                "03/03/2026,0,0,0,Zero both,",
                "04/03/2026,500000,,bad_bal,Valid tx bad balance,04/03/2026",
            ]
        ),
        encoding="utf-8",
    )
    stmt = load_bank_statement(defects, bank="vcb")
    codes = [f.code for f in stmt.findings]
    assert "B006_INVALID_DATE" in codes
    assert codes.count("B005_INVALID_AMOUNT") == 2
    assert len(stmt.transactions) == 1
    assert stmt.transactions[0].balance is None
    assert stmt.transactions[0].value_date == date(2026, 3, 4)

    # Single-column invalid amount + valid counterparty/currency + blank/merged/opening rows
    bad_single = tmp_path / "bad_single.csv"
    bad_single.write_text(
        "Ngày giao dịch,Số tiền,D/C,Diễn giải,Tên đối tác,Loại tiền\n"
        "01/03/2026,1.5000,DR,Bad,,\n"
        "02/03/2026,0,CR,Zero,,\n"
        "03/03/2026,250000,+,Thu khach,Cong ty ABC,VND\n"
        "04/03/2026,100000,-,Chi phi,,USD\n"
        "05/03/2026,50000,UNKNOWN,Fallback sign,,\n"
        ",,,,,\n",
        encoding="utf-8",
    )
    stmt_s = load_bank_statement(bad_single, bank="tcb")
    assert any(f.code == "B005_INVALID_AMOUNT" for f in stmt_s.findings)
    assert len(stmt_s.transactions) == 3
    assert stmt_s.transactions[0].direction == BankDirection.CREDIT
    assert stmt_s.transactions[0].counterparty_name == "Cong ty ABC"
    assert stmt_s.transactions[1].direction == BankDirection.DEBIT
    assert stmt_s.transactions[1].currency == "USD"
    assert stmt_s.transactions[2].direction == BankDirection.CREDIT

    # Oversized file + OSError + cp1258 decode failure + XLSX boolean/non-integral float cell
    big_file = tmp_path / "big.csv"
    big_file.write_text("Ngày giao dịch,Phát sinh nợ,Nội dung\n01/03/2026,1000,X\n", "utf-8")
    assert load_bank_statement(big_file, max_bytes=10).findings[0].code == (
        "B003_EMPTY_OR_CORRUPT_FILE"
    )

    bad_cp = tmp_path / "bad_cp.csv"
    bad_cp.write_bytes(b"\x81\x8d\x8f\x90\x9d")
    assert load_bank_statement(bad_cp).findings[0].code == "B002_DECODE_FAILED"

    # XLSX containing boolean cell, decimal cell, date object, and int tx_ref + extra blank header
    edge_xlsx = tmp_path / "edge.xlsx"
    wb_e = openpyxl.Workbook()
    ws_e = wb_e.active
    assert ws_e is not None
    ws_e.cell(row=1, column=1, value="Ngày giao dịch")
    ws_e.cell(row=1, column=2, value="Phát sinh nợ")
    ws_e.cell(row=1, column=3, value="Nội dung")
    ws_e.cell(row=1, column=4, value=True)
    ws_e.cell(row=1, column=5, value="")
    ws_e.cell(row=2, column=1, value=date(2026, 3, 1))
    ws_e.cell(row=2, column=2, value=Decimal("1234.50"))
    ws_e.cell(row=2, column=3, value="Test decimal")
    ws_e.cell(row=3, column=1, value=46082)
    ws_e.cell(row=3, column=2, value=True)
    ws_e.cell(row=3, column=3, value="Bool amount")
    wb_e.save(edge_xlsx)
    wb_e.close()
    stmt_e = load_bank_statement(edge_xlsx, bank="vcb")
    assert len(stmt_e.transactions) == 1
    assert stmt_e.transactions[0].amount == Decimal("1234.5")
    assert any(f.code == "B005_INVALID_AMOUNT" for f in stmt_e.findings)

    # More parse_bank_amount edge branches
    with pytest.raises(ValueError):
        parse_bank_amount("((100))")
    with pytest.raises(ValueError):
        parse_bank_amount("+(-100)")
    with pytest.raises(ValueError):
        parse_bank_amount("1,2,3.4")
    with pytest.raises(ValueError):
        parse_bank_amount("1.2.345")
    with pytest.raises(ValueError):
        parse_bank_amount("1.2.345,67")
    with pytest.raises(ValueError):
        parse_bank_amount("12a.34")
    with pytest.raises(ValueError):
        parse_bank_amount("123,abc")
    with pytest.raises(ValueError):
        parse_bank_amount("1.2.3.4")
    with pytest.raises(ValueError):
        parse_bank_amount("12.34.")
    with pytest.raises(ValueError):
        parse_bank_amount("(+100)")
    assert parse_bank_amount("1,234,567.89") == Decimal("1234567.89")
    assert parse_bank_amount("1234.56") == Decimal("1234.56")
