"""Bank statement profiles, multi-format loader, and narration parser (M12A)."""

from __future__ import annotations

from vn_invoice_mcp.bank.loader import (
    DEFAULT_MAX_STATEMENT_BYTES,
    DEFAULT_MAX_STATEMENT_CELLS,
    DEFAULT_MAX_STATEMENT_ROWS,
    load_bank_statement,
    parse_bank_amount,
)
from vn_invoice_mcp.bank.memo_parser import ParsedBankMemo, parse_bank_memo
from vn_invoice_mcp.bank.models import (
    BANK_MESSAGES,
    BankColumnAliases,
    BankDiagnosticSpec,
    BankDirection,
    BankProfile,
    BankStatement,
    BankTransaction,
    build_bank_finding,
)
from vn_invoice_mcp.bank.profiles import (
    BUILTIN_BANK_CODES,
    BUILTIN_BANK_PROFILE_FILENAMES,
    iter_builtin_bank_profile_yaml_texts,
    load_all_builtin_bank_profiles,
    load_bank_profile,
    load_bank_profile_from_yaml,
)
from vn_invoice_mcp.bank.report_3way import (
    SUPPORTED_3WAY_FORMATS,
    THREE_WAY_OUTPUT_FILENAMES,
    ThreeWayReportFormat,
    write_three_way_reports,
)
from vn_invoice_mcp.bank.three_way import (
    BankFlowMode,
    BankSideItem,
    ThreeWayConfig,
    ThreeWayMatch,
    ThreeWayReasonCode,
    ThreeWayResult,
    ThreeWayStatus,
    ThreeWaySummary,
    reconcile_three_way,
)

__all__ = [
    "BANK_MESSAGES",
    "BUILTIN_BANK_CODES",
    "BUILTIN_BANK_PROFILE_FILENAMES",
    "DEFAULT_MAX_STATEMENT_BYTES",
    "DEFAULT_MAX_STATEMENT_CELLS",
    "DEFAULT_MAX_STATEMENT_ROWS",
    "SUPPORTED_3WAY_FORMATS",
    "THREE_WAY_OUTPUT_FILENAMES",
    "BankColumnAliases",
    "BankDiagnosticSpec",
    "BankDirection",
    "BankFlowMode",
    "BankProfile",
    "BankSideItem",
    "BankStatement",
    "BankTransaction",
    "ParsedBankMemo",
    "ThreeWayConfig",
    "ThreeWayMatch",
    "ThreeWayReasonCode",
    "ThreeWayReportFormat",
    "ThreeWayResult",
    "ThreeWayStatus",
    "ThreeWaySummary",
    "build_bank_finding",
    "iter_builtin_bank_profile_yaml_texts",
    "load_all_builtin_bank_profiles",
    "load_bank_profile",
    "load_bank_profile_from_yaml",
    "load_bank_statement",
    "parse_bank_amount",
    "parse_bank_memo",
    "reconcile_three_way",
    "write_three_way_reports",
]
