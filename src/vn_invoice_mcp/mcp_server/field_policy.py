"""Schema-aware field policy registry for every MCP output model (fail-closed `DROP`).

Every field emitted by the MCP server must be explicitly registered here with one of the 15
`FieldClass` categories. Unregistered fields default to `DROP` under `strict` and `partial`.

Key separation under `strict`:
- `SHEET_NAME`: emitted strictly as positional indices (`sheet#1`, `sheet#2`, ...); masked
  sheet names open only from `partial` upward.
- `LABEL` (Excel/CSV headers): emitted ONLY if normalized label matches the canonical column
  names/synonyms from `profiles/*.yaml` (and `recon/profiles.py DEFAULT_FIELD_CATALOG`);
  otherwise replaced with `col#1`, `col#2`, ...
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml

from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.recon.profiles import (
    DEFAULT_FIELD_CATALOG,
    iter_builtin_profile_yaml_texts,
)

MoneyScope = Literal["aggregate", "detail"]


class FieldClass(StrEnum):
    """Canonical sensitivity classification for MCP output fields."""

    MONEY = "MONEY"
    CODE = "CODE"
    STATUS = "STATUS"
    COUNT = "COUNT"
    ROWREF = "ROWREF"
    TAXID = "TAXID"
    PERSONID = "PERSONID"
    NAME = "NAME"
    CONTACT = "CONTACT"
    ADDRESS = "ADDRESS"
    FREETEXT = "FREETEXT"
    LABEL = "LABEL"
    SHEET_NAME = "SHEET_NAME"
    EVIDENCE = "EVIDENCE"
    PATH = "PATH"


@dataclass(frozen=True, slots=True)
class FieldRule:
    """Redaction policy rule attached to a single `(model_name, field_name)` pair."""

    field_class: FieldClass
    money_scope: MoneyScope = "detail"
    nested_model: str | None = None
    untrusted: bool = False


def load_standard_column_labels(profiles_dir: Path | None = None) -> frozenset[str]:
    """Load allow-listed normalized column headers from `profiles/*.yaml` + default catalog."""
    allowed: set[str] = set()
    for field_name, spec in DEFAULT_FIELD_CATALOG.items():
        norm_field = normalize_text(field_name)
        if norm_field:
            allowed.add(norm_field)
        for syn in spec.synonyms:
            norm_syn = normalize_text(syn)
            if norm_syn:
                allowed.add(norm_syn)

    yaml_texts: list[str] = []
    if profiles_dir is None:
        yaml_texts = [text for _, text in iter_builtin_profile_yaml_texts()]
    elif profiles_dir.is_dir():
        for yaml_path in sorted(profiles_dir.glob("*.yaml")):
            try:
                yaml_texts.append(yaml_path.read_text(encoding="utf-8"))
            except OSError:
                continue

    for yaml_text in yaml_texts:
        try:
            raw = yaml.safe_load(yaml_text)
        except yaml.YAMLError:
            continue
        if not isinstance(raw, dict):
            continue
        columns = raw.get("columns")
        if not isinstance(columns, dict):
            continue
        for col_key, col_spec in columns.items():
            norm_key = normalize_text(str(col_key))
            if norm_key:
                allowed.add(norm_key)
            if isinstance(col_spec, dict):
                syns = col_spec.get("synonyms")
                if isinstance(syns, list):
                    for syn in syns:
                        norm_syn = normalize_text(str(syn))
                        if norm_syn:
                            allowed.add(norm_syn)
    return frozenset(allowed)


STANDARD_COLUMN_LABELS: frozenset[str] = load_standard_column_labels()

# Shorthand constructors for readable declarative tables.
_MONEY_AGG = FieldRule(FieldClass.MONEY, money_scope="aggregate")
_MONEY_DET = FieldRule(FieldClass.MONEY, money_scope="detail")
_CODE = FieldRule(FieldClass.CODE)
_STATUS = FieldRule(FieldClass.STATUS)
_COUNT = FieldRule(FieldClass.COUNT)
_ROWREF = FieldRule(FieldClass.ROWREF)
_TAXID = FieldRule(FieldClass.TAXID, untrusted=True)
_PERSONID = FieldRule(FieldClass.PERSONID, untrusted=True)
_NAME = FieldRule(FieldClass.NAME, untrusted=True)
_CONTACT = FieldRule(FieldClass.CONTACT, untrusted=True)
_ADDRESS = FieldRule(FieldClass.ADDRESS, untrusted=True)
_FREETEXT = FieldRule(FieldClass.FREETEXT, untrusted=True)
_LABEL = FieldRule(FieldClass.LABEL, untrusted=True)
_SHEET = FieldRule(FieldClass.SHEET_NAME, untrusted=True)
_EVIDENCE = FieldRule(FieldClass.EVIDENCE, untrusted=True)
_PATH = FieldRule(FieldClass.PATH, untrusted=True)


def _nested(model_name: str, *, untrusted: bool = False) -> FieldRule:
    return FieldRule(FieldClass.STATUS, nested_model=model_name, untrusted=untrusted)


MODEL_POLICIES: dict[str, dict[str, FieldRule]] = {
    "Party": {
        "name": _NAME,
        "tax_code": _TAXID,
        "personal_id": _PERSONID,
        "address": _ADDRESS,
        "phone": _CONTACT,
        "email": _CONTACT,
        "bank_account": _CONTACT,
        "bank_name": _FREETEXT,
        "raw": _FREETEXT,
    },
    "LineItem": {
        "line_no": _COUNT,
        "nature": _STATUS,
        "code": _CODE,
        "description": _FREETEXT,
        "unit": _LABEL,
        "quantity": _MONEY_DET,
        "unit_price": _MONEY_DET,
        "discount_rate": _MONEY_DET,
        "discount_amount": _MONEY_DET,
        "amount": _MONEY_DET,
        "tax_rate_raw": _CODE,
        "tax_rate": _CODE,
        "tax_category": _STATUS,
        "source_path": _EVIDENCE,
    },
    "TaxBreakdown": {
        "rate_raw": _CODE,
        "rate": _CODE,
        "taxable_amount": _MONEY_DET,
        "tax_amount": _MONEY_DET,
    },
    "SignatureInfo": {
        "present_seller": _STATUS,
        "present_buyer": _STATUS,
        "present_authority": _STATUS,
        "signature_format": _STATUS,
        "structurally_valid": _STATUS,
        "crypto_verified": _STATUS,
        "signer_subject": _NAME,
        "signing_time": _STATUS,
        "reference_uri_ok": _STATUS,
    },
    "RelatedInvoice": {
        "kind": _STATUS,
        "template_code": _CODE,
        "series": _CODE,
        "number": _CODE,
        "issue_date": _STATUS,
        "note": _FREETEXT,
    },
    "Finding": {
        "code": _CODE,
        "severity": _STATUS,
        "message_vi": _FREETEXT,
        "message_en": _FREETEXT,
        "evidence": _EVIDENCE,
        "fix_hint_vi": _FREETEXT,
        "fix_hint_en": _FREETEXT,
        "source_ref": _EVIDENCE,
    },
    "Invoice": {
        "file": _PATH,
        "vendor_flavor": _STATUS,
        "schema_version": _CODE,
        "template_code": _CODE,
        "series": _CODE,
        "number": _CODE,
        "issue_date": _STATUS,
        "currency": _CODE,
        "fx_rate": _MONEY_DET,
        "payment_method": _STATUS,
        "tax_authority_code": _CODE,
        "seller": _nested("Party", untrusted=True),
        "buyer": _nested("Party", untrusted=True),
        "lines": _nested("LineItem", untrusted=True),
        "tax_breakdown": _nested("TaxBreakdown"),
        "total_before_tax": _MONEY_DET,
        "total_tax": _MONEY_DET,
        "total_discount": _MONEY_DET,
        "total_payable": _MONEY_DET,
        "total_payable_words": _FREETEXT,
        "related_invoice": _nested("RelatedInvoice", untrusted=True),
        "signature": _nested("SignatureInfo"),
        "extra": _FREETEXT,
        "unknown_tags": _CODE,
        "parse_issues": _nested("Finding"),
        "content_hash": _CODE,
    },
    "AuditSummary": {
        "total_invoices": _COUNT,
        "clean_invoices": _COUNT,
        "invoices_with_errors": _COUNT,
        "invoices_with_warnings": _COUNT,
        "replaced_invoices_count": _COUNT,
        "failed_files_count": _COUNT,
        "error_count": _COUNT,
        "warn_count": _COUNT,
        "info_count": _COUNT,
        "by_code": _COUNT,
        "by_vendor": _COUNT,
        "by_schema_version": _COUNT,
        "total_before_tax_vnd": _MONEY_AGG,
        "total_tax_vnd": _MONEY_AGG,
        "total_payable_vnd": _MONEY_AGG,
    },
    "InvoiceAuditEntry": {
        "invoice": _nested("Invoice", untrusted=True),
        "findings": _nested("Finding"),
        "error_count": _COUNT,
        "warn_count": _COUNT,
        "info_count": _COUNT,
        "is_replaced": _STATUS,
    },
    "AuditResult": {
        "run_id": _CODE,
        "items_complete": _STATUS,
        "total_findings": _COUNT,
        "entries": _nested("InvoiceAuditEntry", untrusted=True),
        "findings": _nested("Finding"),
        "load_findings": _nested("Finding"),
        "failed_files": _PATH,
        "summary": _nested("AuditSummary"),
    },
    "ReconSummary": {
        "rows_a_count": _COUNT,
        "rows_b_count": _COUNT,
        "skipped_summary_a": _COUNT,
        "skipped_summary_b": _COUNT,
        "excluded_replaced_a": _COUNT,
        "excluded_replaced_b": _COUNT,
        "green_count": _COUNT,
        "yellow_count": _COUNT,
        "red_count": _COUNT,
        "group_green_count": _COUNT,
        "group_yellow_count": _COUNT,
        "group_red_count": _COUNT,
        "total_amount_a": _MONEY_AGG,
        "total_amount_b": _MONEY_AGG,
        "total_diff": _MONEY_AGG,
        "candidate_pairs_evaluated": _COUNT,
    },
    "CandidateScore": {
        "a_ref": _ROWREF,
        "b_ref": _ROWREF,
        "key_score": _MONEY_DET,
        "name_score": _MONEY_DET,
        "amount_score": _MONEY_DET,
        "date_score": _MONEY_DET,
        "total_score": _MONEY_DET,
        "amount_diff": _MONEY_DET,
        "date_diff_days": _COUNT,
        "used_hard_key": _STATUS,
        "legal_form_diff": _STATUS,
        "matched_key_kind": _CODE,
        "currency_mismatch": _STATUS,
        "compared_currency": _CODE,
        "evidence": _EVIDENCE,
    },
    "MatchResult": {
        "tier": _STATUS,
        "reason_code": _CODE,
        "reason_detail": _FREETEXT,
        "a_ref": _ROWREF,
        "b_ref": _ROWREF,
        "a_name": _NAME,
        "b_name": _NAME,
        "a_amount": _MONEY_DET,
        "b_amount": _MONEY_DET,
        "amount_diff": _MONEY_DET,
        "date_diff_days": _COUNT,
        "score": _MONEY_DET,
        "alternatives": _nested("CandidateScore"),
        "evidence": _EVIDENCE,
        "level": _STATUS,
        "a_group_id": _CODE,
        "b_group_id": _CODE,
        "currency": _CODE,
        "match_id": _CODE,
        "manual_override": _STATUS,
        "review_note": _FREETEXT,
        "a_currency": _CODE,
        "b_currency": _CODE,
        "a_fx_rate": _MONEY_DET,
        "b_fx_rate": _MONEY_DET,
        "a_member_refs": _ROWREF,
        "b_member_refs": _ROWREF,
    },
    "DiffLineItem": {
        "match_id": _CODE,
        "row_id_a": _ROWREF,
        "row_id_b": _ROWREF,
        "a_ref": _ROWREF,
        "b_ref": _ROWREF,
        "company_key": _TAXID,
        "company_name": _NAME,
        "reason_code": _CODE,
        "a_amount_vnd": _MONEY_DET,
        "b_amount_vnd": _MONEY_DET,
        "delta_vnd": _MONEY_DET,
        "level": _STATUS,
        "manual_override": _STATUS,
    },
    "MissingCompanySummary": {
        "company_key": _TAXID,
        "company_name": _NAME,
        "tax_code_root": _TAXID,
        "missing_side": _STATUS,
        "row_count": _COUNT,
        "row_ids": _ROWREF,
        "refs": _ROWREF,
        "total_amount_vnd": _MONEY_AGG,
    },
    "UnconvertedFxEntry": {
        "side": _STATUS,
        "row_id": _ROWREF,
        "ref": _ROWREF,
        "currency": _CODE,
        "amount": _MONEY_DET,
        "reason": _CODE,
    },
    "UnconvertedFxBucket": {
        "currency": _CODE,
        "count_a": _COUNT,
        "sum_a": _MONEY_AGG,
        "count_b": _COUNT,
        "sum_b": _MONEY_AGG,
        "entries": _nested("UnconvertedFxEntry"),
    },
    "SubsetSuggestion": {
        "row_ids": _ROWREF,
        "refs": _ROWREF,
        "signed_amounts_vnd": _MONEY_DET,
        "sum_vnd": _MONEY_AGG,
        "subset_size": _COUNT,
        "is_suggestion_only": _STATUS,
        "disclaimer_vi": _STATUS,
        "disclaimer_en": _STATUS,
    },
    "MitmResult": {
        "target_vnd": _MONEY_AGG,
        "candidate_count": _COUNT,
        "suggestions": _nested("SubsetSuggestion"),
        "truncated": _STATUS,
        "truncated_reason": _STATUS,
    },
    "DiffExplanation": {
        "total_a": _MONEY_AGG,
        "total_b": _MONEY_AGG,
        "total_diff": _MONEY_AGG,
        "pair_deltas": _nested("DiffLineItem", untrusted=True),
        "pair_deltas_sum": _MONEY_AGG,
        "group_deltas": _nested("DiffLineItem", untrusted=True),
        "group_deltas_sum": _MONEY_AGG,
        "missing_in_b": _nested("DiffLineItem", untrusted=True),
        "missing_in_b_sum": _MONEY_AGG,
        "missing_in_a": _nested("DiffLineItem", untrusted=True),
        "missing_in_a_sum": _MONEY_AGG,
        "duplicate_in_a": _nested("DiffLineItem", untrusted=True),
        "duplicate_in_a_sum": _MONEY_AGG,
        "duplicate_in_b": _nested("DiffLineItem", untrusted=True),
        "duplicate_in_b_sum": _MONEY_AGG,
        "explained_diff": _MONEY_AGG,
        "unexplained_residual": _MONEY_AGG,
        "is_fully_explained": _STATUS,
        "excluded_replaced_count": _COUNT,
        "unconverted_fx": _nested("UnconvertedFxBucket"),
        "missing_by_company": _nested("MissingCompanySummary", untrusted=True),
        "mitm": _nested("MitmResult"),
    },
    "ColumnMappingCandidate": {
        "logical_field": _CODE,
        "col_index": _COUNT,
        "col_letter": _CODE,
        "header_raw": _LABEL,
        "header_normalized": _LABEL,
        "confidence": _MONEY_DET,
        "match_kind": _STATUS,
        "inferred_type": _STATUS,
        "required": _STATUS,
    },
    "HeaderDetectionResult": {
        "header_row": _COUNT,
        "mappings": _nested("ColumnMappingCandidate", untrusted=True),
        "unmapped_headers": _LABEL,
        "missing_required": _CODE,
        "matched_count": _COUNT,
        "required_matched_count": _COUNT,
        "total_confidence": _MONEY_DET,
    },
    "SheetInspectReport": {
        "sheet_name": _SHEET,
        "sheet_index": _COUNT,
        "row_count": _COUNT,
        "col_count": _COUNT,
        "trimmed_blank_rows": _COUNT,
        "trimmed_blank_cols": _COUNT,
        "merged_range_count": _COUNT,
        "uncalculated_formula_count": _COUNT,
        "error_cell_count": _COUNT,
        "header_detection": _nested("HeaderDetectionResult", untrusted=True),
    },
    "SourceInspectResult": {
        "file_path": _PATH,
        "file_format": _STATUS,
        "encoding_used": _CODE,
        "csv_delimiter": _CODE,
        "inferred_role": _STATUS,
        "selected_sheet": _SHEET,
        "sheets": _nested("SheetInspectReport", untrusted=True),
        "findings": _nested("Finding"),
        "suggested_yaml": _FREETEXT,
    },
    "LeakIssue": {
        "code": _CODE,
        "severity": _STATUS,
        "table_or_file": _PATH,
        "column": _LABEL,
        "row_index": _COUNT,
        "rate": _MONEY_DET,
        "detail": _FREETEXT,
    },
    "LeakReport": {
        "schema_version": _CODE,
        "passed": _STATUS,
        "manifest_sha256": _CODE,
        "warnings": _nested("LeakIssue"),
        "failures": _nested("LeakIssue"),
        "report_sha256": _CODE,
    },
    "FidelityCheck": {
        "name": _CODE,
        "passed": _STATUS,
        "actual": _MONEY_DET,
        "threshold": _MONEY_DET,
        "detail": _FREETEXT,
    },
    "FidelityReport": {
        "passed": _STATUS,
        "dp_relaxed": _STATUS,
        "checks": _nested("FidelityCheck"),
        "findings": _nested("Finding"),
    },
    "ParseSummary": {
        "files_seen": _COUNT,
        "xml_files": _COUNT,
        "skipped_non_xml": _COUNT,
        "total_invoices": _COUNT,
        "by_vendor": _COUNT,
        "by_schema_version": _COUNT,
    },
    "FindingsListResult": {
        "run_id": _CODE,
        "items_complete": _STATUS,
        "total_findings": _COUNT,
        "findings": _nested("Finding"),
    },
    "RunSummary": {
        "run_id": _CODE,
        "kind": _STATUS,
        "items_complete": _STATUS,
        "total_items": _COUNT,
        "stored_items": _COUNT,
        "findings_count": _COUNT,
        "parse_summary": _nested("ParseSummary"),
        "recon_summary": _nested("ReconSummary"),
        "summary": _nested("ReconSummary"),
        "three_way_summary": _nested("ThreeWaySummary"),
        "cnb_summary": _nested("CnBSummary"),
        "export_summary": _nested("ExportAccountingResult"),
        "audit_summary": _nested("AuditSummary"),
        "shadow_summary": _nested("GenerateShadowResult"),
        "profile_summary": _nested("SourceInspectResult"),
        "report_path": _PATH,
        "findings": _nested("Finding"),
    },
    "PersonRecord": {
        "person_id": _PERSONID,
        "name": _NAME,
        "tax_code": _TAXID,
        "address": _ADDRESS,
        "phone": _CONTACT,
        "email": _CONTACT,
        "note": _FREETEXT,
    },
    "ParseDirResult": {
        "run_id": _CODE,
        "items_complete": _STATUS,
        "total_invoices": _COUNT,
        "files_seen": _COUNT,
        "xml_files": _COUNT,
        "skipped_non_xml": _COUNT,
        "failed_files": _PATH,
        "by_vendor": _COUNT,
        "by_schema_version": _COUNT,
        "invoices": _nested("Invoice", untrusted=True),
        "findings": _nested("Finding"),
    },
    "ReconRunResult": {
        "run_id": _CODE,
        "items_complete": _STATUS,
        "total_matches": _COUNT,
        "summary": _nested("ReconSummary"),
        "green": _nested("MatchResult", untrusted=True),
        "yellow": _nested("MatchResult", untrusted=True),
        "red": _nested("MatchResult", untrusted=True),
        "matches": _nested("MatchResult", untrusted=True),
        "report_path": _PATH,
        "findings": _nested("Finding"),
    },
    "GenerateShadowResult": {
        "out_dir": _PATH,
        "kind": _STATUS,
        "rows": _COUNT,
        "seed": _COUNT,
        "manifest_sha256": _CODE,
        "leak_checked": _STATUS,
        "leak_report": _nested("LeakReport"),
        "fidelity_report": _nested("FidelityReport"),
        "findings": _nested("Finding"),
    },
    "BankSideItem": {
        "tx_id": _CODE,
        "source_ref": _ROWREF,
        "tx_date": _STATUS,
        "direction": _STATUS,
        "amount_vnd": _MONEY_DET,
        "kind": _STATUS,
        "reason": _CODE,
        "tx_ref": _CONTACT,
        "memo": _FREETEXT,
        "raw_memo": _FREETEXT,
        "counterparty_name": _NAME,
        "counterparty_account": _CONTACT,
        "account_no": _CONTACT,
    },
    "ThreeWayMatch": {
        "match_id": _CODE,
        "status": _STATUS,
        "reason_code": _CODE,
        "reason_detail": _FREETEXT,
        "group_label": _STATUS,
        "obligation_ids": _ROWREF,
        "invoice_nos": _CODE,
        "xml_refs": _ROWREF,
        "ledger_refs": _ROWREF,
        "bank_tx_ids": _CODE,
        "bank_refs": _ROWREF,
        "tx_refs": _CONTACT,
        "expected_amount_vnd": _MONEY_DET,
        "paid_amount_vnd": _MONEY_DET,
        "diff_vnd": _MONEY_DET,
        "date_diff_days": _COUNT,
        "counterparty_name": _NAME,
        "counterparty_account": _CONTACT,
        "account_no": _CONTACT,
        "account_number": _CONTACT,
        "memo": _FREETEXT,
        "raw_memo": _FREETEXT,
        "narration": _FREETEXT,
        "evidence": _EVIDENCE,
    },
    "ThreeWaySummary": {
        "flow_mode": _STATUS,
        "resolved_direction": _STATUS,
        "obligations_count": _COUNT,
        "bank_tx_count": _COUNT,
        "green_count": _COUNT,
        "yellow_count": _COUNT,
        "red_count": _COUNT,
        "bank_fee_count": _COUNT,
        "opposite_flow_count": _COUNT,
        "total_expected_vnd": _MONEY_AGG,
        "total_paid_vnd": _MONEY_AGG,
        "total_diff_vnd": _MONEY_AGG,
        "total_bank_fee_vnd": _MONEY_AGG,
        "total_opposite_flow_vnd": _MONEY_AGG,
        "total_red_exposure_vnd": _MONEY_AGG,
    },
    "ThreeWayRunResult": {
        "run_id": _CODE,
        "items_complete": _STATUS,
        "bank_code": _CODE,
        "account_number": _CONTACT,
        "account_no": _CONTACT,
        "total_matches": _COUNT,
        "summary": _nested("ThreeWaySummary"),
        "matches": _nested("ThreeWayMatch", untrusted=True),
        "bank_fees": _nested("BankSideItem", untrusted=True),
        "opposite_flows": _nested("BankSideItem", untrusted=True),
        "report_path": _PATH,
        "findings": _nested("Finding"),
        "input_hash": _CODE,
    },
    "CnBSummary": {
        "period": _STATUS,
        "region": _COUNT,
        "bhxh_cap_vnd": _MONEY_AGG,
        "bhtn_cap_vnd": _MONEY_AGG,
        "disbursement_mode": _STATUS,
        "payroll_count": _COUNT,
        "active_participant_count": _COUNT,
        "d02_count": _COUNT,
        "total_bhxh_fund_vnd": _MONEY_AGG,
        "total_bhtn_fund_vnd": _MONEY_AGG,
        "total_employer_due_vnd": _MONEY_AGG,
        "total_employee_due_vnd": _MONEY_AGG,
        "total_due_vnd": _MONEY_AGG,
        "total_net_pay_vnd": _MONEY_AGG,
        "bank_bhxh_paid_vnd": _MONEY_AGG,
        "bank_salary_paid_vnd": _MONEY_AGG,
        "green_count": _COUNT,
        "yellow_count": _COUNT,
        "red_count": _COUNT,
    },
    "Tier1CheckItem": {
        "check_id": _CODE,
        "metric": _CODE,
        "status": _STATUS,
        "reason_code": _CODE,
        "expected_vnd": _MONEY_AGG,
        "actual_vnd": _MONEY_AGG,
        "diff_vnd": _MONEY_AGG,
    },
    "Tier2InsuranceItem": {
        "item_id": _CODE,
        "status": _STATUS,
        "reason_code": _CODE,
        "insurance_group": _STATUS,
    },
    "PayrollPaymentItem": {
        "item_id": _CODE,
        "status": _STATUS,
        "reason_code": _CODE,
    },
    "CnBRunResult": {
        "run_id": _CODE,
        "items_complete": _STATUS,
        "total_items": _COUNT,
        "summary": _nested("CnBSummary"),
        "tier1_checks": _nested("Tier1CheckItem"),
        "tier2_insurance": _nested("Tier2InsuranceItem"),
        "payroll_payments": _nested("PayrollPaymentItem"),
        "report_path": _PATH,
        "findings": _nested("Finding"),
        "input_hash": _CODE,
    },
    "ExportAccountingResult": {
        "run_id": _CODE,
        "target": _STATUS,
        "granularity": _STATUS,
        "verification_status": _STATUS,
        "non_cash_threshold_vnd": _MONEY_AGG,
        "invoice_count": _COUNT,
        "row_count": _COUNT,
        "flagged_non_cash_count": _COUNT,
        "total_before_tax_vnd": _MONEY_AGG,
        "total_tax_vnd": _MONEY_AGG,
        "total_payable_vnd": _MONEY_AGG,
        "out_path": _PATH,
        "findings": _nested("Finding"),
    },
}


def get_field_rule(model_name: str, field_name: str) -> FieldRule | None:
    """Return the registered `FieldRule`, or `None` (caller MUST drop in strict/partial)."""
    model_table = MODEL_POLICIES.get(model_name)
    if model_table is None:
        return None
    return model_table.get(field_name)


def exempt_truncation_keys() -> frozenset[str]:
    """Return key names carrying `CODE`/`STATUS`/`COUNT`/`ROWREF`/`TAXID` exempt from chopping."""
    exempt: set[str] = {
        "untrusted_data",
        "untrusted_data_notice",
        "redact_mode",
        "truncated",
        "page",
        "page_size",
        "total",
        "next_page",
    }
    exempt_classes = {
        FieldClass.CODE,
        FieldClass.STATUS,
        FieldClass.COUNT,
        FieldClass.MONEY,
        FieldClass.ROWREF,
        FieldClass.TAXID,
        FieldClass.PERSONID,
    }
    for fields in MODEL_POLICIES.values():
        for fname, rule in fields.items():
            if rule.field_class in exempt_classes and rule.nested_model is None:
                exempt.add(fname)
    return frozenset(exempt)
