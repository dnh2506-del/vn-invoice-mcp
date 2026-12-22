"""Unit tests for C&B models (period cap boundaries), YAML profiles, and loader."""

from __future__ import annotations

import importlib.resources
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from pydantic import ValidationError

from vn_invoice_mcp.cnb.loader import (
    load_batch_payroll,
    load_c12_summary,
    load_d02_roster,
    load_payroll_sheet,
)
from vn_invoice_mcp.cnb.models import (
    DEFAULT_FOREIGNER_RATES,
    DEFAULT_VN_STANDARD_RATES,
    CnBConfig,
    CnBRole,
    EmployeeInsuranceGroup,
    build_cnb_finding,
)
from vn_invoice_mcp.cnb.profiles import (
    BUILTIN_CNB_PROFILE_FILENAMES,
    BUILTIN_CNB_ROLES,
    iter_builtin_cnb_profile_yaml_texts,
    load_all_builtin_cnb_profiles,
    load_cnb_profile,
    load_cnb_profile_from_yaml,
)
from vn_invoice_mcp.core.errors import ConfigurationError


@pytest.mark.unit
def test_cnb_config_cap_boundaries_and_overrides() -> None:
    """Verify exact BHXH/BHTN statutory cap boundaries for 2026-06/07, 2026-12/2027-01, pre-2026."""
    assert DEFAULT_VN_STANDARD_RATES.employer_total == Decimal("0.215")
    assert DEFAULT_VN_STANDARD_RATES.employee_total == Decimal("0.105")
    assert DEFAULT_FOREIGNER_RATES.employer_total == Decimal("0.205")
    assert DEFAULT_FOREIGNER_RATES.employee_total == Decimal("0.095")

    # 2026-06 vs 2026-07 BHXH cap boundary
    c_2026_06 = CnBConfig(period="2026-06", region=1)
    assert c_2026_06.effective_caps() == (Decimal("46800000"), Decimal("106200000"))

    c_2026_07 = CnBConfig(period="2026-07", region=1)
    assert c_2026_07.effective_caps() == (Decimal("50600000"), Decimal("106200000"))

    # 2026-12 (NĐ 293/2025) vs 2027-01 (NĐ 399/2026) BHTN cap boundary across all 4 regions
    expected_2026 = {
        1: Decimal("106200000"),
        2: Decimal("94600000"),
        3: Decimal("82800000"),
        4: Decimal("74000000"),
    }
    expected_2027 = {
        1: Decimal("114000000"),
        2: Decimal("101600000"),
        3: Decimal("89000000"),
        4: Decimal("80800000"),
    }
    for region in (1, 2, 3, 4):
        assert CnBConfig(period="2026-12", region=region).effective_caps() == (
            Decimal("50600000"),
            expected_2026[region],
        )
        assert CnBConfig(period="2027-01", region=region).effective_caps() == (
            Decimal("50600000"),
            expected_2027[region],
        )

    # Pre-2026-01 without explicit overrides -> CNB001 finding, never guess
    pre = CnBConfig(period="2025-12", region=1)
    bhxh_cap, bhtn_cap, findings = pre.resolve_caps()
    assert bhxh_cap is None and bhtn_cap is None
    assert len(findings) == 1
    assert findings[0].code == "CNB001_UNSUPPORTED_PERIOD_CAP"
    with pytest.raises(ConfigurationError, match="CNB001_UNSUPPORTED_PERIOD_CAP"):
        pre.effective_caps()

    # Partial override pre-2026-01 still reports missing cap
    partial = CnBConfig(period="2025-12", region=1, bhxh_cap_vnd=Decimal("46800000"))
    b1, b2, f_part = partial.resolve_caps()
    assert b1 == Decimal("46800000") and b2 is None
    assert f_part[0].evidence["missing"] == "bhtn_cap_vnd"

    # Full override pre-2026-01 succeeds
    override = CnBConfig(
        period="2025-12",
        region=1,
        bhxh_cap_vnd=Decimal("46800000"),
        bhtn_cap_vnd=Decimal("99200000"),
    )
    assert override.effective_caps() == (Decimal("46800000"), Decimal("99200000"))

    # Invalid period format rejected
    with pytest.raises(ValidationError):
        CnBConfig(period="2026-13")

    finding = build_cnb_finding("CNB008_ROW_SKIPPED", source_ref="test.xlsx")
    assert finding.code == "CNB008_ROW_SKIPPED"


