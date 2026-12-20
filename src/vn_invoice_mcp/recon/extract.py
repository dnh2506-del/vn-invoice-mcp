"""Pure, context-aware domain key extractors for aviation/e-invoice text (§7.4).

Every extracted value is returned as an immutable ``ExtractedKey(value, confidence, source_field,
kind)`` with ``confidence`` as a ``Decimal`` in ``[0, 1]`` and ZERO binary ``float`` usage.

Key safety rules:
- 6-character PNR codes are extracted ONLY when explicitly preceded by a contextual label
  (``PNR``, ``Mã đặt chỗ``, ``Booking``, ``Code``, ``Ref``...) OR from a column mapped as PNR.
- 13-digit ticket numbers normalize away ``-``/spaces without misclassifying ``10-3`` branch MSTs.
- 3-letter airport itineraries validate every leg against ``VALID_IATA_AIRPORT_CODES`` and run on
  non-folded Unicode text so accented Vietnamese words never false-match.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from vn_invoice_mcp.core.text import fold_diacritics, norm_code, normalize_text, normalize_unicode
from vn_invoice_mcp.models.invoice import Invoice, LineItem
from vn_invoice_mcp.models.recon import ExtractedKey

VIETNAM_IATA_CODES: frozenset[str] = frozenset(
    {
        "HAN",
        "SGN",
        "DAD",
        "CXR",
        "PQC",
        "HPH",
        "HUI",
        "VCA",
        "DLI",
        "VII",
        "UIH",
        "THD",
        "VDH",
        "VCL",
        "PXU",
        "BMV",
        "TBB",
        "VKG",
        "CAH",
        "VCS",
        "DIN",
        "VDO",
    }
)

_INTERNATIONAL_IATA_HUBS: frozenset[str] = frozenset(
    {
        # Southeast Asia & East Asia
        "BKK",
        "DMK",
        "HKT",
        "CNX",
        "SIN",
        "KUL",
        "PEN",
        "BKI",
        "CGK",
        "DPS",
        "MNL",
        "CEB",
        "PNH",
        "REP",
        "SAI",
        "VTE",
        "LPQ",
        "RGN",
        "BWN",
        "ICN",
        "GMP",
        "PUS",
        "CJU",
        "NRT",
        "HND",
        "KIX",
        "NGO",
        "FUK",
        "CTS",
        "OKA",
        "TPE",
        "TSA",
        "KHH",
        "RMQ",
        "HKG",
        "MFM",
        "PEK",
        "PKX",
        "PVG",
        "SHA",
        "CAN",
        "SZX",
        "CTU",
        "TFU",
        "KMG",
        "NNG",
        "HGH",
        "XIY",
        "CKG",
        "WUH",
        "CSX",
        "XMN",
        "TAO",
        "DLC",
        "SHE",
        # South Asia & Oceania
        "DEL",
        "BOM",
        "BLR",
        "MAA",
        "CCU",
        "HYD",
        "AMD",
        "COK",
        "CMB",
        "KTM",
        "DAC",
        "SYD",
        "MEL",
        "BNE",
        "PER",
        "ADL",
        "AKL",
        "CHC",
        # Middle East
        "DXB",
        "AUH",
        "DOH",
        "IST",
        "SAW",
        "RUH",
        "JED",
        # Europe
        "CDG",
        "ORY",
        "FRA",
        "MUC",
        "LHR",
        "LGW",
        "AMS",
        "FCO",
        "MXP",
        "MAD",
        "BCN",
        "ZRH",
        "VIE",
        "PRG",
        "WAW",
        "BRU",
        "CPH",
        "ARN",
        "HEL",
        "DUB",
        "LIS",
        "ATH",
        "SVO",
        "DME",
        # North America
        "SFO",
        "LAX",
        "SEA",
        "JFK",
        "EWR",
        "ORD",
        "DFW",
        "IAH",
        "IAD",
        "ATL",
        "BOS",
        "YVR",
        "YYZ",
        "YUL",
    }
)

VALID_IATA_AIRPORT_CODES: frozenset[str] = VIETNAM_IATA_CODES | _INTERNATIONAL_IATA_HUBS

KNOWN_AIRLINE_CODES: frozenset[str] = frozenset(
    {
        "VN",
        "VJ",
        "QH",
        "VU",
        "BL",
        "0V",
        "SQ",
        "TG",
        "MH",
        "AK",
        "FD",
        "TR",
        "KE",
        "OZ",
        "TW",
        "LJ",
        "JL",
        "NH",
        "CI",
        "BR",
        "JX",
        "CX",
        "HX",
        "CZ",
        "MU",
        "CA",
        "EK",
        "QR",
        "EY",
        "TK",
        "AF",
        "LH",
        "BA",
        "QF",
        "JQ",
        "PR",
        "GA",
        "OD",
        "BI",
        "PG",
        "QV",
        "K6",
        "8M",
        "UL",
        "AI",
        "6E",
    }
)

TICKET_PREFIX_TO_AIRLINE: dict[str, str] = {
    "738": "VN",
    "978": "VJ",
    "926": "QH",
    "550": "BL",
    "618": "SQ",
    "217": "TG",
    "180": "KE",
    "988": "OZ",
    "131": "JL",
    "205": "NH",
    "160": "CX",
    "176": "EK",
    "157": "QR",
    "235": "TK",
    "057": "AF",
    "220": "LH",
}

AIRLINE_NAME_TO_CODE: tuple[tuple[str, str], ...] = (
    ("vietnam airlines", "VN"),
    ("vietjet air", "VJ"),
    ("vietjet", "VJ"),
    ("bamboo airways", "QH"),
    ("vietravel airlines", "VU"),
    ("pacific airlines", "BL"),
    ("jetstar pacific", "BL"),
    ("vasco", "0V"),
)

_PNR_BLACKLIST: frozenset[str] = frozenset(
    {
        "TICKET",
        "FLIGHT",
        "RETURN",
        "CANCEL",
        "REFUND",
        "AMOUNT",
        "NUMBER",
        "BOOKED",
        "ISSUED",
        "ONLINE",
        "OFFICE",
        "SYSTEM",
        "STATUS",
        "CHANGE",
        "DETAIL",
        "REPORT",
        "AGENCY",
        "DIRECT",
        "NORMAL",
        "RECORD",
        "TOTALS",
        "HEADER",
        "MEMBER",
        "CREDIT",
        "BRANCH",
    }
)

_STRONG_PNR_LABELS_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:pnr|ma\s+dat\s+cho|dat\s+cho|booking\s+code|booking\s+ref|booking\s+no|"
    r"booking|record\s+locator|locator|code\s+dat\s+cho|ma\s+code)"
    r"[\s:#=\-(]{1,6}"
    r"([A-Za-z0-9]{6})(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)

_MEDIUM_PNR_LABELS_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:ref\s+no\.?|ref|code|reservation|bk)"
    r"[\s:#=\-(]{1,6}"
    r"([A-Za-z0-9]{6})(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)

_MAPPED_PNR_RE = re.compile(r"^[A-Z0-9]{6}$")

_TICKET_LABEL_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(?:so\s+ve|ma\s+ve|ticket\s+no|ticket\s+number|ticket|etkt|tkt|ve)"
    r"[\s:#=\-(]*$",
    flags=re.IGNORECASE,
)
_NON_TICKET_LABEL_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(?:mst|ma\s+so\s+thue|tax\s*id|tax\s*code|tax|stk|tai\s+khoan|"
    r"account|acct|sdt|dien\s+thoai|phone|tel|cccd|cmnd)[\s:#=\-(0-9A-Za-z]{0,12}$",
    flags=re.IGNORECASE,
)

_TICKET_3_4_6_RE = re.compile(r"(?<!\d)(\d{3})[-\s](\d{4})[-\s](\d{6})(?!\d)")
_TICKET_3_10_RE = re.compile(r"(?<!\d)(\d{3})[-\s](\d{10})(?!\d)")
_TICKET_13_RE = re.compile(r"(?<!\d)(\d{13})(?!\d)")

_ITINERARY_LABEL_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(?:hanh\s+trinh|chang\s+bay|chang|route|itinerary|tuyen\s+bay)"
    r"[\s:#=\-(]*$",
    flags=re.IGNORECASE,
)
_PNR_LABEL_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(?:pnr|ma\s+dat\s+cho|booking\s+code|booking|record\s+locator|code|ref)"
    r"[\s:#=\-(]{1,6}$",
    flags=re.IGNORECASE,
)
_AVIATION_CONTEXT_RE = re.compile(
    r"(?<![a-z0-9])(?:ve|bay|flight|pnr|hanh\s+trinh|chang|airline|ticket|carrier|"
    r"chuyen\s+bay|vn|vj|qh|vu|bl)(?![a-z0-9])",
    flags=re.IGNORECASE,
)

_ITIN_SEP_UPPER_RE = re.compile(r"(?<![A-Za-z])([A-Z]{3}(?:\s*[-/]\s*[A-Z]{3})+)(?![A-Za-z])")
_ITIN_SEP_ANY_RE = re.compile(r"(?<![A-Za-z])([A-Za-z]{3}(?:\s*[-/]\s*[A-Za-z]{3})+)(?![A-Za-z])")
_ITIN_SPACE_UPPER_RE = re.compile(r"(?<![A-Za-z])([A-Z]{3})\s+([A-Z]{3})(?![A-Za-z])")
_ITIN_SPACE_ANY_RE = re.compile(r"(?<![A-Za-z])([A-Za-z]{3})\s+([A-Za-z]{3})(?![A-Za-z])")
_ITIN_CONCAT_UPPER_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{3})([A-Z]{3})(?![A-Za-z0-9])")
_ITIN_CONCAT_ANY_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{3})([A-Za-z]{3})(?![A-Za-z0-9])")

_AIRLINE_SORTED_ALT = "|".join(sorted(KNOWN_AIRLINE_CODES, key=lambda c: (-len(c), c)))
_AIRLINE_LABEL_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:hang\s+bay|hang\s+hang\s+khong|hang|airline|carrier)"
    r"[\s:#=\-(]{1,6}"
    rf"({_AIRLINE_SORTED_ALT})(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)
_FLIGHT_NUMBER_UPPER_RE = re.compile(rf"(?<![A-Za-z0-9])({_AIRLINE_SORTED_ALT})\s?\d{{2,4}}(?!\d)")
_FLIGHT_LABEL_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(?:chuyen\s+bay|flight|flt|cb)[\s:#=\-(]*$",
    flags=re.IGNORECASE,
)
_FLIGHT_NUMBER_ANY_RE = re.compile(
    rf"(?<![A-Za-z0-9])({_AIRLINE_SORTED_ALT})\s?\d{{2,4}}(?!\d)",
    flags=re.IGNORECASE,
)

_TEXT_FREE_FIELDS: frozenset[str] = frozenset(
    {"note", "description", "remarks", "dien_giai", "ghi_chu", "memo"}
)


class ExtractedBundle(BaseModel):
    """Immutable collection of deduplicated domain keys extracted from a source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pnrs: tuple[ExtractedKey, ...] = ()
    tickets: tuple[ExtractedKey, ...] = ()
    itineraries: tuple[ExtractedKey, ...] = ()
    airlines: tuple[ExtractedKey, ...] = ()


