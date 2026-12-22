"""Deterministic Vietnamese bank narration (memo) parser for 3-way matching.

Extracts:
- Candidate invoice numbers (preserving leading zeros, deduplicated in appearance order).
- Invoice series codes (e.g. ``1C26TAA``, ``7C25XAA``, ``C26TAA``).
- Context-gated Vietnamese MSTs (ONLY when preceded by an MST keyword; supports 10 and 13-digit
  ``10-3`` branch format).
- Bank transaction reference codes (``FT...``, ``MBVCB...``, ``TRACE...``, ``IBFT...``, ``REF...``).
- Concise counterparty name hint when present.
- Bank fee flag (``is_bank_fee``) and matched fee keyword reason.

Pure string logic: zero ``float``, zero I/O, 100% deterministic.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from vn_invoice_mcp.core.text import fold_diacritics, normalize_unicode

_MULTI_SPACE_RE = re.compile(r"\s+")
_SERIES_RE = re.compile(r"\b([1-7]?[CK]\d{2}[A-Z]{3})\b")
_SERIES_LABELED_RE = re.compile(r"\b(?:KY\s+HIEU|KH)\s*[:=\-#]?\s*([1-7]?[CK]\d{2}[A-Z]{3})\b")

# Context-gated MST extraction (Bổ sung #10): bare 10-digit numbers MUST NOT be captured.
_LABELED_MST_RE = re.compile(
    r"\b(?:MST|MA\s+SO\s+THUE|TAX\s+CODE|TAX\s+ID)\s*[:=\-#]?\s*(\d{10}(?:-\d{3})?)(?!\d)"
)

# Transaction reference tokens typical of Vietnamese banking rails.
_TX_REF_RE = re.compile(r"\b((?:FT|MBVCB|IBFT|TRACE|REF|GD|BT|CT|TRANS)[A-Z0-9._\-]{4,24})\b")

# Explicit single invoice token patterns (e.g. HD001234, INV-2026-001).
_INV_LABELED_CHUNK_RE = re.compile(
    r"\b(?:HOA\s+DON\s+(?:SO|GT)?|SO\s+HD|HD|INVOICE|INV)\b"
    r"(?:\s*[:=\-#]?\s*|\s+)"
    r"([A-Z0-9][A-Z0-9,;/&+\- ]{0,80})"
)
_INV_COMPACT_RE = re.compile(r"\b(?:HD|INV)[\-_/]?((?:\d{4}[\-_/])?\d{3,10})\b")
_DATE_LIKE_RE = re.compile(r"^\d{1,2}[/\-]\d{1,2}(?:[/\-]\d{2,4})?$")
_YEAR_PREFIX_INV_RE = re.compile(r"^\d{4}[\-_]\d{1,8}$")

# Tokens that terminate a list of invoice numbers after "TT HD ...".
_INV_LIST_STOP_TOKENS = frozenset(
    {
        "NGAY",
        "DATE",
        "MST",
        "MA",
        "TAX",
        "CONG",
        "CTY",
        "COMPANY",
        "CUA",
        "CHO",
        "TAI",
        "THEO",
        "TU",
        "DEN",
        "SO",
        "TIEN",
        "DOT",
        "KY",
        "THANG",
        "NAM",
        "PHI",
        "FEE",
        "FT",
        "MBVCB",
        "TRACE",
        "IBFT",
        "REF",
        "VND",
        "USD",
        "BAN",
        "MUA",
        "HANG",
        "DICH",
        "VU",
        "THANH",
        "TOAN",
    }
)
_INV_LIST_CONN_TOKENS = frozenset({"VA", "AND", "VOI"})

_COMPANY_HINT_RE = re.compile(
    r"\b((?:CONG\s+TY|CTY)\s+(?:TNHH(?:\s+MTV)?|CO\s+PHAN|CP|DNTN)?\s*"
    r"[A-Z0-9][A-Z0-9\s]{1,40}?)(?=\s+(?:MST|MA\s+SO\s+THUE|TT|HD|INV|NGAY|FT\d|TRACE|REF|$)|[,;]|$)"
)

_BANK_FEE_RULES: tuple[tuple[str, str], ...] = (
    ("PHI CHUYEN TIEN", "phi_chuyen_tien"),
    ("PHI GIAO DICH", "phi_giao_dich"),
    ("PHI QUAN LY", "phi_quan_ly"),
    ("PHI DICH VU", "phi_dich_vu"),
    ("PHI DUY TRI", "phi_duy_tri"),
    ("PHI SMS", "phi_sms"),
    ("SMS FEE", "sms_fee"),
    ("PHI THUONG NIEN", "phi_thuong_nien"),
    ("VAT PHI", "vat_phi"),
    ("THUE GTGT PHI", "vat_phi"),
    ("PHI CK", "phi_chuyen_tien"),
    ("PHI GD", "phi_giao_dich"),
    ("SERVICE FEE", "service_fee"),
    ("TRANSFER FEE", "transfer_fee"),
    ("BANK FEE", "bank_fee"),
    ("TRANSACTION FEE", "transaction_fee"),
    ("MAINTENANCE FEE", "maintenance_fee"),
    ("WIRE FEE", "wire_fee"),
)


class ParsedBankMemo(BaseModel):
    """Structured extraction result from a Vietnamese bank transfer narration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    raw: str
    normalized: str
    invoice_numbers: tuple[str, ...] = ()
    invoice_series: tuple[str, ...] = ()
    tax_codes: tuple[str, ...] = ()
    tx_refs: tuple[str, ...] = ()
    counterparty_hint: str | None = None
    is_bank_fee: bool = False
    fee_reason: str | None = None


