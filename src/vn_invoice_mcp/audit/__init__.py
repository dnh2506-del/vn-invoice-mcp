"""Deterministic mathematical and compliance audit rules (A001-A020) and reporting."""

from __future__ import annotations

from vn_invoice_mcp.audit.engine import (
    AuditResult,
    AuditSummary,
    InvoiceAuditEntry,
    audit_invoice,
    audit_invoices,
    audit_paths,
)
from vn_invoice_mcp.audit.report import (
    render_audit_csv,
    render_audit_json,
    render_audit_markdown,
    write_audit_csv,
    write_audit_json,
    write_audit_markdown,
    write_audit_reports,
    write_audit_xlsx,
)
from vn_invoice_mcp.audit.rules import (
    ALLOWED_VAT_RATES,
    EXEMPT_TAX_CATEGORIES,
    AuditConfig,
    AuditToleranceConfig,
    run_single_invoice_rules,
    sort_findings,
)
from vn_invoice_mcp.audit.series import SeriesAuditOutcome, run_series_rules

__all__ = [
    "ALLOWED_VAT_RATES",
    "EXEMPT_TAX_CATEGORIES",
    "AuditConfig",
    "AuditResult",
    "AuditSummary",
    "AuditToleranceConfig",
    "InvoiceAuditEntry",
    "SeriesAuditOutcome",
    "audit_invoice",
    "audit_invoices",
    "audit_paths",
    "render_audit_csv",
    "render_audit_json",
    "render_audit_markdown",
    "run_series_rules",
    "run_single_invoice_rules",
    "sort_findings",
    "write_audit_csv",
    "write_audit_json",
    "write_audit_markdown",
    "write_audit_reports",
    "write_audit_xlsx",
]
