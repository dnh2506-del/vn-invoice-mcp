"""Three-tier fuzzy reconciliation engine, Excel/CSV source profiles, and diff explanation."""

from __future__ import annotations

from vn_invoice_mcp.recon.profiles import (
    DEFAULT_FIELD_CATALOG,
    DEFAULT_FUZZY_HEADER_THRESHOLD,
    ColumnMappingCandidate,
    HeaderDetectionResult,
    SheetInspectReport,
    SourceInspectResult,
    detect_header_row,
    dump_profile_yaml,
    inspect_source,
    load_profile,
    load_profile_from_yaml,
)
from vn_invoice_mcp.recon.sources import (
    DEFAULT_MAX_SPREADSHEET_BYTES,
    BlockSummary,
    SheetGrid,
    SourceLoadResult,
    TotalRowRecord,
    WorkbookData,
    extract_rows_from_workbook,
    load_source,
    read_spreadsheet,
)

__all__ = [
    "DEFAULT_FIELD_CATALOG",
    "DEFAULT_FUZZY_HEADER_THRESHOLD",
    "DEFAULT_MAX_SPREADSHEET_BYTES",
    "BlockSummary",
    "ColumnMappingCandidate",
    "HeaderDetectionResult",
    "SheetGrid",
    "SheetInspectReport",
    "SourceInspectResult",
    "SourceLoadResult",
    "TotalRowRecord",
    "WorkbookData",
    "detect_header_row",
    "dump_profile_yaml",
    "extract_rows_from_workbook",
    "inspect_source",
    "load_profile",
    "load_profile_from_yaml",
    "load_source",
    "read_spreadsheet",
]
