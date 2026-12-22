"""Parity tests between `scripts/check_sensitive_data.py` and `vninv _guard` for BHXH ID PII."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_FINDINGS, EXIT_OK
from vn_invoice_mcp.cli.guards import has_real_bhxh_id_pii, is_exempt_synthetic_bhxh_id

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_PATH = REPO_ROOT / "scripts" / "check_sensitive_data.py"


def _load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_sensitive_data_bhxh_parity", HOOK_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_sensitive_data_bhxh_parity"] = mod
    spec.loader.exec_module(mod)
    return mod


def _join(*parts: str) -> str:
    return "".join(parts)


@pytest.mark.security
def test_bhxh_pii_guard_parity_positive_negative_exempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both `scripts/check_sensitive_data.py` and `vninv _guard` agree on all BHXH ID cases."""
    hook = _load_hook()
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    # Choose a 10-digit BHXH ID that is NOT a mod-11-valid MST so bare-digit tests isolate BHXH.
    raw_10 = _join("79", "1234", "5679")
    raw_space = " ".join(("791", "234", "5679"))
    raw_dot = ".".join(("791", "234", "5679"))
    raw_dash = "-".join(("79", "1234", "5679"))
    synth_99 = _join("99", "1234", "5678")
    synth_zero = _join("00", "00", "123456")
    short_9 = _join("79", "1234", "567")
    long_11 = _join("79", "1234", "56789")

    cases: list[tuple[str, str, int, str]] = [
        ("ma_bhxh.txt", f"ma_bhxh: {raw_10}\n", EXIT_FINDINGS, raw_10),
        ("ma_so_bhxh.yaml", f"Mã số BHXH: '{raw_space}'\n", EXIT_FINDINGS, raw_space),
        ("so_bhxh_dot.txt", f"Số BHXH: {raw_dot}\n", EXIT_FINDINGS, raw_dot),
        ("so_so_bhxh.txt", f"Số sổ BHXH = {raw_dash}\n", EXIT_FINDINGS, raw_dash),
        ("bhxh_id.json", f'{{"bhxh_id": "{raw_10}"}}\n', EXIT_FINDINGS, raw_10),
        ("bhxh_no.txt", f"bhxh_no: {raw_10}\n", EXIT_FINDINGS, raw_10),
        ("social_ins.txt", f"social_insurance_no: {raw_space}\n", EXIT_FINDINGS, raw_space),
        ("ma_bhxh_sp.txt", f"ma bhxh: {raw_10}\n", EXIT_FINDINGS, raw_10),
        ("so_bhxh_sp.txt", f"so bhxh: {raw_10}\n", EXIT_FINDINGS, raw_10),
        ("so_so_sp.txt", f"so so bhxh: {raw_10}\n", EXIT_FINDINGS, raw_10),
        # Negative: bare 10 digits without BHXH keyword
        ("bare_10.txt", f"order_id={raw_10}\n", EXIT_OK, ""),
        # Negative: wrong length (9 or 11 digits)
        ("short_9.txt", f"ma_bhxh: {short_9}\n", EXIT_OK, ""),
        ("long_11.txt", f"ma_bhxh: {long_11}\n", EXIT_OK, ""),
        # Exempt synthetic prefixes
        ("synth_99.txt", f"ma_bhxh: {synth_99}\n", EXIT_OK, ""),
        ("synth_zero.yaml", f"bhxh_id: '{synth_zero}'\n", EXIT_OK, ""),
    ]

    for fname, content, expected_rc, secret_token in cases:
        target = tmp_path / fname
        target.write_text(content, encoding="utf-8")

        guard_res = runner.invoke(app, ["_guard", fname])
        hook_rc = hook.main([fname])
        assert guard_res.exit_code == expected_rc, f"vninv _guard mismatch on {fname}: {guard_res}"
        assert hook_rc == expected_rc, f"check_sensitive_data mismatch on {fname}: rc={hook_rc}"
        assert has_real_bhxh_id_pii(content) == hook.has_real_bhxh_id_pii(content)
        assert has_real_bhxh_id_pii(content) == (expected_rc == EXIT_FINDINGS)

        if secret_token:
            assert secret_token not in guard_res.stdout
            assert secret_token not in guard_res.stderr

    assert is_exempt_synthetic_bhxh_id(synth_99) is True
    assert is_exempt_synthetic_bhxh_id(synth_zero) is True
    assert is_exempt_synthetic_bhxh_id(raw_10) is False
