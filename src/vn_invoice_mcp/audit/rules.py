"""Pure, deterministic single-invoice audit rules (`A001`–`A020`, excluding batch rules).

All arithmetic runs inside `core.money.money_context()` using `Decimal` only (zero `float`).
Rules never short-circuit: `run_single_invoice_rules` always evaluates every rule so the
returned findings list is complete, explainable (`actual`, `expected`, `fix_hint`), and sorted.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.core.ids import validate_tax_id
from vn_invoice_mcp.core.money import money_abs_diff, money_context, money_sum, round_vnd
from vn_invoice_mcp.core.numwords_vi import to_words, words_match_amount
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import (
    Invoice,
    LineItem,
    LineNature,
    RelatedInvoiceKind,
    StrictDecimal,
    TaxBreakdown,
    TaxCategory,
)

ALLOWED_VAT_RATES: frozenset[Decimal] = frozenset(
    {Decimal("0"), Decimal("5"), Decimal("8"), Decimal("10")}
)
EXEMPT_TAX_CATEGORIES: frozenset[TaxCategory] = frozenset(
    {TaxCategory.KCT, TaxCategory.KKKNT, TaxCategory.KTPVDC}
)
_SERIES_YEAR_RE = re.compile(r"^[CK](\d{2})")
_DEFAULT_NUMBER_PATTERN = r"^\d{1,8}$"
_DEFAULT_SERIES_PATTERN = r"^[CK]\d{2}[TDLMNBGHX][A-Z]{2}$"
_HUNDRED = Decimal("100")
_ZERO = Decimal("0")
_ONE = Decimal("1")


class AuditToleranceConfig(BaseModel):
    """Configurable rounding tolerances (`D010` & Spec §5.3) using `Decimal` only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_amount_vnd: StrictDecimal = Decimal("1")
    sum_rounding_per_line_vnd: StrictDecimal = Decimal("1")
    tax_per_rate_vnd: StrictDecimal = Decimal("1")
    total_payable_vnd: StrictDecimal = Decimal("5")
    strict_mode: bool = False
    fx_decimals: int = Field(default=2, ge=0, le=6)


