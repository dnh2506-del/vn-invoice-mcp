"""Safe Rich console output, Windows UTF-8 setup, JSON emitter, and path redaction."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from vn_invoice_mcp.cli.messages import Lang, msg


def configure_windows_utf8() -> None:
    """Safely switch stdout/stderr to UTF-8 on Windows without breaking virtual streams."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, io.UnsupportedOperation, ValueError):
            continue


def make_console(*, stderr: bool = False) -> Console:
    """Create a Rich Console respecting `NO_COLOR` with soft wrapping enabled."""
    return Console(stderr=stderr, soft_wrap=True)


def emit_json(payload: dict[str, Any]) -> None:
    """Write strictly valid, ANSI-free sorted JSON to stdout (no-op when stdout is None)."""
    if sys.stdout is None:
        return
    rendered = json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    sys.stdout.write(rendered)
    sys.stdout.flush()


def emit_error(text: str) -> None:
    """Write a bold red escaped error message to stderr (no-op when stderr is None)."""
    if sys.stderr is None:
        return
    console = make_console(stderr=True)
    console.print(f"[bold red]{escape(text)}[/bold red]")


def emit_verbose_unsafe_warning(lang: Lang) -> None:
    """Emit a red warning on stderr whenever `--verbose-unsafe` is enabled."""
    emit_error(msg("verbose_unsafe_warning", lang))


def emit_kv_table(title: str, rows: list[tuple[str, str]], *, lang: Lang) -> None:
    """Render a compact two-column Rich summary table to stdout."""
    console = make_console(stderr=False)
    table = Table(title=title, show_header=True, header_style="bold cyan")
    table.add_column(msg("col_metric", lang), style="bold")
    table.add_column(msg("col_value", lang))
    for label, value in rows:
        table.add_row(escape(label), escape(value))
    console.print(table)


def redact_path_display(raw_path: str, *, verbose_unsafe: bool) -> str:
    """Return full path only under `--verbose-unsafe`; otherwise return safe basename(s)."""
    if verbose_unsafe:
        return raw_path
    if "!/" in raw_path:
        outer, inner = raw_path.split("!/", 1)
        return f"{Path(outer).name}!/{Path(inner).name}"
    return Path(raw_path).name


__all__ = [
    "configure_windows_utf8",
    "emit_error",
    "emit_json",
    "emit_kv_table",
    "emit_verbose_unsafe_warning",
    "make_console",
    "redact_path_display",
]
