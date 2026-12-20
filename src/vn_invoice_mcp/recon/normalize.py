"""Pure normalization of Invoices, SourceLoadResults, and raw Rows for reconciliation.

Enforces:
- Zero Python ``float`` usage.
- Original raw strings are NEVER silently mutated (normalization stays in matching fields).
- ``tax_code_root``: 10/13-digit enterprise MST -> 10-digit root; 12-digit CCCD -> FULL 12 digits.
- ``invoice_no_norm``: strips leading zeros (all-zero string stays ``"0"``).
- ``symbol_norm``: strips leading template digit ``[1-7]`` from TT78/TT32/TT91 series
  so ``1C26TAA``, ``1/C26TAA``, and ``C26TAA`` match consistently.
- Summary / ``TỔNG CỘNG`` rows are excluded from detail matching and group sums.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from vn_invoice_mcp.core.ids import normalize_invoice_number
from vn_invoice_mcp.core.ids import tax_code_root as core_tax_code_root
from vn_invoice_mcp.core.money import parse_decimal
from vn_invoice_mcp.core.text import norm_code, normalize_text, split_company_name
from vn_invoice_mcp.models.invoice import Invoice, LineNature, RelatedInvoiceKind
from vn_invoice_mcp.models.recon import Row, SourceRole
from vn_invoice_mcp.recon.extract import (
    ExtractedBundle,
    extract_from_invoice,
    extract_from_line,
    extract_from_row_data,
)
from vn_invoice_mcp.recon.sources import SourceLoadResult

_TEMPLATE_SERIES_RE = re.compile(r"^([1-7])([CK]\d{2}[A-Z]{3})$")
_TAX_KEY_PREFERENCE: tuple[str, ...] = (
    "tax_code",
    "mst",
    "cccd",
    "personal_id",
    "buyer_tax_code",
    "seller_tax_code",
    "company_tax_code",
)
_SUMMARY_MARKERS: tuple[str, ...] = ("tong cong", "total", "cong")
_CORP_PREFIXES: tuple[str, ...] = ("tong cong ty", "tong cty", "cong ty", "cty ")

_ADJUST_BOILERPLATE_PHRASES: tuple[str, ...] = (
    "dieu chinh tang giam",
    "tang hoac giam",
    "giam hoac tang",
    "tang giam",
    "giam tang",
    "dieu chinh thay the",
    "increase or decrease",
    "increase decrease",
)
_ADJUST_DECREASE_CUES: tuple[str, ...] = (
    "dieu chinh giam",
    "giam tien",
    "giam gia",
    "giam tru",
    "giam so luong",
    "giam doanh thu",
    "giam thanh tien",
    "giam thue",
    "adjustment decrease",
    "credit note",
)
_ADJUST_INCREASE_CUES: tuple[str, ...] = (
    "dieu chinh tang",
    "tang tien",
    "tang gia",
    "tang so luong",
    "bo sung tang",
    "tang doanh thu",
    "tang thanh tien",
    "tang thue",
    "adjustment increase",
    "debit note",
)


def detect_adjustment_direction(
    texts: Sequence[str | None],
    *,
    amount: Decimal | None = None,
) -> Literal["decrease", "increase", "unknown"]:
    """Determine ``ADJUST`` invoice direction without flipping already-negative amounts.

    Strips generic boilerplate such as ``"điều chỉnh tăng/giảm"`` before matching explicit
    directional cues.
    """
    if amount is not None and amount < Decimal("0"):
        return "decrease"

    has_decrease = False
    has_increase = False
    for raw_text in texts:
        if not raw_text or not raw_text.strip():
            continue
        cleaned = normalize_text(raw_text)
        if not cleaned:
            continue
        for phrase in _ADJUST_BOILERPLATE_PHRASES:
            cleaned = re.sub(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            continue
        if any(
            re.search(rf"(?<![a-z0-9]){re.escape(cue)}(?![a-z0-9])", cleaned) is not None
            for cue in _ADJUST_DECREASE_CUES
        ):
            has_decrease = True
        if any(
            re.search(rf"(?<![a-z0-9]){re.escape(cue)}(?![a-z0-9])", cleaned) is not None
            for cue in _ADJUST_INCREASE_CUES
        ):
            has_increase = True

    if has_decrease and not has_increase:
        return "decrease"
    if has_increase and not has_decrease:
        return "increase"
    return "unknown"


def extract_template_from_symbol(series: str | None) -> str | None:
    """Extract leading template digit ``1..7`` from combined series like ``1C26TAA`` if present."""
    if not series:
        return None
    cleaned = norm_code(series)
    match = _TEMPLATE_SERIES_RE.fullmatch(cleaned)
    return match.group(1) if match is not None else None


def normalize_invoice_symbol(
    series: str | None,
    template_code: str | None = None,
) -> str | None:
    """Normalize ``KHHDon`` consistently with or without leading template digit (e.g. ``1C26TAA``).

    Examples: ``"1C26TAA"`` -> ``"C26TAA"``, ``"1/C26TAA"`` -> ``"C26TAA"``,
    ``"7K26XAA"`` -> ``"K26XAA"``, ``"C26TAA"`` -> ``"C26TAA"``, ``"AA/20E"`` -> ``"AA20E"``.
    """
    if not series:
        return None
    cleaned = norm_code(series)
    if not cleaned:
        return None
    match = _TEMPLATE_SERIES_RE.fullmatch(cleaned)
    if match is not None:
        return match.group(2)
    tpl = (template_code or "").strip()
    if tpl and cleaned.startswith(tpl) and len(cleaned) - len(tpl) == 6:
        tail = cleaned[len(tpl) :]
        if re.fullmatch(r"[CK]\d{2}[A-Z]{3}", tail):
            return tail
    return cleaned


def is_summary_row(row: Row) -> bool:
    """Return True if ``row`` is a summary/``TỔNG CỘNG`` row excluded from detail matching."""
    if row.is_summary:
        return True
    if row.raw.get("__is_summary__", "").strip().lower() == "true":
        return True
    if not row.keys and row.name:
        norm = normalize_text(row.name)
        if norm and not norm.startswith(_CORP_PREFIXES):
            for marker in _SUMMARY_MARKERS:
                if norm == marker or norm.startswith(f"{marker} "):
                    return True
    return False


def _format_amount_key(amount: Decimal | None) -> str:
    if amount is None:
        return ""
    if amount == 0:
        return "0"
    return format(amount.normalize(), "f")


def canonical_row_key(row: Row) -> tuple[str, ...]:
    """Build a deterministic content-based sort key independent of input list order."""
    return (
        row.tax_code_root or "",
        row.symbol_norm or "",
        row.invoice_no_norm or "",
        row.keys.get("ticket_no", ""),
        row.keys.get("booking_code", ""),
        row.row_date.isoformat() if row.row_date is not None else "",
        _format_amount_key(row.amount),
        (row.currency or "VND").strip().upper(),
        row.name_core or "",
        row.legal_form or "",
        row.group_id or "",
        row.ref,
    )


def _apply_bundle_to_keys(
    bundle: ExtractedBundle,
    keys: dict[str, str],
    confidences: dict[str, Decimal],
) -> None:
    if bundle.pnrs:
        top_pnr = bundle.pnrs[0]
        if "booking_code" not in keys or top_pnr.confidence >= confidences.get(
            "booking_code", Decimal("0")
        ):
            keys["booking_code"] = top_pnr.value
            confidences["booking_code"] = top_pnr.confidence
        if len(bundle.pnrs) > 1:
            keys["booking_codes"] = "|".join(sorted(p.value for p in bundle.pnrs))
    if bundle.tickets:
        top_ticket = bundle.tickets[0]
        if "ticket_no" not in keys or top_ticket.confidence >= confidences.get(
            "ticket_no", Decimal("0")
        ):
            keys["ticket_no"] = top_ticket.value
            confidences["ticket_no"] = top_ticket.confidence
        if len(bundle.tickets) > 1:
            keys["ticket_nos"] = "|".join(sorted(t.value for t in bundle.tickets))
    if bundle.itineraries:
        top_itin = bundle.itineraries[0]
        if "itinerary" not in keys:
            keys["itinerary"] = top_itin.value
            confidences["itinerary"] = top_itin.confidence
    if bundle.airlines:
        top_airline = bundle.airlines[0]
        if "airline" not in keys:
            keys["airline"] = top_airline.value
            confidences["airline"] = top_airline.confidence


def _resolve_tax_root(row: Row) -> str | None:
    if row.tax_code_root and row.tax_code_root.strip():
        root = core_tax_code_root(row.tax_code_root)
        return root or None
    for field in _TAX_KEY_PREFERENCE:
        candidate = row.keys.get(field) or row.raw.get(field)
        if candidate and candidate.strip():
            root = core_tax_code_root(candidate)
            if root:
                return root
    return None


def _resolve_fx_rate(row: Row) -> Decimal | None:
    if row.fx_rate is not None:
        return row.fx_rate
    for field in ("fx_rate", "exchange_rate", "ty_gia", "tgia"):
        raw_val = row.raw.get(field)
        if raw_val and raw_val.strip():
            parsed = parse_decimal(raw_val, locale_hint="xml")
            if parsed.value is not None and parsed.value > Decimal("0"):
                return parsed.value
    return None


def normalize_row(row: Row) -> Row:
    """Normalize a ``Row`` idempotently into canonical matching form without mutating ``raw``."""
    new_keys: dict[str, str] = dict(row.keys)
    new_confidences: dict[str, Decimal] = dict(row.key_confidences)

    # Company name split (preserve original row.name!)
    name_core = row.name_core
    legal_form = row.legal_form
    if row.name is not None and row.name.strip():
        parts = split_company_name(row.name)
        name_core = parts.core_name or None
        legal_form = parts.legal_form

    # Tax ID root: 10/13-digit MST -> 10 digits; 12-digit CCCD -> FULL 12 digits!
    tax_root = _resolve_tax_root(row)
    if tax_root and "tax_code_root" not in new_keys:
        new_keys["tax_code_root"] = tax_root

    # Invoice number normalization (strip leading zeros; all-zero stays "0")
    raw_inv_no = row.invoice_no_norm or new_keys.get("invoice_no") or row.raw.get("invoice_no")
    inv_no_norm = normalize_invoice_number(raw_inv_no) or None
    if inv_no_norm:
        new_keys["invoice_no"] = inv_no_norm

    # Symbol / series normalization (consistent with/without leading template digit)
    raw_tpl = new_keys.get("template_code") or row.raw.get("template_code")
    raw_series = row.symbol_norm or new_keys.get("series") or row.raw.get("series")
    inferred_tpl = extract_template_from_symbol(raw_series)
    tpl_norm = (raw_tpl or inferred_tpl or "").strip().upper()
    if tpl_norm:
        new_keys["template_code"] = tpl_norm
    sym_norm = normalize_invoice_symbol(raw_series, tpl_norm or None)
    if sym_norm:
        new_keys["symbol"] = sym_norm

    # Domain key extraction from mapped fields and free text
    had_mapped_pnr = bool(row.keys.get("booking_code"))
    bundle = extract_from_row_data(row.raw, new_keys)
    _apply_bundle_to_keys(bundle, new_keys, new_confidences)
    if had_mapped_pnr and "booking_code" in new_keys and "booking_code" not in new_confidences:
        new_confidences["booking_code"] = Decimal("1.00")

    currency = (row.currency or "VND").strip().upper() or "VND"
    fx_rate = _resolve_fx_rate(row)

    return row.model_copy(
        update={
            "keys": new_keys,
            "key_confidences": new_confidences,
            "tax_code_root": tax_root,
            "invoice_no_norm": inv_no_norm,
            "symbol_norm": sym_norm,
            "name_core": name_core,
            "legal_form": legal_form,
            "currency": currency,
            "fx_rate": fx_rate,
        }
    )


def normalize_rows(
    rows: Sequence[Row],
    *,
    exclude_summary: bool = True,
) -> tuple[tuple[Row, ...], int]:
    """Normalize a sequence of ``Row`` objects and optionally filter out summary rows."""
    normalized: list[Row] = []
    skipped = 0
    for row in rows:
        if exclude_summary and is_summary_row(row):
            skipped += 1
            continue
        normalized.append(normalize_row(row))
    return tuple(normalized), skipped


def normalize_source_result(result: SourceLoadResult) -> tuple[Row, ...]:
    """Convert detail rows of a M4 ``SourceLoadResult`` into normalized ``Row`` objects.

    ``result.total_rows`` (``TỔNG CỘNG`` / grand total rows) are NEVER included.
    """
    normalized, _ = normalize_rows(result.rows, exclude_summary=True)
    return normalized


def _build_invoice_identity(
    seller_root: str | None,
    tpl: str,
    sym_norm: str | None,
    inv_no_norm: str | None,
) -> str | None:
    if not (seller_root and inv_no_norm):
        return None
    return f"{seller_root}|{tpl}|{sym_norm or ''}|{inv_no_norm}"


def _invoice_ref(
    invoice: Invoice,
    *,
    sym_norm: str | None,
    inv_no_norm: str | None,
    multi_in_file: bool,
) -> str:
    base = invoice.file or "invoice"
    if not multi_in_file:
        return base
    suffix = f"{sym_norm or ''}-{inv_no_norm or invoice.content_hash[:8]}"
    return f"{base}#{suffix}"


def _normalize_single_invoice(
    invoice: Invoice,
    *,
    source_id: str,
    party_side: Literal["buyer", "seller"],
    granularity: Literal["invoice", "line"],
    multi_in_file: bool,
) -> tuple[Row, ...]:
    if party_side == "buyer":
        primary = (
            invoice.buyer if (invoice.buyer.name or invoice.buyer.tax_code) else invoice.seller
        )
    else:
        primary = (
            invoice.seller if (invoice.seller.name or invoice.seller.tax_code) else invoice.buyer
        )

    seller_root = core_tax_code_root(invoice.seller.tax_code) if invoice.seller.tax_code else None
    buyer_root = core_tax_code_root(invoice.buyer.tax_code) if invoice.buyer.tax_code else None
    chosen_root = core_tax_code_root(primary.tax_code) if primary.tax_code else None

    inv_no_norm = normalize_invoice_number(invoice.number) or None
    tpl_norm = (
        (invoice.template_code or extract_template_from_symbol(invoice.series) or "")
        .strip()
        .upper()
    )
    sym_norm = normalize_invoice_symbol(invoice.series, tpl_norm or None)
    inv_identity = _build_invoice_identity(seller_root, tpl_norm, sym_norm, inv_no_norm)
    inv_ref = _invoice_ref(
        invoice,
        sym_norm=sym_norm,
        inv_no_norm=inv_no_norm,
        multi_in_file=multi_in_file,
    )

    name_raw = primary.name.strip() if primary.name and primary.name.strip() else None
    name_core: str | None = None
    legal_form: str | None = None
    if name_raw is not None:
        parts = split_company_name(name_raw)
        name_core = parts.core_name or None
        legal_form = parts.legal_form

    base_keys: dict[str, str] = {}
    if chosen_root:
        base_keys["tax_code_root"] = chosen_root
    if primary.tax_code:
        base_keys["tax_code"] = primary.tax_code
    if seller_root:
        base_keys["seller_tax_code_root"] = seller_root
    if buyer_root:
        base_keys["buyer_tax_code_root"] = buyer_root
    if inv_no_norm:
        base_keys["invoice_no"] = inv_no_norm
    if sym_norm:
        base_keys["symbol"] = sym_norm
    if invoice.series:
        base_keys["series"] = invoice.series
    if tpl_norm:
        base_keys["template_code"] = tpl_norm

    base_raw: dict[str, str] = {}
    if invoice.number is not None:
        base_raw["invoice_no"] = invoice.number
    if invoice.series is not None:
        base_raw["series"] = invoice.series
    if invoice.template_code is not None:
        base_raw["template_code"] = invoice.template_code
    if primary.tax_code is not None:
        base_raw["tax_code"] = primary.tax_code
    if invoice.seller.tax_code is not None:
        base_raw["seller_tax_code"] = invoice.seller.tax_code
    if invoice.buyer.tax_code is not None:
        base_raw["buyer_tax_code"] = invoice.buyer.tax_code
    if invoice.seller.name is not None:
        base_raw["seller_name"] = invoice.seller.name
    if invoice.buyer.name is not None:
        base_raw["buyer_name"] = invoice.buyer.name
    if inv_identity is not None:
        base_raw["invoice_identity_key"] = inv_identity
    if invoice.content_hash:
        base_raw["content_hash"] = invoice.content_hash

    rel = invoice.related_invoice
    if rel is not None:
        rel_tpl = (rel.template_code or tpl_norm).strip().upper()
        rel_sym = normalize_invoice_symbol(rel.series or invoice.series, rel_tpl or None) or ""
        rel_num = normalize_invoice_number(rel.number)
        base_raw["related_kind"] = rel.kind.value
        if seller_root and rel_num:
            base_raw["related_target_key"] = f"{seller_root}|{rel_tpl}|{rel_sym}|{rel_num}"
        if rel.number:
            base_raw["related_number"] = rel.number
        if rel.series:
            base_raw["related_series"] = rel.series
        if rel.note and rel.note.strip():
            base_raw["related_note"] = rel.note.strip()
        if "THDon" in invoice.extra and invoice.extra["THDon"].strip():
            base_raw["invoice_title"] = invoice.extra["THDon"].strip()
        if rel.kind == RelatedInvoiceKind.ADJUST:
            dir_texts: list[str | None] = [
                rel.note,
                invoice.extra.get("THDon"),
                *(v for k, v in sorted(invoice.extra.items()) if k != "THDon"),
                *(line.description for line in invoice.lines),
            ]
            direction = detect_adjustment_direction(dir_texts, amount=invoice.total_payable)
            base_raw["adjustment_direction"] = direction
            if invoice.total_payable is not None:
                base_raw["raw_amount"] = format(invoice.total_payable, "f")

    currency = (invoice.currency or "VND").strip().upper() or "VND"
    group_id = inv_identity or inv_ref

    if granularity == "invoice":
        keys = dict(base_keys)
        confidences: dict[str, Decimal] = {}
        raw = dict(base_raw)
        if invoice.lines:
            joined_desc = " | ".join(line.description for line in invoice.lines if line.description)
            if joined_desc:
                raw["description"] = joined_desc
        bundle = extract_from_invoice(invoice)
        _apply_bundle_to_keys(bundle, keys, confidences)
        return (
            Row(
                source_id=source_id,
                source_role=SourceRole.EINVOICE_XML,
                ref=inv_ref,
                keys=keys,
                key_confidences=confidences,
                tax_code_root=chosen_root,
                invoice_no_norm=inv_no_norm,
                symbol_norm=sym_norm,
                name=name_raw,
                name_core=name_core,
                legal_form=legal_form,
                row_date=invoice.issue_date,
                amount=invoice.total_payable,
                currency=currency,
                fx_rate=invoice.fx_rate,
                group_id=group_id,
                is_summary=False,
                raw=raw,
            ),
        )

    rows_out: list[Row] = []
    for idx, line in enumerate(invoice.lines, start=1):
        if line.nature == LineNature.NOTE and (line.amount is None or line.amount == Decimal("0")):
            continue
        keys = dict(base_keys)
        confidences = {}
        raw = dict(base_raw)
        if line.description:
            raw["description"] = line.description
        if line.code:
            raw["line_code"] = line.code
        line_bundle = extract_from_line(line, source_prefix=inv_ref)
        _apply_bundle_to_keys(line_bundle, keys, confidences)
        line_suffix = line.source_path or f"line#{idx}"
        rows_out.append(
            Row(
                source_id=source_id,
                source_role=SourceRole.EINVOICE_XML,
                ref=f"{inv_ref}:{line_suffix}",
                keys=keys,
                key_confidences=confidences,
                tax_code_root=chosen_root,
                invoice_no_norm=inv_no_norm,
                symbol_norm=sym_norm,
                name=name_raw,
                name_core=name_core,
                legal_form=legal_form,
                row_date=invoice.issue_date,
                amount=line.amount,
                currency=currency,
                fx_rate=invoice.fx_rate,
                group_id=group_id,
                is_summary=False,
                raw=raw,
            )
        )
    return tuple(rows_out)


def normalize_invoice(
    invoice: Invoice,
    *,
    source_id: str = "xml",
    party_side: Literal["buyer", "seller"] = "seller",
    granularity: Literal["invoice", "line"] = "invoice",
) -> tuple[Row, ...]:
    """Convert a single ``Invoice`` into normalized reconciliation ``Row`` object(s)."""
    return _normalize_single_invoice(
        invoice,
        source_id=source_id,
        party_side=party_side,
        granularity=granularity,
        multi_in_file=False,
    )


def normalize_invoices(
    invoices: Sequence[Invoice],
    *,
    source_id: str = "xml",
    party_side: Literal["buyer", "seller"] = "seller",
    granularity: Literal["invoice", "line"] = "invoice",
) -> tuple[Row, ...]:
    """Convert a batch of ``Invoice`` objects into normalized ``Row`` objects."""
    file_counts = Counter(inv.file for inv in invoices if inv.file)
    out: list[Row] = []
    for inv in invoices:
        multi = bool(inv.file) and file_counts[inv.file] > 1
        out.extend(
            _normalize_single_invoice(
                inv,
                source_id=source_id,
                party_side=party_side,
                granularity=granularity,
                multi_in_file=multi,
            )
        )
    return tuple(out)


__all__ = [
    "canonical_row_key",
    "detect_adjustment_direction",
    "extract_template_from_symbol",
    "is_summary_row",
    "normalize_invoice",
    "normalize_invoice_symbol",
    "normalize_invoices",
    "normalize_row",
    "normalize_rows",
    "normalize_source_result",
]
