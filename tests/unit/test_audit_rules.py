"""Unit tests for single-invoice audit rules A001-A006, A008-A014, A016-A017, A020."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.audit import (
    AuditConfig,
    AuditToleranceConfig,
    audit_invoice,
)
from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.core.numwords_vi import to_words
from vn_invoice_mcp.models.finding import Severity
from vn_invoice_mcp.models.invoice import (
    Invoice,
    LineItem,
    LineNature,
    Party,
    RelatedInvoice,
    RelatedInvoiceKind,
    SignatureFormat,
    SignatureInfo,
    TaxBreakdown,
    TaxCategory,
)

FIXED_DATE = date(2026, 7, 15)
FIXED_REF_DATE = date(2026, 12, 18)


def _clean_invoice(**overrides: object) -> Invoice:
    seller_mst = make_synthetic_mst("1001")
    defaults: dict[str, object] = {
        "file": "clean.xml",
        "vendor_flavor": "viettel",
        "schema_version": "2.1.1",
        "template_code": "1",
        "series": "C26TAA",
        "number": "1",
        "issue_date": FIXED_DATE,
        "currency": "VND",
        "fx_rate": Decimal("1"),
        "tax_authority_code": "001234",
        "seller": Party(name="CÔNG TY MẪU A", tax_code=seller_mst),
        "buyer": Party(name="CÔNG TY MẪU B", tax_code=make_synthetic_mst("2002")),
        "lines": (
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                description="Dịch vụ A",
                quantity=Decimal("2"),
                unit_price=Decimal("500000"),
                amount=Decimal("1000000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
                source_path="/DLHDon/NDHDon/DSHHDVu/HHDVu[1]",
            ),
        ),
        "tax_breakdown": (
            TaxBreakdown(
                rate_raw="10%",
                rate=Decimal("10"),
                taxable_amount=Decimal("1000000"),
                tax_amount=Decimal("100000"),
            ),
        ),
        "total_before_tax": Decimal("1000000"),
        "total_tax": Decimal("100000"),
        "total_discount": None,
        "total_payable": Decimal("1100000"),
        "total_payable_words": to_words(1100000),
        "signature": SignatureInfo(
            present_seller=True,
            present_authority=True,
            signature_format=SignatureFormat.XADES,
            structurally_valid=True,
            reference_uri_ok=True,
        ),
        "content_hash": "hash-clean-1",
    }
    defaults.update(overrides)
    return Invoice(**defaults)  # type: ignore[arg-type]


@pytest.mark.unit
def test_clean_invoice_passes_with_zero_findings() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    entry = audit_invoice(_clean_invoice(), config=cfg)
    assert entry.status == "PASS"
    assert entry.findings == ()


@pytest.mark.unit
def test_a001_and_a020_line_amount_tolerance_and_strict_mode() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    inv_round = _clean_invoice(
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("3"),
                unit_price=Decimal("333333"),
                amount=Decimal("1000000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
                source_path="/HHDVu[1]",
            ),
        ),
    )
    entry_round = audit_invoice(inv_round, config=cfg)
    assert [f.code for f in entry_round.findings] == ["A020"]
    assert entry_round.findings[0].severity == Severity.INFO
    assert entry_round.findings[0].evidence["check"] == "A001"
    assert entry_round.status == "INFO"

    strict_cfg = AuditConfig(
        reference_date=FIXED_REF_DATE,
        tolerance=AuditToleranceConfig(strict_mode=True),
    )
    entry_strict = audit_invoice(inv_round, config=strict_cfg)
    assert [f.code for f in entry_strict.findings] == ["A001"]
    assert entry_strict.findings[0].severity == Severity.ERROR

    # Discount rate & discount amount on NORMAL line
    inv_disc_line = _clean_invoice(
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("2"),
                unit_price=Decimal("600000"),
                discount_amount=Decimal("200000"),
                amount=Decimal("1000000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
    )
    assert audit_invoice(inv_disc_line, config=cfg).findings == ()

    inv_disc_rate = _clean_invoice(
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("2"),
                unit_price=Decimal("625000"),
                discount_rate=Decimal("20"),
                amount=Decimal("1000000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
    )
    assert audit_invoice(inv_disc_rate, config=cfg).findings == ()


@pytest.mark.unit
def test_a002_a003_a004_a005_a020_with_line_natures_and_qd1233_rates() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    inv = _clean_invoice(
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("1"),
                unit_price=Decimal("1000000"),
                amount=Decimal("1000000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
            LineItem(
                line_no=2,
                nature=LineNature.PROMO,
                quantity=Decimal("1"),
                unit_price=Decimal("0"),
                amount=Decimal("0"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
            LineItem(
                line_no=3,
                nature=LineNature.DISCOUNT,
                quantity=Decimal("1"),
                unit_price=Decimal("100000"),
                amount=Decimal("100000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
            LineItem(
                line_no=4,
                nature=LineNature.NOTE,
                description="Ghi chú",
                amount=Decimal("0"),
            ),
            LineItem(
                line_no=5,
                nature=LineNature.NORMAL,
                quantity=Decimal("1"),
                unit_price=Decimal("200000"),
                amount=Decimal("200000"),
                tax_rate_raw="KTPVDC",
                tax_rate=None,
                tax_category=TaxCategory.KTPVDC,
            ),
        ),
        tax_breakdown=(
            TaxBreakdown(
                rate_raw="10%",
                rate=Decimal("10"),
                taxable_amount=Decimal("900000"),
                tax_amount=Decimal("90000"),
            ),
            TaxBreakdown(
                rate_raw="KTPVDC",
                rate=None,
                taxable_amount=Decimal("200000"),
                tax_amount=Decimal("0"),
            ),
        ),
        total_before_tax=Decimal("1100000"),
        total_tax=Decimal("90000"),
        total_payable=Decimal("1190000"),
        total_payable_words=to_words(1190000),
    )
    assert audit_invoice(inv, config=cfg).findings == ()

    # Rounding <= 5 VND on total_payable triggers A020; > 5 triggers A005
    inv_pay_round = inv.model_copy(
        update={
            "total_payable": Decimal("1190004"),
            "total_payable_words": to_words(1190004),
        }
    )
    res_round = audit_invoice(inv_pay_round, config=cfg)
    assert [f.code for f in res_round.findings] == ["A020"]
    assert res_round.findings[0].evidence["check"] == "A005"

    inv_pay_err = inv.model_copy(
        update={
            "total_payable": Decimal("1190006"),
            "total_payable_words": to_words(1190006),
        }
    )
    res_err = audit_invoice(inv_pay_err, config=cfg)
    assert any(f.code == "A005" and f.severity == Severity.ERROR for f in res_err.findings)


@pytest.mark.unit
def test_a006_negative_adjust_and_foreign_currency() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    adj_unsigned_words = _clean_invoice(
        series="C26DAA",
        related_invoice=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST, template_code="1", series="C26TAA", number="1"
        ),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("1"),
                unit_price=Decimal("-100000"),
                amount=Decimal("-100000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
        tax_breakdown=(
            TaxBreakdown(
                rate_raw="10%",
                rate=Decimal("10"),
                taxable_amount=Decimal("-100000"),
                tax_amount=Decimal("-10000"),
            ),
        ),
        total_before_tax=Decimal("-100000"),
        total_tax=Decimal("-10000"),
        total_payable=Decimal("-110000"),
        total_payable_words=to_words(110000),
    )
    assert audit_invoice(adj_unsigned_words, config=cfg).findings == ()

    adj_signed_words = adj_unsigned_words.model_copy(
        update={"total_payable_words": to_words(-110000)}
    )
    assert audit_invoice(adj_signed_words, config=cfg).findings == ()

    fx_inv = _clean_invoice(
        currency="USD",
        fx_rate=Decimal("25000"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("1.5"),
                unit_price=Decimal("200"),
                amount=Decimal("300"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
        tax_breakdown=(
            TaxBreakdown(
                rate_raw="10%",
                rate=Decimal("10"),
                taxable_amount=Decimal("300"),
                tax_amount=Decimal("30"),
            ),
        ),
        total_before_tax=Decimal("300"),
        total_tax=Decimal("30"),
        total_payable=Decimal("330"),
        total_payable_words="Three hundred thirty USD",
    )
    assert audit_invoice(fx_inv, config=cfg).findings == ()


@pytest.mark.unit
def test_a010_mst_10_13_and_cccd_12_validation() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    valid_branch = _clean_invoice(
        seller=Party(name="Branch", tax_code=make_synthetic_mst("1001", branch="001")),
        buyer=Party(name="Individual", tax_code="079200000123"),
    )
    assert audit_invoice(valid_branch, config=cfg).findings == ()

    bad_ids = _clean_invoice(
        seller=Party(name="Bad Seller", tax_code="9910010000"),
        buyer=Party(name="Bad CCCD", tax_code="099200000123"),
    )
    a010 = [f for f in audit_invoice(bad_ids, config=cfg).findings if f.code == "A010"]
    assert len(a010) == 2
    assert {f.evidence["party"] for f in a010} == {"seller", "buyer"}


@pytest.mark.unit
def test_no_short_circuit_emits_all_applicable_findings_on_one_invoice() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    multi_bad = _clean_invoice(
        series="BAD",
        number="0000",
        issue_date=date(2027, 1, 1),
        currency="VND",
        fx_rate=Decimal("25000"),
        seller=Party(name="Seller", tax_code="12345"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("2"),
                unit_price=Decimal("500000"),
                amount=Decimal("900000"),
                tax_rate_raw="12%",
                tax_rate=Decimal("12"),
                tax_category=TaxCategory.RATE,
            ),
            LineItem(
                line_no=2,
                nature=LineNature.PROMO,
                amount=Decimal("1000"),
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
        tax_breakdown=(
            TaxBreakdown(
                rate_raw="KTPVDC",
                rate=None,
                taxable_amount=Decimal("900000"),
                tax_amount=Decimal("5000"),
            ),
        ),
        total_before_tax=Decimal("0"),
        total_tax=Decimal("0"),
        total_payable=Decimal("0"),
        total_payable_words="một nghìn đồng",
        signature=SignatureInfo(
            present_seller=False,
            present_authority=False,
            structurally_valid=False,
            reference_uri_ok=False,
        ),
    )
    codes = {f.code for f in audit_invoice(multi_bad, config=cfg).findings}
    expected = {
        "A001",
        "A002",
        "A003",
        "A004",
        "A006",
        "A008",
        "A009",
        "A010",
        "A011",
        "A012",
        "A013",
        "A014",
        "A016",
        "A017",
    }
    assert expected.issubset(codes)
