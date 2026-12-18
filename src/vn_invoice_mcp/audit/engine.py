"""Audit execution engine: orchestrates single-invoice, series, and loader diagnostics."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.audit.rules import AuditConfig, run_single_invoice_rules, sort_findings
from vn_invoice_mcp.audit.series import run_series_rules
from vn_invoice_mcp.core.money import money_sum
from vn_invoice_mcp.einvoice.loader import LoadOptions, load_invoices
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import Invoice, StrictDecimal

_ZERO = Decimal("0")


class InvoiceAuditEntry(BaseModel):
    """Per-invoice audit outcome holding immutable findings and severity counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invoice: Invoice
    findings: tuple[Finding, ...] = ()
    error_count: int = 0
    warn_count: int = 0
    info_count: int = 0
    is_replaced: bool = False

    @property
    def status(self) -> str:
        """Overall status label (`ERROR`, `WARN`, `INFO`, or `PASS`)."""
        if self.error_count > 0:
            return "ERROR"
        if self.warn_count > 0:
            return "WARN"
        if self.info_count > 0:
            return "INFO"
        return "PASS"


class AuditSummary(BaseModel):
    """Aggregated audit metrics, breakdowns, and active VND totals."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_invoices: int = 0
    clean_invoices: int = 0
    invoices_with_errors: int = 0
    invoices_with_warnings: int = 0
    replaced_invoices_count: int = 0
    failed_files_count: int = 0
    error_count: int = 0
    warn_count: int = 0
    info_count: int = 0
    by_code: dict[str, int] = Field(default_factory=dict)
    by_vendor: dict[str, int] = Field(default_factory=dict)
    by_schema_version: dict[str, int] = Field(default_factory=dict)
    total_before_tax_vnd: StrictDecimal = _ZERO
    total_tax_vnd: StrictDecimal = _ZERO
    total_payable_vnd: StrictDecimal = _ZERO


class AuditResult(BaseModel):
    """Complete deterministic output of an audit batch run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[InvoiceAuditEntry, ...] = ()
    findings: tuple[Finding, ...] = ()
    load_findings: tuple[Finding, ...] = ()
    failed_files: tuple[str, ...] = ()
    replaced_keys: tuple[tuple[str, str, str, str], ...] = ()
    summary: AuditSummary = Field(default_factory=AuditSummary)
    config: AuditConfig = Field(default_factory=AuditConfig)


def _canonical_invoice_sort_key(invoice: Invoice) -> tuple[str, tuple[str, str, str, str], str]:
    return (invoice.file, invoice.normalized_identity_key, invoice.content_hash)


def _is_vnd(invoice: Invoice) -> bool:
    return (invoice.currency or "VND").strip().upper() == "VND"


def _build_entry(
    invoice: Invoice,
    findings: Sequence[Finding],
    *,
    is_replaced: bool = False,
) -> InvoiceAuditEntry:
    sorted_items = sort_findings(list(findings))
    err = sum(1 for item in sorted_items if item.severity == Severity.ERROR)
    warn = sum(1 for item in sorted_items if item.severity == Severity.WARN)
    info = sum(1 for item in sorted_items if item.severity == Severity.INFO)
    return InvoiceAuditEntry(
        invoice=invoice,
        findings=sorted_items,
        error_count=err,
        warn_count=warn,
        info_count=info,
        is_replaced=is_replaced,
    )


def audit_invoice(
    invoice: Invoice,
    *,
    config: AuditConfig | None = None,
) -> InvoiceAuditEntry:
    """Audit a single `Invoice` with all single-invoice rules (no batch context)."""
    cfg = config if config is not None else AuditConfig()
    combined: list[Finding] = list(run_single_invoice_rules(invoice, cfg))
    if cfg.include_parse_issues:
        for issue in invoice.parse_issues:
            if issue.code not in {"A008", "A009"}:
                combined.append(issue)
    return _build_entry(invoice, combined, is_replaced=False)