def _dedupe_keys(items: Sequence[ExtractedKey]) -> tuple[ExtractedKey, ...]:
    best: dict[str, ExtractedKey] = {}
    for item in items:
        existing = best.get(item.value)
        if (
            existing is None
            or item.confidence > existing.confidence
            or (
                item.confidence == existing.confidence and item.source_field < existing.source_field
            )
        ):
            best[item.value] = item
    return tuple(sorted(best.values(), key=lambda k: (-k.confidence, k.value, k.source_field)))


def _has_letter(code: str) -> bool:
    return any("A" <= ch <= "Z" for ch in code)


def extract_pnrs(
    text: str,
    *,
    source_field: str,
    from_mapped_column: bool = False,
) -> tuple[ExtractedKey, ...]:
    """Extract 6-char alphanumeric PNR codes ONLY with explicit context or mapped PNR column."""
    if not text or not text.strip():
        return ()

    found: list[ExtractedKey] = []
    folded = fold_diacritics(text)

    for match in _STRONG_PNR_LABELS_RE.finditer(folded):
        candidate = match.group(1).upper()
        if candidate in _PNR_BLACKLIST:
            continue
        found.append(
            ExtractedKey(
                value=candidate,
                confidence=Decimal("0.95"),
                source_field=source_field,
                kind="pnr",
            )
        )

    for match in _MEDIUM_PNR_LABELS_RE.finditer(folded):
        candidate = match.group(1).upper()
        if candidate in _PNR_BLACKLIST:
            continue
        conf = Decimal("0.88") if _has_letter(candidate) else Decimal("0.70")
        found.append(
            ExtractedKey(
                value=candidate,
                confidence=conf,
                source_field=source_field,
                kind="pnr",
            )
        )

    if from_mapped_column and not found:
        direct = norm_code(text)
        if _MAPPED_PNR_RE.fullmatch(direct) and direct not in _PNR_BLACKLIST:
            conf = Decimal("1.00") if _has_letter(direct) else Decimal("0.95")
            found.append(
                ExtractedKey(
                    value=direct,
                    confidence=conf,
                    source_field=source_field,
                    kind="pnr",
                )
            )

    return _dedupe_keys(found)


