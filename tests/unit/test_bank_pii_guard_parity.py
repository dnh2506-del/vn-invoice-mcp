"""Parity tests between `scripts/check_sensitive_data.py` and `vninv _guard` for bank STK PII."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_FINDINGS, EXIT_OK
from vn_invoice_mcp.cli.guards import has_real_bank_account_pii, is_exempt_synthetic_bank_account

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_PATH = REPO_ROOT / "scripts" / "check_sensitive_data.py"


def _load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_sensitive_data_bank_parity", HOOK_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_sensitive_data_bank_parity"] = mod
    spec.loader.exec_module(mod)
    return mod


def _join_stk(*parts: str) -> str:
    """Assemble bank account digit strings at runtime so no real STK sits literal in source."""
    return "".join(parts)


@pytest.mark.security
def test_bank_stk_pii_guard_parity_positive_negative_exempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both `scripts/check_sensitive_data.py` and `vninv _guard` agree on all STK test cases."""
    hook = _load_hook()
    monkeypatch.chdir(tmp_path)
    synth_dir = tmp_path / "tests" / "fixtures" / "synthetic"
    synth_dir.mkdir(parents=True)
    runner = CliRunner()

    # Construct positive STK test strings dynamically at runtime from short fragments.
    raw_12 = _join_stk("190", "345", "678", "901")
    raw_12_space = " ".join(("1903", "4567", "8901"))
    raw_12_dot = ".".join(("1903", "4567", "8901"))
    raw_10 = _join_stk("001", "100", "234", "5")
    raw_14_iban = _join_stk("88", "001", "234", "567", "890")
    synth_99 = _join_stk("99", "00", "123", "456", "789", "0")
    synth_zero = _join_stk("00", "00", "123", "456", "789", "0")

    cases: list[tuple[str, str, int, str]] = [
        # Positive cases (must be BLOCKED by both, and raw STK must NOT be echoed)
        ("stk_colon.txt", f"stk: {raw_12}\n", EXIT_FINDINGS, raw_12),
        ("stk_space.yaml", f"so_tai_khoan: '{raw_12_space}'\n", EXIT_FINDINGS, raw_12_space),
        ("stk_dot.txt", f"Số tài khoản: {raw_12_dot}\n", EXIT_FINDINGS, raw_12_dot),
        ("acct_no.json", f'{{"account_no": "{raw_10}"}}\n', EXIT_FINDINGS, raw_10),
        ("acct_num.txt", f"account_number = {raw_12}\n", EXIT_FINDINGS, raw_12),
        ("bank_acct.yaml", f"bank_account: {raw_10}\n", EXIT_FINDINGS, raw_10),
        ("iban_case.txt", f"iban: VN{raw_14_iban}\n", EXIT_FINDINGS, raw_14_iban),
        ("xml_stk.xml", f"<STKNHang>{raw_12}</STKNHang>\n", EXIT_FINDINGS, raw_12),
        # Negative cases (bare digits without bank context keyword -> ALLOWED)
        ("bare_10.txt", f"total={raw_10}\n", EXIT_OK, ""),
        ("bare_12.xml", f"<OrderId>{raw_12}</OrderId>\n", EXIT_OK, ""),
        ("bare_spaces.txt", f"ref {raw_12_space}\n", EXIT_OK, ""),
        # Too short (< 8 digits) even with keyword -> ALLOWED
        ("short_7.txt", "stk: " + _join_stk("123", "456", "7") + "\n", EXIT_OK, ""),
        # Exempt synthetic prefixes (99... and 0000...) even with keyword -> ALLOWED
        ("synth_99.txt", f"stk: {synth_99}\n", EXIT_OK, ""),
        ("synth_99_xml.xml", f"<STKNHang>{synth_99}</STKNHang>\n", EXIT_OK, ""),
        ("synth_0000.yaml", f"bank_account: '{synth_zero}'\n", EXIT_OK, ""),
    ]

    for fname, content, expected_rc, secret_token in cases:
        rel = f"tests/fixtures/synthetic/{fname}" if fname.endswith(".xml") else fname
        target = tmp_path / rel
        target.write_text(content, encoding="utf-8")

        guard_res = runner.invoke(app, ["_guard", rel])
        hook_rc = hook.main([rel])
        assert guard_res.exit_code == expected_rc, f"vninv _guard mismatch on {fname}: {guard_res}"
        assert hook_rc == expected_rc, f"check_sensitive_data mismatch on {fname}: rc={hook_rc}"
        assert guard_res.exit_code == hook_rc, f"parity mismatch on {fname}"

        assert has_real_bank_account_pii(content) == hook.has_real_bank_account_pii(content)
        assert has_real_bank_account_pii(content) == (expected_rc == EXIT_FINDINGS)

        if secret_token:
            assert secret_token not in guard_res.stdout
            assert secret_token not in guard_res.stderr


@pytest.mark.security
def test_bank_stk_guard_directory_expansion_and_helpers(tmp_path: Path) -> None:
    """Both guards expand directories recursively and skip __pycache__ cleanly."""
    hook = _load_hook()
    scan_dir = tmp_path / "pkg"
    cache_dir = scan_dir / "__pycache__"
    cache_dir.mkdir(parents=True)
    clean_file = scan_dir / "clean.yaml"
    clean_file.write_text("bank_account: '99001122334455'\n", encoding="utf-8")
    (cache_dir / "ignored.txt").write_text("stk: " + _join_stk("190", "345", "678", "901"), "utf-8")

    runner = CliRunner()
    assert runner.invoke(app, ["_guard", str(scan_dir)]).exit_code == EXIT_OK
    assert hook.main([str(scan_dir)]) == EXIT_OK

    assert is_exempt_synthetic_bank_account("9900112233") is True
    assert is_exempt_synthetic_bank_account("0000112233") is True
    assert is_exempt_synthetic_bank_account(_join_stk("190", "345", "678", "90")) is False
