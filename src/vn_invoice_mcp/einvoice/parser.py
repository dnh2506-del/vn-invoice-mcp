"""Tolerant, version-agnostic, envelope-agnostic e-invoice XML parser.

Accepts bare `<DLHDon>`, `<HDon><DLHDon>`, and message envelopes such as
`<TDiep><DLieu><HDon><DLHDon>` with or without default namespaces. Unknown tags never fail the
parse; they are collected in `unknown_tags`/`extra`/`Party.raw`. All numbers go through
`core.money.parse_decimal` (no binary floating point anywhere).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.core.money import money_context, parse_decimal
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.einvoice import fieldmap as fm
from vn_invoice_mcp.einvoice.signature import (
    analyze_signatures,
    verify_signatures_crypto,
)
from vn_invoice_mcp.einvoice.vendors import detect_vendor
from vn_invoice_mcp.einvoice.xml_safe import (
    XmlElement,
    XmlLimits,
    element_text,
    find_all,
    find_first,
    iter_children,
    iter_descendants,
    local_name,
    parse_xml_safe,
    xpath_of,
)
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import (
    Invoice,
    LineItem,
    Party,
    RelatedInvoice,
    TaxBreakdown,
)

MAX_UNKNOWN_TAGS = 500


@dataclass(frozen=True, slots=True)
class ParseOutcome:
    """Result of parsing one XML document (may contain several invoices)."""

    invoices: tuple[Invoice, ...]
    findings: tuple[Finding, ...]
    encoding: str | None = None

    @property
    def ok(self) -> bool:
        """True when at least one invoice was produced."""
        return bool(self.invoices)


@dataclass(slots=True)
class _Ctx:
    """Mutable per-invoice accumulation scratchpad (local to one parse call)."""

    dl: XmlElement
    findings: list[Finding]
    consumed: dict[int, XmlElement]
    unknown: set[str]
    extra: dict[str, str]
    vendor_signals: list[str]

    def mark(self, node: XmlElement) -> None:
        """Record `node` as consumed (keeps a reference so `id()` stays unique)."""
        self.consumed[id(node)] = node


# ----------------------------------------------------------------------------
# Scalar extraction
# ----------------------------------------------------------------------------


def _rel_path(element: XmlElement, dl: XmlElement) -> str:
    names: list[str] = []
    node: XmlElement | None = element
    while node is not None and node is not dl:
        names.append(local_name(node))
        node = node.getparent()
    return "/".join(reversed(names))


def _first_text(
    ctx: _Ctx, parent: XmlElement, paths: tuple[str, ...]
) -> tuple[str | None, XmlElement | None]:
    for path in paths:
        for node in find_all(parent, path):
            ctx.mark(node)
            text = element_text(node)
            if text is not None:
                return text, node
    return None, None


def _convert(
    ctx: _Ctx, text: str | None, kind: fm.FieldKind, source_ref: str
) -> str | date | Decimal | int | None:
    if text is None:
        return None
    if kind == "str":
        return text
    if kind == "date":
        date_result = parse_date(text, source_ref=source_ref)
        ctx.findings.extend(date_result.findings)
        return date_result.value
    number = parse_decimal(text, locale_hint="xml", source_ref=source_ref)
    ctx.findings.extend(number.findings)
    if kind == "decimal":
        return number.value
    if number.value is not None and number.value == number.value.to_integral_value():
        return int(number.value)
    return None


def _field(ctx: _Ctx, name: str, parent: XmlElement | None = None) -> Any:
    spec = fm.FIELD_MAP[name]
    base = parent if parent is not None else ctx.dl
    text, node = _first_text(ctx, base, spec.paths)
    source_ref = xpath_of(node) if node is not None else f"{xpath_of(base)}/{spec.paths[0]}"
    value = _convert(ctx, text, spec.kind, source_ref)
    if spec.required and text is None:
        ctx.findings.append(
            build_finding(
                "P004_REQUIRED_FIELD_MISSING",
                evidence={"field": name, "candidates": " | ".join(spec.paths)},
                source_ref=source_ref,
            )
        )
    return value


def _tagged(
    ctx: _Ctx,
    parent: XmlElement,
    tags: dict[str, tuple[str, fm.FieldKind]],
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, (tag, kind) in tags.items():
        node = find_first(parent, tag)
        if node is None:
            values[key] = None
            continue
        ctx.mark(node)
        values[key] = _convert(ctx, element_text(node), kind, xpath_of(node))
    return values


# ----------------------------------------------------------------------------
# Structured sections
# ----------------------------------------------------------------------------


def _collect_ttkhac(ctx: _Ctx, container: XmlElement, prefix: str = "") -> dict[str, str]:
    pairs: dict[str, str] = {}
    for ttin in find_all(container, "TTin"):
        ctx.mark(ttin)
        for child in ttin:
            ctx.mark(child)
        name = element_text(find_first(ttin, fm.TTIN_NAME_TAG))
        value = element_text(find_first(ttin, fm.TTIN_VALUE_TAG)) or ""
        if name is None:
            continue
        key = f"{prefix}{name}"
        suffix = 2
        while key in pairs:
            key = f"{prefix}{name}#{suffix}"
            suffix += 1
        pairs[key] = value
    return pairs


def _record_unknown_leaf(ctx: _Ctx, node: XmlElement, into: dict[str, str] | None) -> None:
    rel = _rel_path(node, ctx.dl)
    ctx.unknown.add(rel)
    text = element_text(node)
    if text is not None:
        if into is not None:
            into.setdefault(local_name(node), text)
        else:
            ctx.extra.setdefault(f"xml:{rel}", text)


def _build_party(
    ctx: _Ctx, containers: tuple[str, ...], *, name_fallback: tuple[str, ...] = ()
) -> Party:
    container: XmlElement | None = None
    for path in containers:
        container = find_first(ctx.dl, path)
        if container is not None:
            break
    if container is None:
        return Party()
    ctx.mark(container)

    values: dict[str, str | None] = {}
    for attr, tags in fm.PARTY_TAGS.items():
        candidate_tags = tags + (name_fallback if attr == "name" else ())
        text: str | None = None
        for tag in candidate_tags:
            for node in iter_children(container, tag):
                ctx.mark(node)
                text = text or element_text(node)
        values[attr] = text

    raw: dict[str, str] = {}
    for child in container:
        if id(child) in ctx.consumed or local_name(child) == "":
            continue
        if local_name(child) == "TTKhac":
            ctx.mark(child)
            raw.update(_collect_ttkhac(ctx, child, prefix="TTKhac:"))
            continue
        if len(child) == 0:
            ctx.mark(child)
            _record_unknown_leaf(ctx, child, raw)
        else:
            ctx.unknown.add(_rel_path(child, ctx.dl))
            for leaf in child.iter():
                if leaf is not child and len(leaf) == 0 and isinstance(leaf.tag, str):
                    ctx.mark(leaf)
                    _record_unknown_leaf(ctx, leaf, raw)
            ctx.mark(child)
    return Party(raw=raw, **values)


def _build_lines(ctx: _Ctx) -> tuple[LineItem, ...]:
    lines: list[LineItem] = []
    for path in fm.LINE_CONTAINERS:
        for node in find_all(ctx.dl, path):
            ctx.mark(node)
            data = _tagged(ctx, node, fm.LINE_TAGS)
            source_path = xpath_of(node)
            tax_ref = f"{source_path}/TSuat"
            rate = fm.parse_tax_rate(data["tax_rate_raw"], source_ref=tax_ref)
            ctx.findings.extend(rate.findings)
            for ttkhac in find_all(node, "TTKhac"):
                ctx.mark(ttkhac)
                pairs = _collect_ttkhac(ctx, ttkhac)
                for key, value in pairs.items():
                    ctx.extra[f"{_rel_path(node, ctx.dl)}[{len(lines) + 1}]:{key}"] = value
            for child in node:
                if id(child) not in ctx.consumed and isinstance(child.tag, str):
                    ctx.unknown.add(_rel_path(child, ctx.dl))
                    ctx.mark(child)
            lines.append(
                LineItem(
                    line_no=data["line_no"],
                    nature=fm.map_line_nature(data["nature"]),
                    code=data["code"],
                    description=data["description"],
                    unit=data["unit"],
                    quantity=data["quantity"],
                    unit_price=data["unit_price"],
                    discount_rate=data["discount_rate"],
                    discount_amount=data["discount_amount"],
                    amount=data["amount"],
                    tax_rate_raw=data["tax_rate_raw"],
                    tax_rate=rate.rate,
                    tax_category=rate.category,
                    source_path=source_path,
                )
            )
    return tuple(lines)


def _build_tax_breakdown(ctx: _Ctx) -> tuple[TaxBreakdown, ...]:
    buckets: list[TaxBreakdown] = []
    for path in fm.TAX_BREAKDOWN_CONTAINERS:
        for node in find_all(ctx.dl, path):
            ctx.mark(node)
            data = _tagged(ctx, node, fm.TAX_BREAKDOWN_TAGS)
            raw = data["rate_raw"] or ""
            rate = fm.parse_tax_rate(raw, source_ref=f"{xpath_of(node)}/TSuat")
            ctx.findings.extend(rate.findings)
            for child in node:
                if id(child) not in ctx.consumed and isinstance(child.tag, str):
                    ctx.unknown.add(_rel_path(child, ctx.dl))
                    ctx.mark(child)
            buckets.append(
                TaxBreakdown(
                    rate_raw=raw,
                    rate=rate.rate,
                    taxable_amount=data["taxable_amount"],
                    tax_amount=data["tax_amount"],
                )
            )
    return tuple(buckets)


def _build_related(ctx: _Ctx) -> RelatedInvoice | None:
    for path in fm.RELATED_CONTAINERS:
        node = find_first(ctx.dl, path)
        if node is None:
            continue
        ctx.mark(node)
        data = _tagged(ctx, node, fm.RELATED_TAGS)
        return RelatedInvoice(
            kind=fm.map_related_kind(data["kind"]),
            template_code=data["template_code"],
            series=data["series"],
            number=data["number"],
            issue_date=data["issue_date"],
            note=data["note"],
        )
    return None


def _collect_unknown(ctx: _Ctx, node: XmlElement, rel: str) -> None:
    for child in node:
        if not isinstance(child.tag, str):
            continue
        name = local_name(child)
        path = f"{rel}/{name}" if rel else name
        if id(child) in ctx.consumed:
            continue
        if path in fm.KNOWN_CONTAINERS:
            _collect_unknown(ctx, child, path)
        elif len(child) == 0:
            _record_unknown_leaf(ctx, child, None)
        else:
            ctx.unknown.add(path)
            _collect_unknown(ctx, child, path)


# ----------------------------------------------------------------------------
# Hashing
# ----------------------------------------------------------------------------


def _norm_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == 0:
        return "0"
    with money_context():
        normalized = value.normalize()
    return format(normalized, "f")


def _norm_str(value: str | None) -> str | None:
    return normalize_text(value) if value else None


def _content_hash(invoice: Invoice) -> str:
    """sha256 over normalized business content (excludes identity, signature, file, vendor)."""
    payload: dict[str, Any] = {
        "issue_date": invoice.issue_date.isoformat() if invoice.issue_date else None,
        "currency": _norm_str(invoice.currency),
        "fx_rate": _norm_decimal(invoice.fx_rate),
        "seller": [_norm_str(invoice.seller.tax_code), _norm_str(invoice.seller.name)],
        "buyer": [_norm_str(invoice.buyer.tax_code), _norm_str(invoice.buyer.name)],
        "lines": [
            [
                line.nature.value,
                _norm_str(line.code),
                _norm_str(line.description),
                _norm_str(line.unit),
                _norm_decimal(line.quantity),
                _norm_decimal(line.unit_price),
                _norm_decimal(line.discount_rate),
                _norm_decimal(line.discount_amount),
                _norm_decimal(line.amount),
                _norm_str(line.tax_rate_raw),
            ]
            for line in invoice.lines
        ],
        "tax_breakdown": [
            [
                _norm_str(item.rate_raw),
                _norm_decimal(item.taxable_amount),
                _norm_decimal(item.tax_amount),
            ]
            for item in invoice.tax_breakdown
        ],
        "totals": [
            _norm_decimal(invoice.total_before_tax),
            _norm_decimal(invoice.total_tax),
            _norm_decimal(invoice.total_discount),
            _norm_decimal(invoice.total_payable),
        ],
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------------
# Invoice assembly
# ----------------------------------------------------------------------------


def _build_invoice(
    dl: XmlElement,
    hdon: XmlElement | None,
    *,
    file: str,
    file_findings: tuple[Finding, ...],
    verify_signature: bool,
) -> Invoice:
    ctx = _Ctx(
        dl=dl,
        findings=list(file_findings),
        consumed={},
        unknown=set(),
        extra={},
        vendor_signals=[],
    )
    schema_version = _field(ctx, "schema_version")
    invoice_title = _field(ctx, "invoice_title")
    if invoice_title is not None:
        ctx.extra["THDon"] = invoice_title
    template_code = _field(ctx, "template_code")
    series = _field(ctx, "series")
    number = _field(ctx, "number")
    issue_date = _field(ctx, "issue_date")
    currency = _field(ctx, "currency")
    fx_rate = _field(ctx, "fx_rate")
    payment_method = _field(ctx, "payment_method")
    authority = _field(ctx, "tax_authority_code")
    if authority is None and hdon is not None:
        authority, node = _first_text(ctx, hdon, fm.ENVELOPE_AUTHORITY_CODE_PATHS)
        if node is not None:
            ctx.mark(node)

    seller = _build_party(ctx, fm.SELLER_CONTAINERS)
    buyer = _build_party(ctx, fm.BUYER_CONTAINERS, name_fallback=fm.BUYER_NAME_FALLBACK_TAGS)
    lines = _build_lines(ctx)
    breakdown = _build_tax_breakdown(ctx)
    total_before_tax = _field(ctx, "total_before_tax")
    total_tax = _field(ctx, "total_tax")
    total_discount = _field(ctx, "total_discount")
    total_payable = _field(ctx, "total_payable")
    total_words = _field(ctx, "total_payable_words")
    related = _build_related(ctx)

    for container_path in fm.TTKHAC_CONTAINERS:
        if container_path.startswith(("NDHDon/NBan", "NDHDon/NMua")):
            continue
        for container in find_all(dl, container_path):
            ctx.mark(container)
            for key, value in _collect_ttkhac(ctx, container).items():
                target = key
                suffix = 2
                while target in ctx.extra:
                    target = f"{key}#{suffix}"
                    suffix += 1
                ctx.extra[target] = value
                ctx.vendor_signals.extend((key, value))

    _collect_unknown(ctx, dl, "")

    signature_analysis = analyze_signatures(hdon, dl, expect_authority=bool(authority))
    signature_info = signature_analysis.info
    ctx.findings.extend(signature_analysis.findings)
    if verify_signature:
        crypto = verify_signatures_crypto(hdon, signature_analysis.details)
        signature_info = signature_info.model_copy(update={"crypto_verified": crypto.verified})
        ctx.findings.extend(crypto.findings)

    for ident in (dl.get("Id"), dl.get("ID"), dl.get("id")):
        if ident:
            ctx.vendor_signals.append(str(ident))
    if hdon is not None:
        for ident in (hdon.get("Id"), hdon.get("ID")):
            if ident:
                ctx.vendor_signals.append(str(ident))
    ctx.vendor_signals.extend(
        detail.signer_subject for detail in signature_analysis.details if detail.signer_subject
    )

    extra = dict(sorted(ctx.extra.items()))
    unknown_tags = tuple(sorted(ctx.unknown))[:MAX_UNKNOWN_TAGS]
    invoice = Invoice(
        file=file,
        vendor_flavor=detect_vendor(ctx.vendor_signals),
        schema_version=schema_version,
        template_code=template_code,
        series=series,
        number=number,
        issue_date=issue_date,
        currency=currency,
        fx_rate=fx_rate,
        payment_method=payment_method,
        tax_authority_code=authority,
        seller=seller,
        buyer=buyer,
        lines=lines,
        tax_breakdown=breakdown,
        total_before_tax=total_before_tax,
        total_tax=total_tax,
        total_discount=total_discount,
        total_payable=total_payable,
        total_payable_words=total_words,
        related_invoice=related,
        signature=signature_info,
        extra=extra,
        unknown_tags=unknown_tags,
        parse_issues=tuple(ctx.findings),
    )
    return invoice.model_copy(update={"content_hash": _content_hash(invoice)})


def _locate_invoice_roots(root: XmlElement) -> list[XmlElement]:
    if local_name(root) == "DLHDon":
        return [root]
    roots: list[XmlElement] = []
    for node in iter_descendants(root, "DLHDon"):
        parent = node.getparent()
        nested = False
        while parent is not None:
            if local_name(parent) == "DLHDon":
                nested = True
                break
            parent = parent.getparent()
        if not nested:
            roots.append(node)
    return roots


def parse_invoice_bytes(
    data: bytes,
    *,
    file: str = "",
    limits: XmlLimits | None = None,
    verify_signature: bool = False,
) -> ParseOutcome:
    """Parse XML bytes into zero or more `Invoice` objects. Never raises on bad data."""
    safe = parse_xml_safe(data, source_ref=file, limits=limits)
    if safe.root is None:
        return ParseOutcome((), safe.findings, safe.encoding)

    roots = _locate_invoice_roots(safe.root)
    if not roots:
        finding = build_finding(
            "P003_ROOT_NOT_FOUND",
            evidence={"root_tag": local_name(safe.root), "xpath": xpath_of(safe.root)},
            source_ref=file or xpath_of(safe.root),
        )
        return ParseOutcome((), (*safe.findings, finding), safe.encoding)

    invoices: list[Invoice] = []
    for dl in roots:
        parent = dl.getparent()
        hdon = parent if parent is not None and local_name(parent) == "HDon" else None
        invoices.append(
            _build_invoice(
                dl,
                hdon,
                file=file,
                file_findings=safe.findings,
                verify_signature=verify_signature,
            )
        )
    return ParseOutcome(tuple(invoices), safe.findings, safe.encoding)
