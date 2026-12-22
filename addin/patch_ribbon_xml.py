"""Thin CLI wrapper invoking `inject_ribbon_custom_ui` to patch an `.xlam` Ribbon."""

from __future__ import annotations

import argparse
from pathlib import Path

from vn_invoice_mcp.ui.excel_addin import inject_ribbon_custom_ui


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and inject `customUI/customUI14.xml` into an `.xlam` archive."""
    parser = argparse.ArgumentParser(
        description="Inject VN Invoice customUI14.xml Ribbon into an .xlam workbook."
    )
    parser.add_argument("--input", dest="xlam_in", type=Path, required=True, help="Source .xlam")
    parser.add_argument("--output", dest="xlam_out", type=Path, required=True, help="Target .xlam")
    parser.add_argument(
        "--custom-ui",
        dest="custom_ui",
        type=Path,
        default=None,
        help="Optional customUI14.xml path (defaults to packaged asset).",
    )
    args = parser.parse_args(argv)
    ui_xml = args.custom_ui.read_text(encoding="utf-8") if args.custom_ui is not None else None
    inject_ribbon_custom_ui(args.xlam_in, args.xlam_out, custom_ui_xml=ui_xml)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