def extract_ticket_numbers(
    text: str,
    *,
    source_field: str,
    from_mapped_column: bool = False,
) -> tuple[ExtractedKey, ...]:
    """Extract 13-digit e-ticket numbers without misclassifying ``10-3`` branch MSTs."""
    if not text or not text.strip():
        return ()

    found: list[ExtractedKey] = []
    if from_mapped_column:
        cleaned = re.sub(r"[\s-]+", "", text.strip())
        if len(cleaned) == 13 and cleaned.isdigit():
            return (
                ExtractedKey(
                    value=cleaned,
                    confidence=Decimal("1.00"),
                    source_field=source_field,
                    kind="ticket_no",
                ),
            )

    folded = fold_diacritics(text)
    consumed_spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in consumed_spans)

    for pattern in (_TICKET_3_4_6_RE, _TICKET_3_10_RE):
        for match in pattern.finditer(folded):
            start, end = match.span()
            if _overlaps(start, end):
                continue
            digits = "".join(match.groups())
            prefix = folded[max(0, start - 25) : start]
            conf = (
                Decimal("0.98")
                if _TICKET_LABEL_BEFORE_RE.search(prefix) is not None
                else Decimal("0.95")
            )
            found.append(
                ExtractedKey(
                    value=digits,
                    confidence=conf,
                    source_field=source_field,
                    kind="ticket_no",
                )
            )
            consumed_spans.append((start, end))

    for match in _TICKET_13_RE.finditer(folded):
        start, end = match.span()
        if _overlaps(start, end):
            continue
        digits = match.group(1)
        prefix = folded[max(0, start - 25) : start]
        if _NON_TICKET_LABEL_BEFORE_RE.search(prefix) is not None:
            continue
        if _TICKET_LABEL_BEFORE_RE.search(prefix) is not None:
            conf = Decimal("0.98")
        elif digits[:3] in TICKET_PREFIX_TO_AIRLINE:
            conf = Decimal("0.90")
        else:
            conf = Decimal("0.80")
        found.append(
            ExtractedKey(
                value=digits,
                confidence=conf,
                source_field=source_field,
                kind="ticket_no",
            )
        )
        consumed_spans.append((start, end))

    return _dedupe_keys(found)


