"""Structural signature layer: XMLDSig vs XAdES, NBan/CQT split, Reference resolution."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from vn_invoice_mcp.einvoice import analyze_signatures, parse_invoice_bytes
from vn_invoice_mcp.einvoice.signature import empty_signature_analysis
from vn_invoice_mcp.einvoice.xml_safe import parse_xml_safe
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import Invoice, SignatureFormat


def _inv(path: Path) -> Invoice:
    return parse_invoice_bytes(path.read_bytes(), file=path.name).invoices[0]


def _issues(invoice: Invoice) -> list[str]:
    return [f.evidence.get("issue", "") for f in invoice.parse_issues if f.code in {"A008", "A009"}]


def test_xmldsig_seller_and_authority_parsed_in_parallel(valid_dir: Path) -> None:
    sig = _inv(valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").signature
    assert sig.signature_format is SignatureFormat.XMLDSIG
    assert (sig.present_seller, sig.present_authority, sig.present_buyer) == (True, True, False)
    assert sig.structurally_valid is True
    assert sig.reference_uri_ok is True
    assert sig.crypto_verified is None
    assert sig.signing_time == datetime(2026, 7, 15, 9, 30)


def test_xades_detected_via_qualifying_properties(valid_dir: Path) -> None:
    sig = _inv(valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml").signature
    assert sig.signature_format is SignatureFormat.XADES
    assert sig.structurally_valid is True
    assert sig.signing_time is not None and sig.signing_time.year == 2026


def test_mixed_formats(valid_dir: Path) -> None:
    sig = _inv(valid_dir / "02_vnpt_2_1_0_tdiep_wrapped_ns.xml").signature
    assert sig.signature_format is SignatureFormat.MIXED


@pytest.mark.parametrize("name", ["14_id_attr_ID.xml", "15_id_attr_id.xml"])
def test_reference_resolves_by_id_variants(valid_dir: Path, name: str) -> None:
    inv = _inv(valid_dir / name)
    assert inv.signature.reference_uri_ok is True
    assert _issues(inv) == []


@pytest.mark.parametrize(
    ("name", "issue"),
    [
        ("sig_missing_signature_value.xml", "signature_value_missing"),
        ("sig_broken_reference.xml", "reference_broken"),
        ("sig_missing_certificate.xml", "certificate_missing"),
        ("sig_missing_digest.xml", "digest_value_missing"),
        ("sig_external_reference.xml", "reference_external"),
        ("sig_duplicate_id.xml", "reference_ambiguous"),
    ],
)
def test_structural_defects_reported_as_a009(defect_dir: Path, name: str, issue: str) -> None:
    inv = _inv(defect_dir / name)
    assert issue in _issues(inv)
    assert inv.signature.structurally_valid is False
    findings = [f for f in inv.parse_issues if f.evidence.get("issue") == issue]
    assert findings[0].code == "A009"
    assert findings[0].severity is Severity.ERROR
    assert findings[0].evidence["xpath"].startswith("/HDon/DSCKS")
    assert findings[0].message_vi and findings[0].message_en


def test_broken_and_ambiguous_reference_flags(defect_dir: Path) -> None:
    for name in ("sig_broken_reference.xml", "sig_external_reference.xml", "sig_duplicate_id.xml"):
        assert _inv(defect_dir / name).signature.reference_uri_ok is False
    assert _inv(defect_dir / "sig_missing_certificate.xml").signature.reference_uri_ok is True


def test_missing_seller_signature_is_a008_error(defect_dir: Path) -> None:
    inv = _inv(defect_dir / "sig_missing_seller.xml")
    assert inv.signature.present_seller is False
    assert inv.signature.present_authority is True
    a008 = [f for f in inv.parse_issues if f.code == "A008"]
    assert [f.severity for f in a008] == [Severity.ERROR]
    assert a008[0].evidence["role"] == "SELLER"


def test_orphan_signature_flagged_and_not_counted_as_seller(defect_dir: Path) -> None:
    inv = _inv(defect_dir / "sig_orphan_signature.xml")
    assert inv.signature.present_seller is False
    assert "role_unassigned" in _issues(inv)
    orphan = next(f for f in inv.parse_issues if f.evidence.get("issue") == "role_unassigned")
    assert orphan.severity is Severity.WARN


def test_missing_authority_signature_for_coded_invoice_is_warn() -> None:
    xml = (
        "<HDon><DLHDon Id='d'><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon>"
        "<SHDon>1</SHDon><NLap>2026-07-01</NLap><MCCQT>X</MCCQT></TTChung></DLHDon>"
        "<DSCKS/></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    severities = {f.evidence["role"]: f.severity for f in inv.parse_issues if f.code == "A008"}
    assert severities == {"SELLER": Severity.ERROR, "AUTHORITY": Severity.WARN}
    assert inv.signature.signature_format is SignatureFormat.NONE
    assert inv.signature.structurally_valid is None
    assert inv.signature.reference_uri_ok is None


def test_signature_outside_dscks_is_flagged() -> None:
    xml = (
        "<HDon><DLHDon Id='d'><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon>"
        "<SHDon>1</SHDon><NLap>2026-07-01</NLap></TTChung>"
        "<Signature xmlns='http://www.w3.org/2000/09/xmldsig#'/></DLHDon><DSCKS/></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert "signature_outside_dscks" in _issues(inv)


def test_signature_without_signedinfo_and_reference_variants() -> None:
    xml = (
        "<HDon><DLHDon Id='d'><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon>"
        "<SHDon>1</SHDon><NLap>2026-07-01</NLap></TTChung></DLHDon><DSCKS>"
        "<NBan><Signature xmlns='http://www.w3.org/2000/09/xmldsig#'/></NBan>"
        "<NMua><Signature xmlns='http://www.w3.org/2000/09/xmldsig#'><SignedInfo/></Signature>"
        "</NMua><CQT><Signature xmlns='http://www.w3.org/2000/09/xmldsig#'><SignedInfo>"
        "<Reference><DigestValue>AAAA</DigestValue></Reference>"
        "<Reference URI=''><DigestValue>AAAA</DigestValue></Reference>"
        "<Reference URI='#other'><DigestValue>AAAA</DigestValue></Reference>"
        "</SignedInfo></Signature></CQT></DSCKS></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    issues = _issues(inv)
    assert {"signed_info_missing", "reference_missing", "reference_uri_missing"} <= set(issues)
    assert "reference_broken" in issues
    assert inv.signature.present_buyer is True


def test_seller_reference_to_non_dlhdon_target_is_flagged() -> None:
    xml = (
        "<HDon><DLHDon Id='d'><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon>"
        "<SHDon>1</SHDon><NLap>2026-07-01</NLap></TTChung></DLHDon>"
        "<MCCQT Id='m'>X</MCCQT><DSCKS><NBan><Signature xmlns='http://www.w3.org/2000/09/xmldsig#'>"
        "<SignedInfo><Reference URI='#m'><DigestValue>AAAA</DigestValue></Reference></SignedInfo>"
        "</Signature></NBan></DSCKS></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert "reference_not_dlhdon" in _issues(inv)


def test_reference_only_to_signed_properties_has_no_data_reference() -> None:
    xml = (
        "<HDon><DLHDon Id='d'><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon>"
        "<SHDon>1</SHDon><NLap>2026-07-01</NLap></TTChung></DLHDon><DSCKS><NBan>"
        "<Signature xmlns='http://www.w3.org/2000/09/xmldsig#'><SignedInfo>"
        "<Reference Type='http://uri.etsi.org/01903#SignedProperties' URI='#sp'>"
        "<DigestValue>AAAA</DigestValue></Reference></SignedInfo><Object>"
        "<QualifyingProperties xmlns='http://uri.etsi.org/01903/v1.3.2#'>"
        "<SignedProperties Id='sp'><SignedSignatureProperties><SigningTime>bad</SigningTime>"
        "</SignedSignatureProperties></SignedProperties></QualifyingProperties></Object>"
        "</Signature></NBan></DSCKS></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert "reference_no_data" in _issues(inv)
    assert inv.signature.signing_time is None
    assert inv.signature.signature_format is SignatureFormat.XADES


def test_x509_subject_name_fallback() -> None:
    xml = (
        "<HDon><DLHDon Id='d'><TTChung><KHMSHDon>1</KHMSHDon><KHHDon>C26TAA</KHHDon>"
        "<SHDon>1</SHDon><NLap>2026-07-01</NLap></TTChung></DLHDon><DSCKS><NBan>"
        "<Signature xmlns='http://www.w3.org/2000/09/xmldsig#'><SignedInfo>"
        "<Reference URI='#d'><DigestValue>AAAA</DigestValue></Reference></SignedInfo>"
        "<SignatureValue>AAAA</SignatureValue><KeyInfo><X509Data>"
        "<X509SubjectName>CN=Synthetic Signer</X509SubjectName>"
        "<X509Certificate>AAAA</X509Certificate></X509Data></KeyInfo></Signature></NBan>"
        "</DSCKS></HDon>"
    )
    inv = parse_invoice_bytes(xml.encode()).invoices[0]
    assert inv.signature.signer_subject == "CN=Synthetic Signer"
    assert inv.signature.structurally_valid is True


def test_bare_document_cannot_carry_signature() -> None:
    assert analyze_signatures(None, None) == empty_signature_analysis()
    root = parse_xml_safe(b"<DLHDon/>").root
    assert analyze_signatures(None, root).findings == ()


def test_findings_are_explainable(valid_dir: Path, defect_dir: Path) -> None:
    findings: list[Finding] = []
    for path in sorted(defect_dir.glob("sig_*.xml")):
        findings.extend(_inv(path).parse_issues)
    assert findings
    for finding in findings:
        assert finding.code and finding.evidence and finding.source_ref