def _dedupe_preserve_order(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _normalize_memo(memo: str) -> str:
    nfc = normalize_unicode(memo)
    folded = fold_diacritics(nfc).upper()
    return _MULTI_SPACE_RE.sub(" ", folded).strip()


def _extract_invoice_candidates(norm: str) -> tuple[str, ...]:
    candidates: list[str] = []

    # 1. Explicit compact forms such as HD001234, INV-2026-001.
    for match in _INV_COMPACT_RE.finditer(norm):
        token = match.group(1)
        if _YEAR_PREFIX_INV_RE.fullmatch(token):
            candidates.append(f"INV-{token}")
        elif token.isdigit():
            candidates.append(token)

    # 2. Labeled lists such as "TT HD 000123 000124", "SO HD 456", "HD 1C26TAA 000123".
    for match in _INV_LABELED_CHUNK_RE.finditer(norm):
        chunk = match.group(1).strip()
        raw_tokens = re.split(r"[\s,;/&+]+", chunk)
        for raw_tok in raw_tokens:
            tok = raw_tok.strip(".:()[]")
            if not tok:
                continue
            if tok in _INV_LIST_CONN_TOKENS:
                continue
            if tok in _INV_LIST_STOP_TOKENS:
                break
            if _DATE_LIKE_RE.fullmatch(tok):
                break
            if _SERIES_RE.fullmatch(tok):
                continue
            if tok.startswith(("FT", "MBVCB", "IBFT", "TRACE", "REF")) and any(
                c.isdigit() for c in tok
            ):
                break
            if tok.isdigit():
                # Avoid swallowing bare 10/12/13-digit MST/CCCD/STK as invoice numbers.
                if 1 <= len(tok) <= 9:
                    candidates.append(tok)
                elif candidates:
                    break
                continue
            if _YEAR_PREFIX_INV_RE.fullmatch(tok):
                candidates.append(f"INV-{tok}")
                continue
            # Stop at non-numeric prose once at least one number was collected.
            if candidates:
                break

    # Also capture full "INV-2026-001" directly if formatted with INV prefix.
    for match in re.finditer(r"\b(INV-\d{4}-\d{1,8})\b", norm):
        candidates.append(match.group(1))

    # Deduplicate keeping leading zeros and preferring INV-YYYY-NNN over bare tail if both match.
    return _dedupe_preserve_order(candidates)


def parse_bank_memo(memo: str) -> ParsedBankMemo:
    """Parse Vietnamese bank transfer narration into deterministic structured clues."""
    raw_nfc = normalize_unicode(memo).strip()
    norm = _normalize_memo(raw_nfc)
    if not norm:
        return ParsedBankMemo(raw=raw_nfc, normalized="")

    series_hits = [m.group(1) for m in _SERIES_LABELED_RE.finditer(norm)]
    series_hits.extend(m.group(1) for m in _SERIES_RE.finditer(norm))
    invoice_series = _dedupe_preserve_order(series_hits)

    tax_codes = _dedupe_preserve_order([m.group(1) for m in _LABELED_MST_RE.finditer(norm)])

    tx_refs = _dedupe_preserve_order(
        [m.group(1) for m in _TX_REF_RE.finditer(norm) if any(ch.isdigit() for ch in m.group(1))]
    )

    invoice_numbers = _extract_invoice_candidates(norm)

    cp_match = _COMPANY_HINT_RE.search(norm)
    counterparty_hint = cp_match.group(1).strip() if cp_match is not None else None

    is_bank_fee = False
    fee_reason: str | None = None
    for phrase, reason in _BANK_FEE_RULES:
        if phrase in norm:
            is_bank_fee = True
            fee_reason = reason
            break

    return ParsedBankMemo(
        raw=raw_nfc,
        normalized=norm,
        invoice_numbers=invoice_numbers,
        invoice_series=invoice_series,
        tax_codes=tax_codes,
        tx_refs=tx_refs,
        counterparty_hint=counterparty_hint,
        is_bank_fee=is_bank_fee,
        fee_reason=fee_reason,
    )


__all__ = [
    "ParsedBankMemo",
    "parse_bank_memo",
]
