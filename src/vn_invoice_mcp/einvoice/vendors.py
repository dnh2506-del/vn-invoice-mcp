"""Heuristic vendor (e-invoice software provider) detection. Never required for parsing.

Signals are free text harvested from `TTKhac` pairs, root `Id` attributes and certificate/signature
metadata. Vendor-specific structural markers remain `PENDING_REAL_SAMPLE` (see DECISIONS.md).
"""

from __future__ import annotations

from collections.abc import Iterable

VENDOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "viettel_sinvoice": ("sinvoice", "viettel"),
    "vnpt": ("vnpt",),
    "misa_meinvoice": ("meinvoice", "misa"),
    "bkav": ("bkav", "ehoadon"),
    "fpt": ("fpt.einvoice", "fpt invoice", "fpt-invoice"),
}


def detect_vendor(signals: Iterable[str]) -> str | None:
    """Return the vendor flavor whose keywords appear in `signals`, or None if absent/ambiguous."""
    haystack = " ".join(signal.lower() for signal in signals if signal)
    if not haystack:
        return None
    matched = [
        vendor
        for vendor, keywords in VENDOR_KEYWORDS.items()
        if any(keyword in haystack for keyword in keywords)
    ]
    if len(matched) == 1:
        return matched[0]
    return None
