"""Frozen Pydantic v2 models for normalized Vietnamese e-invoices (TT78 / TT32 / TT91 / QD1233)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from vn_invoice_mcp.core.ids import normalize_invoice_number, normalize_tax_code
from vn_invoice_mcp.models.finding import Finding


def _reject_float_and_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("bool is not allowed for Decimal fields")
    if value is not None and not isinstance(value, Decimal | int | str):
        raise ValueError(
            f"Unsupported type {type(value).__name__} for Decimal field; "
            "binary floating-point is forbidden"
        )
    return value


StrictDecimal = Annotated[Decimal, BeforeValidator(_reject_float_and_bool)]
OptionalStrictDecimal = Annotated[Decimal | None, BeforeValidator(_reject_float_and_bool)]


class LineNature(StrEnum):
    """Line item nature from XML tag `TChat`."""

    NORMAL = "NORMAL"
    PROMO = "PROMO"
    DISCOUNT = "DISCOUNT"
    NOTE = "NOTE"
    UNKNOWN = "UNKNOWN"


class TaxCategory(StrEnum):
    """VAT rate category including `KTPVDC` (Appendix V, QĐ 1233/QĐ-CT)."""

    RATE = "RATE"
    KCT = "KCT"
    KKKNT = "KKKNT"
    KTPVDC = "KTPVDC"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class RelatedInvoiceKind(StrEnum):
    """Relationship to an original invoice (replacement / adjustment / cancellation)."""

    REPLACE = "REPLACE"
    ADJUST = "ADJUST"
    CANCEL = "CANCEL"
    UNKNOWN = "UNKNOWN"


class SignatureFormat(StrEnum):
    """Digital signature format (parallel XMLDSig & XAdES per QĐ 1233/QĐ-CT)."""

    XMLDSIG = "XMLDSIG"
    XADES = "XADES"
    MIXED = "MIXED"
    NONE = "NONE"
    UNKNOWN = "UNKNOWN"


class Party(BaseModel):
    """Seller or buyer entity details extracted from an e-invoice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = None
    tax_code: str | None = None
    address: str | None = None
    phone: str | None = None
    email: str | None = None
    bank_account: str | None = None
    bank_name: str | None = None
    raw: dict[str, str] = Field(default_factory=dict)


class LineItem(BaseModel):
    """Normalized line item (`HHDVu`) with original values and XPath evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_no: int | None = None
    nature: LineNature = LineNature.UNKNOWN
    code: str | None = None
    description: str | None = None
    unit: str | None = None
    quantity: OptionalStrictDecimal = None
    unit_price: OptionalStrictDecimal = None
    discount_rate: OptionalStrictDecimal = None
    discount_amount: OptionalStrictDecimal = None
    amount: OptionalStrictDecimal = None
    tax_rate_raw: str | None = None
    tax_rate: OptionalStrictDecimal = None
    tax_category: TaxCategory = TaxCategory.UNKNOWN
    source_path: str = ""


class TaxBreakdown(BaseModel):
    """Aggregated tax rate bucket (`THTTLTSuat/LTSuat`) from invoice summary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rate_raw: str
    rate: OptionalStrictDecimal = None
    taxable_amount: OptionalStrictDecimal = None
    tax_amount: OptionalStrictDecimal = None


class SignatureInfo(BaseModel):
    """Structural and optional cryptographic digital signature metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present_seller: bool = False
    present_buyer: bool = False
    present_authority: bool = False
    signature_format: SignatureFormat = SignatureFormat.NONE
    structurally_valid: bool | None = None
    crypto_verified: bool | None = None
    signer_subject: str | None = None
    signing_time: datetime | None = None
    reference_uri_ok: bool | None = None


class RelatedInvoice(BaseModel):
    """Reference to an original invoice for replacement, adjustment, or cancellation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: RelatedInvoiceKind = RelatedInvoiceKind.UNKNOWN
    template_code: str | None = None
    series: str | None = None
    number: str | None = None
    issue_date: date | None = None
    note: str | None = None


class Invoice(BaseModel):
    """Canonical immutable representation of a Vietnamese e-invoice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str
    vendor_flavor: str | None = None
    schema_version: str | None = None
    template_code: str | None = None
    series: str | None = None
    number: str | None = None
    issue_date: date | None = None
    currency: str | None = None
    fx_rate: OptionalStrictDecimal = None
    payment_method: str | None = None
    tax_authority_code: str | None = None
    seller: Party = Field(default_factory=Party)
    buyer: Party = Field(default_factory=Party)
    lines: tuple[LineItem, ...] = ()
    tax_breakdown: tuple[TaxBreakdown, ...] = ()
    total_before_tax: OptionalStrictDecimal = None
    total_tax: OptionalStrictDecimal = None
    total_discount: OptionalStrictDecimal = None
    total_payable: OptionalStrictDecimal = None
    total_payable_words: str | None = None
    related_invoice: RelatedInvoice | None = None
    signature: SignatureInfo = Field(default_factory=SignatureInfo)
    extra: dict[str, str] = Field(default_factory=dict)
    unknown_tags: tuple[str, ...] = ()
    parse_issues: tuple[Finding, ...] = ()
    content_hash: str = ""

    @property
    def identity_key(self) -> tuple[str | None, str | None, str | None, str | None]:
        """Return the raw business identity tuple `(seller_mst, template, series, number)`."""
        return (
            self.seller.tax_code,
            self.template_code,
            self.series,
            self.number,
        )

    @property
    def normalized_identity_key(self) -> tuple[str, str, str, str]:
        """Return the matching-layer identity tuple without mutating stored raw values."""
        return (
            normalize_tax_code(self.seller.tax_code or ""),
            (self.template_code or "").strip().upper(),
            (self.series or "").strip().upper(),
            normalize_invoice_number(self.number),
        )
