"""Digital signature inspection for Vietnamese e-invoices (XMLDSig + XAdES).

Two layers:

1. **Structural (default, always on):** locates `DSCKS/{NBan,NMua,CQT}/Signature`, classifies
   XMLDSig vs XAdES (`QualifyingProperties`), checks `SignedInfo`, `Reference@URI` resolution by
   `Id`/`ID`/`id`, `DigestValue`, `SignatureValue`, `X509Certificate`, and reads signer subject
   and signing time. It never performs cryptography and never touches the network.
2. **Cryptographic (opt-in, extra `[crypto]`):** `verify_signatures_crypto` verifies each signature
   against its embedded certificate using `signxml`. It does NOT check the trust chain,
   revocation (CRL/OCSP) or certificate validity period, and it never claims legal validity.
"""

from __future__ import annotations

import base64
import binascii
import copy
import importlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.einvoice.xml_safe import (
    XmlElement,
    element_text,
    find_all,
    find_first,
    iter_descendants,
    local_name,
    xpath_of,
)
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import SignatureFormat, SignatureInfo

ID_ATTRIBUTES: tuple[str, ...] = ("Id", "ID", "id")
ROLE_TAGS: dict[str, str] = {"NBan": "SELLER", "NMua": "BUYER", "CQT": "AUTHORITY"}
_SIGNED_PROPERTIES_TYPE_SUFFIX = "#SignedProperties"

_ISSUE_TEXT: dict[str, tuple[str, str]] = {
    "signed_info_missing": ("Thiếu thẻ SignedInfo.", "SignedInfo element is missing."),
    "reference_missing": ("SignedInfo không có Reference.", "SignedInfo contains no Reference."),
    "reference_uri_missing": (
        "Reference thiếu thuộc tính URI.",
        "Reference is missing the URI attribute.",
    ),
    "reference_external": (
        "Reference trỏ tới URI ngoài tài liệu (không được phép).",
        "Reference points to an external URI (not allowed).",
    ),
    "reference_broken": (
        "Reference URI không trỏ tới phần tử nào có Id/ID/id tương ứng.",
        "Reference URI does not resolve to any element carrying a matching Id/ID/id.",
    ),
    "reference_ambiguous": (
        "Nhiều phần tử trùng Id mà Reference trỏ tới (nghi ngờ tấn công signature wrapping).",
        "Multiple elements share the referenced Id (possible signature-wrapping attack).",
    ),
    "reference_not_dlhdon": (
        "Chữ ký người bán không có Reference nào trỏ tới DLHDon.",
        "Seller signature has no Reference pointing to DLHDon.",
    ),
    "reference_no_data": (
        "Chữ ký không có Reference tới dữ liệu hóa đơn.",
        "Signature has no Reference to invoice data.",
    ),
    "digest_value_missing": (
        "Reference thiếu DigestValue hoặc DigestValue không phải base64.",
        "Reference is missing DigestValue or it is not valid base64.",
    ),
    "signature_value_missing": (
        "Thiếu SignatureValue hoặc SignatureValue không phải base64.",
        "SignatureValue is missing or is not valid base64.",
    ),
    "certificate_missing": (
        "Thiếu KeyInfo/X509Data/X509Certificate hoặc không phải base64.",
        "KeyInfo/X509Data/X509Certificate is missing or is not valid base64.",
    ),
    "role_unassigned": (
        "Signature nằm trong DSCKS nhưng không thuộc NBan/NMua/CQT.",
        "Signature in DSCKS is not under NBan/NMua/CQT.",
    ),
    "signature_outside_dscks": (
        "Phát hiện Signature nằm ngoài DSCKS.",
        "Signature element found outside DSCKS.",
    ),
}


@dataclass(frozen=True, slots=True)
class SignatureDetail:
    """Structural analysis of a single `Signature` element."""

    role: str
    signature_format: SignatureFormat
    xpath: str
    structurally_valid: bool
    reference_uri_ok: bool
    signer_subject: str | None
    signing_time: datetime | None
    id_attributes: tuple[str, ...]
    element: XmlElement = field(repr=False, compare=False, default=None)


@dataclass(frozen=True, slots=True)
class SignatureAnalysis:
    """Aggregated structural signature result for one invoice."""

    info: SignatureInfo
    details: tuple[SignatureDetail, ...]
    findings: tuple[Finding, ...]


@dataclass(frozen=True, slots=True)
class CryptoOutcome:
    """Result of the optional cryptographic verification layer."""

    verified: bool | None
    findings: tuple[Finding, ...]


