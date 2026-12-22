"""`vninv gui` command supporting headless `--job-file` IPC (Commit 1) and desktop UI."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from vn_invoice_mcp.cli.exit_codes import EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.output import emit_error
from vn_invoice_mcp.ui.controller import UiController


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
        exit_code = UiController().run_job_file(job_file, result_path=result_file)
        if exit_code != EXIT_OK:
            raise typer.Exit(exit_code)
        return

    del paths
    emit_error("Chế độ giao diện desktop đang được hoàn thiện. Hãy dùng --job-file.")
    raise typer.Exit(EXIT_USAGE)


__all__ = ["gui_command"]
