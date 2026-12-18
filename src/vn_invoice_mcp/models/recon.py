"""Frozen Pydantic v2 models for reconciliation rows, scoring, configs, and tolerances."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class Row(BaseModel):
    """Normalized record from XML or Excel/CSV ready for 3-tier reconciliation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    source_role: SourceRole | str = SourceRole.GENERIC
    ref: str
    keys: dict[str, str] = Field(default_factory=dict)
    name: str | None = None
    name_core: str | None = None
    legal_form: str | None = None
    row_date: date | None = None
    amount: OptionalStrictDecimal = None
    currency: str = "VND"
    group_id: str | None = None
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
    amount_diff: StrictDecimal
    date_diff_days: int | None = None
    used_hard_key: bool = False
    legal_form_diff: bool = False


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
    multi_candidate_gap: StrictDecimal = Decimal("5")
    name_green_threshold: StrictDecimal = Decimal("0.97")
    legal_form_penalty: StrictDecimal = Decimal("0.10")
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
        return self
