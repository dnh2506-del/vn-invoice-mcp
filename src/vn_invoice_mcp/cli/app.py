"""Root Typer application and `main()` entry point for the `vninv` CLI."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

import typer

from vn_invoice_mcp import __version__
from vn_invoice_mcp.cli.audit_cmd import audit_command
from vn_invoice_mcp.cli.desktop_cmd import desktop_app
from vn_invoice_mcp.cli.doctor_cmd import doctor_command
from vn_invoice_mcp.cli.excel_addin_cmd import excel_addin_app
from vn_invoice_mcp.cli.exit_codes import EXIT_FINDINGS, EXIT_INTERRUPTED, EXIT_OK
from vn_invoice_mcp.cli.export_accounting_cmd import export_accounting_command
from vn_invoice_mcp.cli.gui_cmd import gui_command
from vn_invoice_mcp.cli.init_cmd import guard_command, init_command
from vn_invoice_mcp.cli.mcp_cmd import PlainMcpCommand, mcp_command
from vn_invoice_mcp.cli.output import configure_windows_utf8, emit_json
from vn_invoice_mcp.cli.parse_cmd import parse_command
from vn_invoice_mcp.cli.profile_cmd import profile_app
from vn_invoice_mcp.cli.recon_3way_cmd import recon_3way_command
from vn_invoice_mcp.cli.recon_cmd import recon_app
from vn_invoice_mcp.cli.recon_cnb_cmd import recon_cnb_command
from vn_invoice_mcp.cli.shadow_cmd import shadow_app

app = typer.Typer(
    name="vninv",
    help=(
        "Công cụ đọc, kiểm toán hóa đơn điện tử Việt Nam, đối soát công nợ "
        "và sinh dữ liệu shadow an toàn."
    ),
    no_args_is_help=False,
    add_completion=False,
)


@app.callback(invoke_without_command=True)
def root_options(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Hiển thị phiên bản của vn-invoice-mcp và thoát.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Xuất JSON hợp lệ cho --version.",
        ),
    ] = False,
) -> None:
    """Tùy chọn gốc của `vninv`."""
    if version:
        if json_output:
            emit_json({"name": "vn-invoice-mcp", "version": __version__})
        else:
            typer.echo(f"vn-invoice-mcp {__version__}")
        raise typer.Exit(EXIT_OK)
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(EXIT_OK)


app.command(
    "parse",
    help="Đọc và trích xuất dữ liệu hóa đơn điện tử XML/ZIP an toàn (offline).",
)(parse_command)
app.command(
    "audit",
    help="Kiểm toán toán học và tuân thủ A001-A020 cho lô hóa đơn điện tử.",
)(audit_command)
app.add_typer(recon_app, name="recon")
app.command(
    "recon-3way",
    help="Đối soát 3 chiều: Hóa đơn XML <-> Sổ công nợ <-> Sao kê ngân hàng.",
)(recon_3way_command)
app.command(
    "recon-cnb",
    help="Đối soát C&B 2 tầng: Bảng lương <-> C12-TS / D02-LT <-> Batch / Sao kê NH.",
)(recon_cnb_command)
app.command(
    "export-accounting",
    help="Kết xuất hóa đơn XML sang mẫu Import MISA/Fast hoặc Bảng kê GTGT đầu vào.",
)(export_accounting_command)
app.add_typer(profile_app, name="profile")
app.add_typer(shadow_app, name="shadow")
app.command(
    "mcp",
    cls=PlainMcpCommand,
    context_settings={"color": False},
    help="Chạy MCP Server cục bộ qua stdio (offline, sandbox đường dẫn, redact strict mặc định).",
)(mcp_command)
app.command(
    "gui",
    help="Mở giao diện desktop offline (Tkinter) hoặc chạy tác vụ IPC qua --job-file.",
)(gui_command)
app.add_typer(desktop_app, name="desktop")
app.add_typer(excel_addin_app, name="excel-addin")
app.command(
    "doctor",
    help="Kiểm tra môi trường Python, thư viện, encoding console và quyền ghi thư mục tạm.",
)(doctor_command)
app.command(
    "init",
    help="Khởi tạo cấu hình mẫu, .gitignore an toàn và pre-commit.sample.",
)(init_command)
app.command("_guard", hidden=True)(guard_command)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `vninv` CLI application and return a normalized integer exit code."""
    configure_windows_utf8()
    try:
        app(args=list(argv) if argv is not None else None, prog_name="vninv")
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except SystemExit as exc:
        return (
            exc.code
            if isinstance(exc.code, int)
            else (EXIT_OK if exc.code is None else EXIT_FINDINGS)
        )
    return EXIT_OK


__all__ = ["app", "main"]
