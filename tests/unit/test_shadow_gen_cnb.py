"""Unit tests for C&B shadow generator, privacy classification, and leak verifier checks."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.cnb.loader import (
    load_batch_payroll,
    load_c12_summary,
    load_d02_roster,
    load_payroll_sheet,
)
from vn_invoice_mcp.shadow.gen_cnb import generate_shadow_cnb_bundle, generate_synthetic_bhxh_id
from vn_invoice_mcp.shadow.privacy import RealReference, classify_column
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.verify import verify_leak


@pytest.mark.security
def test_cnb_shadow_bundle_determinism_and_loader_roundtrip(tmp_path: Path) -> None:
    """Same seed produces byte-identical 5-file bundles that roundtrip through C&B loaders."""
    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"
    real = RealReference(
        sensitive_values=frozenset({"Nguyễn Văn Canary"}),
        sensitive_tokens=frozenset({"canary"}),
        real_names_raw=("Nguyễn Văn Canary",),
    )

    res_a = generate_shadow_cnb_bundle(
        dir_a,
        period="2026-08",
        region=1,
        seed=123,
        c12_layout="key_value",
        bank_format="csv",
        real=real,
    )
    res_b = generate_shadow_cnb_bundle(
        dir_b,
        period="2026-08",
        region=1,
        seed=123,
        c12_layout="key_value",
        bank_format="csv",
        real=real,
    )

    assert res_a.leak_checked is True
    assert res_a.leak_passed is True
    assert res_a.manifest_sha256 == res_b.manifest_sha256
    assert res_a.payroll_path.read_bytes() == res_b.payroll_path.read_bytes()
    assert res_a.c12_path.read_bytes() == res_b.c12_path.read_bytes()
    assert res_a.d02_path.read_bytes() == res_b.d02_path.read_bytes()
    assert res_a.batch_payroll_path.read_bytes() == res_b.batch_payroll_path.read_bytes()
    assert res_a.bank_statement_path.read_bytes() == res_b.bank_statement_path.read_bytes()

    # Roundtrip loaders
    p_res = load_payroll_sheet(res_a.payroll_path)
    c_res = load_c12_summary(res_a.c12_path)
    d_res = load_d02_roster(res_a.d02_path)
    b_res = load_batch_payroll(res_a.batch_payroll_path)
    assert len(p_res.payroll_rows) == 8
    assert c_res.c12_summary is not None and c_res.layout_used == "key_value"
    assert len(d_res.d02_rows) == 7
    assert len(b_res.batch_rows) == 8

    # Flat-table C12 + xlsx bank + no anomalies branch
    dir_c = tmp_path / "run_c"
    res_c = generate_shadow_cnb_bundle(
        dir_c,
        period="2027-01",
        region=4,
        seed=99,
        c12_layout="flat_table",
        bank_format="xlsx",
        include_anomalies=False,
    )
    assert res_c.leak_checked is False
    c_flat = load_c12_summary(res_c.c12_path)
    assert c_flat.layout_used == "flat_table"
    assert c_flat.c12_summary is not None and c_flat.c12_summary.late_interest_vnd == 0

    synth_bhxh = generate_synthetic_bhxh_id(Rng(7))
    assert synth_bhxh.startswith("99") and len(synth_bhxh) == 10 and synth_bhxh.isdigit()


@pytest.mark.security
def test_cnb_privacy_classification_and_verify_leak_catches_real_pii(tmp_path: Path) -> None:
    """Privacy classifier marks C&B columns sensitive and verify_leak catches BHXH/STK/CCCD/name."""
    assert classify_column("ma_bhxh", ["9901234567"]) == ("numeric_id", True)
    assert classify_column("stk_nhan_luong", ["990011223344"]) == ("numeric_id", True)
    assert classify_column("ho_ten", ["Nguyễn Văn An"]) == ("string", True)
    assert classify_column("thuc_linh", [15000000]) == ("amount", False)

    # Assemble fake real-shaped PII strictly at runtime
    real_bhxh = "".join(("79", "1234", "5678"))
    real_bhxh_sp = " ".join(("791", "234", "5678"))
    real_cccd = "".join(("079", "190", "012", "345"))
    real_stk = "".join(("190", "345", "678", "901"))
    canary_name = "Trần Minh Zxcanary"
    real = RealReference(
        sensitive_values=frozenset({canary_name}),
        sensitive_tokens=frozenset({"zxcanary"}),
        real_names_raw=(canary_name,),
    )

    leak_dir = tmp_path / "leak"
    leak_dir.mkdir()
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append([f"BẢNG LƯƠNG - MA BHXH: {real_bhxh_sp}"])
    ws.append(["Họ và tên", "Mã số BHXH", "CCCD", "STK nhận lương"])
    ws.append([canary_name, real_bhxh, real_cccd, real_stk])
    wb.save(leak_dir / "bad_payroll.xlsx")
    wb.close()

    report = verify_leak(leak_dir, real)
    assert report.passed is False
    codes = {issue.code for issue in report.failures}
    assert "LK011_REAL_BHXH_ID" in codes
    assert "LK010_REAL_BANK_ACCOUNT_OR_REF" in codes
    assert "LK006_REAL_TAX_OR_CCCD_ID" in codes
    assert "LK001_RAW_SENSITIVE_VALUE" in codes
