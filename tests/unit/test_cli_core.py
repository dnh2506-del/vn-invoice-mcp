"""Unit and subprocess tests for core CLI infrastructure, exit codes, and Windows UTF-8 UX."""

from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

import vn_invoice_mcp
from vn_invoice_mcp.cli.app import app, main
from vn_invoice_mcp.cli.exit_codes import (
    EXIT_FINDINGS,
    EXIT_INPUT_ERROR,
    EXIT_INTERNAL_ERROR,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_USAGE,
)
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import msg, validate_lang
from vn_invoice_mcp.cli.out_dir import resolve_out_dir
from vn_invoice_mcp.cli.output import configure_windows_utf8, redact_path_display

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNTH_XML_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "xml"
SYNTH_CLEAN_XML = SYNTH_XML_DIR / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"


@pytest.mark.unit
def test_version_and_help_outputs() -> None:
    """Root `--version` (text & JSON), bare invocation, and all `--help` exit 0 with Vietnamese."""
    runner = CliRunner()

    res_ver = runner.invoke(app, ["--version"])
    assert res_ver.exit_code == EXIT_OK
    assert f"vn-invoice-mcp {vn_invoice_mcp.__version__}" in res_ver.stdout

    for args in (["--version", "--json"], ["--json", "--version"]):
        res_json = runner.invoke(app, args)
        assert res_json.exit_code == EXIT_OK
        data = json.loads(res_json.stdout)
        assert data == {"name": "vn-invoice-mcp", "version": vn_invoice_mcp.__version__}

    res_bare = runner.invoke(app, [])
    assert res_bare.exit_code == EXIT_OK
    assert "Công cụ đọc, kiểm toán hóa đơn điện tử Việt Nam" in res_bare.stdout

    for help_args in (["--help"], ["parse", "--help"], ["audit", "--help"]):
        res_help = runner.invoke(app, help_args)
        assert res_help.exit_code == EXIT_OK
        assert any(ch in res_help.stdout for ch in ("Đ", "đ", "ệ", "ă", "ơ", "ư"))

    # M9: `vninv mcp` MUST appear in root help, while `_guard` stays hidden.
    root_help = runner.invoke(app, ["--help"])
    assert root_help.exit_code == EXIT_OK
    assert "mcp" in root_help.stdout
    assert "_guard" not in root_help.stdout

    mcp_help = runner.invoke(app, ["mcp", "--help"])
    assert mcp_help.exit_code == EXIT_OK
    for flag in (
        "--roots",
        "--shadow-only",
        "--redact",
        "--read-only",
        "--i-understand-data-leaves-machine",
    ):
        assert flag in mcp_help.stdout


@pytest.mark.unit
def test_messages_and_redact_path_display() -> None:
    """Bilingual messages resolve cleanly and path redaction hides directories by default."""
    assert validate_lang(" VI ") == "vi"
    assert validate_lang("EN") == "en"
    assert msg("col_metric", "vi") == "Chỉ tiêu"
    assert msg("col_metric", "en") == "Metric"
    assert "xlsx" in msg("err_invalid_format", "en", fmt="pdf")

    assert redact_path_display("/secret/client/inv01.xml", verbose_unsafe=False) == "inv01.xml"
    assert (
        redact_path_display("/secret/client/inv01.xml", verbose_unsafe=True)
        == "/secret/client/inv01.xml"
    )
    assert (
        redact_path_display("/secret/batch.zip!/nested/inv02.xml", verbose_unsafe=False)
        == "batch.zip!/inv02.xml"
    )


