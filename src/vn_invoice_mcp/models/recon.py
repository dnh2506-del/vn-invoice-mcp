"""Frozen Pydantic v2 models for reconciliation rows, scoring, configs, and tolerances."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal


class SourceRole(StrEnum):
    """Domain source role in e-invoice / travel-agency reconciliation (§2 & §7.1)."""

    EINVOICE_XML = "einvoice_xml"
    INVOICE_REQUEST = "invoice_request"
    AIRLINE_STATEMENT = "airline_statement"
    MONTHLY_SHEET = "monthly_sheet"
    STANDARD_TABLE = "standard_table"
    GENERIC = "generic"


class MatchTier(StrEnum):
    """Traffic-light classification tiers for reconciliation."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"


class ReasonCode(StrEnum):
    """Explainable reconciliation reason codes (§7.7)."""

    R_GREEN_KEY = "R-GREEN-KEY"
    R_GREEN_NAME_TAX = "R-GREEN-NAME-TAX"
    R_YELLOW_NAME_FUZZY = "R-YELLOW-NAME-FUZZY"
    R_YELLOW_AMOUNT_SMALL = "R-YELLOW-AMOUNT-SMALL"
    R_YELLOW_DATE_SHIFT = "R-YELLOW-DATE-SHIFT"
    R_YELLOW_MULTI_CANDIDATE = "R-YELLOW-MULTI-CANDIDATE"
    R_YELLOW_LEGAL_FORM = "R-YELLOW-LEGAL-FORM"
    R_RED_MISSING_IN_A = "R-RED-MISSING-IN-A"
    R_RED_MISSING_IN_B = "R-RED-MISSING-IN-B"
    R_RED_AMOUNT_MISMATCH = "R-RED-AMOUNT-MISMATCH"
    R_RED_DUPLICATE = "R-RED-DUPLICATE"
    R_RED_REPLACED_OR_CANCELLED = "R-RED-REPLACED-OR-CANCELLED"
    R_RED_LOW_SCORE = "R-RED-LOW-SCORE"


class ExtractedKey(BaseModel):
    """Immutable extracted domain key (PNR, ticket, itinerary, airline) with confidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str
    confidence: StrictDecimal
    source_field: str
    kind: str = ""

    @model_validator(mode="after")
    def _validate_confidence(self) -> ExtractedKey:
        if self.confidence < Decimal("0") or self.confidence > Decimal("1"):
            raise ValueError("confidence must be within [0, 1]")
        return self


class Row(BaseModel):
    """Normalized record from XML or Excel/CSV ready for 3-tier reconciliation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    source_role: SourceRole | str = SourceRole.GENERIC
    ref: str
    keys: dict[str, str] = Field(default_factory=dict)
    key_confidences: dict[str, StrictDecimal] = Field(default_factory=dict)
    tax_code_root: str | None = None
    invoice_no_norm: str | None = None
    symbol_norm: str | None = None
    name: str | None = None
    name_core: str | None = None
    legal_form: str | None = None
    row_date: date | None = None
    amount: OptionalStrictDecimal = None
    currency: str = "VND"
    fx_rate: OptionalStrictDecimal = None
    group_id: str | None = None
    is_summary: bool = False
    raw: dict[str, str] = Field(default_factory=dict)


ReconRow = Row


