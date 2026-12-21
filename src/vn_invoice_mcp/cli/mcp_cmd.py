"""CLI command `vninv mcp` — hardened local `stdio` MCP server entrypoint.

Design invariants:
- Zero `float`, zero `print()`, zero ANSI escape codes on `stdout` or `stderr`.
- All configuration errors are written as plain shortened text to `sys.stderr` with
  `stdout` remaining strictly 0 bytes, exiting with `EXIT_USAGE` (2).
- Logging and Python `warnings` are routed strictly to `sys.stderr` both before AND after
  `create_mcp_server(...)` (defeating `MCPServer.__init__`'s default `RichHandler`).
- `run_store.clear()` is always invoked in `finally` on normal exit, EOF, or `KeyboardInterrupt`.
"""

from __future__ import annotations

import logging
import sys
import warnings
from pathlib import Path
from typing import Annotated, Any, TextIO, cast

import typer

from vn_invoice_mcp.cli.exit_codes import EXIT_INTERRUPTED, EXIT_USAGE
from vn_invoice_mcp.cli.output import configure_windows_utf8
from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.mcp_server.config import (
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TOOL_TIMEOUT_SECONDS,
    VALID_REDACT_MODES,
    McpServerConfig,
    RedactMode,
)
from vn_invoice_mcp.mcp_server.errors import McpToolError, format_error_payload
from vn_invoice_mcp.mcp_server.server import VnInvoiceMcpServer, create_mcp_server
from vn_invoice_mcp.recon.report_xlsx import shorten_report_paths


class PlainMcpCommand(typer.core.TyperCommand):
    """Typer/Click command subclass disabling Rich markup and ANSI output for `vninv mcp`."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["rich_markup_mode"] = None
        super().__init__(*args, **kwargs)


def _emit_plain_stderr(message: str) -> None:
    """Write a single ANSI-free, path-shortened error line directly to `sys.stderr`."""
    cleaned = shorten_report_paths(message).replace("\r", " ").strip()
    sys.stderr.write(f"{cleaned}\n")
    sys.stderr.flush()


def _plain_showwarning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    """Route warnings as plain single-line text to `sys.stderr` (never `stdout`, never ANSI)."""
    del file, line
    short_file = shorten_report_paths(filename)
    short_msg = shorten_report_paths(str(message)).replace("\r", " ").replace("\n", " ").strip()
    sys.stderr.write(f"WARNING {category.__name__} ({short_file}:{lineno}): {short_msg}\n")
    sys.stderr.flush()


def _configure_stdio_logging_and_warnings() -> None:
    """Ensure UTF-8 streams and plain `stderr`-only logging and warnings."""
    configure_windows_utf8()
    logging.basicConfig(
        level=logging.ERROR,
        stream=sys.stderr,
        format="%(levelname)s: %(message)s",
        force=True,
    )
    warnings.showwarning = _plain_showwarning


def build_mcp_config_from_cli(
    *,
    roots: list[Path] | None = None,
    shadow_only: bool = False,
    redact: str = "strict",
    read_only: bool = False,
    i_understand_data_leaves_machine: bool = False,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    tool_timeout: int = DEFAULT_TOOL_TIMEOUT_SECONDS,
) -> McpServerConfig:
    """Validate CLI options manually and build an immutable `McpServerConfig`."""
    normalized_redact = redact.strip().casefold()
    if normalized_redact not in VALID_REDACT_MODES:
        raise ConfigurationError("Invalid --redact value; expected one of: strict, partial, off.")
    if (
        isinstance(max_response_bytes, bool)
        or not isinstance(max_response_bytes, int)
        or max_response_bytes <= 0
    ):
        raise ConfigurationError("--max-response-bytes must be a positive integer.")
    if isinstance(tool_timeout, bool) or not isinstance(tool_timeout, int) or tool_timeout <= 0:
        raise ConfigurationError("--tool-timeout must be a positive integer.")

    resolved_roots: tuple[Path, ...] = () if not roots else tuple(roots)
    return McpServerConfig(
        roots=resolved_roots,
        shadow_only=shadow_only,
        redact_mode=cast(RedactMode, normalized_redact),
        read_only=read_only,
        allow_data_leaves_machine=i_understand_data_leaves_machine,
        max_response_bytes=max_response_bytes,
        tool_timeout_seconds=tool_timeout,
    )


def _run_stdio_server(server: VnInvoiceMcpServer) -> None:
    """Execute the MCP server over `stdio` transport."""
    server.run(transport="stdio")


def mcp_command(
    roots: Annotated[
        list[Path] | None,
        typer.Option(
            "--roots",
            help=(
                "Thư mục gốc được phép đọc/ghi (có thể lặp lại nhiều lần). "
                "Nên truyền tường minh tới thư mục dữ liệu cụ thể."
            ),
        ),
    ] = None,
    shadow_only: Annotated[
        bool,
        typer.Option(
            "--shadow-only",
            help="Chỉ cho phép truy cập dữ liệu giả có shadow.manifest.json hợp lệ.",
        ),
    ] = False,
    redact: Annotated[
        str,
        typer.Option(
            "--redact",
            help="Chế độ che dữ liệu nhạy cảm: strict (mặc định), partial, hoặc off.",
        ),
    ] = "strict",
    read_only: Annotated[
        bool,
        typer.Option(
            "--read-only",
            help="Chặn mọi thao tác ghi file trên đĩa (generate_shadow_data, recon có out).",
        ),
    ] = False,
    i_understand_data_leaves_machine: Annotated[
        bool,
        typer.Option(
            "--i-understand-data-leaves-machine",
            help="Cho phép --redact off trên dữ liệu thật (chỉ dùng khi chấp nhận rủi ro).",
        ),
    ] = False,
    max_response_bytes: Annotated[
        int,
        typer.Option(
            "--max-response-bytes",
            help="Trần kích thước wire (UTF-8 bytes) cho mỗi phản hồi MCP (mặc định: 200000).",
        ),
    ] = DEFAULT_MAX_RESPONSE_BYTES,
    tool_timeout: Annotated[
        int,
        typer.Option(
            "--tool-timeout",
            help="Thời gian chờ tối đa (giây) cho mỗi lời gọi tool (mặc định: 60).",
        ),
    ] = DEFAULT_TOOL_TIMEOUT_SECONDS,
) -> None:
    """Chạy MCP Server cục bộ qua stdio (offline, sandbox đường dẫn, redact strict mặc định)."""
    configure_windows_utf8()
    try:
        config = build_mcp_config_from_cli(
            roots=roots,
            shadow_only=shadow_only,
            redact=redact,
            read_only=read_only,
            i_understand_data_leaves_machine=i_understand_data_leaves_machine,
            max_response_bytes=max_response_bytes,
            tool_timeout=tool_timeout,
        )
    except McpToolError as exc:
        payload = format_error_payload(exc)
        _emit_plain_stderr(f"{payload['code']}: {payload['message_en']}")
        raise typer.Exit(EXIT_USAGE) from None
    except (ConfigurationError, ValueError) as exc:
        _emit_plain_stderr(str(exc))
        raise typer.Exit(EXIT_USAGE) from None

    _configure_stdio_logging_and_warnings()
    server = create_mcp_server(config)
    # Re-apply after create_mcp_server() because MCPServer.__init__ installs RichHandler.
    _configure_stdio_logging_and_warnings()
    try:
        _run_stdio_server(server)
    except KeyboardInterrupt:
        raise typer.Exit(EXIT_INTERRUPTED) from None
    finally:
        server.state.run_store.clear()


__all__ = ["PlainMcpCommand", "build_mcp_config_from_cli", "mcp_command"]
