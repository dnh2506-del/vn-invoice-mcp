"""`vninv desktop` commands installing/checking/removing Windows `.lnk` shortcuts."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from vn_invoice_mcp.cli.exit_codes import EXIT_OK
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.output import emit_error

desktop_app = typer.Typer(
    name="desktop",
    help="Quản lý shortcut Desktop và SendTo (.lnk) mở giao diện offline không nháy CMD.",
    no_args_is_help=False,
    add_completion=False,
)


@desktop_app.callback(invoke_without_command=True)
def desktop_root(ctx: typer.Context) -> None:
    """Hiển thị hướng dẫn khi gọi `vninv desktop` không kèm lệnh con."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(EXIT_OK)


@desktop_app.command("install", help="Tạo shortcut Desktop và/hoặc SendTo (.lnk).")
@guarded
def desktop_install_command(
    sendto_only: Annotated[
        bool,
        typer.Option("--sendto-only", help="Chỉ tạo shortcut trong thư mục SendTo."),
    ] = False,
    desktop_only: Annotated[
        bool,
        typer.Option("--desktop-only", help="Chỉ tạo shortcut trên Desktop."),
    ] = False,
    desktop_dir: Annotated[
        Path | None,
        typer.Option("--desktop-dir", help="Ghi đè thư mục Desktop đích (tùy chọn)."),
    ] = None,
    sendto_dir: Annotated[
        Path | None,
        typer.Option("--sendto-dir", help="Ghi đè thư mục SendTo đích (tùy chọn)."),
    ] = None,
) -> None:
    """Cài đặt shortcut `.lnk` dùng `pythonw.exe -m vn_invoice_mcp gui`."""
    from vn_invoice_mcp.ui.desktop_shortcut import install_desktop_shortcuts
    from vn_invoice_mcp.ui.job_protocol import JobProtocolError

    try:
        result = install_desktop_shortcuts(
            sendto_only=sendto_only,
            desktop_only=desktop_only,
            desktop_dir=desktop_dir,
            sendto_dir=sendto_dir,
        )
    except JobProtocolError as exc:
        emit_error(exc.message_vi)
        raise typer.Exit(exc.exit_code) from exc

    for path in result.installed_paths:
        typer.echo(f"Đã tạo shortcut: {path}")


@desktop_app.command("status", help="Kiểm tra trạng thái shortcut Desktop và SendTo.")
@guarded
def desktop_status_command(
    desktop_dir: Annotated[
        Path | None,
        typer.Option("--desktop-dir", help="Ghi đè thư mục Desktop kiểm tra (tùy chọn)."),
    ] = None,
    sendto_dir: Annotated[
        Path | None,
        typer.Option("--sendto-dir", help="Ghi đè thư mục SendTo kiểm tra (tùy chọn)."),
    ] = None,
) -> None:
    """Hiển thị trạng thái tồn tại của shortcut `.lnk`."""
    from vn_invoice_mcp.ui.desktop_shortcut import desktop_shortcuts_status
    from vn_invoice_mcp.ui.job_protocol import JobProtocolError

    try:
        status = desktop_shortcuts_status(desktop_dir=desktop_dir, sendto_dir=sendto_dir)
    except JobProtocolError as exc:
        emit_error(exc.message_vi)
        raise typer.Exit(exc.exit_code) from exc

    typer.echo(f"Desktop: {'OK' if status.desktop_exists else 'MISSING'} ({status.desktop_path})")
    typer.echo(f"SendTo:  {'OK' if status.sendto_exists else 'MISSING'} ({status.sendto_path})")


@desktop_app.command("uninstall", help="Gỡ shortcut Desktop và SendTo (.lnk).")
@guarded
def desktop_uninstall_command(
    desktop_dir: Annotated[
        Path | None,
        typer.Option("--desktop-dir", help="Ghi đè thư mục Desktop đích (tùy chọn)."),
    ] = None,
    sendto_dir: Annotated[
        Path | None,
        typer.Option("--sendto-dir", help="Ghi đè thư mục SendTo đích (tùy chọn)."),
    ] = None,
) -> None:
    """Gỡ bỏ shortcut `.lnk` an toàn."""
    from vn_invoice_mcp.ui.desktop_shortcut import uninstall_desktop_shortcuts
    from vn_invoice_mcp.ui.job_protocol import JobProtocolError

    try:
        result = uninstall_desktop_shortcuts(desktop_dir=desktop_dir, sendto_dir=sendto_dir)
    except JobProtocolError as exc:
        emit_error(exc.message_vi)
        raise typer.Exit(exc.exit_code) from exc

    if not result.removed_paths:
        typer.echo("Không có shortcut nào để gỡ.")
        return
    for path in result.removed_paths:
        typer.echo(f"Đã gỡ shortcut: {path}")


__all__ = [
    "desktop_app",
    "desktop_install_command",
    "desktop_status_command",
    "desktop_uninstall_command",
]