@pytest.mark.unit
def test_resolve_out_dir_with_fixed_clock(tmp_path: Path) -> None:
    """`resolve_out_dir` uses injected `clock_fn`, deduplicates collisions, and avoids rmtree."""
    fixed_clock = lambda: datetime(2026, 12, 21, 9, 30, 45)  # noqa: E731

    fresh = tmp_path / "fresh"
    assert (
        resolve_out_dir(fresh, expected_files=["a.json"], overwrite=False, clock_fn=fixed_clock)
        == fresh
    )
    assert fresh.is_dir()

    # Existing unrelated file does NOT trigger timestamp subdir when expected_files are absent
    (fresh / "keep.txt").write_text("keep", encoding="utf-8")
    assert (
        resolve_out_dir(fresh, expected_files=["a.json"], overwrite=False, clock_fn=fixed_clock)
        == fresh
    )

    # Empty expected_files triggers timestamp subdir on non-empty dir
    sub_nonempty = resolve_out_dir(fresh, expected_files=[], overwrite=False, clock_fn=fixed_clock)
    assert sub_nonempty == fresh / "20261221_093045"
    assert sub_nonempty.is_dir()

    # Existing expected file triggers collision suffix _1, _2
    (fresh / "a.json").write_text("{}", encoding="utf-8")
    sub_1 = resolve_out_dir(fresh, expected_files=["a.json"], overwrite=False, clock_fn=fixed_clock)
    assert sub_1 == fresh / "20261221_093045_1"
    sub_2 = resolve_out_dir(fresh, expected_files=["a.json"], overwrite=False, clock_fn=fixed_clock)
    assert sub_2 == fresh / "20261221_093045_2"

    # overwrite=True returns base dir without deleting unrelated files
    overwritten = resolve_out_dir(
        fresh, expected_files=["a.json"], overwrite=True, clock_fn=fixed_clock
    )
    assert overwritten == fresh
    assert (fresh / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.unit
def test_configure_windows_utf8_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """`configure_windows_utf8` calls reconfigure safely and ignores unsupported streams."""
    calls: list[tuple[str, str]] = []

    class GoodStream:
        def reconfigure(self, *, encoding: str, errors: str) -> None:
            calls.append((encoding, errors))

    class BadStream:
        def reconfigure(self, *, encoding: str, errors: str) -> None:
            raise io.UnsupportedOperation("not supported")

    class NoReconfigureStream:
        name = "virtual"

    monkeypatch.setattr(sys, "stdout", GoodStream())
    monkeypatch.setattr(sys, "stderr", BadStream())
    configure_windows_utf8()
    assert calls == [("utf-8", "replace")]

    monkeypatch.setattr(sys, "stdout", NoReconfigureStream())
    monkeypatch.setattr(sys, "stderr", NoReconfigureStream())
    configure_windows_utf8()


@pytest.mark.unit
def test_all_six_exit_codes_clirunner_and_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify exit codes 0, 1, 2, 3, 4, 130 via BOTH `CliRunner` and `main()`."""
    runner = CliRunner()

    # 0: clean version & clean parse
    assert runner.invoke(app, ["--version"]).exit_code == EXIT_OK
    assert main(["--version"]) == EXIT_OK

    # 1: strict parse on corrupt XML
    bad_xml = tmp_path / "broken.xml"
    bad_xml.write_text("<broken", encoding="utf-8")
    assert runner.invoke(app, ["parse", str(bad_xml), "--strict"]).exit_code == EXIT_FINDINGS
    assert main(["parse", str(bad_xml), "--strict"]) == EXIT_FINDINGS

    # 2: invalid CLI options
    for bad_args in (
        ["parse", str(SYNTH_CLEAN_XML), "--format", "docx"],
        ["parse", str(SYNTH_CLEAN_XML), "--workers", "0"],
        ["parse", str(SYNTH_CLEAN_XML), "--lang", "fr"],
        ["audit", str(SYNTH_CLEAN_XML), "--fail-on", "critical"],
    ):
        assert runner.invoke(app, bad_args).exit_code == EXIT_USAGE
        assert main(bad_args) == EXIT_USAGE

    # 3: missing input path & PermissionError (Excel lock hint) & ConfigurationError & OSError
    missing = tmp_path / "does_not_exist.xml"
    assert runner.invoke(app, ["parse", str(missing)]).exit_code == EXIT_INPUT_ERROR
    assert main(["parse", str(missing)]) == EXIT_INPUT_ERROR

    def _raise_perm(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("locked by Excel")

    monkeypatch.setattr("vn_invoice_mcp.cli.parse_cmd.load_invoices", _raise_perm)
    res_perm = runner.invoke(app, ["parse", str(SYNTH_CLEAN_XML)])
    assert res_perm.exit_code == EXIT_INPUT_ERROR
    assert "Excel" in res_perm.stderr
    assert main(["parse", str(SYNTH_CLEAN_XML)]) == EXIT_INPUT_ERROR

    def _raise_oserror(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk read failed")

    monkeypatch.setattr("vn_invoice_mcp.cli.parse_cmd.load_invoices", _raise_oserror)
    res_os = runner.invoke(app, ["parse", str(SYNTH_CLEAN_XML), "--lang", "en"])
    assert res_os.exit_code == EXIT_INPUT_ERROR
    assert "OSError" in res_os.stderr
    assert main(["parse", str(SYNTH_CLEAN_XML), "--lang", "en"]) == EXIT_INPUT_ERROR

    # 4: unexpected internal error (must NOT leak sensitive business detail)
    def _raise_secret(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("SECRET_BUSINESS_CANARY_9988")

    monkeypatch.setattr("vn_invoice_mcp.cli.parse_cmd.load_invoices", _raise_secret)
    res_int = runner.invoke(app, ["parse", str(SYNTH_CLEAN_XML)])
    assert res_int.exit_code == EXIT_INTERNAL_ERROR
    assert "SECRET_BUSINESS_CANARY_9988" not in res_int.stdout
    assert "SECRET_BUSINESS_CANARY_9988" not in res_int.stderr
    assert main(["parse", str(SYNTH_CLEAN_XML)]) == EXIT_INTERNAL_ERROR

    # 130: KeyboardInterrupt caught inside @guarded
    def _raise_kb(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt()

    monkeypatch.setattr("vn_invoice_mcp.cli.parse_cmd.load_invoices", _raise_kb)
    assert runner.invoke(app, ["parse", str(SYNTH_CLEAN_XML)]).exit_code == EXIT_INTERRUPTED
    assert main(["parse", str(SYNTH_CLEAN_XML)]) == EXIT_INTERRUPTED

    # Direct @guarded test for KeyboardInterrupt & typer.Exit passthrough
    test_app = typer.Typer()

    @test_app.command()
    @guarded
    def kb_cmd() -> None:
        raise KeyboardInterrupt()

    assert runner.invoke(test_app, []).exit_code == EXIT_INTERRUPTED

    cli_app_mod = importlib.import_module("vn_invoice_mcp.cli.app")

    # main() handling KeyboardInterrupt, SystemExit(None), SystemExit("err"), and normal return
    def _app_kb(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr(cli_app_mod, "app", _app_kb)
    assert main(["--version"]) == EXIT_INTERRUPTED

    def _app_exit_none(*args: Any, **kwargs: Any) -> None:
        raise SystemExit(None)

    monkeypatch.setattr(cli_app_mod, "app", _app_exit_none)
    assert main(["--version"]) == EXIT_OK

    def _app_exit_str(*args: Any, **kwargs: Any) -> None:
        raise SystemExit("text error")

    monkeypatch.setattr(cli_app_mod, "app", _app_exit_str)
    assert main(["--version"]) == EXIT_FINDINGS

    def _app_noop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(cli_app_mod, "app", _app_noop)
    assert main(["--version"]) == EXIT_OK


@pytest.mark.unit
def test_subprocess_windows_cp1252_vietnamese_no_unicode_error() -> None:
    """Running under cp1252 with PYTHONUTF8=0 activates UTF-8 reconfigure and prints Vietnamese."""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "0"
    env["PYTHONIOENCODING"] = "cp1252"

    proc_help = subprocess.run(
        [sys.executable, "-m", "vn_invoice_mcp", "--help"],
        env=env,
        capture_output=True,
        check=False,
    )
    assert proc_help.returncode == EXIT_OK
    decoded_help = proc_help.stdout.decode("utf-8")
    assert "kiểm toán hóa đơn điện tử Việt Nam" in decoded_help
    assert b"UnicodeEncodeError" not in proc_help.stderr

    proc_parse = subprocess.run(
        [sys.executable, "-m", "vn_invoice_mcp", "parse", str(SYNTH_CLEAN_XML)],
        env=env,
        capture_output=True,
        check=False,
    )
    assert proc_parse.returncode == EXIT_OK
    decoded_parse = proc_parse.stdout.decode("utf-8")
    assert "hóa đơn" in decoded_parse
    assert b"UnicodeEncodeError" not in proc_parse.stderr