def _validate_legs(legs: Sequence[str]) -> str | None:
    if len(legs) < 2:
        return None
    upper_legs = [leg.upper() for leg in legs]
    for leg in upper_legs:
        if leg not in VALID_IATA_AIRPORT_CODES:
            return None
    for idx in range(len(upper_legs) - 1):
        if upper_legs[idx] == upper_legs[idx + 1]:
            return None
    return "-".join(upper_legs)


def extract_itineraries(
    text: str,
    *,
    source_field: str,
    from_mapped_column: bool = False,
) -> tuple[ExtractedKey, ...]:
    """Extract normalized airport itineraries (e.g. ``HAN-SGN``) validated against IATA codes."""
    if not text or not text.strip():
        return ()

    raw_nfc = normalize_unicode(text)
    folded_ctx = fold_diacritics(raw_nfc)
    has_aviation_ctx = _AVIATION_CONTEXT_RE.search(folded_ctx) is not None
    found: list[ExtractedKey] = []

    sep_pattern = _ITIN_SEP_ANY_RE if from_mapped_column else _ITIN_SEP_UPPER_RE
    for match in sep_pattern.finditer(raw_nfc):
        legs = re.split(r"\s*[-/]\s*", match.group(1).strip())
        normalized = _validate_legs(legs)
        if normalized is None:
            continue
        conf = Decimal("1.00") if from_mapped_column else Decimal("0.95")
        found.append(
            ExtractedKey(
                value=normalized,
                confidence=conf,
                source_field=source_field,
                kind="itinerary",
            )
        )

    if not from_mapped_column:
        for match in _ITIN_SEP_ANY_RE.finditer(raw_nfc):
            prefix = fold_diacritics(raw_nfc[max(0, match.start() - 24) : match.start()])
            if _ITINERARY_LABEL_BEFORE_RE.search(prefix) is None:
                continue
            legs = re.split(r"\s*[-/]\s*", match.group(1).strip())
            normalized = _validate_legs(legs)
            if normalized is None:
                continue
            found.append(
                ExtractedKey(
                    value=normalized,
                    confidence=Decimal("0.95"),
                    source_field=source_field,
                    kind="itinerary",
                )
            )

    space_pattern = _ITIN_SPACE_ANY_RE if from_mapped_column else _ITIN_SPACE_UPPER_RE
    for match in space_pattern.finditer(raw_nfc):
        legs = [match.group(1), match.group(2)]
        normalized = _validate_legs(legs)
        if normalized is None:
            continue
        prefix = fold_diacritics(raw_nfc[max(0, match.start() - 24) : match.start()])
        has_label = _ITINERARY_LABEL_BEFORE_RE.search(prefix) is not None
        has_vn_leg = any(leg.upper() in VIETNAM_IATA_CODES for leg in legs)
        if not from_mapped_column and not has_label and not (has_vn_leg and has_aviation_ctx):
            continue
        conf = Decimal("0.95") if from_mapped_column else Decimal("0.88")
        found.append(
            ExtractedKey(
                value=normalized,
                confidence=conf,
                source_field=source_field,
                kind="itinerary",
            )
        )

    concat_pattern = _ITIN_CONCAT_ANY_RE if from_mapped_column else _ITIN_CONCAT_UPPER_RE
    for match in concat_pattern.finditer(raw_nfc):
        legs = [match.group(1), match.group(2)]
        normalized = _validate_legs(legs)
        if normalized is None:
            continue
        prefix = fold_diacritics(raw_nfc[max(0, match.start() - 24) : match.start()])
        if _PNR_LABEL_BEFORE_RE.search(prefix) is not None:
            continue
        has_label = _ITINERARY_LABEL_BEFORE_RE.search(prefix) is not None
        has_vn_leg = any(leg.upper() in VIETNAM_IATA_CODES for leg in legs)
        if not from_mapped_column and not has_label and not has_vn_leg and not has_aviation_ctx:
            continue
        conf = Decimal("0.95") if from_mapped_column else Decimal("0.85")
        found.append(
            ExtractedKey(
                value=normalized,
                confidence=conf,
                source_field=source_field,
                kind="itinerary",
            )
        )

    return _dedupe_keys(found)