class CandidateScore(BaseModel):
    """Component and composite scores for a candidate reconciliation pair `(a_ref, b_ref)`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    a_ref: str
    b_ref: str
    key_score: StrictDecimal
    name_score: StrictDecimal
    amount_score: StrictDecimal
    date_score: StrictDecimal
    total_score: StrictDecimal
    amount_diff: OptionalStrictDecimal = None
    date_diff_days: int | None = None
    used_hard_key: bool = False
    legal_form_diff: bool = False
    matched_key_kind: str | None = None
    currency_mismatch: bool = False
    compared_currency: str | None = None
    evidence: dict[str, str] = Field(default_factory=dict)


class MatchResult(BaseModel):
    """Final explainable reconciliation outcome for a row or group."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier: MatchTier
    reason_code: ReasonCode
    reason_detail: str = ""
    a_ref: str | None = None
    b_ref: str | None = None
    a_name: str | None = None
    b_name: str | None = None
    a_amount: OptionalStrictDecimal = None
    b_amount: OptionalStrictDecimal = None
    amount_diff: OptionalStrictDecimal = None
    date_diff_days: int | None = None
    score: StrictDecimal = Decimal("0")
    alternatives: tuple[CandidateScore, ...] = ()
    evidence: dict[str, str] = Field(default_factory=dict)
    level: Literal["row", "group"] = "row"
    a_group_id: str | None = None
    b_group_id: str | None = None
    currency: str = "VND"
    match_id: str | None = None
    manual_override: bool = False
    review_note: str = ""
    a_currency: str | None = None
    b_currency: str | None = None
    a_fx_rate: OptionalStrictDecimal = None
    b_fx_rate: OptionalStrictDecimal = None
    a_member_refs: tuple[str, ...] = ()
    b_member_refs: tuple[str, ...] = ()