@pytest.mark.unit
def test_cnb_profiles_loading_and_packaged_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Built-in C&B profiles load CWD-independently, validate schema, and handle errors."""
    orig_cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        items = iter_builtin_cnb_profile_yaml_texts()
        assert {name for name, _ in items} == set(BUILTIN_CNB_PROFILE_FILENAMES)
        builtins = load_all_builtin_cnb_profiles()
        assert set(builtins.keys()) == set(BUILTIN_CNB_ROLES)
        for prof in builtins.values():
            assert prof.verification_status == "PENDING_REAL_SAMPLE"
        assert load_cnb_profile("c12_ts_summary").layout_mode == "hybrid"
    finally:
        os.chdir(orig_cwd)

    # Custom YAML file path
    custom_yaml = tmp_path / "custom_cnb.yaml"
    custom_yaml.write_text(
        "role: payroll_sheet\nprofile_name: custom\ncolumn_aliases:\n  emp_code: ['id']\n",
        encoding="utf-8",
    )
    assert load_cnb_profile(custom_yaml).profile_name == "custom"

    # Error branches
    with pytest.raises(ConfigurationError):
        load_cnb_profile(tmp_path / "nonexistent.yaml")
    with pytest.raises(ConfigurationError):
        load_cnb_profile_from_yaml("role: [unclosed")
    with pytest.raises(ConfigurationError):
        load_cnb_profile_from_yaml("- list-not-dict")
    with pytest.raises(ConfigurationError):
        load_cnb_profile_from_yaml("role: bad_role\nprofile_name: x\n")

    # Packaged resources branch
    fake_pkg = tmp_path / "fake_pkg"
    cnb_dir = fake_pkg / "profiles" / "cnb"
    cnb_dir.mkdir(parents=True)
    (cnb_dir / "payroll_sheet.yaml").write_text(
        "role: payroll_sheet\nprofile_name: packed\n", encoding="utf-8"
    )
    (cnb_dir / "ignore.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: fake_pkg)
    packed = iter_builtin_cnb_profile_yaml_texts()
    assert [n for n, _ in packed] == ["payroll_sheet.yaml"]

    # Empty packaged dir falls back to repo profiles
    empty_pkg = tmp_path / "empty_pkg"
    (empty_pkg / "profiles" / "cnb").mkdir(parents=True)
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: empty_pkg)
    assert {n for n, _ in iter_builtin_cnb_profile_yaml_texts()} == set(
        BUILTIN_CNB_PROFILE_FILENAMES
    )


@pytest.mark.unit
def test_cnb_loaders_xlsx_csv_numeric_id_and_c12_layouts(tmp_path: Path) -> None:
    """Cover payroll/C12/D02/batch loaders, cp1258/utf-16, OLE2, and numeric ID zfill warnings."""
    # 1. Missing / empty / OLE2 / corrupt files
    missing = load_payroll_sheet(tmp_path / "missing.xlsx")
    assert missing.findings[0].code == "CNB002_EMPTY_OR_CORRUPT_FILE"

    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    assert load_c12_summary(empty).findings[0].code == "CNB002_EMPTY_OR_CORRUPT_FILE"

    ole2 = tmp_path / "legacy.xls"
    ole2.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32)
    res_ole = load_d02_roster(ole2)
    assert res_ole.file_format == "legacy_xls"
    assert res_ole.findings[0].code == "CNB009_LEGACY_XLS_UNSUPPORTED"

    corrupt_xlsx = tmp_path / "corrupt.xlsx"
    corrupt_xlsx.write_bytes(b"PK\x03\x04not-a-valid-zip")
    assert load_batch_payroll(corrupt_xlsx).findings[0].code == "CNB002_EMPTY_OR_CORRUPT_FILE"

    empty_xlsx = tmp_path / "empty.xlsx"
    wb_e = openpyxl.Workbook()
    wb_e.save(empty_xlsx)
    wb_e.close()
    assert load_payroll_sheet(empty_xlsx).findings[0].code == "CNB002_EMPTY_OR_CORRUPT_FILE"

    # Bad header CSV
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("col_x,col_y\n1,2\n", encoding="utf-8")
    assert load_payroll_sheet(bad_csv).findings[0].code == "CNB005_HEADER_NOT_FOUND"
    assert load_c12_summary(bad_csv).findings[0].code == "CNB005_HEADER_NOT_FOUND"
    assert load_d02_roster(bad_csv).findings[0].code == "CNB005_HEADER_NOT_FOUND"
    assert load_batch_payroll(bad_csv).findings[0].code == "CNB005_HEADER_NOT_FOUND"

    # Bad encoding bytes (invalid utf-16)
    bad_u16 = tmp_path / "bad_u16.csv"
    bad_u16.write_bytes(b"\xff\xfe\x00")
    assert load_payroll_sheet(bad_u16).findings[0].code == "CNB003_DECODE_FAILED"

    # 2. Payroll XLSX with numeric BHXH/CCCD IDs losing leading zeros -> restored + warning
    payroll_xlsx = tmp_path / "payroll.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(
        [
            "Mã NV",
            "Họ và tên",
            "Mã số BHXH",
            "CCCD",
            "STK nhận lương",
            "Nhóm đối tượng",
            "Lương đóng BHXH",
            "Tổng lương",
            "Thực lĩnh",
        ]
    )
    ws.append(
        [
            "NV01",
            "Nguyễn Văn An",
            99123456,  # 8-digit numeric -> zfill(10) = "0099123456"
            99012345678,  # 11-digit numeric -> zfill(12) = "099012345678"
            "990011223344",
            "foreigner",
            15000000,
            20000000,
            18000000,
        ]
    )
    ws.append(["", "", "", "", "", "", "", "", ""])
    ws.append(
        ["NV02", "Trần Thị Bình", "9900112233", "990000112233", "990099887766", "thai sản", 0, 0, 0]
    )
    ws.append(
        [
            "NV03",
            "Lê Minh Châu",
            "9900112244",
            "990000112244",
            "990099887755",
            "miễn đóng",
            0,
            10000000,
            10000000,
        ]
    )
    ws.append(["Tổng cộng", "", "", "", "", "", 15000000, 30000000, 28000000])
    wb.save(payroll_xlsx)
    wb.close()

    p_res = load_payroll_sheet(payroll_xlsx)
    assert p_res.role == CnBRole.PAYROLL_SHEET
    assert len(p_res.payroll_rows) == 3
    assert p_res.payroll_rows[0].bhxh_id == "0099123456"
    assert p_res.payroll_rows[0].cccd == "099012345678"
    assert p_res.payroll_rows[0].insurance_group == EmployeeInsuranceGroup.FOREIGNER
    assert p_res.payroll_rows[1].insurance_group == EmployeeInsuranceGroup.MATERNITY_OR_SICK
    assert p_res.payroll_rows[2].insurance_group == EmployeeInsuranceGroup.EXEMPT
    assert any(w.code == "CNB_NUMERIC_ID_PRECISION_OR_LEADING_ZERO" for w in p_res.warnings)

    # 3. cp1258 CSV payroll & UTF-16 CSV batch payroll (raw Windows-1258 bytes)
    cp_csv = tmp_path / "payroll_cp.csv"
    cp_csv.write_bytes(
        b"Ma NV;Ho va ten;Ma so BHXH;Luong dong BHXH;Thuc linh\n"
        b"NV09;Nguy\xea\xden An;9901234567;bad_amt;12000000\n"
    )
    cp_res = load_payroll_sheet(cp_csv)
    assert cp_res.encoding_used == "cp1258"
    assert cp_res.csv_delimiter == ";"
    assert any(f.code == "CNB004_ENCODING_FALLBACK" for f in cp_res.findings)
    assert any(w.code == "CNB006_INVALID_AMOUNT" for w in cp_res.warnings)

    u16_csv = tmp_path / "batch_u16.csv"
    u16_text = (
        "Ngày chi,Mã NV,Họ và tên,STK nhận lương,Số tiền\n"
        "25/08/2026,NV01,Nguyễn An,990011223344,12000000\n"
        "bad-date,NV02,Lê Bình,990011223355,0\n"
        "not_a_date,NV03,Trần Cúc,990011223366,5000000\n"
    )
    u16_csv.write_bytes(u16_text.encode("utf-16"))
    b_res = load_batch_payroll(u16_csv)
    assert b_res.encoding_used == "utf-16"
    assert len(b_res.batch_rows) == 2
    assert b_res.batch_rows[0].payment_date == date(2026, 8, 25)
    assert any(f.code == "CNB008_ROW_SKIPPED" for f in b_res.findings)
    assert any(w.code == "CNB007_INVALID_DATE" for w in b_res.warnings)

    # 4. C12-TS Key-Value & Flat-table CSV
    c12_kv = tmp_path / "c12_kv.csv"
    c12_kv.write_text(
        "Chỉ tiêu,Giá trị\n"
        "Kỳ báo cáo,08/2026\n"
        "Mã đơn vị,SYN01\n"
        "A. Kỳ trước chuyển sang,100000\n"
        "B.1 Số lao động tham gia,5\n"
        "B.2 Quỹ lương BHXH,75000000\n"
        "B.3 Quỹ lương BHTN,60000000\n"
        "B. Phát sinh phải đóng trong kỳ,24000000\n"
        "B.4 Lãi chậm đóng,50000\n"
        "C. Số tiền đã nộp trong kỳ,24050000\n"
        "D. Chuyển kỳ sau,100000\n",
        encoding="utf-8-sig",
    )
    kv_res = load_c12_summary(c12_kv)
    assert kv_res.layout_used == "key_value"
    assert kv_res.c12_summary is not None
    assert kv_res.c12_summary.period == "2026-08"
    assert kv_res.c12_summary.participant_count == 5
    assert kv_res.c12_summary.late_interest_vnd == Decimal("50000")

    c12_flat = tmp_path / "c12_flat.csv"
    c12_flat.write_text(
        "Kỳ báo cáo,Số lao động,Quỹ lương BHXH,Phát sinh phải đóng,"
        "Lãi chậm đóng,Số đã nộp trong kỳ\n"
        "2026-08,3,45000000,14400000,0,14400000\n",
        encoding="utf-8",
    )
    fl_res = load_c12_summary(c12_flat)
    assert fl_res.layout_used == "flat_table"
    assert fl_res.c12_summary is not None
    assert fl_res.c12_summary.period_due_total_vnd == Decimal("14400000")

    # 5. D02-LT CSV (with Excel date serial, blank row, footer, skipped row)
    d02_csv = tmp_path / "d02.csv"
    d02_csv.write_text(
        "Mã NV,Họ và tên,Mã số BHXH,Mức lương đóng,Mã trạng thái,Từ tháng,Đến tháng\n"
        "NV01,Nguyễn An,9901234567,15000000,ACTIVE,01/01/2026,31/12/2026\n"
        ",,,,,, \n"
        ",,,10000000,ACTIVE,,\n"
        "Tổng cộng,,,,,,\n",
        encoding="utf-8",
    )
    d_res = load_d02_roster(d02_csv)
    assert len(d_res.d02_rows) == 1
    assert d_res.rows_skipped == 1
    assert d_res.d02_rows[0].effective_from == date(2026, 1, 1)
    assert d_res.d02_rows[0].effective_to == date(2026, 12, 31)

    # 6. Additional edge branches: oversized file, invalid cp1258 byte, Excel float/bool/datetime
    oversized = load_payroll_sheet(cp_csv, max_bytes=4)
    assert oversized.findings[0].code == "CNB002_EMPTY_OR_CORRUPT_FILE"

    bad_cp = tmp_path / "bad_cp.csv"
    bad_cp.write_bytes(b"\x81\x8d\x8f")
    assert load_payroll_sheet(bad_cp).findings[0].code == "CNB003_DECODE_FAILED"

    edge_xlsx = tmp_path / "edge_batch.xlsx"
    from datetime import datetime as _dt

    wb_x = openpyxl.Workbook()
    ws_x = wb_x.active
    assert ws_x is not None
    ws_x.append(["Ngày chi", "Mã NV", "Họ và tên", "STK nhận lương", "Số tiền", "Ghi chú"])
    ws_x.append([_dt(2026, 8, 25), "NV01", "Nguyễn An", "990011223344", 12500000, True])
    ws_x.append(["", "", "", "", "", ""])
    ws_x.append(["Tổng cộng", "", "", "", 12500000, ""])
    wb_x.save(edge_xlsx)
    wb_x.close()
    bx_res = load_batch_payroll(edge_xlsx)
    assert len(bx_res.batch_rows) == 1
    assert bx_res.batch_rows[0].payment_date == date(2026, 8, 25)
    assert bx_res.batch_rows[0].amount_vnd == Decimal("12500000")

    # 7. Payroll skipped empty-id row + C12 flat table footer + blank lines
    p_skip = tmp_path / "p_skip.csv"
    p_skip.write_text(
        "Mã NV,Họ và tên,Mã số BHXH,Lương đóng BHXH,Thực lĩnh\n"
        ",,,1000000,1000000\n"
        "NV02,Lê Bình,9901234568,10000000,9000000\n",
        encoding="utf-8",
    )
    ps_res = load_payroll_sheet(p_skip)
    assert ps_res.rows_skipped == 1
    assert len(ps_res.payroll_rows) == 1

    c12_only_hdr = tmp_path / "c12_only_hdr.csv"
    c12_only_hdr.write_text(
        "Kỳ báo cáo,Số lao động,Quỹ lương BHXH,Phát sinh phải đóng\nNgười lập biểu,,,\n",
        encoding="utf-8",
    )
    from vn_invoice_mcp.cnb.profiles import load_cnb_profile

    c12_flat_prof = load_cnb_profile("c12_ts_summary").model_copy(
        update={"layout_mode": "flat_table"}
    )
    assert (
        load_c12_summary(c12_only_hdr, profile=c12_flat_prof).findings[0].code
        == "CNB005_HEADER_NOT_FOUND"
    )

    # 8. Unreadable directory path -> OSError branch
    dir_path = tmp_path / "is_a_dir"
    dir_path.mkdir()
    assert load_payroll_sheet(dir_path).findings[0].code == "CNB002_EMPTY_OR_CORRUPT_FILE"
