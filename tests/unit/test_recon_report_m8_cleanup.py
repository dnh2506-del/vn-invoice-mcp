"""Unit tests for M8 Commit 2 upgrades in `recon/report_xlsx.py`."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models.recon import Row
from vn_invoice_mcp.recon.engine import reconcile_rows
from vn_invoice_mcp.recon.report_xlsx import (
    _upsert_keyword_token,
    apply_review,
    build_recon_workbook,
    extract_review_state_tokens,
    verify_review_tokens_against,
    verify_review_xlsx_state_token,
    write_recon_xlsx,
)
from vn_invoice_mcp.recon.row_ids import compute_result_input_hash


def _make_vnd_pair() -> tuple[list[Row], list[Row]]:
    d = date(2026, 8, 1)
    m1 = make_synthetic_mst("7101")
    m2 = make_synthetic_mst("7102")
    ra = [
        Row(
            source_id="a",
            ref="a#1",
            name="Công ty TNHH Một",
            keys={"tax_code": m1, "invoice_no": "1"},
            row_date=d,
            amount=Decimal("1000000"),
        ),
        Row(
            source_id="a",
            ref="a#2",
            name="Công ty TNHH Hai",
            keys={"tax_code": m2, "invoice_no": "2"},
            row_date=d,
            amount=Decimal("2001000"),
        ),
    ]
    rb = [
        ra[0].model_copy(update={"source_id": "b", "ref": "b#1"}),
        ra[1].model_copy(update={"source_id": "b", "ref": "b#2", "amount": Decimal("2000000")}),
    ]
    return ra, rb


@pytest.mark.unit
def test_report_xlsx_created_at_source_logs_dashes_and_vnd_hidden_fx(tmp_path: Path) -> None:
    """Verify B4 default, sanitized source_logs, '-' totals, header padding, and hidden FX cols."""
    ra, rb = _make_vnd_pair()
    res = reconcile_rows(ra, rb)
    expected_hash = compute_result_input_hash(res)
    assert res.input_hash == expected_hash

    wb_def = build_recon_workbook(
        res,
        review_sheet=True,
        source_logs=(
            {
                "kind": "SOURCE",
                "code": "SIDE_A",
                "ref": "file_a.xml",
                "detail_vi": "=HYPERLINK('http://evil')",
                "detail_en": "Sanitized test",
            },
        ),
    )
    try:
        ws_sum = wb_def["Tổng hợp"]
        assert ws_sum["B3"].value == res.input_hash
        assert ws_sum["B4"].value == "N/A (deterministic)"

        # Total/aggregate rows show '-' in column C ('Số mục')
        assert ws_sum["C18"].value == "-"
        assert ws_sum["C25"].value == "-"
        assert ws_sum["C26"].value == "-"

        # 100% VND -> Q, R, S, T hidden (outline_level=1), columns NOT deleted
        for sheet_name in ("Xanh", "Vàng", "Đỏ"):
            ws_t = wb_def[sheet_name]
            for col_let in ("Q", "R", "S", "T"):
                assert ws_t.column_dimensions[col_let].hidden is True
                assert ws_t.column_dimensions[col_let].outline_level == 1
            assert ws_t.cell(row=1, column=24).value == "Tính vào tổng hiệu lực"
            # Header padding check: width >= len(header) + 7 (capped at 48)
            h_len = len(str(ws_t.cell(row=1, column=1).value))
            assert (ws_t.column_dimensions["A"].width or 0) >= min(48, h_len + 7)

        # Nhật ký keeps Z1 header + Z2:Z4 dropdown + Z5 state_token, auto_filter strictly A..E
        ws_log = wb_def["Nhật ký"]
        assert ws_log["Z1"].value == "Danh sách quyết định"
        assert [ws_log[f"Z{i}"].value for i in (2, 3, 4)] == ["Chấp nhận", "Từ chối", "Sửa tay"]
        assert ws_log["Z5"].value == res.input_hash
        assert ws_log.column_dimensions["Z"].hidden is True
        assert ws_log.auto_filter.ref is not None and ws_log.auto_filter.ref.startswith("A1:E")

        # Formula injection in source_logs sanitized
        found_san = any(
            str(ws_log.cell(row=r, column=4).value or "").startswith("'=")
            for r in range(2, ws_log.max_row + 1)
        )
        assert found_san is True

        # Keywords carry state_token without overwriting prefix
        assert f"state_token={res.input_hash}" in (wb_def.properties.keywords or "")
        tokens = extract_review_state_tokens(wb_def)
        assert tokens == {
            "z5": res.input_hash,
            "keywords": res.input_hash,
            "summary_b3": res.input_hash,
        }
        ok, _, reason = verify_review_tokens_against(wb_def, res.input_hash)
        assert ok is True and reason == ""
    finally:
        wb_def.close()

    # Upsert keywords helper preserves existing tokens and updates instead of duplicating
    kw1 = _upsert_keyword_token("vn-invoice-mcp;is_synthetic=true", "state_token", "aaa")
    assert kw1 == "vn-invoice-mcp;is_synthetic=true;state_token=aaa"
    kw2 = _upsert_keyword_token(kw1, "state_token", "bbb")
    assert kw2 == "vn-invoice-mcp;is_synthetic=true;state_token=bbb"
    assert kw2.count("state_token=") == 1

    # Explicit created_at overrides default
    p_custom = write_recon_xlsx(res, tmp_path / "custom.xlsx", created_at="2026-12-21 10:00:00")
    wb_c = openpyxl.load_workbook(p_custom)
    try:
        assert wb_c["Tổng hợp"]["B4"].value == "2026-12-21 10:00:00"
    finally:
        wb_c.close()

    # FX row keeps Q, R, S, T visible
    fx_a = [
        *ra,
        Row(source_id="a", ref="a#fx", name="FX Co", amount=Decimal("100"), currency="USD"),
    ]
    res_fx = reconcile_rows(fx_a, rb)
    wb_fx = build_recon_workbook(res_fx)
    try:
        for sheet_name in ("Xanh", "Vàng", "Đỏ"):
            for col_let in ("Q", "R", "S", "T"):
                assert wb_fx[sheet_name].column_dimensions[col_let].hidden is False
    finally:
        wb_fx.close()


@pytest.mark.unit
def test_state_token_single_location_tamper_detection(tmp_path: Path) -> None:
    """Tampering ANY one of (Z5, keywords, B3) or stripping all 3 rejects the workbook."""
    ra, rb = _make_vnd_pair()
    res = reconcile_rows(ra, rb)
    expected = res.input_hash

    for tamper_target in ("z5", "keywords", "b3", "strip_all"):
        target = tmp_path / f"tamper_{tamper_target}.xlsx"
        write_recon_xlsx(res, target, review_sheet=True)
        wb = openpyxl.load_workbook(target)
        try:
            if tamper_target == "z5":
                wb["Nhật ký"]["Z5"] = "f" * 64
            elif tamper_target == "keywords":
                wb.properties.keywords = f"vn-invoice-mcp;state_token={'e' * 64}"
            elif tamper_target == "b3":
                wb["Tổng hợp"]["B3"] = "d" * 64
            else:
                wb["Nhật ký"]["Z5"] = ""
                wb.properties.keywords = ""
                wb["Tổng hợp"]["B3"] = ""
            wb.save(target)
        finally:
            wb.close()

        ok, reason = verify_review_xlsx_state_token(target, expected)
        assert ok is False, f"Expected failure for {tamper_target}"
        assert reason
        reviewed = apply_review(res, target)
        assert any(f.code == "RV01_REVIEW_HASH_MISMATCH" for f in reviewed.findings)

    # Corrupt zip / missing file rejected cleanly
    ok_miss, _ = verify_review_xlsx_state_token(tmp_path / "missing.xlsx", expected)
    assert ok_miss is False
    bad_zip = tmp_path / "corrupt.xlsx"
    bad_zip.write_bytes(b"not-a-zip")
    ok_bad, _ = verify_review_xlsx_state_token(bad_zip, expected)
    assert ok_bad is False


@pytest.mark.unit
def test_display_refs_strip_abs_dirs_preserve_suffix_and_windows_drive(tmp_path: Path) -> None:
    """Shorten paths across ALL sheets of XLSX + CSV/JSON/MD while preserving raw state refs."""
    import re
    import warnings

    from vn_invoice_mcp.models.finding import Finding, Severity
    from vn_invoice_mcp.recon.report_xlsx import (
        _load_review_workbook,
        shorten_report_paths,
        write_recon_reports,
    )

    assert shorten_report_paths(None) == ""
    assert shorten_report_paths("=CMD|x") == "=CMD|x"
    assert shorten_report_paths("plain_ref") == "plain_ref"
    assert (
        shorten_report_paths(
            r"C:\Users\NGOC HAN\AppData\Local\Temp\dir 1\accounting.xlsx#BangKe!R2"
        )
        == "accounting.xlsx#BangKe!R2"
    )
    assert (
        shorten_report_paths("C:/Users/NGOC HAN/My Docs/inv_01.xml:/HDon/DLHDon")
        == "inv_01.xml:/HDon/DLHDon"
    )
    assert (
        shorten_report_paths(r"\\fileserver\share\2026 Q4\data file.xlsx#Sheet 1!A5")
        == "data file.xlsx#Sheet 1!A5"
    )
    assert shorten_report_paths("//fileserver/share/folder space/file.csv") == "file.csv"
    assert (
        shorten_report_paths("C:/Users/alice/batch.zip!/nested dir/inv_03.xml#line[1]")
        == "batch.zip!/inv_03.xml#line[1]"
    )
    assert (
        shorten_report_paths("/Users/alice/My Invoices/inv_04.xml#line[2]") == "inv_04.xml#line[2]"
    )

    d = date(2026, 8, 10)
    m1 = make_synthetic_mst("7201")
    m2 = make_synthetic_mst("7202")
    raw_a1 = "C:/Users/NGOC HAN/My Docs/inv_01.xml"
    raw_b1 = r"C:\Users\NGOC HAN\AppData\Local\dir 1\accounting.xlsx#BangKe!R2"
    raw_a2 = r"\\fileserver\share\2026 Q4\inv_02.xml:/HDon/DLHDon"
    raw_b2 = "/Users/alice/My Invoices/inv_04.xml#line[2]"
    raw_a3 = "C:/Users/alice/batch.zip!/nested dir/inv_03.xml#line[1]"

    rows_a = [
        Row(
            source_id="a",
            ref=raw_a1,
            name="Alpha Co",
            keys={"tax_code": m1, "invoice_no": "1"},
            row_date=d,
            amount=Decimal("1000000"),
        ),
        Row(
            source_id="a",
            ref=raw_a2,
            name="Beta Co",
            keys={"tax_code": m2, "invoice_no": "2"},
            row_date=d,
            amount=Decimal("2001000"),
        ),
        Row(
            source_id="a",
            ref=raw_a3,
            name="Gamma Co",
            keys={"tax_code": make_synthetic_mst("7203"), "invoice_no": "3"},
            row_date=d,
            amount=Decimal("500000"),
        ),
    ]
    rows_b = [
        rows_a[0].model_copy(update={"source_id": "b", "ref": raw_b1}),
        rows_a[1].model_copy(
            update={"source_id": "b", "ref": raw_b2, "amount": Decimal("2000000")}
        ),
    ]

    res = reconcile_rows(rows_a, rows_b).model_copy(
        update={
            "source_metadata": {"source_a": raw_a1, "source_b": raw_b1},
            "skipped_rows_log": (
                {
                    "kind": "SKIPPED",
                    "code": "SUM",
                    "ref": raw_b1,
                    "reason_vi": f"Bỏ qua tại {raw_b1}",
                    "reason_en": f"Skipped at {raw_b1}",
                },
            ),
        }
    )
    audit_findings = (
        Finding(
            code="A001",
            severity=Severity.WARN,
            message_vi=f"Lỗi ở {raw_a1}",
            message_en=f"Issue at {raw_a1}",
            source_ref=raw_a1,
            evidence={"file": raw_a2},
        ),
    )
    source_logs = (
        {
            "kind": "SOURCE",
            "code": "LOAD_A",
            "ref": raw_a1,
            "detail_vi": f"Đọc {raw_a3}",
            "detail_en": f"Loaded {raw_a3}",
        },
    )

    assert {r.ref for r in res.rows_a} == {raw_a1, raw_a2, raw_a3}
    assert {r.ref for r in res.rows_b} == {raw_b1, raw_b2}

    out_dir = tmp_path / "all_reports"
    written = write_recon_reports(
        res,
        out_dir,
        formats=("xlsx", "csv", "json", "md"),
        review_sheet=True,
        audit_findings=audit_findings,
        source_logs=source_logs,
    )

    abs_drive_re = re.compile(r"(?<![A-Za-z0-9_.])[A-Za-z]:[\\/]")
    forbidden_substrings = ("/Users/", "AppData", "\\\\fileserver", "//fileserver")

    wb = _load_review_workbook(written["xlsx"])
    try:
        for sname in wb.sheetnames:
            ws = wb[sname]
            for r_idx in range(1, ws.max_row + 1):
                for c_idx in range(1, ws.max_column + 1):
                    val = str(ws.cell(row=r_idx, column=c_idx).value or "")
                    if not val:
                        continue
                    assert abs_drive_re.search(val) is None, f"Drive leak {sname}!R{r_idx}C{c_idx}"
                    for token in forbidden_substrings:
                        assert token not in val, f"{token} leak {sname}!R{r_idx}C{c_idx}"
        ws_y = wb["Vàng"]
        assert ws_y.max_row >= 2
        ws_y.cell(row=2, column=27, value="Chấp nhận")
        wb.save(written["xlsx"])
    finally:
        wb.close()

    for fmt in ("csv", "json", "md"):
        encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
        text = written[fmt].read_text(encoding=encoding)
        assert abs_drive_re.search(text) is None, f"Drive leak in recon.{fmt}"
        for token in forbidden_substrings:
            assert token not in text, f"{token} leak in recon.{fmt}"
        if fmt in ("csv", "json"):
            assert "inv_01.xml" in text

    applied = apply_review(res, written["xlsx"])
    assert applied.summary.green_count == res.summary.green_count + 1

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb_reopen = _load_review_workbook(written["xlsx"])
        wb_reopen.close()
    assert not any("Data Validation extension" in str(w.message) for w in caught)