class AuditToleranceConfig(BaseModel):
    """Rounding tolerances for e-invoice audit (D010 defaults: 1 VND line, 5 VND total)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_amount_vnd: StrictDecimal = Decimal("1")
    sum_rounding_per_line_vnd: StrictDecimal = Decimal("1")
    tax_per_rate_vnd: StrictDecimal = Decimal("1")
    total_payable_vnd: StrictDecimal = Decimal("5")
    fx_decimals: int = 2
    strict_mode: bool = False

    @model_validator(mode="after")
    def _validate_non_negative(self) -> AuditToleranceConfig:
        for field_name, val in (
            ("line_amount_vnd", self.line_amount_vnd),
            ("sum_rounding_per_line_vnd", self.sum_rounding_per_line_vnd),
            ("tax_per_rate_vnd", self.tax_per_rate_vnd),
            ("total_payable_vnd", self.total_payable_vnd),
        ):
            if val < Decimal("0"):
                raise ValueError(f"{field_name} must be >= 0")
        if self.fx_decimals < 0:
            raise ValueError("fx_decimals must be >= 0")
        return self


class ReconWeightsWithKey(BaseModel):
    """Composite scoring weights when a hard key matches (must sum to 1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: StrictDecimal = Decimal("0.50")
    amount: StrictDecimal = Decimal("0.30")
    date: StrictDecimal = Decimal("0.10")
    name: StrictDecimal = Decimal("0.10")

    @model_validator(mode="after")
    def _validate_sum(self) -> ReconWeightsWithKey:
        total = self.key + self.amount + self.date + self.name
        if total != Decimal("1"):
            raise ValueError(f"ReconWeightsWithKey must sum to 1, got {total}")
        return self


class ReconWeightsWithoutKey(BaseModel):
    """Composite scoring weights without a hard key match (must sum to 1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: StrictDecimal = Decimal("0.40")
    amount: StrictDecimal = Decimal("0.35")
    date: StrictDecimal = Decimal("0.20")
    key_fuzzy: StrictDecimal = Decimal("0.05")

    @model_validator(mode="after")
    def _validate_sum(self) -> ReconWeightsWithoutKey:
        total = self.name + self.amount + self.date + self.key_fuzzy
        if total != Decimal("1"):
            raise ValueError(f"ReconWeightsWithoutKey must sum to 1, got {total}")
        return self


class ReconConfig(BaseModel):
    """Reconciliation thresholds and scoring weights (D010 defaults)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tol_green_vnd: StrictDecimal = Decimal("0")
    tol_yellow_vnd: StrictDecimal = Decimal("5000")
    date_tol_green_days: int = 0
    date_tol_days: int = 3
    green_min_score: StrictDecimal = Decimal("95")
    yellow_min_score: StrictDecimal = Decimal("70")
    min_match_score: StrictDecimal = Decimal("50")
    multi_candidate_gap: StrictDecimal = Decimal("5")
    name_green_threshold: StrictDecimal = Decimal("0.97")
    legal_form_penalty: StrictDecimal = Decimal("0.10")
    amount_bucket_step_vnd: StrictDecimal = Decimal("5000")
    max_name_token_bucket: int = 50
    max_tax_bucket_pairs: int = 10_000
    hungarian_max_component_size: int = 12
    max_alternatives: int = 3
    pnr_hard_key_min_confidence: StrictDecimal = Decimal("0.85")
    fx_decimals: int = 2
    reconcile_groups: bool = True
    weights_with_key: ReconWeightsWithKey = Field(default_factory=ReconWeightsWithKey)
    weights_without_key: ReconWeightsWithoutKey = Field(default_factory=ReconWeightsWithoutKey)

    @model_validator(mode="after")
    def _validate_bounds(self) -> ReconConfig:
        if self.tol_green_vnd < Decimal("0"):
            raise ValueError("tol_green_vnd must be >= 0")
        if self.tol_yellow_vnd < self.tol_green_vnd:
            raise ValueError("tol_yellow_vnd must be >= tol_green_vnd")
        if self.date_tol_green_days < 0 or self.date_tol_days < self.date_tol_green_days:
            raise ValueError("date_tol_days must be >= date_tol_green_days >= 0")
        if self.yellow_min_score > self.green_min_score:
            raise ValueError("yellow_min_score must be <= green_min_score")
        if self.min_match_score < Decimal("0") or self.min_match_score > self.yellow_min_score:
            raise ValueError("min_match_score must be in [0, yellow_min_score]")
        if self.amount_bucket_step_vnd <= Decimal("0"):
            raise ValueError("amount_bucket_step_vnd must be > 0")
        if self.max_name_token_bucket < 1:
            raise ValueError("max_name_token_bucket must be >= 1")
        if self.max_tax_bucket_pairs < 1:
            raise ValueError("max_tax_bucket_pairs must be >= 1")
        if self.hungarian_max_component_size < 1:
            raise ValueError("hungarian_max_component_size must be >= 1")
        if self.max_alternatives < 0:
            raise ValueError("max_alternatives must be >= 0")
        if self.pnr_hard_key_min_confidence < Decimal(
            "0"
        ) or self.pnr_hard_key_min_confidence > Decimal("1"):
            raise ValueError("pnr_hard_key_min_confidence must be in [0, 1]")
        if self.fx_decimals < 0:
            raise ValueError("fx_decimals must be >= 0")
        return self


class ReconSummary(BaseModel):
    """Aggregate metrics for a completed reconciliation run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows_a_count: int = 0
    rows_b_count: int = 0
    skipped_summary_a: int = 0
    skipped_summary_b: int = 0
    excluded_replaced_a: int = 0
    excluded_replaced_b: int = 0
    green_count: int = 0
    yellow_count: int = 0
    red_count: int = 0
    group_green_count: int = 0
    group_yellow_count: int = 0
    group_red_count: int = 0
    total_amount_a: StrictDecimal = Decimal("0")
    total_amount_b: StrictDecimal = Decimal("0")
    total_diff: StrictDecimal = Decimal("0")
    candidate_pairs_evaluated: int = 0


class ReconResult(BaseModel):
    """Complete deterministic output of the 3-tier reconciliation engine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_matches: tuple[MatchResult, ...] = ()
    group_matches: tuple[MatchResult, ...] = ()
    findings: tuple[Finding, ...] = ()
    summary: ReconSummary = Field(default_factory=ReconSummary)
    config: ReconConfig = Field(default_factory=ReconConfig)
    rows_a: tuple[Row, ...] = ()
    rows_b: tuple[Row, ...] = ()
    input_hash: str = ""
    skipped_rows_log: tuple[dict[str, str], ...] = ()
    source_metadata: dict[str, str] = Field(default_factory=dict)
