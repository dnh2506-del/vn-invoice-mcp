"""Module entrypoint enabling `python -m vn_invoice_mcp`."""

from __future__ import annotations

from vn_invoice_mcp.cli.app import main

if __name__ == "__main__":
    raise SystemExit(main())
