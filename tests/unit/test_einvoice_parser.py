"""Tolerant, version-agnostic parser: envelopes, namespaces, PBan, tax codes, encodings."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.einvoice import fieldmap as fm
from vn_invoice_mcp.einvoice import parse_invoice_bytes
from vn_invoice_mcp.models.invoice import (
    Invoice,
    LineNature,
    RelatedInvoiceKind,
    SignatureFormat,
    TaxCategory,
)

VALID_NAMES = sorted(
    p.name for p in (Path(__file__).resolve().parents[1] / "fixtures/synthetic/xml").glob("*.xml")
)


def _one(path: Path) -> Invoice:
    outcome = parse_invoice_bytes(path.read_bytes(), file=path.name)
    assert len(outcome.invoices) == 1, outcome.findings
    return outcome.invoices[0]


def _codes(invoice: Invoice) -> set[str]:
    return {f.code for f in invoice.parse_issues}


@pytest.mark.parametrize("name", VALID_NAMES)
def test_every_valid_fixture_parses(valid_dir: Path, name: str) -> None:
    outcome = parse_invoice_bytes((valid_dir / name).read_bytes(), file=name)
    assert outcome.ok
    for invoice in outcome.invoices:
        assert invoice.number
        assert invoice.series
        assert invoice.template_code
        assert invoice.issue_date is not None
        assert len(invoice.content_hash) == 64
        assert not any(c.startswith(("P001", "P002", "P003", "P004")) for c in _codes(invoice))
        for line in invoice.lines:
            for value in (line.quantity, line.unit_price, line.amount):
                assert value is None or isinstance(value, Decimal)


def test_viettel_xmldsig_original_exact_values(valid_dir: Path) -> None:
    inv = _one(valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml")
    assert inv.vendor_flavor == "viettel_sinvoice"
    assert inv.schema_version == "2.1.0"
    assert (inv.template_code, inv.series, inv.number) == ("1", "C26TAA", "1")
    assert inv.issue_date == date(2026, 7, 15)
    assert inv.currency == "VND"
    assert inv.fx_rate == Decimal(1)
    assert inv.total_before_tax == Decimal("3500000")
    assert inv.total_tax == Decimal("350000")
    assert inv.total_payable == Decimal("3850000")
    assert inv.total_payable_words
    assert inv.seller.tax_code is not None and inv.seller.tax_code.startswith("99")
    assert inv.seller.name == "CÔNG TY TNHH DỊCH VỤ MẪU ALPHA"
    assert inv.seller.phone == "0900000001"
    assert inv.seller.email == "ketoan@alpha.example.invalid"
    assert inv.tax_authority_code and inv.tax_authority_code.startswith("00")
    assert inv.related_invoice is None
    assert inv.extra["THDon"] == "Hóa đơn giá trị gia tăng"
    assert inv.extra["NhaCungCapPM"] == "Viettel SInvoice (synthetic)"
    assert inv.unknown_tags == ()
    first = inv.lines[0]
    assert first.line_no == 1
    assert first.nature is LineNature.NORMAL
    assert (first.quantity, first.unit_price, first.amount) == (
        Decimal(2),
        Decimal(1500000),
        Decimal(3000000),
    )
    assert first.tax_rate == Decimal(10) and first.tax_category is TaxCategory.RATE
    assert first.source_path == "/HDon/DLHDon/NDHDon/DSHHDVu/HHDVu[1]"
    assert inv.signature.signature_format is SignatureFormat.XMLDSIG
    assert inv.signature.present_seller and inv.signature.present_authority
    assert inv.parse_issues == ()


def test_tdiep_envelope_with_default_namespace_and_mixed_rates(valid_dir: Path) -> None:
    inv = _one(valid_dir / "02_vnpt_2_1_0_tdiep_wrapped_ns.xml")
    assert inv.vendor_flavor == "vnpt"
    assert inv.number == "25"
    assert inv.total_payable == Decimal("4198000")
    assert [b.rate_raw for b in inv.tax_breakdown] == ["8%", "0%", "5%"]
    assert [b.rate for b in inv.tax_breakdown] == [Decimal(8), Decimal(0), Decimal(5)]
    assert inv.lines[0].source_path.startswith("/TDiep/DLieu/HDon/DLHDon/")
    assert inv.signature.signature_format is SignatureFormat.MIXED


def test_pban_211_and_all_qd1233_tax_codes(valid_dir: Path) -> None:
    inv = _one(valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml")
    assert inv.schema_version == "2.1.1"
    assert inv.vendor_flavor == "misa_meinvoice"
    cats = [(ln.tax_rate_raw, ln.tax_category, ln.tax_rate) for ln in inv.lines]
    assert cats == [
        ("10%", TaxCategory.RATE, Decimal(10)),
        ("KCT", TaxCategory.KCT, None),
        ("KKKNT", TaxCategory.KKKNT, None),
        ("KTPVDC", TaxCategory.KTPVDC, None),
        ("KHAC:3.5%", TaxCategory.OTHER, Decimal("3.5")),
    ]
    assert [b.rate_raw for b in inv.tax_breakdown] == ["10%", "KCT", "KKKNT", "KTPVDC", "KHAC:3.5%"]
    assert inv.total_tax == Decimal("135000")
    assert inv.total_payable == Decimal("3635000")
    assert inv.signature.signature_format is SignatureFormat.XADES


def test_adjustment_invoice_related_and_negative_amounts(valid_dir: Path) -> None:
    inv = _one(valid_dir / "04_viettel_2_1_1_adjustment.xml")
    assert inv.related_invoice is not None
    assert inv.related_invoice.kind is RelatedInvoiceKind.ADJUST
    assert (inv.related_invoice.series, inv.related_invoice.number) == ("C26TAA", "1")
    assert inv.related_invoice.issue_date == date(2026, 7, 15)
    assert inv.total_payable == Decimal("-330000")


def test_replacement_invoice_related(valid_dir: Path) -> None:
    inv = _one(valid_dir / "05_vnpt_2_1_0_replacement.xml")
    assert inv.related_invoice is not None
    assert inv.related_invoice.kind is RelatedInvoiceKind.REPLACE
    assert inv.related_invoice.number == "25"


def test_personal_cccd_buyer_and_branch_seller(valid_dir: Path) -> None:
    inv = _one(valid_dir / "06_misa_2_1_1_personal_cccd_buyer_branch_seller.xml")
    assert inv.buyer.tax_code == "096999000111"
    assert inv.buyer.name == "NGUYỄN VĂN MẪU"
    assert inv.seller.tax_code is not None
    assert len(inv.seller.tax_code) == 14
    assert inv.seller.tax_code.endswith("-001")


def test_bare_dlhdon_without_signature(valid_dir: Path) -> None:
    inv = _one(valid_dir / "07_bare_dlhdon_no_signature.xml")
    assert inv.number == "0000009"
    assert inv.signature.signature_format is SignatureFormat.NONE
    assert inv.signature.structurally_valid is None
    assert not any(c.startswith("A00") for c in _codes(inv))


def test_foreign_currency_natures_unknown_tags(valid_dir: Path) -> None:
    inv = _one(valid_dir / "08_usd_promo_discount_note_unknown_tags.xml")
    assert inv.currency == "USD"
    assert inv.fx_rate == Decimal(25000)
    assert [ln.nature for ln in inv.lines] == [
        LineNature.NORMAL,
        LineNature.PROMO,
        LineNature.DISCOUNT,
        LineNature.NOTE,
    ]
    assert inv.lines[0].quantity == Decimal("1.5")
    assert inv.lines[2].amount == Decimal(-20)
    assert inv.total_discount == Decimal(0)
    assert inv.total_payable == Decimal(308)
    assert "NDHDon/TTThemMoi" in inv.unknown_tags
    assert "NDHDon/DSHHDVu/HHDVu/TruongLaDong" in inv.unknown_tags
    assert inv.extra["xml:NDHDon/TTThemMoi/TruongLa"] == "giá trị lạ"
    assert inv.vendor_flavor is None


def test_multi_invoice_tdiep(valid_dir: Path) -> None:
    outcome = parse_invoice_bytes((valid_dir / "09_tdiep_multi_invoice.xml").read_bytes())
    assert [i.number for i in outcome.invoices] == ["40", "41"]
    for invoice in outcome.invoices:
        assert invoice.signature.structurally_valid is True
        assert not any(c.startswith("A009") for c in _codes(invoice))


@pytest.mark.parametrize(
    "name",
    [
        "10_utf8_bom.xml",
        "11_utf16_le_bom.xml",
        "12_utf16_be_bom.xml",
        "13_cp1258_declared.xml",
    ],
)
def test_encodings_parse_identically(valid_dir: Path, name: str) -> None:
    base = _one(valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml")
    other = _one(valid_dir / name)
    assert other.number == base.number
    assert other.total_payable == base.total_payable
    assert other.content_hash == base.content_hash
    assert other.parse_issues == ()


def test_id_attribute_variants_and_content_hash(valid_dir: Path) -> None:
    base = _one(valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml")
    upper = _one(valid_dir / "14_id_attr_ID.xml")
    lower = _one(valid_dir / "15_id_attr_id.xml")
    for inv in (upper, lower):
        assert inv.signature.reference_uri_ok is True
        assert inv.signature.structurally_valid is True
        assert inv.content_hash == base.content_hash  # same content, different number
        assert inv.number != base.number


def test_missing_required_fields_returns_p004_but_still_parses(defect_dir: Path) -> None:
    outcome = parse_invoice_bytes((defect_dir / "missing_required_fields.xml").read_bytes())
    inv = outcome.invoices[0]
    missing = {f.evidence["field"] for f in inv.parse_issues if f.code.startswith("P004")}
    assert missing == {"template_code", "series", "number", "issue_date"}
    assert all(f.evidence["candidates"] for f in inv.parse_issues if f.code.startswith("P004"))
    assert inv.number is None
    assert inv.total_payable == Decimal("3850000")


@pytest.mark.parametrize("name", ["no_invoice_root.xml", "tdiep_without_hdon.xml"])
def test_p003_when_no_invoice_root(defect_dir: Path, name: str) -> None:
    outcome = parse_invoice_bytes((defect_dir / name).read_bytes(), file=name)
    assert not outcome.ok
    assert outcome.findings[-1].code.startswith("P003")
    assert outcome.findings[-1].evidence["root_tag"] in {"ThongBao", "TDiep"}


def test_undeclared_cp1258_emits_p007_on_invoice(defect_dir: Path) -> None:
    inv = _one(defect_dir / "cp1258_no_declaration.xml")
    assert "P007_ENCODING_GUESSED" in _codes(inv)


def test_attack_fixture_never_yields_invoice(attack_dir: Path) -> None:
    for path in sorted(attack_dir.glob("*.xml")):
        outcome = parse_invoice_bytes(path.read_bytes(), file=path.name)
        assert not outcome.ok, path.name
        assert outcome.findings[-1].code[:4] in {"P001", "P002"}


def test_parse_is_deterministic(valid_dir: Path) -> None:
    data = (valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml").read_bytes()
    first = parse_invoice_bytes(data, file="x").invoices[0]
    second = parse_invoice_bytes(data, file="x").invoices[0]
    assert first.model_dump_json() == second.model_dump_json()


def test_invalid_number_and_date_become_findings() -> None:
    xml = (
        "<DLHDon><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon><SHDon>5</SHDon>"
        "<NLap>2026-13-45</NLap></TTChung><NDHDon><DSHHDVu><HHDVu><TChat>9</TChat>"
        "<STT>x</STT><SLuong>abc</SLuong><ThTien>1.000.000,5</ThTien><TSuat>weird</TSuat>"
        "</HHDVu></DSHHDVu><TToan><TgTTTBSo>12</TgTTTBSo></TToan></NDHDon></DLHDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    codes = _codes(inv)
    assert "P006_INVALID_DATE" in codes
    assert "P005_AMBIGUOUS_NUMBER" in codes
    assert inv.issue_date is None
    line = inv.lines[0]
    assert line.quantity is None
    assert line.amount == Decimal("1000000.5")
    assert line.nature is LineNature.UNKNOWN
    assert line.tax_category is TaxCategory.UNKNOWN
    assert line.line_no is None


def test_unknown_party_children_go_to_raw() -> None:
    xml = (
        "<DLHDon><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon><SHDon>5</SHDon>"
        "<NLap>2026-07-01</NLap></TTChung><NDHDon><NBan><Ten>A</Ten><Fax>123</Fax>"
        "<ThongTinThem><Mot>1</Mot></ThongTinThem><TTKhac><TTin><TTruong>k</TTruong>"
        "<DLieu>v</DLieu></TTin></TTKhac></NBan></NDHDon></DLHDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert inv.seller.raw["Fax"] == "123"
    assert inv.seller.raw["Mot"] == "1"
    assert inv.seller.raw["TTKhac:k"] == "v"
    assert "NDHDon/NBan/Fax" in inv.unknown_tags
    assert "NDHDon/NBan/ThongTinThem" in inv.unknown_tags


def test_line_ttkhac_and_duplicate_pair_names() -> None:
    xml = (
        "<DLHDon><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon><SHDon>5</SHDon>"
        "<NLap>2026-07-01</NLap><TTKhac><TTin><TTruong>a</TTruong><DLieu>1</DLieu></TTin>"
        "<TTin><TTruong>a</TTruong><DLieu>2</DLieu></TTin><TTin><DLieu>orphan</DLieu></TTin>"
        "</TTKhac></TTChung><NDHDon><DSHHDVu><HHDVu><ThTien>1</ThTien><TTKhac><TTin>"
        "<TTruong>lk</TTruong><DLieu>lv</DLieu></TTin></TTKhac></HHDVu></DSHHDVu></NDHDon>"
        "</DLHDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert inv.extra["a"] == "1"
    assert inv.extra["a#2"] == "2"
    assert inv.extra["NDHDon/DSHHDVu/HHDVu[1]:lk"] == "lv"


def test_authority_code_inside_dlhdon_and_hdon_ids() -> None:
    xml = (
        '<HDon Id="SInvoice-1"><DLHDon Id="x"><TTChung><KHMSHDon>1</KHMSHDon>'
        "<KHHDon>C26TAA</KHHDon><SHDon>5</SHDon><NLap>2026-07-01</NLap>"
        "<MCCQT>ABC</MCCQT></TTChung></DLHDon></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert inv.tax_authority_code == "ABC"
    assert inv.vendor_flavor == "viettel_sinvoice"


def test_nested_dlhdon_is_not_double_counted() -> None:
    xml = "<TDiep><DLHDon><X><DLHDon/></X></DLHDon></TDiep>"
    outcome = parse_invoice_bytes(xml.encode())
    assert len(outcome.invoices) == 1


# ---------------------------------------------------------------- fieldmap


@pytest.mark.parametrize(
    ("raw", "rate", "category"),
    [
        ("10%", Decimal(10), TaxCategory.RATE),
        (" 8 % ", Decimal(8), TaxCategory.RATE),
        ("0%", Decimal(0), TaxCategory.RATE),
        ("5", Decimal(5), TaxCategory.RATE),
        ("kct", None, TaxCategory.KCT),
        ("KKKNT", None, TaxCategory.KKKNT),
        ("KTPVDC", None, TaxCategory.KTPVDC),
        ("KHAC:3.5%", Decimal("3.5"), TaxCategory.OTHER),
        ("KHAC", None, TaxCategory.OTHER),
        ("KHAC:", None, TaxCategory.OTHER),
        ("", None, TaxCategory.UNKNOWN),
        (None, None, TaxCategory.UNKNOWN),
        ("weird", None, TaxCategory.UNKNOWN),
        ("%", None, TaxCategory.UNKNOWN),
    ],
)
def test_parse_tax_rate(raw: str | None, rate: Decimal | None, category: TaxCategory) -> None:
    parsed = fm.parse_tax_rate(raw)
    assert parsed.rate == rate
    assert parsed.category is category


def test_map_line_nature_and_related_kind() -> None:
    assert fm.map_line_nature("1") is LineNature.NORMAL
    assert fm.map_line_nature(" 4 ") is LineNature.NOTE
    assert fm.map_line_nature("9") is LineNature.UNKNOWN
    assert fm.map_line_nature(None) is LineNature.UNKNOWN
    assert fm.map_related_kind("1") is RelatedInvoiceKind.REPLACE
    assert fm.map_related_kind("2") is RelatedInvoiceKind.ADJUST
    assert fm.map_related_kind("3") is RelatedInvoiceKind.UNKNOWN
    assert fm.map_related_kind(None) is RelatedInvoiceKind.UNKNOWN
