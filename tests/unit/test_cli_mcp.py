"""Unit tests for `vninv mcp` CLI command, plain ANSI-free errors, and config wiring."""

from __future__ import annotations

import logging
import sys
import warnings
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app, main
from vn_invoice_mcp.cli.exit_codes import EXIT_INTERRUPTED, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.mcp_cmd import (
    _configure_stdio_logging_and_warnings,
    _run_stdio_server,
    build_mcp_config_from_cli,
)
from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.server import VnInvoiceMcpServer

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.unit
def test_mcp_help_and_visibility() -> None:
    """`vninv --help` shows `mcp` and hides `_guard`; `vninv mcp --help` has no ANSI codes."""
    runner = CliRunner()

    root_help = runner.invoke(app, ["--help"])
    assert root_help.exit_code == EXIT_OK
    assert "mcp" in root_help.stdout
    assert "_guard" not in root_help.stdout

    mcp_help = runner.invoke(app, ["mcp", "--help"])
    assert mcp_help.exit_code == EXIT_OK
    assert "\x1b[" not in mcp_help.stdout
    assert "\x1b[" not in mcp_help.stderr
    for flag in (
        "--roots",
        "--shadow-only",
        "--redact",
        "--read-only",
        "--i-understand-data-leaves-machine",
        "--max-response-bytes",
        "--tool-timeout",
    ):
        assert flag in mcp_help.stdout


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_args",
    [
        ["mcp", "--roots", "C:\\"],
        ["mcp", "--redact", "invalid"],
        ["mcp", "--max-response-bytes", "0"],
        ["mcp", "--tool-timeout", "0"],
        ["mcp", "--max-response-bytes", "-5"],
        ["mcp", "--tool-timeout", "-1"],
    ],
)
def test_mcp_cli_config_errors_fail_closed_zero_stdout(
    bad_args: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Invalid CLI flags exit 2 with 0 bytes on stdout and plain ANSI-free stderr."""
    runner = CliRunner()
    res = runner.invoke(app, bad_args)
    assert res.exit_code == EXIT_USAGE
    assert res.stdout == ""
    assert res.stderr.strip() != ""
    assert "\x1b[" not in res.stderr

    rc = main(bad_args)
    captured = capsys.readouterr()
    assert rc == EXIT_USAGE
    assert captured.out == ""
    assert captured.err.strip() != ""
    assert "\x1b[" not in captured.err


@pytest.mark.unit
def test_mcp_cli_nonexistent_root_and_mcp_tool_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nonexistent root and `McpToolError` both fail closed with 0 bytes on stdout."""
    runner = CliRunner()
    missing = tmp_path / "does_not_exist_root"
    res = runner.invoke(app, ["mcp", "--roots", str(missing)])
    assert res.exit_code == EXIT_USAGE
    assert res.stdout == ""
    assert res.stderr.strip() != ""
    assert "\x1b[" not in res.stderr

    def _raise_mcp_error(**kwargs: Any) -> McpServerConfig:
        del kwargs
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="outside_roots")

    monkeypatch.setattr("vn_invoice_mcp.cli.mcp_cmd.build_mcp_config_from_cli", _raise_mcp_error)
    res_err = runner.invoke(app, ["mcp"])
    assert res_err.exit_code == EXIT_USAGE
    assert res_err.stdout == ""
    assert "E_PATH_DENIED" in res_err.stderr
    assert "\x1b[" not in res_err.stderr


@pytest.mark.unit
def test_mcp_cli_wiring_and_run_store_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI flags map accurately to `McpServerConfig` and clear `run_store` in `finally`."""
    dir1 = tmp_path / "root_a"
    dir2 = tmp_path / "root_b"
    dir1.mkdir()
    dir2.mkdir()

    captured_servers: list[VnInvoiceMcpServer] = []
    cleared_calls: list[str] = []

    def _fake_run_stdio(server: VnInvoiceMcpServer) -> None:
        captured_servers.append(server)
        orig_clear = server.state.run_store.clear

        def _tracked_clear() -> None:
            cleared_calls.append("cleared")
            orig_clear()

        monkeypatch.setattr(server.state.run_store, "clear", _tracked_clear)
        # Ensure MCPServer.__init__ RichHandler was replaced by plain StreamHandler.
        root_logger = logging.getLogger()
        assert all(type(handler) is logging.StreamHandler for handler in root_logger.handlers)

    monkeypatch.setattr("vn_invoice_mcp.cli.mcp_cmd._run_stdio_server", _fake_run_stdio)

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "mcp",
            "--roots",
            str(dir1),
            "--roots",
            str(dir2),
            "--shadow-only",
            "--redact",
            "PARTIAL",
            "--read-only",
            "--i-understand-data-leaves-machine",
            "--max-response-bytes",
            "150000",
            "--tool-timeout",
            "30",
        ],
    )
    assert res.exit_code == EXIT_OK
    assert res.stdout == ""
    assert len(captured_servers) == 1
    assert cleared_calls == ["cleared"]

    cfg = captured_servers[0].state.config
    assert cfg.roots == (dir1.resolve(), dir2.resolve())
    assert cfg.shadow_only is True
    assert cfg.redact_mode == "partial"
    assert cfg.read_only is True
    assert cfg.allow_data_leaves_machine is True
    assert cfg.max_response_bytes == 150_000
    assert cfg.tool_timeout_seconds == 30

    # KeyboardInterrupt exits 130 AND still clears run_store.
    kb_cleared: list[str] = []

    def _fake_run_kb(server: VnInvoiceMcpServer) -> None:
        orig_clear = server.state.run_store.clear

        def _tracked_clear() -> None:
            kb_cleared.append("cleared")
            orig_clear()

        monkeypatch.setattr(server.state.run_store, "clear", _tracked_clear)
        raise KeyboardInterrupt()

    monkeypatch.setattr("vn_invoice_mcp.cli.mcp_cmd._run_stdio_server", _fake_run_kb)
    res_kb = runner.invoke(app, ["mcp", "--roots", str(dir1)])
    assert res_kb.exit_code == EXIT_INTERRUPTED
    assert kb_cleared == ["cleared"]


@pytest.mark.unit
def test_build_mcp_config_implicit_cwd_and_bool_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty `roots` uses implicit `cwd`; bool values for integer options are rejected."""
    safe_cwd = REPO_ROOT / "tests"
    monkeypatch.setattr(Path, "cwd", lambda: safe_cwd)
    cfg = build_mcp_config_from_cli(roots=None)
    assert cfg.roots == (safe_cwd.resolve(),)

    with pytest.raises(Exception, match="--max-response-bytes"):
        build_mcp_config_from_cli(roots=[safe_cwd], max_response_bytes=True)
    with pytest.raises(Exception, match="--tool-timeout"):
        build_mcp_config_from_cli(roots=[safe_cwd], tool_timeout=False)


@pytest.mark.unit
def test_stdio_logging_warnings_and_run_helper(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Warnings are routed as plain ANSI-free stderr lines; `_run_stdio_server` uses stdio."""
    _configure_stdio_logging_and_warnings()
    warnings.warn(r"Warning from C:\secret\folder\invoice.xml", UserWarning, stacklevel=1)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "UserWarning" in captured.err
    assert "invoice.xml" in captured.err
    assert r"C:\secret\folder" not in captured.err
    assert "\x1b[" not in captured.err

    seen_transports: list[str] = []

    class _StubServer:
        def run(self, *, transport: str) -> None:
            seen_transports.append(transport)

    monkeypatch.setattr(sys, "argv", ["vninv"])
    _run_stdio_server(_StubServer())  # type: ignore[arg-type]
    assert seen_transports == ["stdio"]
