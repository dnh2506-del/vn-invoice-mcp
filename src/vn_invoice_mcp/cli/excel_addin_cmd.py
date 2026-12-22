"""`vninv excel-addin` commands: `install`, `export-source`, and `patch-ribbon`."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from vn_invoice_mcp.cli.exit_codes import EXIT_OK
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.output import emit_error

excel_addin_app = typer.Typer(
    name="excel-addin",
    help="Xuất mã nguồn VBA/Ribbon, vá OOXML customUI14.xml và cài đặt Excel Add-in (.xlam).",
    no_args_is_help=False,
    add_completion=False,
)


@excel_addin_app.callback(invoke_without_command=True)
def excel_addin_root(ctx: typer.Context) -> None:
    """Hiển thị hướng dẫn khi gọi `vninv excel-addin` không kèm lệnh con."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(EXIT_OK)


@excel_addin_app.command(
    "install",
    help="Kiểm tra .xlam (có xl/vbaProject.bin), đối chiếu SHA-256, chép và gỡ MotW.",
)
@guarded
def excel_addin_install_command(
    from_file: Annotated[
        Path,
        typer.Option("--from-file", help="Đường dẫn file .xlam nguồn."),
    ],
    sha256: Annotated[
        str | None,
        typer.Option("--sha256", help="Mã SHA-256 mong đợi (64 ký tự hex, tùy chọn)."),
    ] = None,
    dest_dir: Annotated[
        Path | None,
        typer.Option("--dest-dir", help="Thư mục AddIns đích (mặc định %APPDATA% Excel AddIns)."),
    ] = None,
) -> None:
    """Cài đặt Excel Add-in `.xlam` an toàn."""
    from vn_invoice_mcp.ui.excel_addin import install_excel_addin
    from vn_invoice_mcp.ui.job_protocol import JobProtocolError

    try:
        result = install_excel_addin(
            from_file,
            expected_sha256=sha256,
            dest_dir=dest_dir,
        )
    except JobProtocolError as exc:
        emit_error(exc.message_vi)
        raise typer.Exit(exc.exit_code) from exc

    typer.echo(f"Đã cài Excel Add-in: {result.installed_path}")
    typer.echo(f"SHA-256: {result.sha256}")


@excel_addin_app.command(
    "export-source",
    help="Xuất VnInvRibbon.bas (giữ nguyên CRLF) và customUI14.xml ra thư mục đích.",
)
@guarded
def excel_addin_export_source_command(
    out_dir: Annotated[
        Path,
        typer.Option("--out-dir", "-o", help="Thư mục xuất mã nguồn add-in."),
    ],
) -> None:
    """Xuất nguyên byte tài nguyên `VnInvRibbon.bas` và `customUI14.xml`."""
    from vn_invoice_mcp.ui.excel_addin import export_addin_sources
    from vn_invoice_mcp.ui.job_protocol import JobProtocolError

    try:
        written = export_addin_sources(out_dir)
    except JobProtocolError as exc:
        emit_error(exc.message_vi)
        raise typer.Exit(exc.exit_code) from exc

    for path in written:
        typer.echo(f"Đã xuất: {path}")


@excel_addin_app.command(
    "patch-ribbon",
    help="Tiêm customUI/customUI14.xml vào file .xlam (giữ nguyên xl/vbaProject.bin).",
)
@guarded
def excel_addin_patch_ribbon_command(
    xlam_input: Annotated[
        Path,
        typer.Option("--input", "-i", help="File .xlam đầu vào."),
    ],
    xlam_output: Annotated[
        Path,
        typer.Option("--output", "-o", help="File .xlam đầu ra."),
    ],
    custom_ui: Annotated[
        Path | None,
        typer.Option("--custom-ui", help="Đường dẫn customUI14.xml tùy chỉnh (tùy chọn)."),
    ] = None,
) -> None:
    """Vá OOXML Ribbon cho `.xlam` một cách idempotent."""
    from vn_invoice_mcp.ui.excel_addin import inject_ribbon_custom_ui
    from vn_invoice_mcp.ui.job_protocol import JobProtocolError

    try:
        ui_xml = custom_ui.read_text(encoding="utf-8") if custom_ui is not None else None
        patched = inject_ribbon_custom_ui(xlam_input, xlam_output, custom_ui_xml=ui_xml)
    except JobProtocolError as exc:
        emit_error(exc.message_vi)
        raise typer.Exit(exc.exit_code) from exc

    typer.echo(f"Đã vá Ribbon thành công: {patched}")


__all__ = [
    "excel_addin_app",
    "excel_addin_export_source_command",
    "excel_addin_install_command",
    "excel_addin_patch_ribbon_command",
]
