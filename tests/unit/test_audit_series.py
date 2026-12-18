"""Unit tests for series/batch rules (A007, A011 seq, A015, A018, A019) & order-invariance."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.audit import (
    AuditConfig,
    audit_invoices,
    render_audit_csv,
    render_audit_json,
    render_audit_markdown,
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

FIXED_REF_DATE = date(2026, 12, 18)


def _mk(
    *,
    file: str,
    number: str,
    issue_date: date = date(2026, 7, 15),
    series: str = "C26TAA",
    amount: Decimal = Decimal("100000"),
    seller_seed: str = "1001",
    related: RelatedInvoice | None = None,
    content_hash: str | None = None,
) -> Invoice:
    tax = amount / Decimal("10")
    payable = amount + tax
    words_val = (
        int(abs(payable)) if related and related.kind == RelatedInvoiceKind.ADJUST else int(payable)
    )
    return Invoice(
        file=file,
        vendor_flavor="viettel",
        schema_version="2.1.1",
        template_code="1",
        series=series,
        number=number,
        issue_date=issue_date,
        currency="VND",
        fx_rate=Decimal("1"),
        tax_authority_code="00123",
        seller=Party(name="CÔNG TY A", tax_code=make_synthetic_mst(seller_seed)),
        buyer=Party(name="CÔNG TY B", tax_code=make_synthetic_mst("2002")),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                quantity=Decimal("1"),
                unit_price=amount,
                amount=amount,
                tax_rate_raw="10%",
                tax_rate=Decimal("10"),
                tax_category=TaxCategory.RATE,
            ),
        ),
        tax_breakdown=(
            TaxBreakdown(
                rate_raw="10%",
                rate=Decimal("10"),
                taxable_amount=amount,
                tax_amount=tax,
            ),
        ),
        total_before_tax=amount,
        total_tax=tax,
        total_payable=payable,
        total_payable_words=to_words(words_val),
        related_invoice=related,
        signature=SignatureInfo(
            present_seller=True,
            present_authority=True,
            signature_format=SignatureFormat.XADES,
            structurally_valid=True,
            reference_uri_ok=True,
        ),
        content_hash=content_hash or f"hash-{file}-{number}",
    )


@pytest.mark.unit
def test_a007_duplicate_identity_normalizes_leading_zeros_but_keeps_raw_number() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    inv_a = _mk(file="a.xml", number="0000005")
    inv_b = _mk(file="b.xml", number="5")
    result = audit_invoices([inv_a, inv_b], config=cfg)

    a007 = [f for f in result.findings if f.code == "A007"]
    assert len(a007) == 2
    assert all(f.severity == Severity.ERROR for f in a007)
    raw_numbers = {f.evidence["raw_number"] for f in a007}
    assert raw_numbers == {"0000005", "5"}
    assert [e.invoice.number for e in result.entries] == ["0000005", "5"]


@pytest.mark.unit
def test_a015_gaps_and_a011_date_sequence_inversion_with_leading_zeros() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    inv1 = _mk(file="01.xml", number="0001", issue_date=date(2026, 7, 20))
    inv2 = _mk(file="02.xml", number="0004", issue_date=date(2026, 7, 10))
    result = audit_invoices([inv1, inv2], config=cfg)

    a015 = [f for f in result.findings if f.code == "A015"]
    assert len(a015) == 1
    assert a015[0].severity == Severity.INFO
    assert a015[0].evidence["prev_raw_number"] == "0001"
    assert a015[0].evidence["curr_raw_number"] == "0004"
    assert a015[0].evidence["missing_count"] == "2"

    a011_seq = [
        f
        for f in result.findings
        if f.code == "A011" and f.evidence.get("check") == "date_sequence_inversion"
    ]
    assert len(a011_seq) == 1
    assert a011_seq[0].severity == Severity.WARN


@pytest.mark.unit
def test_a018_duplicate_content_hash_across_different_numbers() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    inv1 = _mk(file="1.xml", number="1", content_hash="same-hash")
    inv2 = _mk(file="2.xml", number="2", content_hash="same-hash")
    result = audit_invoices([inv1, inv2], config=cfg)

    a018 = [f for f in result.findings if f.code == "A018"]
    assert len(a018) == 2
    assert all(f.severity == Severity.WARN for f in a018)


@pytest.mark.unit
def test_a019_tt91_2026_chains_missing_replaced_active_and_mixed_chains() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)

    # Consistent multi-adjustment chain: 1 <- 2 (ADJUST) <- 3 (ADJUST) -> NO A019!
    orig = _mk(file="01.xml", number="1", issue_date=date(2026, 7, 1))
    adj1 = _mk(
        file="02.xml",
        number="2",
        issue_date=date(2026, 7, 2),
        amount=Decimal("20000"),
        related=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST, template_code="1", series="C26TAA", number="1"
        ),
    )
    adj2 = _mk(
        file="03.xml",
        number="3",
        issue_date=date(2026, 7, 3),
        amount=Decimal("10000"),
        related=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST, template_code="1", series="C26TAA", number="2"
        ),
    )
    ok_res = audit_invoices([orig, adj1, adj2], config=cfg)
    assert [f for f in ok_res.findings if f.code == "A019"] == []

    # Mixed ADJUST + REPLACE on same root (Art. 10 TT 91/2026 violation!)
    rep_mix = _mk(
        file="04.xml",
        number="4",
        issue_date=date(2026, 7, 4),
        related=RelatedInvoice(
            kind=RelatedInvoiceKind.REPLACE, template_code="1", series="C26TAA", number="1"
        ),
    )
    mix_res = audit_invoices([orig, adj1, rep_mix], config=cfg)
    issues = [f.evidence.get("issue") for f in mix_res.findings if f.code == "A019"]
    assert "replaced_root_active" in issues
    assert issues.count("mixed_correction_chain_tt91") == 2
    # Replaced original excluded from active VND totals
    assert mix_res.summary.replaced_invoices_count == 1
    assert mix_res.summary.total_payable_vnd == Decimal("132000")

    # Missing root reference
    orphan_adj = _mk(
        file="05.xml",
        number="5",
        related=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST, template_code="1", series="C26TAA", number="99"
        ),
    )
    miss_res = audit_invoices([orphan_adj], config=cfg)
    assert any(
        f.code == "A019" and f.evidence.get("issue") == "missing_root_invoice"
        for f in miss_res.findings
    )

    # Self-reference cycle
    cyclic = _mk(
        file="06.xml",
        number="6",
        related=RelatedInvoice(
            kind=RelatedInvoiceKind.ADJUST, template_code="1", series="C26TAA", number="6"
        ),
    )
    cyc_res = audit_invoices([cyclic], config=cfg)
    assert any(
        f.code == "A019" and f.evidence.get("issue") == "cyclic_reference" for f in cyc_res.findings
    )


@pytest.mark.unit
def test_order_invariance_across_20_random_permutations() -> None:
    cfg = AuditConfig(reference_date=FIXED_REF_DATE)
    batch = [
        _mk(file="inv_01.xml", number="0001", issue_date=date(2026, 7, 1)),
        _mk(file="inv_02.xml", number="0003", issue_date=date(2026, 7, 2)),
        _mk(
            file="inv_03.xml",
            number="0004",
            issue_date=date(2026, 7, 3),
            related=RelatedInvoice(
                kind=RelatedInvoiceKind.REPLACE, template_code="1", series="C26TAA", number="1"
            ),
        ),
        _mk(file="inv_04.xml", number="0005", issue_date=date(2026, 7, 4), content_hash="dup"),
        _mk(file="inv_05.xml", number="0006", issue_date=date(2026, 7, 5), content_hash="dup"),
        _mk(file="inv_06.xml", number="0006", issue_date=date(2026, 7, 5)),
    ]
    baseline = audit_invoices(batch, config=cfg)
    base_json = render_audit_json(baseline)
    base_md = render_audit_markdown(baseline)
    base_csv = render_audit_csv(baseline)

    rng = random.Random(42)
    for _ in range(20):
        shuffled = list(batch)
        rng.shuffle(shuffled)
        cand = audit_invoices(shuffled, config=cfg)
        assert cand.findings == baseline.findings
        assert cand.summary == baseline.summary
        assert render_audit_json(cand) == base_json
        assert render_audit_markdown(cand) == base_md
        assert render_audit_csv(cand) == base_csv
