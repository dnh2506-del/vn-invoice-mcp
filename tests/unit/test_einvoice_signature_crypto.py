"""Optional cryptographic layer ([crypto] extra): valid RSA, tampered payload, Id/ID/id, XAdES."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("signxml")
pytest.importorskip("cryptography")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml import XMLSigner, methods
from signxml.xades import XAdESSigner

from vn_invoice_mcp.einvoice import crypto_available, parse_invoice_bytes
from vn_invoice_mcp.einvoice import signature as signature_module
from vn_invoice_mcp.models.invoice import SignatureFormat

EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"


def _make_identity(common_name: str) -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1001)
        .not_valid_before(datetime(2026, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2026, 2, 1, tzinfo=UTC))  # already expired: validity not checked
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return key_pem, cert.public_bytes(serialization.Encoding.PEM)


@pytest.fixture(scope="module")
def identity() -> tuple[bytes, bytes]:
    return _make_identity("Synthetic Signer (test only)")


@pytest.fixture(scope="module")
def other_identity() -> tuple[bytes, bytes]:
    return _make_identity("Other Signer (test only)")


def _local(el: Any) -> str:
    return str(etree.QName(el).localname)


def _sign(
    source: Path,
    identity: tuple[bytes, bytes],
    *,
    id_attr: str,
    xades: bool = False,
) -> bytes:
    root = etree.fromstring(source.read_bytes())
    dl = next(el for el in root.iter() if isinstance(el.tag, str) and _local(el) == "DLHDon")
    dscks = next(el for el in root.iter() if isinstance(el.tag, str) and _local(el) == "DSCKS")
    for child in list(dscks):
        dscks.remove(child)
    seller = etree.SubElement(dscks, "NBan")
    kwargs: dict[str, Any] = {
        "method": methods.detached,
        "signature_algorithm": "rsa-sha256",
        "digest_algorithm": "sha256",
        "c14n_algorithm": EXC_C14N,
    }
    signer = XAdESSigner(**kwargs) if xades else XMLSigner(**kwargs)
    signature = signer.sign(
        root,
        key=identity[0],
        cert=identity[1],
        reference_uri=f"#{dl.get(id_attr)}",
        id_attribute=id_attr,
    )
    seller.append(signature)
    return bytes(etree.tostring(root, encoding="utf-8", xml_declaration=True))


@pytest.mark.parametrize(
    ("fixture", "id_attr"),
    [
        ("01_viettel_sinvoice_2_1_0_xmldsig_original.xml", "Id"),
        ("14_id_attr_ID.xml", "ID"),
        ("15_id_attr_id.xml", "id"),
    ],
)
def test_valid_rsa_signature_verifies_for_each_id_attribute(
    valid_dir: Path, identity: tuple[bytes, bytes], fixture: str, id_attr: str
) -> None:
    signed = _sign(valid_dir / fixture, identity, id_attr=id_attr)
    inv = parse_invoice_bytes(signed, file=fixture, verify_signature=True).invoices[0]
    assert inv.signature.crypto_verified is True
    assert inv.signature.structurally_valid is True
    assert inv.signature.signer_subject is not None
    assert "Synthetic Signer" in inv.signature.signer_subject
    ok = [f for f in inv.parse_issues if f.code == "C003_SIGNATURE_CRYPTO_OK"]
    assert len(ok) == 1
    assert "trust chain" in ok[0].message_en.lower()
    assert "Trust chain" in ok[0].message_en or "trust" in ok[0].message_en.lower()


def test_xades_signature_verifies_with_default_namespace_document(
    valid_dir: Path, identity: tuple[bytes, bytes], tmp_path: Path
) -> None:
    source = valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml"  # default xmlns + PBan 2.1.1
    signed = _sign(source, identity, id_attr="Id", xades=True)
    inv = parse_invoice_bytes(signed, file="xades.xml", verify_signature=True).invoices[0]
    assert inv.signature.signature_format is SignatureFormat.XADES
    assert inv.signature.structurally_valid is True
    assert inv.signature.crypto_verified is True


def test_tampered_payload_is_detected(valid_dir: Path, identity: tuple[bytes, bytes]) -> None:
    signed = _sign(
        valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml", identity, id_attr="Id"
    )
    tampered = signed.replace(b"<TgTTTBSo>3850000</TgTTTBSo>", b"<TgTTTBSo>3850001</TgTTTBSo>")
    assert tampered != signed
    inv = parse_invoice_bytes(tampered, verify_signature=True).invoices[0]
    assert inv.signature.crypto_verified is False
    failed = [f for f in inv.parse_issues if f.code == "C002_SIGNATURE_CRYPTO_FAILED"]
    assert failed
    assert failed[0].evidence["role"] == "SELLER"
    assert "reason" in failed[0].evidence
    assert "Traceback" not in failed[0].evidence["reason"]
    assert not any(f.code == "C003_SIGNATURE_CRYPTO_OK" for f in inv.parse_issues)


def test_certificate_swap_is_detected(
    valid_dir: Path, identity: tuple[bytes, bytes], other_identity: tuple[bytes, bytes]
) -> None:
    signed = _sign(
        valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml", identity, id_attr="Id"
    )
    evil = base64.b64encode(
        x509.load_pem_x509_certificate(other_identity[1]).public_bytes(serialization.Encoding.DER)
    ).decode("ascii")
    root = etree.fromstring(signed)
    cert_el = next(
        el for el in root.iter() if isinstance(el.tag, str) and _local(el) == "X509Certificate"
    )
    cert_el.text = evil
    swapped = bytes(etree.tostring(root, encoding="utf-8"))
    assert swapped != signed
    inv = parse_invoice_bytes(swapped, verify_signature=True).invoices[0]
    assert inv.signature.crypto_verified is False


def test_structural_only_by_default(valid_dir: Path, identity: tuple[bytes, bytes]) -> None:
    signed = _sign(
        valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml", identity, id_attr="Id"
    )
    inv = parse_invoice_bytes(signed).invoices[0]
    assert inv.signature.crypto_verified is None
    assert not any(f.code.startswith("C00") for f in inv.parse_issues)


def test_structurally_fake_signature_fails_crypto_gracefully(valid_dir: Path) -> None:
    data = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()
    inv = parse_invoice_bytes(data, verify_signature=True).invoices[0]
    assert inv.signature.structurally_valid is True
    assert inv.signature.crypto_verified is False
    reasons = {f.evidence["reason"] for f in inv.parse_issues if f.code.startswith("C002")}
    assert reasons  # certificate_unparseable (synthetic junk certificate)


def test_missing_certificate_reason(defect_dir: Path) -> None:
    data = (defect_dir / "sig_missing_certificate.xml").read_bytes()
    inv = parse_invoice_bytes(data, verify_signature=True).invoices[0]
    assert inv.signature.crypto_verified is False
    reasons = [f.evidence["reason"] for f in inv.parse_issues if f.code.startswith("C002")]
    assert "certificate_missing" in reasons


def test_missing_crypto_extra_reports_c001_without_breaking_core(
    valid_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signature_module, "_load_crypto", lambda: None)
    assert crypto_available() is False
    data = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()
    inv = parse_invoice_bytes(data, verify_signature=True).invoices[0]
    assert inv.signature.crypto_verified is None
    assert inv.signature.structurally_valid is True
    c001 = [f for f in inv.parse_issues if f.code == "C001_CRYPTO_EXTRA_MISSING"]
    assert len(c001) == 1
    assert "[crypto]" in c001[0].message_en
    assert "[crypto]" in c001[0].fix_hint_en


def test_crypto_available_with_extra_installed() -> None:
    assert crypto_available() is True


def test_bare_or_unsigned_document_skips_crypto(valid_dir: Path) -> None:
    data = (valid_dir / "07_bare_dlhdon_no_signature.xml").read_bytes()
    inv = parse_invoice_bytes(data, verify_signature=True).invoices[0]
    assert inv.signature.crypto_verified is None
    assert not any(f.code.startswith("C00") for f in inv.parse_issues)