def empty_signature_analysis() -> SignatureAnalysis:
    """Analysis for documents that cannot carry signatures (bare `DLHDon`)."""
    return SignatureAnalysis(SignatureInfo(), (), ())


# ----------------------------------------------------------------------------
# Structural layer
# ----------------------------------------------------------------------------


def _is_base64(text: str | None) -> bool:
    if text is None:
        return False
    compact = "".join(text.split())
    if not compact:
        return False
    try:
        base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def _build_id_index(root: XmlElement) -> dict[str, list[tuple[XmlElement, str]]]:
    index: dict[str, list[tuple[XmlElement, str]]] = {}
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        for attr in ID_ATTRIBUTES:
            value = node.get(attr)
            if value:
                index.setdefault(str(value), []).append((node, attr))
    return index


def _issue(code: str, role: str, xpath: str, detail: str = "") -> Finding:
    vi, en = _ISSUE_TEXT[code]
    evidence = {"issue": code, "role": role, "xpath": xpath}
    if detail:
        evidence["detail"] = detail
    return build_finding(
        "A009",
        severity=Severity.ERROR,
        evidence=evidence,
        source_ref=xpath,
        message_vi=vi,
        message_en=en,
    )


def _certificate_b64(signature: XmlElement) -> str | None:
    for node in iter_descendants(signature, "X509Certificate"):
        text = element_text(node)
        if text is not None:
            return text
    return None


def _subject_from_der(der: bytes) -> str | None:
    try:
        x509 = importlib.import_module("cryptography.x509")
        cert = x509.load_der_x509_certificate(der)
    except (ImportError, ValueError):
        return None
    return str(cert.subject.rfc4514_string())


def _certificate_subject(signature: XmlElement) -> str | None:
    cert_b64 = _certificate_b64(signature)
    if cert_b64 is not None and _is_base64(cert_b64):
        subject = _subject_from_der(base64.b64decode("".join(cert_b64.split())))
        if subject is not None:
            return subject
    for node in iter_descendants(signature, "X509SubjectName"):
        text = element_text(node)
        if text is not None:
            return text
    return None


def _signing_time(signature: XmlElement) -> datetime | None:
    for node in iter_descendants(signature, "SigningTime"):
        text = element_text(node)
        if text is None:
            continue
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


def _analyze_one(
    signature: XmlElement,
    role: str,
    id_index: dict[str, list[tuple[XmlElement, str]]],
) -> tuple[SignatureDetail, list[Finding]]:
    xpath = xpath_of(signature)
    issues: list[Finding] = []
    uri_issue = False
    used_attrs: list[str] = []

    is_xades = any(True for _ in iter_descendants(signature, "QualifyingProperties"))
    fmt = SignatureFormat.XADES if is_xades else SignatureFormat.XMLDSIG

    signed_info = find_first(signature, "SignedInfo")
    data_refs = 0
    dlhdon_ref = False
    if signed_info is None:
        issues.append(_issue("signed_info_missing", role, xpath))
        uri_issue = True
    else:
        references = find_all(signed_info, "Reference")
        if not references:
            issues.append(_issue("reference_missing", role, xpath))
            uri_issue = True
        for ref in references:
            ref_xpath = xpath_of(ref)
            digest = element_text(find_first(ref, "DigestValue"))
            if not _is_base64(digest):
                issues.append(_issue("digest_value_missing", role, ref_xpath))
            uri = ref.get("URI")
            ref_type = str(ref.get("Type") or "")
            is_props = ref_type.endswith(_SIGNED_PROPERTIES_TYPE_SUFFIX)
            if uri is None:
                issues.append(_issue("reference_uri_missing", role, ref_xpath))
                uri_issue = True
                continue
            if uri == "":
                data_refs += 1
                dlhdon_ref = True
                continue
            if not uri.startswith("#"):
                issues.append(_issue("reference_external", role, ref_xpath, detail=uri))
                uri_issue = True
                continue
            matches = id_index.get(uri[1:], [])
            if not matches:
                issues.append(_issue("reference_broken", role, ref_xpath, detail=uri))
                uri_issue = True
                continue
            if len(matches) > 1:
                issues.append(_issue("reference_ambiguous", role, ref_xpath, detail=uri))
                uri_issue = True
                continue
            target, attr = matches[0]
            if attr not in used_attrs:
                used_attrs.append(attr)
            if not is_props:
                data_refs += 1
                if local_name(target) in {"DLHDon", "HDon"}:
                    dlhdon_ref = True
        if references and data_refs == 0 and not uri_issue:
            issues.append(_issue("reference_no_data", role, xpath))
            uri_issue = True
        if role == "SELLER" and data_refs > 0 and not dlhdon_ref and not uri_issue:
            issues.append(_issue("reference_not_dlhdon", role, xpath))
            uri_issue = True

    if not _is_base64(element_text(find_first(signature, "SignatureValue"))):
        issues.append(_issue("signature_value_missing", role, xpath))
    if not _is_base64(_certificate_b64(signature)):
        issues.append(_issue("certificate_missing", role, xpath))

    attrs = tuple(used_attrs) if used_attrs else ID_ATTRIBUTES
    for attr in ID_ATTRIBUTES:
        if attr not in attrs:
            attrs = (*attrs, attr)
    detail = SignatureDetail(
        role=role,
        signature_format=fmt,
        xpath=xpath,
        structurally_valid=not issues,
        reference_uri_ok=not uri_issue,
        signer_subject=_certificate_subject(signature),
        signing_time=_signing_time(signature),
        id_attributes=attrs,
        element=signature,
    )
    return detail, issues