def extract_airline_codes(
    text: str,
    *,
    source_field: str,
    from_mapped_column: bool = False,
    tickets: Sequence[ExtractedKey] = (),
) -> tuple[ExtractedKey, ...]:
    """Extract airline IATA carrier codes from mapped columns, text, flight numbers, or tickets."""
    found: list[ExtractedKey] = []

    if text and text.strip():
        raw_nfc = normalize_unicode(text)
        folded_norm = normalize_text(raw_nfc)

        if from_mapped_column:
            code = norm_code(raw_nfc)
            if code in KNOWN_AIRLINE_CODES:
                found.append(
                    ExtractedKey(
                        value=code,
                        confidence=Decimal("1.00"),
                        source_field=source_field,
                        kind="airline",
                    )
                )
            else:
                matched_name = False
                for airline_name, carrier_code in AIRLINE_NAME_TO_CODE:
                    if airline_name in folded_norm:
                        found.append(
                            ExtractedKey(
                                value=carrier_code,
                                confidence=Decimal("0.95"),
                                source_field=source_field,
                                kind="airline",
                            )
                        )
                        matched_name = True
                if not matched_name and len(code) == 2 and code.isalnum():
                    found.append(
                        ExtractedKey(
                            value=code,
                            confidence=Decimal("0.85"),
                            source_field=source_field,
                            kind="airline",
                        )
                    )
        else:
            folded = fold_diacritics(raw_nfc)
            for match in _AIRLINE_LABEL_RE.finditer(folded):
                found.append(
                    ExtractedKey(
                        value=match.group(1).upper(),
                        confidence=Decimal("0.95"),
                        source_field=source_field,
                        kind="airline",
                    )
                )
            for match in _FLIGHT_NUMBER_UPPER_RE.finditer(raw_nfc):
                found.append(
                    ExtractedKey(
                        value=match.group(1).upper(),
                        confidence=Decimal("0.95"),
                        source_field=source_field,
                        kind="airline",
                    )
                )
            for match in _FLIGHT_NUMBER_ANY_RE.finditer(raw_nfc):
                prefix = fold_diacritics(raw_nfc[max(0, match.start() - 20) : match.start()])
                if _FLIGHT_LABEL_BEFORE_RE.search(prefix) is not None:
                    found.append(
                        ExtractedKey(
                            value=match.group(1).upper(),
                            confidence=Decimal("0.95"),
                            source_field=source_field,
                            kind="airline",
                        )
                    )
            for airline_name, carrier_code in AIRLINE_NAME_TO_CODE:
                if re.search(rf"(?<![a-z0-9]){re.escape(airline_name)}(?![a-z0-9])", folded_norm):
                    found.append(
                        ExtractedKey(
                            value=carrier_code,
                            confidence=Decimal("0.90"),
                            source_field=source_field,
                            kind="airline",
                        )
                    )

    for ticket in tickets:
        carrier = TICKET_PREFIX_TO_AIRLINE.get(ticket.value[:3])
        if carrier is not None:
            found.append(
                ExtractedKey(
                    value=carrier,
                    confidence=Decimal("0.85"),
                    source_field=f"{ticket.source_field}:ticket_prefix",
                    kind="airline",
                )
            )

    return _dedupe_keys(found)


