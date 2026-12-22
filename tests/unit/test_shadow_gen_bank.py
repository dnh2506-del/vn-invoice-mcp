"""Unit tests for synthetic bank statement shadow generator (`shadow/gen_bank.py`)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.bank import BUILTIN_BANK_CODES, load_bank_statement, parse_bank_memo
from vn_invoice_mcp.cli.init_cmd import check_staged_paths
from vn_invoice_mcp.mcp_server.manifest_guard import verify_shadow_manifest
from vn_invoice_mcp.shadow import (
    RealReference,
    ShadowInvoiceRef,
    generate_shadow_bank_statement,
)


@pytest.mark.unit
@pytest.mark.parametrize("output_format", ["xlsx", "csv", "html_xls"])
def test_generate_shadow_bank_all_formats_roundtrip_and_determinism(
    tmp_path: Path,
    output_format: str,
) -> None:
    """Same seed produces byte-identical files across xlsx/csv/html_xls and round-trips cleanly."""
    dir_a = tmp_path / f"run_a_{output_format}"
    dir_b = tmp_path / f"run_b_{output_format}"

    res_a = generate_shadow_bank_statement(
        dir_a,
        bank="vcb",
        output_format=output_format,  # type: ignore[arg-type]
        seed=1234,
    )
    res_b = generate_shadow_bank_statement(
        dir_b,
        bank="vcb",
        output_format=output_format,  # type: ignore[arg-type]
        seed=1234,
    )
    assert res_a.statement_path.read_bytes() == res_b.statement_path.read_bytes()
    assert res_a.manifest_sha256 == res_b.manifest_sha256
    assert res_a.scenarios == {
        "one_to_one": 2,
        "bank_fee": 1,
        "many_to_one": 1,
        "one_to_many": 1,
        "unmatched_expense": 1,
        "opposite_flow_interest": 1,
    }
    assert res_a.leak_checked is False
    assert res_a.leak_passed is None

    # Round-trip through bank/loader.py
    stmt = load_bank_statement(res_a.statement_path)
    assert stmt.bank_code == "VCB"
    assert len(stmt.transactions) == res_a.transaction_count
    assert stmt.account_number is not None
    assert stmt.account_number.startswith("9900")
    assert not [f for f in stmt.findings if f.severity.value == "ERROR"]

    # Memo parser detects bank fee, N-1 multi-invoice memo, and MST clues
    parsed_memos = [parse_bank_memo(tx.memo) for tx in stmt.transactions]
    assert any(m.is_bank_fee for m in parsed_memos)
    assert any(len(m.invoice_numbers) == 3 for m in parsed_memos)
    assert any(m.tax_codes for m in parsed_memos)

    # Verify manifest passes MCP manifest_guard
    verified_dir = verify_shadow_manifest(dir_a, tmp_path, max_file_bytes=10 * 1024 * 1024)
    assert res_a.statement_path in verified_dir
    verified_file = verify_shadow_manifest(
        res_a.statement_path, tmp_path, max_file_bytes=10 * 1024 * 1024
    )
    assert res_a.statement_path in verified_file

    # Check PII guard passes on generated ground_truth.json (synthetic 9900... STK & 99... MST).
    assert check_staged_paths([str(res_a.ground_truth_path)]) == []


@pytest.mark.unit
@pytest.mark.parametrize("bank_code", BUILTIN_BANK_CODES)
def test_generate_shadow_bank_all_5_profiles_and_single_column(
    tmp_path: Path,
    bank_code: str,
) -> None:
    """All 5 built-in bank profiles generate valid dual-column & single-column statements."""
    out_dual = tmp_path / f"{bank_code}_dual"
    res_dual = generate_shadow_bank_statement(out_dual, bank=bank_code, output_format="csv", seed=7)
    stmt_dual = load_bank_statement(res_dual.statement_path, bank=bank_code)
    assert stmt_dual.bank_code == bank_code.upper()
    assert len(stmt_dual.transactions) == res_dual.transaction_count

    out_single = tmp_path / f"{bank_code}_single"
    res_single = generate_shadow_bank_statement(
        out_single,
        bank=bank_code,
        output_format="xlsx",
        seed=7,
        single_column_model=True,
    )
    stmt_single = load_bank_statement(res_single.statement_path, bank=bank_code)
    assert stmt_single.bank_code == bank_code.upper()
    assert stmt_single.total_debit == stmt_dual.total_debit


@pytest.mark.unit
def test_generate_shadow_bank_custom_invoices_validation_and_leak_check(tmp_path: Path) -> None:
    """Supports caller-supplied invoices, invalid bank rejection, and canary leak verification."""
    with pytest.raises(ValueError, match="Unsupported bank"):
        generate_shadow_bank_statement(tmp_path / "bad", bank="unknown_bank")

    custom_invs = (
        ShadowInvoiceRef(
            invoice_no="000101",
            series="1C26TAA",
            issue_date=date(2026, 4, 1),
            seller_mst="9901234569",
            seller_name="Công ty TNHH Alpha",
            amount_vnd=Decimal("1000000"),
        ),
    )
    out_custom = tmp_path / "custom_xls"
    canary = "_".join(("BANK", "CANARY", "Z9Q2M1"))
    real = RealReference(
        sensitive_values=frozenset({canary}),
        real_names_raw=(canary,),
    )
    res = generate_shadow_bank_statement(
        out_custom,
        bank="acb",
        output_format="html_xls",
        seed=99,
        invoices=custom_invs,
        real=real,
    )
    assert res.leak_checked is True
    assert res.leak_passed is True
    assert res.scenarios == {
        "one_to_one": 1,
        "bank_fee": 1,
        "many_to_one": 0,
        "one_to_many": 0,
        "unmatched_expense": 1,
        "opposite_flow_interest": 1,
    }
    gt = json.loads(res.ground_truth_path.read_text(encoding="utf-8"))
    assert gt["is_synthetic"] is True
    assert gt["bank_code"] == "ACB"
    assert gt["account_number"].startswith("9900")

    # Confirm raw canary detection triggers False when canary is injected into .xls
    from vn_invoice_mcp.shadow.gen_bank import _check_raw_xls_canary

    res.statement_path.write_text(
        res.statement_path.read_text(encoding="utf-8") + canary,
        encoding="utf-8",
    )
    assert _check_raw_xls_canary(res.statement_path, real) is False


@pytest.mark.unit
def test_verify_leak_blocks_all_four_bank_canary_vectors(tmp_path: Path) -> None:
    """`verify_leak` catches real STK, `tx_ref`, counterparty name, and `raw_memo` leaks."""
    import csv

    import openpyxl

    from vn_invoice_mcp.shadow.profiler import profile_sources
    from vn_invoice_mcp.shadow.verify import verify_leak

    # Build synthetic "real" values dynamically at runtime (never literal real PII/STK).
    real_acct = "".join(("1903", "8821", "4455"))
    real_cp_acct = "".join(("0071", "0044", "9988", "2"))
    real_tx_ref = "_".join(("FT26123", "REALREF", "9Q8X"))
    real_cp_name = " ".join(("CONG TY", "CANARYX", "THUONG MAI", "Q9M7"))
    real_memo = " ".join(("Thanh toan hop dong", "HDREAL", "Z7K4M9", "dot cuoi"))

    real_csv = tmp_path / "real_bank.csv"
    with real_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Ngày giao dịch", "Số CT", "Nợ", "Có", "Nội dung", "Tên đối tác", "TK đối ứng"])
        for i in range(6):
            w.writerow(
                [
                    f"2026-05-0{i + 1}",
                    real_tx_ref if i == 0 else f"FTREAL{i:04d}ZZ",
                    "1000000",
                    "",
                    real_memo if i == 0 else f"Noi dung real {i} QZ99",
                    real_cp_name,
                    real_cp_acct,
                ]
            )

    _, real_ref = profile_sources([real_csv], k=2)
    assert real_tx_ref.lower() in {v.lower() for v in real_ref.sensitive_values}
    assert real_cp_acct in real_ref.sensitive_values

    # Check all 4 leak vectors on xlsx, csv, and html_xls shadow outputs.
    for fmt, field, value, expected_codes in (
        ("csv", "account_no", real_acct, {"LK010_REAL_BANK_ACCOUNT_OR_REF"}),
        ("csv", "counterparty_account", real_cp_acct, {"LK010_REAL_BANK_ACCOUNT_OR_REF"}),
        (
            "csv",
            "tx_ref",
            real_tx_ref,
            {"LK001_RAW_SENSITIVE_VALUE", "LK002_HIGH_ENTROPY_ID_MATCH"},
        ),
        (
            "xlsx",
            "counterparty_name",
            real_cp_name,
            {"LK001_RAW_SENSITIVE_VALUE", "LK003_OOV_TOKEN_LEAK"},
        ),
        (
            "xlsx",
            "memo",
            real_memo,
            {"LK001_RAW_SENSITIVE_VALUE", "LK003_OOV_TOKEN_LEAK"},
        ),
        (
            "html_xls",
            "counterparty_account",
            real_cp_acct,
            {"LK010_REAL_BANK_ACCOUNT_OR_REF"},
        ),
        (
            "html_xls",
            "tx_ref",
            real_tx_ref,
            {"LK001_RAW_SENSITIVE_VALUE", "LK002_HIGH_ENTROPY_ID_MATCH"},
        ),
    ):
        case_dir = tmp_path / f"leak_{fmt}_{field}"
        res = generate_shadow_bank_statement(case_dir, bank="vcb", output_format=fmt, seed=11)
        if fmt == "csv":
            txt = res.statement_path.read_text(encoding="utf-8-sig")
            if field == "account_no":
                txt = f"STK: {value}\n" + txt
            else:
                txt = txt + f"\n2026-05-01,{value},100000,0,0,OK,Ben,990011223344\n"
            res.statement_path.write_text(txt, encoding="utf-8-sig")
            if field == "counterparty_account":
                rows_csv = [
                    r
                    for r in csv.reader(res.statement_path.read_text("utf-8-sig").splitlines())
                    if r
                ]
                # Replace synthetic counterparty account cell in last column of the appended row.
                rows_csv[-1][-1] = value
                with res.statement_path.open("w", encoding="utf-8-sig", newline="") as out_fh:
                    csv.writer(out_fh).writerows(rows_csv)
        elif fmt == "xlsx":
            wb = openpyxl.load_workbook(res.statement_path)
            try:
                ws = wb.active
                assert ws is not None
                target_col = 5 if field == "memo" else 7
                ws.cell(row=4, column=target_col, value=value)
                wb.save(res.statement_path)
            finally:
                wb.close()
        else:
            import re

            raw_html = res.statement_path.read_text(encoding="utf-8")
            if field == "counterparty_account":
                res.statement_path.write_text(
                    re.sub(r"<td>9900\d+</td>", f"<td>{value}</td>", raw_html, count=1),
                    encoding="utf-8",
                )
            else:
                res.statement_path.write_text(
                    re.sub(r"<td>MBVCB[A-Za-z0-9]+</td>", f"<td>{value}</td>", raw_html, count=1),
                    encoding="utf-8",
                )

        # For account_no banner in CSV (single-cell row with STK prefix), ensure Check 3b triggers.
        if field == "account_no":
            # Also put real_acct in a proper account column cell (skip header rows with text).
            rows_csv = list(csv.reader(res.statement_path.read_text("utf-8-sig").splitlines()))
            header_seen = False
            for r in rows_csv:
                if len(r) >= 8:
                    if not header_seen:
                        header_seen = True
                        continue
                    r[-1] = value
                    break
            with res.statement_path.open("w", encoding="utf-8-sig", newline="") as out_fh:
                csv.writer(out_fh).writerows(rows_csv)

        rep = verify_leak(case_dir, real_ref)
        found_codes = {issue.code for issue in rep.failures}
        assert rep.passed is False, f"Expected leak fail for {fmt}/{field}"
        assert found_codes & expected_codes, f"{fmt}/{field}: {found_codes} vs {expected_codes}"
