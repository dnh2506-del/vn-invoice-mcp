"""Entry point for the `vninv` command-line interface."""

from __future__ import annotations

from typing import Annotated

import typer

from vn_invoice_mcp import __version__

app = typer.Typer(
    name="vninv",
    help=(
        "Công cụ đọc, kiểm toán hóa đơn điện tử Việt Nam, đối soát công nợ "
        "và sinh dữ liệu shadow an toàn."
    ),
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"vn-invoice-mcp {__version__}")
        raise typer.Exit()


@app.callback()
def root_options(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Hiển thị phiên bản của vn-invoice-mcp và thoát.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Root CLI options for vninv."""
    _ = version


def main() -> None:
    """Run the `vninv` CLI application."""
    app()


if __name__ == "__main__":
    main()
