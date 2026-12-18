"""Candidate-path field mapping for Vietnamese e-invoice XML (QĐ 1450 / QĐ 1233, version-agnostic).

Every logical field is a *priority-ordered list* of candidate paths (local names, relative to the
`DLHDon` element) rather than a single fixed path, so that `PBan 2.1.0`, `2.1.1` and vendor
variants parse alike. All entries are `[VERIFY]` against real samples (see `docs/DECISIONS.md`,
status `PENDING_REAL_SAMPLE`).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from vn_invoice_mcp.core.money import parse_decimal
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import LineNature, RelatedInvoiceKind, TaxCategory

FieldKind = Literal["str", "date", "decimal", "int"]


@dataclass(frozen=True, slots=True)
class Field:
    """One logical invoice field: ordered candidate paths, value kind, required flag."""

    paths: tuple[str, ...]
    kind: FieldKind = "str"
    required: bool = False


# --- Header (TTChung) -------------------------------------------------------
FIELD_MAP: dict[str, Field] = {
    "schema_version": Field(("TTChung/PBan",)),
    "invoice_title": Field(("TTChung/THDon",)),
    "template_code": Field(("TTChung/KHMSHDon",), required=True),
    "series": Field(("TTChung/KHHDon",), required=True),
    "number": Field(("TTChung/SHDon",), required=True),
    "issue_date": Field(("TTChung/NLap",), kind="date", required=True),
    "currency": Field(("TTChung/DVTTe",)),
    "fx_rate": Field(("TTChung/TGia",), kind="decimal"),
    "payment_method": Field(("TTChung/HTTToan",)),
    "tax_authority_code": Field(("TTChung/MCCQT",)),
    "total_before_tax": Field(("NDHDon/TToan/TgTCThue",), kind="decimal"),
    "total_tax": Field(("NDHDon/TToan/TgTThue",), kind="decimal"),
    "total_discount": Field(("NDHDon/TToan/TTCKTMai",), kind="decimal"),
    "total_payable": Field(("NDHDon/TToan/TgTTTBSo",), kind="decimal"),
    "total_payable_words": Field(("NDHDon/TToan/TgTTTBChu",)),
}

# Tax authority code sits on the `HDon` envelope next to `DLHDon` in QĐ 1450 messages.
ENVELOPE_AUTHORITY_CODE_PATHS: tuple[str, ...] = ("MCCQT",)

# --- Parties ----------------------------------------------------------------
SELLER_CONTAINERS: tuple[str, ...] = ("NDHDon/NBan",)
BUYER_CONTAINERS: tuple[str, ...] = ("NDHDon/NMua",)

PARTY_TAGS: dict[str, tuple[str, ...]] = {
    "name": ("Ten",),
    "tax_code": ("MST",),
    "address": ("DChi",),
    "phone": ("SDThoai",),
    "email": ("DCTDTu",),
    "bank_account": ("STKNHang",),
    "bank_name": ("TNHang",),
}
BUYER_NAME_FALLBACK_TAGS: tuple[str, ...] = ("HVTNMHang",)

# --- Lines ------------------------------------------------------------------
LINE_CONTAINERS: tuple[str, ...] = ("NDHDon/DSHHDVu/HHDVu",)
LINE_TAGS: dict[str, tuple[str, FieldKind]] = {
    "line_no": ("STT", "int"),
    "nature": ("TChat", "str"),
    "code": ("MHHDVu", "str"),
    "description": ("THHDVu", "str"),
    "unit": ("DVTinh", "str"),
    "quantity": ("SLuong", "decimal"),
    "unit_price": ("DGia", "decimal"),
    "discount_rate": ("TLCKhau", "decimal"),
    "discount_amount": ("STCKhau", "decimal"),
    "amount": ("ThTien", "decimal"),
    "tax_rate_raw": ("TSuat", "str"),
}

# --- Tax breakdown ----------------------------------------------------------
TAX_BREAKDOWN_CONTAINERS: tuple[str, ...] = ("NDHDon/TToan/THTTLTSuat/LTSuat",)
TAX_BREAKDOWN_TAGS: dict[str, tuple[str, FieldKind]] = {
    "rate_raw": ("TSuat", "str"),
    "taxable_amount": ("ThTien", "decimal"),
    "tax_amount": ("TThue", "decimal"),
}

# --- Free-form key/value pairs (TTKhac/TTin/{TTruong, DLieu}) ---------------
TTKHAC_CONTAINERS: tuple[str, ...] = (
    "TTChung/TTKhac",
    "NDHDon/TToan/TTKhac",
    "NDHDon/NBan/TTKhac",
    "NDHDon/NMua/TTKhac",
)

# --- Related invoice (replacement / adjustment) -----------------------------
RELATED_CONTAINERS: tuple[str, ...] = ("TTChung/TTHDLQuan", "TTHDLQuan")
RELATED_TAGS: dict[str, tuple[str, FieldKind]] = {
    "kind": ("TCHDon", "str"),
    "template_code": ("KHMSHDCLQuan", "str"),
    "series": ("KHHDCLQuan", "str"),
    "number": ("SHDCLQuan", "str"),
    "issue_date": ("NLHDCLQuan", "date"),
    "note": ("GChu", "str"),
}
RELATED_KIND_MAP: dict[str, RelatedInvoiceKind] = {
    "1": RelatedInvoiceKind.REPLACE,
    "2": RelatedInvoiceKind.ADJUST,
}

# --- Structural containers (never reported as unknown tags) -----------------
KNOWN_CONTAINERS: frozenset[str] = frozenset(
    {
        "TTChung",
        "TTChung/TTHDLQuan",
        "TTChung/TTKhac",
        "TTChung/TTKhac/TTin",
        "NDHDon",
        "NDHDon/NBan",
        "NDHDon/NBan/TTKhac",
        "NDHDon/NBan/TTKhac/TTin",
        "NDHDon/NMua",
        "NDHDon/NMua/TTKhac",
        "NDHDon/NMua/TTKhac/TTin",
        "NDHDon/DSHHDVu",
        "NDHDon/DSHHDVu/HHDVu",
        "NDHDon/DSHHDVu/HHDVu/TTKhac",
        "NDHDon/DSHHDVu/HHDVu/TTKhac/TTin",
        "NDHDon/TToan",
        "NDHDon/TToan/THTTLTSuat",
        "NDHDon/TToan/THTTLTSuat/LTSuat",
        "NDHDon/TToan/TTKhac",
        "NDHDon/TToan/TTKhac/TTin",
    }
)

TCHAT_MAP: dict[str, LineNature] = {
    "1": LineNature.NORMAL,
    "2": LineNature.PROMO,
    "3": LineNature.DISCOUNT,
    "4": LineNature.NOTE,
}

TTIN_NAME_TAG = "TTruong"
TTIN_VALUE_TAG = "DLieu"


def map_line_nature(raw: str | None) -> LineNature:
    """Map `TChat` to `LineNature`; unmapped or missing values become `UNKNOWN`."""
    if raw is None:
        return LineNature.UNKNOWN
    return TCHAT_MAP.get(raw.strip(), LineNature.UNKNOWN)


def map_related_kind(raw: str | None) -> RelatedInvoiceKind:
    """Map `TCHDon` to `RelatedInvoiceKind`; unmapped values become `UNKNOWN`."""
    if raw is None:
        return RelatedInvoiceKind.UNKNOWN
    return RELATED_KIND_MAP.get(raw.strip(), RelatedInvoiceKind.UNKNOWN)


@dataclass(frozen=True, slots=True)
class TaxRateParse:
    """Parsed VAT rate token: percent value (e.g. `10` for `10%`), category and findings."""

    rate: Decimal | None
    category: TaxCategory
    findings: tuple[Finding, ...] = ()


_SPECIAL_CATEGORIES: dict[str, TaxCategory] = {
    "KCT": TaxCategory.KCT,
    "KKKNT": TaxCategory.KKKNT,
    "KTPVDC": TaxCategory.KTPVDC,
}


def _parse_percent(body: str, source_ref: str) -> tuple[Decimal | None, tuple[Finding, ...]]:
    number = body.strip().removesuffix("%").strip()
    if not number:
        return None, ()
    result = parse_decimal(number, locale_hint="xml", source_ref=source_ref)
    return result.value, result.findings


def parse_tax_rate(raw: str | None, *, source_ref: str = "") -> TaxRateParse:
    """Parse `TSuat` tokens: `10%`, `0%`, `KCT`, `KKKNT`, `KTPVDC`, `KHAC:3.5%` (QĐ 1233 App. V).

    The percent value is returned as written (`10` for `10%`); non-numeric categories carry
    `rate=None`. Unrecognized tokens yield `TaxCategory.UNKNOWN` without raising.
    """
    if raw is None or not raw.strip():
        return TaxRateParse(None, TaxCategory.UNKNOWN)
    token = raw.strip().replace(" ", "").upper()
    if token in _SPECIAL_CATEGORIES:
        return TaxRateParse(None, _SPECIAL_CATEGORIES[token])
    if token.startswith("KHAC"):
        body = token[4:].lstrip(":")
        rate, findings = _parse_percent(body, source_ref)
        return TaxRateParse(rate, TaxCategory.OTHER, findings)
    if token.endswith("%") or token.replace(".", "", 1).replace(",", "", 1).isdigit():
        rate, findings = _parse_percent(token, source_ref)
        if rate is None:
            return TaxRateParse(None, TaxCategory.UNKNOWN, findings)
        return TaxRateParse(rate, TaxCategory.RATE, findings)
    return TaxRateParse(None, TaxCategory.UNKNOWN)