class AuditConfig(BaseModel):
    """Full configuration for single-invoice and batch e-invoice auditing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tolerance: AuditToleranceConfig = Field(default_factory=AuditToleranceConfig)
    reference_date: date | None = None
    min_issue_date: date = date(2015, 1, 1)
    invoice_number_pattern: str = _DEFAULT_NUMBER_PATTERN
    series_pattern: str = _DEFAULT_SERIES_PATTERN
    include_parse_issues: bool = True
    check_date_sequence: bool = True


def _is_vnd(invoice: Invoice) -> bool:
    return (invoice.currency or "VND").strip().upper() == "VND"


def _fmt_dec(value: Decimal | None) -> str:
    if value is None:
        return ""
    if value == _ZERO:
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _effective_tol(base_vnd: Decimal, invoice: Invoice, config: AuditConfig) -> Decimal:
    if config.tolerance.strict_mode:
        return _ZERO
    if _is_vnd(invoice):
        return base_vnd
    unit = _ONE.scaleb(-config.tolerance.fx_decimals)
    with money_context():
        return base_vnd * unit


def _invoice_ref(invoice: Invoice, suffix: str = "") -> str:
    base = invoice.file or ":".join(part or "" for part in invoice.identity_key) or "invoice"
    return f"{base}{suffix}" if suffix else base


def _line_ref(invoice: Invoice, line: LineItem, idx: int) -> str:
    if line.source_path:
        return f"{invoice.file}:{line.source_path}" if invoice.file else line.source_path
    return _invoice_ref(invoice, f"#line[{idx}]")


def _signed_line_amount(line: LineItem) -> Decimal | None:
    if line.amount is None:
        return None
    if line.nature in (LineNature.PROMO, LineNature.NOTE):
        return None
    if line.nature == LineNature.DISCOUNT:
        with money_context():
            return -abs(line.amount)
    return line.amount


def _tax_bucket_key(
    category: TaxCategory,
    rate: Decimal | None,
    rate_raw: str | None,
) -> str:
    if category in EXEMPT_TAX_CATEGORIES:
        return category.value
    if category == TaxCategory.RATE and rate is not None:
        return f"RATE:{_fmt_dec(rate)}%"
    if category == TaxCategory.OTHER and rate is not None:
        return f"KHAC:{_fmt_dec(rate)}%"
    return f"RAW:{(rate_raw or '').strip().upper()}"


def _tolerance_or_error_finding(
    *,
    code: str,
    actual: Decimal,
    expected: Decimal,
    tol: Decimal,
    source_ref: str,
    extra_evidence: dict[str, str],
    message_vi_override: str | None = None,
    message_en_override: str | None = None,
) -> Finding | None:
    diff = money_abs_diff(actual, expected)
    if diff == _ZERO:
        return None
    base_evidence = {
        **extra_evidence,
        "actual": _fmt_dec(actual),
        "expected": _fmt_dec(expected),
        "diff": _fmt_dec(diff),
        "tolerance": _fmt_dec(tol),
    }
    if diff <= tol:
        return build_finding(
            "A020",
            severity=Severity.INFO,
            evidence={**base_evidence, "check": code},
            source_ref=source_ref,
            message_vi=(
                f"[{code}] Chênh lệch làm tròn {_fmt_dec(diff)} nằm trong dung sai "
                f"<= {_fmt_dec(tol)} (thực tế {_fmt_dec(actual)}, kỳ vọng {_fmt_dec(expected)})."
            ),
            message_en=(
                f"[{code}] Rounding difference {_fmt_dec(diff)} within tolerance "
                f"<= {_fmt_dec(tol)} (actual {_fmt_dec(actual)}, expected {_fmt_dec(expected)})."
            ),
        )
    return build_finding(
        code,
        evidence=base_evidence,
        source_ref=source_ref,
        message_vi=message_vi_override,
        message_en=message_en_override,
    )


def _expected_line_amount(line: LineItem) -> Decimal | None:
    if line.quantity is None or line.unit_price is None:
        return None
    with money_context():
        gross = line.quantity * line.unit_price
        if line.discount_amount is not None:
            return gross - line.discount_amount
        if line.discount_rate is not None:
            return gross * (_ONE - line.discount_rate / _HUNDRED)
        return gross


def check_a001_line_amounts(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A001: Compare `SLuong * DGia` (net of line discount) against `ThTien` on lines."""
    tol = _effective_tol(config.tolerance.line_amount_vnd, invoice, config)
    findings: list[Finding] = []
    for idx, line in enumerate(invoice.lines, start=1):
        if line.nature in (LineNature.PROMO, LineNature.NOTE):
            continue
        raw_expected = _expected_line_amount(line)
        if raw_expected is None or line.amount is None:
            continue
        if line.nature == LineNature.DISCOUNT:
            with money_context():
                expected = abs(raw_expected)
                actual = abs(line.amount)
        else:
            expected = raw_expected
            actual = line.amount
        finding = _tolerance_or_error_finding(
            code="A001",
            actual=actual,
            expected=expected,
            tol=tol,
            source_ref=_line_ref(invoice, line, idx),
            extra_evidence={
                "rule": "A001",
                "line_no": str(line.line_no if line.line_no is not None else idx),
                "xpath": line.source_path,
            },
        )
        if finding is not None:
            findings.append(finding)
    return tuple(findings)