def audit_invoices(
    invoices: Sequence[Invoice],
    *,
    config: AuditConfig | None = None,
    load_findings: Sequence[Finding] = (),
    failed_files: Sequence[str] = (),
) -> AuditResult:
    """Audit a batch of invoices deterministically (order-invariant across permutations)."""
    cfg = config if config is not None else AuditConfig()
    ordered_invoices = tuple(sorted(invoices, key=_canonical_invoice_sort_key))
    series_outcome = run_series_rules(ordered_invoices, cfg)

    entries: list[InvoiceAuditEntry] = []
    all_findings: list[Finding] = []

    for idx, inv in enumerate(ordered_invoices):
        inv_findings: list[Finding] = list(run_single_invoice_rules(inv, cfg))
        if cfg.include_parse_issues:
            for issue in inv.parse_issues:
                if issue.code not in {"A008", "A009"}:
                    inv_findings.append(issue)
        inv_findings.extend(series_outcome.findings_by_index.get(idx, ()))
        is_replaced = inv.normalized_identity_key in series_outcome.replaced_keys
        entry = _build_entry(inv, inv_findings, is_replaced=is_replaced)
        entries.append(entry)
        all_findings.extend(entry.findings)

    sorted_load_findings = sort_findings(list(load_findings))
    all_findings.extend(series_outcome.batch_findings)
    all_findings.extend(sorted_load_findings)
    sorted_all = sort_findings(all_findings)

    sorted_failed = tuple(sorted(failed_files))
    sorted_replaced = tuple(sorted(series_outcome.replaced_keys))

    code_counts: Counter[str] = Counter(item.code for item in sorted_all)
    vendor_counts: Counter[str] = Counter(
        entry.invoice.vendor_flavor or "unknown" for entry in entries
    )
    version_counts: Counter[str] = Counter(
        entry.invoice.schema_version or "unknown" for entry in entries
    )

    active_vnd = [
        entry.invoice for entry in entries if not entry.is_replaced and _is_vnd(entry.invoice)
    ]
    before_tax_vnd = money_sum(
        inv.total_before_tax for inv in active_vnd if inv.total_before_tax is not None
    )
    tax_vnd = money_sum(inv.total_tax for inv in active_vnd if inv.total_tax is not None)
    payable_vnd = money_sum(
        inv.total_payable for inv in active_vnd if inv.total_payable is not None
    )

    summary = AuditSummary(
        total_invoices=len(entries),
        clean_invoices=sum(
            1 for e in entries if e.error_count == 0 and e.warn_count == 0 and e.info_count == 0
        ),
        invoices_with_errors=sum(1 for e in entries if e.error_count > 0),
        invoices_with_warnings=sum(1 for e in entries if e.warn_count > 0),
        replaced_invoices_count=sum(1 for e in entries if e.is_replaced),
        failed_files_count=len(sorted_failed),
        error_count=sum(1 for f in sorted_all if f.severity == Severity.ERROR),
        warn_count=sum(1 for f in sorted_all if f.severity == Severity.WARN),
        info_count=sum(1 for f in sorted_all if f.severity == Severity.INFO),
        by_code=dict(sorted(code_counts.items())),
        by_vendor=dict(sorted(vendor_counts.items())),
        by_schema_version=dict(sorted(version_counts.items())),
        total_before_tax_vnd=before_tax_vnd,
        total_tax_vnd=tax_vnd,
        total_payable_vnd=payable_vnd,
    )

    return AuditResult(
        entries=tuple(entries),
        findings=sorted_all,
        load_findings=sorted_load_findings,
        failed_files=sorted_failed,
        replaced_keys=sorted_replaced,
        summary=summary,
        config=cfg,
    )


def audit_paths(
    inputs: Sequence[str | Path],
    *,
    config: AuditConfig | None = None,
    load_options: LoadOptions | None = None,
) -> AuditResult:
    """Load XML files/directories/ZIPs safely and run full batch auditing."""
    report = load_invoices(inputs, options=load_options)
    return audit_invoices(
        report.invoices,
        config=config,
        load_findings=report.findings,
        failed_files=report.failed_files,
    )


__all__ = [
    "AuditResult",
    "AuditSummary",
    "InvoiceAuditEntry",
    "audit_invoice",
    "audit_invoices",
    "audit_paths",
]