def analyze_signatures(
    hdon: XmlElement | None,
    dlhdon: XmlElement | None,
    *,
    expect_authority: bool = False,
) -> SignatureAnalysis:
    """Structurally analyze `DSCKS` signatures of an `HDon` envelope (no cryptography)."""
    if hdon is None:
        return empty_signature_analysis()

    root = hdon.getroottree().getroot()
    id_index = _build_id_index(root)
    dscks = find_first(hdon, "DSCKS")
    if dscks is None and dlhdon is not None:
        dscks = find_first(dlhdon, "DSCKS")

    details: list[SignatureDetail] = []
    findings: list[Finding] = []
    counted: set[int] = set()

    if dscks is not None:
        for child in dscks:
            name = local_name(child)
            if name in ROLE_TAGS:
                for sig in iter_descendants(child, "Signature"):
                    detail, issues = _analyze_one(sig, ROLE_TAGS[name], id_index)
                    details.append(detail)
                    findings.extend(issues)
                    counted.add(id(sig))
            elif name == "Signature":
                detail, issues = _analyze_one(child, "UNASSIGNED", id_index)
                details.append(detail)
                findings.extend(issues)
                findings.append(
                    _issue("role_unassigned", "UNASSIGNED", xpath_of(child)).model_copy(
                        update={"severity": Severity.WARN}
                    )
                )
                counted.add(id(child))

    for sig in iter_descendants(hdon, "Signature"):
        if id(sig) not in counted and not _inside_signature(sig):
            findings.append(
                _issue("signature_outside_dscks", "UNASSIGNED", xpath_of(sig)).model_copy(
                    update={"severity": Severity.WARN}
                )
            )

    present_seller = any(d.role == "SELLER" for d in details)
    present_buyer = any(d.role == "BUYER" for d in details)
    present_authority = any(d.role == "AUTHORITY" for d in details)

    dscks_ref = xpath_of(dscks) if dscks is not None else xpath_of(hdon) + "/DSCKS"
    if not present_seller:
        findings.append(
            build_finding(
                "A008",
                severity=Severity.ERROR,
                evidence={
                    "role": "SELLER",
                    "xpath": dscks_ref,
                    "issue": "seller_signature_missing",
                },
                source_ref=dscks_ref,
                message_vi="Thiếu chữ ký số của người bán (DSCKS/NBan/Signature).",
                message_en="Seller digital signature is missing (DSCKS/NBan/Signature).",
            )
        )
    if expect_authority and not present_authority:
        findings.append(
            build_finding(
                "A008",
                severity=Severity.WARN,
                evidence={
                    "role": "AUTHORITY",
                    "xpath": dscks_ref,
                    "issue": "cqt_signature_missing",
                },
                source_ref=dscks_ref,
                message_vi="Hóa đơn có mã CQT nhưng thiếu chữ ký CQT (DSCKS/CQT/Signature).",
                message_en="Invoice has a tax-authority code but lacks DSCKS/CQT/Signature.",
            )
        )

    formats = {d.signature_format for d in details}
    if not formats:
        overall = SignatureFormat.NONE
    elif len(formats) == 1:
        overall = next(iter(formats))
    else:
        overall = SignatureFormat.MIXED

    primary = next((d for d in details if d.role == "SELLER"), details[0] if details else None)
    info = SignatureInfo(
        present_seller=present_seller,
        present_buyer=present_buyer,
        present_authority=present_authority,
        signature_format=overall,
        structurally_valid=(all(d.structurally_valid for d in details) if details else None),
        crypto_verified=None,
        signer_subject=primary.signer_subject if primary else None,
        signing_time=primary.signing_time if primary else None,
        reference_uri_ok=(all(d.reference_uri_ok for d in details) if details else None),
    )
    return SignatureAnalysis(info=info, details=tuple(details), findings=tuple(findings))


