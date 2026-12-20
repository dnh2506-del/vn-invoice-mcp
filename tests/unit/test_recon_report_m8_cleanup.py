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
