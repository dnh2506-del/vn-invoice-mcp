"""Safe e-invoice XML loader, parser, field mappings, vendor detection, and signature checks."""

from __future__ import annotations

from vn_invoice_mcp.einvoice.loader import LoadOptions, LoadReport, ZipLimits, load_invoices
from vn_invoice_mcp.einvoice.parser import ParseOutcome, parse_invoice_bytes
from vn_invoice_mcp.einvoice.signature import (
    SignatureAnalysis,
    analyze_signatures,
    crypto_available,
    verify_signatures_crypto,
)
from vn_invoice_mcp.einvoice.vendors import detect_vendor
from vn_invoice_mcp.einvoice.xml_safe import SafeXmlResult, XmlLimits, parse_xml_safe

__all__ = [
    "LoadOptions",
    "LoadReport",
    "ParseOutcome",
    "SafeXmlResult",
    "SignatureAnalysis",
    "XmlLimits",
    "ZipLimits",
    "analyze_signatures",
    "crypto_available",
    "detect_vendor",
    "load_invoices",
    "parse_invoice_bytes",
    "parse_xml_safe",
    "verify_signatures_crypto",
]
