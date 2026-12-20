"""Backward-compatible re-export of the `vninv` Typer app and `main()`."""

from __future__ import annotations

from vn_invoice_mcp.cli.app import app, main

__all__ = ["app", "main"]
