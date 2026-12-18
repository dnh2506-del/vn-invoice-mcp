"""Mutation-injection tests covering 100% of audit rules A001-A020 on synthetic XML."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from vn_invoice_mcp.audit import AuditConfig, audit_invoices
from vn_invoice_mcp.core.numwords_vi import to_words
from vn_invoice_mcp.einvoice.parser import parse_invoice_bytes
from vn_invoice_mcp.models.finding import Severity

FIXED_REF_DATE = date(2026, 12, 18)
CFG = AuditConfig(reference_date=FIXED_REF_DATE)


def _base_xml_text(valid_dir: Path) -> str:
    return (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_text(
        encoding="utf-8"
    )


def _parse(xml_text: str, *, file: str = "mutated.xml"):
    outcome = parse_invoice_bytes(xml_text.encode("utf-8"), file=file)
    assert outcome.ok
    return outcome.invoices[0]


@pytest.mark.unit
def test_clean_baseline_xml_produces_zero_findings(valid_dir: Path) -> None:
    inv = _parse(_base_xml_text(valid_dir), file="01_clean.xml")
    result = audit_invoices([inv], config=CFG)
    assert result.findings == ()
    assert result.summary.clean_invoices == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    ("rule_code", "expected_severity"),
    [
        ("A001", Severity.ERROR),
        ("A002", Severity.ERROR),
        ("A003", Severity.ERROR),
        ("A004", Severity.ERROR),
        ("A005", Severity.ERROR),
        ("A006", Severity.ERROR),
        ("A007", Severity.ERROR),
        ("A008", Severity.ERROR),
        ("A009", Severity.ERROR),
        ("A010", Severity.WARN),
        ("A011", Severity.WARN),
        ("A012", Severity.WARN),
        ("A013", Severity.ERROR),
        ("A014", Severity.ERROR),
        ("A015", Severity.INFO),
        ("A016", Severity.WARN),
        ("A017", Severity.WARN),
        ("A018", Severity.WARN),
        ("A019", Severity.WARN),
        ("A020", Severity.INFO),
    ],
)
def test_mutation_injection_covers_all_a001_to_a020(
    valid_dir: Path,
    rule_code: str,
    expected_severity: Severity,
) -> None:
    """Mutate a single field/aspect of clean XML and assert exact rule code & zero side-effects."""
    base = _base_xml_text(valid_dir)
    invoices = []

    if rule_code == "A001":
        xml = base.replace("<DGia>1500000</DGia>", "<DGia>1400000</DGia>", 1)
        invoices.append(_parse(xml, file="a001.xml"))
    elif rule_code == "A002":
        xml = (
            base.replace("<TgTCThue>3500000</TgTCThue>", "<TgTCThue>3600000</TgTCThue>", 1)
            .replace("<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>3950000</TgTTTBSo>", 1)
            .replace(
                "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
                f"<TgTTTBChu>{to_words(3950000)}</TgTTTBChu>",
                1,
            )
        )
        invoices.append(_parse(xml, file="a002.xml"))
    elif rule_code == "A003":
        xml = (
            base.replace("<TThue>350000</TThue>", "<TThue>350100</TThue>", 1)
            .replace("<TgTThue>350000</TgTThue>", "<TgTThue>350100</TgTThue>", 1)
            .replace("<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>3850100</TgTTTBSo>", 1)
            .replace(
                "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
                f"<TgTTTBChu>{to_words(3850100)}</TgTTTBChu>",
                1,
            )
        )
        invoices.append(_parse(xml, file="a003.xml"))
    elif rule_code == "A004":
        xml = (
            base.replace("<TgTThue>350000</TgTThue>", "<TgTThue>360000</TgTThue>", 1)
            .replace("<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>3860000</TgTTTBSo>", 1)
            .replace(
                "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
                f"<TgTTTBChu>{to_words(3860000)}</TgTTTBChu>",
                1,
            )
        )
        invoices.append(_parse(xml, file="a004.xml"))
    elif rule_code == "A005":
        xml = base.replace(
            "<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>3855000</TgTTTBSo>", 1
        ).replace(
            "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
            f"<TgTTTBChu>{to_words(3855000)}</TgTTTBChu>",
            1,
        )
        invoices.append(_parse(xml, file="a005.xml"))
    elif rule_code == "A006":
        xml = base.replace(
            "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
            "<TgTTTBChu>ba triệu đồng</TgTTTBChu>",
            1,
        )
        invoices.append(_parse(xml, file="a006.xml"))
    elif rule_code == "A007":
        xml1 = base.replace("<SHDon>1</SHDon>", "<SHDon>0001</SHDon>", 1)
        xml2 = base.replace("THỬ NGHIỆM BETA", "THỬ NGHIỆM GAMMA", 1)
        invoices.extend([_parse(xml1, file="a007_1.xml"), _parse(xml2, file="a007_2.xml")])
    elif rule_code == "A008":
        start = base.index("<NBan><Signature")
        end = base.index("</NBan><CQT>") + len("</NBan>")
        xml = base[:start] + base[end:]
        invoices.append(_parse(xml, file="a008.xml"))
    elif rule_code == "A009":
        xml = base.replace('URI="#DLHDon-01"', 'URI="#BROKEN-ID"', 1)
        invoices.append(_parse(xml, file="a009.xml"))
    elif rule_code == "A010":
        xml = base.replace("<MST>9910010006</MST>", "<MST>9910010007</MST>", 1)
        invoices.append(_parse(xml, file="a010.xml"))
    elif rule_code == "A011":
        xml = base.replace("<NLap>2026-07-15</NLap>", "<NLap>2026-12-30</NLap>", 1)
        invoices.append(_parse(xml, file="a011.xml"))
    elif rule_code == "A012":
        xml = (
            base.replace("<DGia>1500000</DGia>", "<DGia>0</DGia>", 1)
            .replace("<ThTien>3000000</ThTien>", "<ThTien>0</ThTien>", 1)
            .replace("<DGia>500000</DGia>", "<DGia>0</DGia>", 1)
            .replace("<ThTien>500000</ThTien>", "<ThTien>0</ThTien>", 1)
            .replace("<ThTien>3500000</ThTien>", "<ThTien>0</ThTien>", 1)
            .replace("<TThue>350000</TThue>", "<TThue>0</TThue>", 1)
            .replace("<TgTCThue>3500000</TgTCThue>", "<TgTCThue>0</TgTCThue>", 1)
            .replace("<TgTThue>350000</TgTThue>", "<TgTThue>0</TgTThue>", 1)
            .replace("<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>0</TgTTTBSo>", 1)
            .replace(
                "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
                f"<TgTTTBChu>{to_words(0)}</TgTTTBChu>",
                1,
            )
        )
        invoices.append(_parse(xml, file="a012.xml"))
    elif rule_code == "A013":
        xml = base.replace("<TGia>1</TGia>", "<TGia>2</TGia>", 1)
        invoices.append(_parse(xml, file="a013.xml"))
    elif rule_code == "A014":
        xml = (
            base.replace("<TSuat>10%</TSuat>", "<TSuat>12%</TSuat>", 3)
            .replace("<TThue>350000</TThue>", "<TThue>420000</TThue>", 1)
            .replace("<TgTThue>350000</TgTThue>", "<TgTThue>420000</TgTThue>", 1)
            .replace("<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>3920000</TgTTTBSo>", 1)
            .replace(
                "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
                f"<TgTTTBChu>{to_words(3920000)}</TgTTTBChu>",
                1,
            )
        )
        invoices.append(_parse(xml, file="a014.xml"))
    elif rule_code == "A015":
        xml2 = base.replace("<SHDon>1</SHDon>", "<SHDon>3</SHDon>", 1).replace(
            "THỬ NGHIỆM BETA", "THỬ NGHIỆM GAMMA", 1
        )
        invoices.extend([_parse(base, file="a015_1.xml"), _parse(xml2, file="a015_2.xml")])
    elif rule_code == "A016":
        promo_line = (
            "<HHDVu><TChat>2</TChat><STT>3</STT><THHDVu>Quà tặng</THHDVu>"
            "<DVTinh>Cái</DVTinh><SLuong>1</SLuong><DGia>0</DGia>"
            "<ThTien>5000</ThTien><TSuat>10%</TSuat></HHDVu>"
        )
        xml = base.replace("</DSHHDVu>", f"{promo_line}</DSHHDVu>", 1)
        invoices.append(_parse(xml, file="a016.xml"))
    elif rule_code == "A017":
        xml = base.replace("<KHHDon>C26TAA</KHHDon>", "<KHHDon>C26_BAD</KHHDon>", 1)
        invoices.append(_parse(xml, file="a017.xml"))
    elif rule_code == "A018":
        xml2 = base.replace("<SHDon>1</SHDon>", "<SHDon>2</SHDon>", 1)
        invoices.extend([_parse(base, file="a018_1.xml"), _parse(xml2, file="a018_2.xml")])
    elif rule_code == "A019":
        related = (
            "<TTHDLQuan><TCHDon>2</TCHDon><KHMSHDCLQuan>1</KHMSHDCLQuan>"
            "<KHHDCLQuan>C26TAA</KHHDCLQuan><SHDCLQuan>99</SHDCLQuan>"
            "<NLHDCLQuan>2026-07-01</NLHDCLQuan></TTHDLQuan>"
        )
        xml = base.replace("</HTTToan>", f"</HTTToan>{related}", 1)
        invoices.append(_parse(xml, file="a019.xml"))
    elif rule_code == "A020":
        xml = base.replace(
            "<TgTTTBSo>3850000</TgTTTBSo>", "<TgTTTBSo>3850003</TgTTTBSo>", 1
        ).replace(
            "<TgTTTBChu>ba triệu tám trăm năm mươi nghìn đồng</TgTTTBChu>",
            f"<TgTTTBChu>{to_words(3850003)}</TgTTTBChu>",
            1,
        )
        invoices.append(_parse(xml, file="a020.xml"))

    result = audit_invoices(invoices, config=CFG)
    codes = {f.code for f in result.findings}
    assert codes == {rule_code}, f"Expected only {rule_code}, got {codes}: {result.findings}"
    target_findings = [f for f in result.findings if f.code == rule_code]
    assert all(f.severity == expected_severity for f in target_findings)
    for finding in target_findings:
        assert finding.message_vi
        assert finding.message_en
        assert finding.fix_hint_vi
        assert finding.fix_hint_en
        assert "actual" in finding.evidence
        assert "expected" in finding.evidence
