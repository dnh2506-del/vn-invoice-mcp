"""`vninv gui` command supporting headless `--job-file` IPC and offline Tkinter desktop UI."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from vn_invoice_mcp.cli.exit_codes import EXIT_OK
from vn_invoice_mcp.cli.guards import guarded


def _launch_gui(paths: list[str]) -> int:
    """Lazy-import `tk_app` so `--job-file` mode never imports `tkinter`."""
    from vn_invoice_mcp.ui.tk_app import launch_desktop_app

    return launch_desktop_app(initial_paths=paths)


@guarded
def gui_command(
    paths: Annotated[
        list[str] | None,
        typer.Argument(help="Danh sách file/thư mục đầu vào điền sẵn cho giao diện."),
    ] = None,
    job_file: Annotated[
        Path | None,
        typer.Option(
            "--job-file",
            help="Chạy tác vụ headless từ file JSON IPC và ghi job_result.json.",
        ),
    ] = None,
    result_file: Annotated[
        Path | None,
        typer.Option(
            "--result-file",
            help="Đường dẫn file kết quả JSON IPC (mặc định: job_result.json cạnh job file).",
        ),
    ] = None,
) -> None:
    """Mở giao diện desktop offline hoặc chạy tác vụ IPC qua `--job-file`."""
    if job_file is not None:
        from vn_invoice_mcp.ui.controller import UiController

        exit_code = UiController().run_job_file(job_file, result_path=result_file)
        if exit_code != EXIT_OK:
            raise typer.Exit(exit_code)
        return

    exit_code = _launch_gui(list(paths or ()))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


__all__ = ["_launch_gui", "gui_command"]