def check_a002_total_before_tax(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A002: Compare signed sum of line `ThTien` (by `TChat`) against `TgTCThue`."""
    if invoice.total_before_tax is None or not invoice.lines:
        return ()
    contribs = [amt for line in invoice.lines if (amt := _signed_line_amount(line)) is not None]
    if not contribs:
        return ()
    expected = money_sum(contribs)
    unit_tol = _effective_tol(config.tolerance.sum_rounding_per_line_vnd, invoice, config)
    with money_context():
        tol = unit_tol * Decimal(len(contribs))
    finding = _tolerance_or_error_finding(
        code="A002",
        actual=invoice.total_before_tax,
        expected=expected,
        tol=tol,
        source_ref=_invoice_ref(invoice, ":/NDHDon/TToan/TgTCThue"),
        extra_evidence={
            "rule": "A002",
            "xpath": "/DLHDon/NDHDon/TToan/TgTCThue",
            "line_count": str(len(contribs)),
        },
    )
    return (finding,) if finding is not None else ()


def check_a003_tax_breakdown(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A003: Verify `THTTLTSuat/LTSuat` taxable amounts against lines and `ThTien * TSuat`."""
    findings: list[Finding] = []
    unit_tol = _effective_tol(config.tolerance.sum_rounding_per_line_vnd, invoice, config)
    rate_tol = _effective_tol(config.tolerance.tax_per_rate_vnd, invoice, config)

    line_sums: dict[str, Decimal] = {}
    line_counts: dict[str, int] = {}
    for line in invoice.lines:
        amt = _signed_line_amount(line)
        if amt is None:
            continue
        key = _tax_bucket_key(line.tax_category, line.tax_rate, line.tax_rate_raw)
        line_sums[key] = money_sum((line_sums.get(key, _ZERO), amt))
        line_counts[key] = line_counts.get(key, 0) + 1

    seen_keys: set[str] = set()
    for idx, bucket in enumerate(invoice.tax_breakdown, start=1):
        b_key = _tax_bucket_key(_bucket_category(bucket), bucket.rate, bucket.rate_raw)
        seen_keys.add(b_key)
        bucket_ref = _invoice_ref(invoice, f":/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]")

        if line_sums and bucket.taxable_amount is not None:
            expected_taxable = line_sums.get(b_key, _ZERO)
            count = max(line_counts.get(b_key, 1), 1)
            with money_context():
                bucket_tol = unit_tol * Decimal(count)
            taxable_finding = _tolerance_or_error_finding(
                code="A003",
                actual=bucket.taxable_amount,
                expected=expected_taxable,
                tol=bucket_tol,
                source_ref=f"{bucket_ref}/ThTien",
                extra_evidence={
                    "rule": "A003",
                    "check_part": "taxable_amount",
                    "rate": bucket.rate_raw,
                    "xpath": f"/DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]/ThTien",
                },
            )
            if taxable_finding is not None:
                findings.append(taxable_finding)

        cat = _bucket_category(bucket)
        if (
            cat in (TaxCategory.RATE, TaxCategory.OTHER)
            and bucket.rate is not None
            and bucket.taxable_amount is not None
            and bucket.tax_amount is not None
        ):
            with money_context():
                expected_tax = bucket.taxable_amount * bucket.rate / _HUNDRED
            tax_finding = _tolerance_or_error_finding(
                code="A003",
                actual=bucket.tax_amount,
                expected=expected_tax,
                tol=rate_tol,
                source_ref=f"{bucket_ref}/TThue",
                extra_evidence={
                    "rule": "A003",
                    "check_part": "tax_amount",
                    "rate": bucket.rate_raw,
                    "xpath": f"/DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]/TThue",
                },
            )
            if tax_finding is not None:
                findings.append(tax_finding)

    if invoice.tax_breakdown:
        for b_key in sorted(set(line_sums) - seen_keys):
            line_total = line_sums[b_key]
            count = max(line_counts.get(b_key, 1), 1)
            with money_context():
                bucket_tol = unit_tol * Decimal(count)
            missing_finding = _tolerance_or_error_finding(
                code="A003",
                actual=_ZERO,
                expected=line_total,
                tol=bucket_tol,
                source_ref=_invoice_ref(invoice, ":/NDHDon/TToan/THTTLTSuat"),
                extra_evidence={
                    "rule": "A003",
                    "check_part": "missing_tax_bucket",
                    "rate": b_key,
                    "xpath": "/DLHDon/NDHDon/TToan/THTTLTSuat",
                },
            )
            if missing_finding is not None:
                findings.append(missing_finding)

    return tuple(findings)


def _bucket_category(bucket: TaxBreakdown) -> TaxCategory:
    token = bucket.rate_raw.strip().replace(" ", "").upper()
    if token == "KCT":
        return TaxCategory.KCT
    if token == "KKKNT":
        return TaxCategory.KKKNT
    if token == "KTPVDC":
        return TaxCategory.KTPVDC
    if token.startswith("KHAC"):
        return TaxCategory.OTHER
    if bucket.rate is not None:
        return TaxCategory.RATE
    return TaxCategory.UNKNOWN


def check_a004_total_tax(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A004: Compare sum of `LTSuat/TThue` against `TgTThue`."""
    if invoice.total_tax is None or not invoice.tax_breakdown:
        return ()
    taxes = [b.tax_amount for b in invoice.tax_breakdown if b.tax_amount is not None]
    if not taxes:
        return ()
    expected = money_sum(taxes)
    tol = _effective_tol(config.tolerance.tax_per_rate_vnd, invoice, config)
    finding = _tolerance_or_error_finding(
        code="A004",
        actual=invoice.total_tax,
        expected=expected,
        tol=tol,
        source_ref=_invoice_ref(invoice, ":/NDHDon/TToan/TgTThue"),
        extra_evidence={
            "rule": "A004",
            "xpath": "/DLHDon/NDHDon/TToan/TgTThue",
            "bucket_count": str(len(taxes)),
        },
    )
    return (finding,) if finding is not None else ()


def check_a005_total_payable(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A005: Compare `TgTCThue + TgTThue - TTCKTMai` against `TgTTTBSo`."""
    if invoice.total_before_tax is None or invoice.total_payable is None:
        return ()
    tax = invoice.total_tax if invoice.total_tax is not None else _ZERO
    discount = invoice.total_discount if invoice.total_discount is not None else _ZERO
    with money_context():
        expected = invoice.total_before_tax + tax - discount
    tol = _effective_tol(config.tolerance.total_payable_vnd, invoice, config)
    finding = _tolerance_or_error_finding(
        code="A005",
        actual=invoice.total_payable,
        expected=expected,
        tol=tol,
        source_ref=_invoice_ref(invoice, ":/NDHDon/TToan/TgTTTBSo"),
        extra_evidence={
            "rule": "A005",
            "xpath": "/DLHDon/NDHDon/TToan/TgTTTBSo",
        },
    )
    return (finding,) if finding is not None else ()


def check_a006_amount_in_words(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A006: Compare Vietnamese amount in words (`TgTTTBChu`) against `TgTTTBSo` (VND)."""
    del config
    if not _is_vnd(invoice) or invoice.total_payable is None:
        return ()
    rounded = round_vnd(invoice.total_payable)
    expected_words = to_words(int(rounded))
    words = (invoice.total_payable_words or "").strip()
    source_ref = _invoice_ref(invoice, ":/NDHDon/TToan/TgTTTBChu")

    if not words:
        return (
            build_finding(
                "A006",
                evidence={
                    "rule": "A006",
                    "actual": "",
                    "expected": expected_words,
                    "total_payable": _fmt_dec(invoice.total_payable),
                    "xpath": "/DLHDon/NDHDon/TToan/TgTTTBChu",
                },
                source_ref=source_ref,
            ),
        )

    matched = words_match_amount(words, rounded)
    if (
        not matched
        and rounded < _ZERO
        and invoice.related_invoice is not None
        and invoice.related_invoice.kind == RelatedInvoiceKind.ADJUST
    ):
        matched = words_match_amount(words, abs(rounded))

    if matched:
        return ()

    return (
        build_finding(
            "A006",
            evidence={
                "rule": "A006",
                "actual": words,
                "expected": expected_words,
                "total_payable": _fmt_dec(invoice.total_payable),
                "xpath": "/DLHDon/NDHDon/TToan/TgTTTBChu",
            },
            source_ref=source_ref,
        ),
    )


def _enrich_signature_finding(finding: Finding, invoice: Invoice, expected_hint: str) -> Finding:
    evidence = dict(finding.evidence)
    if "actual" not in evidence:
        evidence["actual"] = evidence.get("detail") or evidence.get("issue") or "invalid"
    if "expected" not in evidence:
        evidence["expected"] = expected_hint
    evidence.setdefault("rule", finding.code)
    source_ref = finding.source_ref
    if invoice.file and not source_ref.startswith(invoice.file):
        source_ref = f"{invoice.file}:{source_ref}" if source_ref else invoice.file
    return finding.model_copy(update={"evidence": evidence, "source_ref": source_ref})


def check_a008_signature_presence(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A008: Verify seller signature (ERROR) and authority signature when coded (WARN)."""
    del config
    existing = [f for f in invoice.parse_issues if f.code == "A008"]
    findings: list[Finding] = [
        _enrich_signature_finding(f, invoice, "valid signature present in DSCKS") for f in existing
    ]
    existing_roles = {f.evidence.get("role") for f in existing}
    dscks_ref = _invoice_ref(invoice, ":/HDon/DSCKS")

    if not invoice.signature.present_seller and "SELLER" not in existing_roles:
        findings.append(
            build_finding(
                "A008",
                severity=Severity.ERROR,
                evidence={
                    "rule": "A008",
                    "role": "SELLER",
                    "issue": "seller_signature_missing",
                    "actual": "missing",
                    "expected": "DSCKS/NBan/Signature",
                    "xpath": "/HDon/DSCKS/NBan",
                },
                source_ref=dscks_ref,
                message_vi="Thiếu chữ ký số của người bán (DSCKS/NBan/Signature).",
                message_en="Seller digital signature is missing (DSCKS/NBan/Signature).",
            )
        )

    if (
        bool(invoice.tax_authority_code)
        and not invoice.signature.present_authority
        and "AUTHORITY" not in existing_roles
    ):
        findings.append(
            build_finding(
                "A008",
                severity=Severity.WARN,
                evidence={
                    "rule": "A008",
                    "role": "AUTHORITY",
                    "issue": "cqt_signature_missing",
                    "actual": "missing",
                    "expected": "DSCKS/CQT/Signature",
                    "xpath": "/HDon/DSCKS/CQT",
                },
                source_ref=dscks_ref,
                message_vi="Hóa đơn có mã CQT nhưng thiếu chữ ký CQT (DSCKS/CQT/Signature).",
                message_en="Invoice has a tax-authority code but lacks DSCKS/CQT/Signature.",
            )
        )

    return tuple(findings)


def check_a009_signature_structure(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A009: Verify digital signature structure and `Reference@URI` resolution."""
    del config
    existing = [f for f in invoice.parse_issues if f.code == "A009"]
    if existing:
        return tuple(
            _enrich_signature_finding(
                f, invoice, "valid SignedInfo/Reference@URI/SignatureValue/X509Certificate"
            )
            for f in existing
        )

    if invoice.signature.structurally_valid is False or invoice.signature.reference_uri_ok is False:
        return (
            build_finding(
                "A009",
                severity=Severity.ERROR,
                evidence={
                    "rule": "A009",
                    "actual": (
                        f"structurally_valid={invoice.signature.structurally_valid}, "
                        f"reference_uri_ok={invoice.signature.reference_uri_ok}"
                    ),
                    "expected": "structurally_valid=True, reference_uri_ok=True",
                    "xpath": "/HDon/DSCKS",
                },
                source_ref=_invoice_ref(invoice, ":/HDon/DSCKS"),
            ),
        )
    return ()


def check_a010_tax_ids(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A010: Validate seller and buyer MST (10/13-digit) or 12-digit personal CCCD."""
    del config
    findings: list[Finding] = []
    expected_desc = "10/13-digit MST or 12-digit CCCD (001..096)"

    seller_mst = (invoice.seller.tax_code or "").strip()
    if not seller_mst:
        findings.append(
            build_finding(
                "A010",
                evidence={
                    "rule": "A010",
                    "party": "seller",
                    "actual": "",
                    "expected": expected_desc,
                    "reason": "missing seller tax_code",
                    "xpath": "/DLHDon/NDHDon/NBan/MST",
                },
                source_ref=_invoice_ref(invoice, ":/NDHDon/NBan/MST"),
            )
        )
    else:
        res = validate_tax_id(seller_mst)
        if not res.valid:
            findings.append(
                build_finding(
                    "A010",
                    evidence={
                        "rule": "A010",
                        "party": "seller",
                        "actual": seller_mst,
                        "expected": expected_desc,
                        "reason": res.reason or "invalid tax id",
                        "xpath": "/DLHDon/NDHDon/NBan/MST",
                    },
                    source_ref=_invoice_ref(invoice, ":/NDHDon/NBan/MST"),
                )
            )

    buyer_mst = (invoice.buyer.tax_code or "").strip()
    if buyer_mst:
        res = validate_tax_id(buyer_mst)
        if not res.valid:
            findings.append(
                build_finding(
                    "A010",
                    evidence={
                        "rule": "A010",
                        "party": "buyer",
                        "actual": buyer_mst,
                        "expected": expected_desc,
                        "reason": res.reason or "invalid tax id",
                        "xpath": "/DLHDon/NDHDon/NMua/MST",
                    },
                    source_ref=_invoice_ref(invoice, ":/NDHDon/NMua/MST"),
                )
            )

    return tuple(findings)


def check_a011_issue_date(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A011: Check future issue date, pre-cutoff date, and `KHHDon` 2-digit year mismatch."""
    if invoice.issue_date is None:
        return ()
    findings: list[Finding] = []
    ref_date = config.reference_date if config.reference_date is not None else date.today()
    source_ref = _invoice_ref(invoice, ":/TTChung/NLap")

    if invoice.issue_date > ref_date:
        findings.append(
            build_finding(
                "A011",
                evidence={
                    "rule": "A011",
                    "check": "future_date",
                    "actual": invoice.issue_date.isoformat(),
                    "expected": f"<= {ref_date.isoformat()}",
                    "xpath": "/DLHDon/TTChung/NLap",
                },
                source_ref=source_ref,
            )
        )

    if invoice.issue_date < config.min_issue_date:
        findings.append(
            build_finding(
                "A011",
                evidence={
                    "rule": "A011",
                    "check": "before_min_date",
                    "actual": invoice.issue_date.isoformat(),
                    "expected": f">= {config.min_issue_date.isoformat()}",
                    "xpath": "/DLHDon/TTChung/NLap",
                },
                source_ref=source_ref,
            )
        )

    if invoice.series:
        match = _SERIES_YEAR_RE.match(invoice.series.strip().upper())
        if match is not None:
            series_yy = int(match.group(1))
            issue_yy = invoice.issue_date.year % 100
            if series_yy != issue_yy:
                findings.append(
                    build_finding(
                        "A011",
                        evidence={
                            "rule": "A011",
                            "check": "series_year_mismatch",
                            "actual": f"{invoice.issue_date.year} (KHHDon={invoice.series})",
                            "expected": f"year ending in {series_yy:02d}",
                            "xpath": "/DLHDon/TTChung/NLap",
                        },
                        source_ref=source_ref,
                    )
                )

    return tuple(findings)


def check_a012_non_positive_total(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A012: Flag non-positive `TgTTTBSo` unless invoice is ADJUST or CANCEL."""
    del config
    if invoice.total_payable is None or invoice.total_payable > _ZERO:
        return ()
    if invoice.related_invoice is not None and invoice.related_invoice.kind in (
        RelatedInvoiceKind.ADJUST,
        RelatedInvoiceKind.CANCEL,
    ):
        return ()
    return (
        build_finding(
            "A012",
            evidence={
                "rule": "A012",
                "actual": _fmt_dec(invoice.total_payable),
                "expected": "> 0 (or related ADJUST/CANCEL invoice)",
                "xpath": "/DLHDon/NDHDon/TToan/TgTTTBSo",
            },
            source_ref=_invoice_ref(invoice, ":/NDHDon/TToan/TgTTTBSo"),
        ),
    )


def check_a013_currency_fx_rate(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A013: Validate `TGia` consistency with `DVTTe`."""
    del config
    currency = (invoice.currency or "VND").strip().upper()
    source_ref = _invoice_ref(invoice, ":/TTChung/TGia")
    if currency != "VND":
        if invoice.fx_rate is None or invoice.fx_rate <= _ZERO:
            return (
                build_finding(
                    "A013",
                    evidence={
                        "rule": "A013",
                        "currency": currency,
                        "actual": _fmt_dec(invoice.fx_rate) if invoice.fx_rate else "missing",
                        "expected": f"TGia > 0 for currency {currency}",
                        "xpath": "/DLHDon/TTChung/TGia",
                    },
                    source_ref=source_ref,
                ),
            )
    elif invoice.fx_rate is not None and invoice.fx_rate != _ONE:
        return (
            build_finding(
                "A013",
                evidence={
                    "rule": "A013",
                    "currency": currency,
                    "actual": _fmt_dec(invoice.fx_rate),
                    "expected": "1 or omitted for VND",
                    "xpath": "/DLHDon/TTChung/TGia",
                },
                source_ref=source_ref,
            ),
        )
    return ()


def check_a014_tax_rates(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A014: Enforce permitted VAT rates (QĐ 1233/QĐ-CT) & zero tax on exempt buckets."""
    del config
    findings: list[Finding] = []
    expected_rates = "0%, 5%, 8%, 10%, KCT, KKKNT, KTPVDC, KHAC:x%"

    for idx, line in enumerate(invoice.lines, start=1):
        if line.nature == LineNature.NOTE and not (line.tax_rate_raw or "").strip():
            continue
        if line.tax_category == TaxCategory.UNKNOWN:
            findings.append(
                build_finding(
                    "A014",
                    evidence={
                        "rule": "A014",
                        "scope": "line",
                        "line_no": str(line.line_no if line.line_no is not None else idx),
                        "actual": line.tax_rate_raw or "",
                        "expected": expected_rates,
                        "xpath": f"{line.source_path}/TSuat" if line.source_path else "",
                    },
                    source_ref=_line_ref(invoice, line, idx),
                )
            )
        elif line.tax_category == TaxCategory.RATE and (
            line.tax_rate is None or line.tax_rate not in ALLOWED_VAT_RATES
        ):
            findings.append(
                build_finding(
                    "A014",
                    evidence={
                        "rule": "A014",
                        "scope": "line",
                        "line_no": str(line.line_no if line.line_no is not None else idx),
                        "actual": line.tax_rate_raw or _fmt_dec(line.tax_rate),
                        "expected": expected_rates,
                        "xpath": f"{line.source_path}/TSuat" if line.source_path else "",
                    },
                    source_ref=_line_ref(invoice, line, idx),
                )
            )
        elif line.tax_category == TaxCategory.OTHER and (
            line.tax_rate is None or line.tax_rate < _ZERO or line.tax_rate > _HUNDRED
        ):
            findings.append(
                build_finding(
                    "A014",
                    evidence={
                        "rule": "A014",
                        "scope": "line",
                        "line_no": str(line.line_no if line.line_no is not None else idx),
                        "actual": line.tax_rate_raw or "",
                        "expected": "KHAC:x% with 0 <= x <= 100",
                        "xpath": f"{line.source_path}/TSuat" if line.source_path else "",
                    },
                    source_ref=_line_ref(invoice, line, idx),
                )
            )

    for idx, bucket in enumerate(invoice.tax_breakdown, start=1):
        cat = _bucket_category(bucket)
        bucket_ref = _invoice_ref(invoice, f":/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]")
        if cat == TaxCategory.UNKNOWN or (
            cat == TaxCategory.RATE
            and (bucket.rate is None or bucket.rate not in ALLOWED_VAT_RATES)
        ):
            findings.append(
                build_finding(
                    "A014",
                    evidence={
                        "rule": "A014",
                        "scope": "tax_breakdown",
                        "actual": bucket.rate_raw,
                        "expected": expected_rates,
                        "xpath": f"/DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]/TSuat",
                    },
                    source_ref=bucket_ref,
                )
            )
        elif cat == TaxCategory.OTHER and (
            bucket.rate is None or bucket.rate < _ZERO or bucket.rate > _HUNDRED
        ):
            findings.append(
                build_finding(
                    "A014",
                    evidence={
                        "rule": "A014",
                        "scope": "tax_breakdown",
                        "actual": bucket.rate_raw,
                        "expected": "KHAC:x% with 0 <= x <= 100",
                        "xpath": f"/DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]/TSuat",
                    },
                    source_ref=bucket_ref,
                )
            )
        elif (
            cat in EXEMPT_TAX_CATEGORIES
            and bucket.tax_amount is not None
            and bucket.tax_amount != _ZERO
        ):
            findings.append(
                build_finding(
                    "A014",
                    evidence={
                        "rule": "A014",
                        "scope": "tax_breakdown",
                        "rate": bucket.rate_raw,
                        "actual": _fmt_dec(bucket.tax_amount),
                        "expected": "0",
                        "xpath": f"/DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat[{idx}]/TThue",
                    },
                    source_ref=f"{bucket_ref}/TThue",
                )
            )

    return tuple(findings)


def check_a016_note_promo_amounts(invoice: Invoice, config: AuditConfig) -> tuple[Finding, ...]:
    """A016: Warn if NOTE line has non-zero amount or PROMO line has non-zero `ThTien`."""
    del config
    findings: list[Finding] = []
    for idx, line in enumerate(invoice.lines, start=1):
        if line.nature == LineNature.NOTE:
            bad_amt = line.amount is not None and line.amount != _ZERO
            bad_disc = line.discount_amount is not None and line.discount_amount != _ZERO
            if bad_amt or bad_disc:
                findings.append(
                    build_finding(
                        "A016",
                        evidence={
                            "rule": "A016",
                            "nature": line.nature.value,
                            "line_no": str(line.line_no if line.line_no is not None else idx),
                            "actual": _fmt_dec(line.amount if bad_amt else line.discount_amount),
                            "expected": "0",
                            "xpath": line.source_path,
                        },
                        source_ref=_line_ref(invoice, line, idx),
                    )
                )
        elif line.nature == LineNature.PROMO and line.amount is not None and line.amount != _ZERO:
            findings.append(
                build_finding(
                    "A016",
                    evidence={
                        "rule": "A016",
                        "nature": line.nature.value,
                        "line_no": str(line.line_no if line.line_no is not None else idx),
                        "actual": _fmt_dec(line.amount),
                        "expected": "0",
                        "xpath": line.source_path,
                    },
                    source_ref=_line_ref(invoice, line, idx),
                )
            )
    return tuple(findings)


def check_a017_number_and_series_format(
    invoice: Invoice, config: AuditConfig
) -> tuple[Finding, ...]:
    """A017: Validate `SHDon` and `KHHDon` format against configurable regex patterns."""
    findings: list[Finding] = []

    if invoice.number is not None:
        raw_num = invoice.number.strip()
        num_ok = bool(re.fullmatch(config.invoice_number_pattern, raw_num))
        if num_ok and raw_num.isdigit():
            num_ok = int(raw_num) > 0
        if not num_ok:
            findings.append(
                build_finding(
                    "A017",
                    evidence={
                        "rule": "A017",
                        "field": "SHDon",
                        "actual": invoice.number,
                        "expected": f"regex {config.invoice_number_pattern} (> 0)",
                        "xpath": "/DLHDon/TTChung/SHDon",
                    },
                    source_ref=_invoice_ref(invoice, ":/TTChung/SHDon"),
                )
            )

    if invoice.series is not None:
        raw_ser = invoice.series.strip()
        if not re.fullmatch(config.series_pattern, raw_ser):
            findings.append(
                build_finding(
                    "A017",
                    evidence={
                        "rule": "A017",
                        "field": "KHHDon",
                        "actual": invoice.series,
                        "expected": f"regex {config.series_pattern}",
                        "xpath": "/DLHDon/TTChung/KHHDon",
                    },
                    source_ref=_invoice_ref(invoice, ":/TTChung/KHHDon"),
                )
            )

    return tuple(findings)


SingleRuleFn = Callable[[Invoice, AuditConfig], tuple[Finding, ...]]

SINGLE_INVOICE_RULES: tuple[SingleRuleFn, ...] = (
    check_a001_line_amounts,
    check_a002_total_before_tax,
    check_a003_tax_breakdown,
    check_a004_total_tax,
    check_a005_total_payable,
    check_a006_amount_in_words,
    check_a008_signature_presence,
    check_a009_signature_structure,
    check_a010_tax_ids,
    check_a011_issue_date,
    check_a012_non_positive_total,
    check_a013_currency_fx_rate,
    check_a014_tax_rates,
    check_a016_note_promo_amounts,
    check_a017_number_and_series_format,
)


def sort_findings(findings: list[Finding] | tuple[Finding, ...]) -> tuple[Finding, ...]:
    """Sort findings deterministically by severity, code, source_ref, message, and evidence."""
    severity_rank = {Severity.ERROR: 0, Severity.WARN: 1, Severity.INFO: 2}
    return tuple(
        sorted(
            findings,
            key=lambda f: (
                severity_rank[f.severity],
                f.code,
                f.source_ref,
                f.message_en,
                tuple(sorted(f.evidence.items())),
            ),
        )
    )


def run_single_invoice_rules(
    invoice: Invoice,
    config: AuditConfig | None = None,
) -> tuple[Finding, ...]:
    """Run all single-invoice audit rules without short-circuiting and sort findings."""
    cfg = config if config is not None else AuditConfig()
    collected: list[Finding] = []
    for rule_fn in SINGLE_INVOICE_RULES:
        collected.extend(rule_fn(invoice, cfg))
    return sort_findings(collected)


__all__ = [
    "ALLOWED_VAT_RATES",
    "EXEMPT_TAX_CATEGORIES",
    "SINGLE_INVOICE_RULES",
    "AuditConfig",
    "AuditToleranceConfig",
    "check_a001_line_amounts",
    "check_a002_total_before_tax",
    "check_a003_tax_breakdown",
    "check_a004_total_tax",
    "check_a005_total_payable",
    "check_a006_amount_in_words",
    "check_a008_signature_presence",
    "check_a009_signature_structure",
    "check_a010_tax_ids",
    "check_a011_issue_date",
    "check_a012_non_positive_total",
    "check_a013_currency_fx_rate",
    "check_a014_tax_rates",
    "check_a016_note_promo_amounts",
    "check_a017_number_and_series_format",
    "run_single_invoice_rules",
    "sort_findings",
]