def extract_from_text(
    text: str,
    *,
    source_field: str,
    mapped_role: str | None = None,
) -> ExtractedBundle:
    """Extract PNR, ticket, itinerary, and airline keys from a single field string."""
    if not text or not text.strip():
        return ExtractedBundle()

    pnrs = extract_pnrs(
        text,
        source_field=source_field,
        from_mapped_column=(mapped_role == "booking_code"),
    )
    tickets = extract_ticket_numbers(
        text,
        source_field=source_field,
        from_mapped_column=(mapped_role == "ticket_no"),
    )
    itineraries = extract_itineraries(
        text,
        source_field=source_field,
        from_mapped_column=(mapped_role == "itinerary"),
    )
    airlines = extract_airline_codes(
        text,
        source_field=source_field,
        from_mapped_column=(mapped_role == "airline"),
        tickets=tickets,
    )
    return ExtractedBundle(
        pnrs=pnrs,
        tickets=tickets,
        itineraries=itineraries,
        airlines=airlines,
    )


def _merge_bundles(bundles: Sequence[ExtractedBundle]) -> ExtractedBundle:
    pnrs: list[ExtractedKey] = []
    tickets: list[ExtractedKey] = []
    itineraries: list[ExtractedKey] = []
    airlines: list[ExtractedKey] = []
    for bundle in bundles:
        pnrs.extend(bundle.pnrs)
        tickets.extend(bundle.tickets)
        itineraries.extend(bundle.itineraries)
        airlines.extend(bundle.airlines)
    return ExtractedBundle(
        pnrs=_dedupe_keys(pnrs),
        tickets=_dedupe_keys(tickets),
        itineraries=_dedupe_keys(itineraries),
        airlines=_dedupe_keys(airlines),
    )


