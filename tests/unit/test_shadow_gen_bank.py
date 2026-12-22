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