def _inside_signature(element: XmlElement) -> bool:
    parent = element.getparent()
    while parent is not None:
        if local_name(parent) == "Signature":
            return True
        parent = parent.getparent()
    return False


# ----------------------------------------------------------------------------
# Cryptographic layer (optional extra [crypto])
# ----------------------------------------------------------------------------


def _load_crypto() -> tuple[Any, Any] | None:
    try:
        signxml = importlib.import_module("signxml")
        x509 = importlib.import_module("cryptography.x509")
    except ImportError:
        return None
    return signxml, x509


def crypto_available() -> bool:
    """True when the optional `[crypto]` extra (`signxml` + `cryptography`) is importable."""
    return _load_crypto() is not None


def _verify_one(
    modules: tuple[Any, Any],
    root: XmlElement,
    signature_index: int,
    id_attributes: tuple[str, ...],
) -> str | None:
    """Return None on success, otherwise a short failure reason (never a traceback)."""
    signxml, x509 = modules
    root_copy = copy.deepcopy(root)
    signatures = [n for n in root_copy.iter() if local_name(n) == "Signature"]
    target = signatures[signature_index]
    for other in signatures:
        parent = other.getparent()
        if other is not target and parent is not None and not _inside_signature(other):
            parent.remove(other)

    cert_b64 = _certificate_b64(target)
    if cert_b64 is None:
        return "certificate_missing"
    try:
        cert = x509.load_der_x509_certificate(base64.b64decode("".join(cert_b64.split())))
    except (ValueError, binascii.Error):
        return "certificate_unparseable"

    methods = frozenset(m for m in signxml.SignatureMethod if not m.name.startswith("HMAC"))
    config = signxml.SignatureConfiguration(
        location=".//",
        expect_references=True,
        require_x509=True,
        signature_methods=methods,
        digest_algorithms=frozenset(signxml.DigestAlgorithm),
        verification_time=cert.not_valid_before_utc + timedelta(seconds=1),
    )
    last_reason = "verification_failed"
    for attr in id_attributes:
        try:
            signxml.XMLVerifier().verify(
                root_copy,
                x509_cert=cert,
                id_attribute=attr,
                expect_config=config,
            )
        except Exception as exc:
            last_reason = (
                f"{type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}"
            )
            continue
        return None
    return last_reason


def verify_signatures_crypto(
    hdon: XmlElement | None,
    details: tuple[SignatureDetail, ...],
) -> CryptoOutcome:
    """Cryptographically verify each signature (opt-in). Never raises on bad signatures."""
    if hdon is None or not details:
        return CryptoOutcome(None, ())
    modules = _load_crypto()
    if modules is None:
        return CryptoOutcome(None, (build_finding("C001_CRYPTO_EXTRA_MISSING"),))

    root = hdon.getroottree().getroot()
    all_signatures = [n for n in root.iter() if local_name(n) == "Signature"]
    findings: list[Finding] = []
    verified = True
    for detail in details:
        index = next((i for i, sig in enumerate(all_signatures) if sig is detail.element), None)
        reason = (
            "signature_not_found"
            if index is None
            else _verify_one(modules, root, index, detail.id_attributes)
        )
        evidence = {"role": detail.role, "xpath": detail.xpath}
        if reason is None:
            findings.append(
                build_finding(
                    "C003_SIGNATURE_CRYPTO_OK", evidence=evidence, source_ref=detail.xpath
                )
            )
        else:
            verified = False
            findings.append(
                build_finding(
                    "C002_SIGNATURE_CRYPTO_FAILED",
                    evidence={**evidence, "reason": reason},
                    source_ref=detail.xpath,
                )
            )
    return CryptoOutcome(verified, tuple(findings))


__all__ = [
    "ID_ATTRIBUTES",
    "CryptoOutcome",
    "SignatureAnalysis",
    "SignatureDetail",
    "analyze_signatures",
    "crypto_available",
    "empty_signature_analysis",
    "verify_signatures_crypto",
]