def extract_from_line(line: LineItem, *, source_prefix: str = "") -> ExtractedBundle:
    """Extract travel/aviation domain keys from an XML invoice ``LineItem`` (``THHDVu``)."""
    base = line.source_path or source_prefix or f"line[{line.line_no or 0}]"
    bundles: list[ExtractedBundle] = []
    if line.description:
        bundles.append(extract_from_text(line.description, source_field=f"{base}/THHDVu"))
    if line.code:
        bundles.append(extract_from_text(line.code, source_field=f"{base}/MHHDVu"))
    return _merge_bundles(bundles)


def extract_from_invoice(invoice: Invoice) -> ExtractedBundle:
    """Extract travel/aviation domain keys from all lines and ``TTKhac`` metadata of an Invoice."""
    bundles: list[ExtractedBundle] = []
    for line in invoice.lines:
        bundles.append(extract_from_line(line, source_prefix=invoice.file))
    for key in sorted(invoice.extra):
        val = invoice.extra[key]
        if val:
            bundles.append(extract_from_text(val, source_field=f"{invoice.file}:extra[{key}]"))
    return _merge_bundles(bundles)


def extract_from_row_data(
    raw: Mapping[str, str],
    keys: Mapping[str, str],
) -> ExtractedBundle:
    """Extract domain keys from mapped reconciliation row columns and free-text fields."""
    bundles: list[ExtractedBundle] = []
    seen_fields: set[str] = set()

    for field in ("booking_code", "ticket_no", "itinerary", "airline"):
        raw_val = raw.get(field) or keys.get(field) or ""
        if raw_val.strip():
            bundles.append(extract_from_text(raw_val, source_field=field, mapped_role=field))
            seen_fields.add(field)

    for field in sorted(raw):
        if field in seen_fields:
            continue
        if field in _TEXT_FREE_FIELDS or field.startswith("extra[") or field.startswith("line["):
            val = raw[field]
            if val.strip():
                bundles.append(extract_from_text(val, source_field=field))

    return _merge_bundles(bundles)


__all__ = [
    "AIRLINE_NAME_TO_CODE",
    "KNOWN_AIRLINE_CODES",
    "TICKET_PREFIX_TO_AIRLINE",
    "VALID_IATA_AIRPORT_CODES",
    "VIETNAM_IATA_CODES",
    "ExtractedBundle",
    "extract_airline_codes",
    "extract_from_invoice",
    "extract_from_line",
    "extract_from_row_data",
    "extract_from_text",
    "extract_itineraries",
    "extract_pnrs",
    "extract_ticket_numbers",
]
