"""Vietnamese Tax ID (10/13-digit MST & 12-digit CCCD) and invoice identity normalization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

MST_WEIGHTS: tuple[int, ...] = (31, 29, 23, 19, 17, 13, 7, 5, 3)
_PROVINCE_MIN = 1
_PROVINCE_MAX = 96
_NON_DIGIT_DASH_RE = re.compile(r"[^0-9-]+")
_WHITESPACE_RE = re.compile(r"\s+")


class TaxIdKind(StrEnum):
    """Classification of Vietnamese tax/personal identifiers (TT 86/2024 & TT 90/2026)."""

    ENTERPRISE_10 = "ENTERPRISE_10"
    BRANCH_13 = "BRANCH_13"
    PERSONAL_CCCD_12 = "PERSONAL_CCCD_12"
    INVALID = "INVALID"


@dataclass(frozen=True, slots=True)
class TaxIdValidation:
    """Validation result for a Vietnamese MST or 12-digit personal CCCD."""

    raw: str
    normalized: str
    root: str
    kind: TaxIdKind
    valid: bool
    is_synthetic: bool
    reason: str | None = None


def normalize_tax_code(raw: str) -> str:
    """Normalize a tax code string, formatting 13-digit branch MSTs as `XXXXXXXXXX-XXX`."""
    cleaned = _WHITESPACE_RE.sub("", raw.strip())
    cleaned = _NON_DIGIT_DASH_RE.sub("", cleaned)
    digits_only = cleaned.replace("-", "")
    if len(digits_only) == 13 and ("-" not in cleaned or cleaned.count("-") == 1):
        return f"{digits_only[:10]}-{digits_only[10:]}"
    return digits_only if "-" not in cleaned else cleaned


def tax_code_root(raw: str) -> str:
    """Return the 10-digit enterprise root for MSTs or 12-digit CCCD for individuals."""
    normalized = normalize_tax_code(raw)
    digits_only = normalized.replace("-", "")
    if len(digits_only) in (10, 13):
        return digits_only[:10]
    if len(digits_only) == 12:
        return digits_only
    return normalized


def compute_mst_check_digit(first9: str) -> int | None:
    """Compute the 10th mod-11 check digit for a 9-digit MST prefix, or None if invalid."""
    if len(first9) != 9 or not first9.isdigit():
        return None
    total = sum(int(first9[idx]) * MST_WEIGHTS[idx] for idx in range(9))
    remainder = total % 11
    if remainder in (0, 10):
        return None
    return 10 - remainder


def validate_tax_id(raw: str) -> TaxIdValidation:
    """Validate 10-digit MST, 13-digit branch MST (`10-3`), or 12-digit CCCD."""
    normalized = normalize_tax_code(raw)
    if not normalized:
        return TaxIdValidation(
            raw=raw,
            normalized="",
            root="",
            kind=TaxIdKind.INVALID,
            valid=False,
            is_synthetic=False,
            reason="empty tax identifier",
        )

    if "-" in normalized:
        parts = normalized.split("-")
        if len(parts) != 2 or len(parts[0]) != 10 or len(parts[1]) != 3:
            return TaxIdValidation(
                raw=raw,
                normalized=normalized,
                root=tax_code_root(normalized),
                kind=TaxIdKind.INVALID,
                valid=False,
                is_synthetic=False,
                reason="malformed 13-digit branch MST",
            )
        enterprise_part, branch_part = parts
        if not (enterprise_part.isdigit() and branch_part.isdigit()):
            return TaxIdValidation(
                raw=raw,
                normalized=normalized,
                root=enterprise_part,
                kind=TaxIdKind.INVALID,
                valid=False,
                is_synthetic=False,
                reason="branch MST must contain digits",
            )
        if branch_part == "000":
            return TaxIdValidation(
                raw=raw,
                normalized=normalized,
                root=enterprise_part,
                kind=TaxIdKind.BRANCH_13,
                valid=False,
                is_synthetic=enterprise_part.startswith("99"),
                reason="branch suffix 000 is invalid (must be 001..999)",
            )
        expected = compute_mst_check_digit(enterprise_part[:9])
        valid = expected is not None and int(enterprise_part[9]) == expected
        return TaxIdValidation(
            raw=raw,
            normalized=normalized,
            root=enterprise_part,
            kind=TaxIdKind.BRANCH_13,
            valid=valid,
            is_synthetic=enterprise_part.startswith("99"),
            reason=None if valid else "invalid enterprise MST checksum",
        )

    if not normalized.isdigit():
        return TaxIdValidation(
            raw=raw,
            normalized=normalized,
            root=normalized,
            kind=TaxIdKind.INVALID,
            valid=False,
            is_synthetic=False,
            reason="tax identifier contains invalid characters",
        )

    if len(normalized) == 10:
        expected = compute_mst_check_digit(normalized[:9])
        valid = expected is not None and int(normalized[9]) == expected
        return TaxIdValidation(
            raw=raw,
            normalized=normalized,
            root=normalized,
            kind=TaxIdKind.ENTERPRISE_10,
            valid=valid,
            is_synthetic=normalized.startswith("99"),
            reason=None if valid else "invalid 10-digit MST checksum",
        )

    if len(normalized) == 12:
        province = int(normalized[:3])
        valid = _PROVINCE_MIN <= province <= _PROVINCE_MAX
        return TaxIdValidation(
            raw=raw,
            normalized=normalized,
            root=normalized,
            kind=TaxIdKind.PERSONAL_CCCD_12,
            valid=valid,
            is_synthetic=False,
            reason=None if valid else "CCCD province code must be in 001..096",
        )

    return TaxIdValidation(
        raw=raw,
        normalized=normalized,
        root=normalized,
        kind=TaxIdKind.INVALID,
        valid=False,
        is_synthetic=False,
        reason=f"unsupported tax identifier length ({len(normalized)})",
    )


def make_synthetic_mst(
    seed_digits: str,
    *,
    prefix: str = "99",
    branch: str | None = None,
) -> str:
    """Create a deterministic checksum-valid synthetic MST starting with `prefix`."""
    if not prefix.isdigit() or len(prefix) >= 9:
        raise ValueError("prefix must be 1..8 digits")
    clean_seed = "".join(ch for ch in seed_digits if ch.isdigit())
    needed = 9 - len(prefix)
    body = clean_seed.ljust(needed, "0")[:needed]
    first9 = f"{prefix}{body}"
    check = compute_mst_check_digit(first9)
    if check is None:
        # Adjust the 9th digit deterministically until mod-11 yields a valid single digit (1..9).
        last_digit = int(first9[8])
        for offset in range(1, 10):
            candidate_first9 = f"{first9[:8]}{(last_digit + offset) % 10}"
            check = compute_mst_check_digit(candidate_first9)
            if check is not None:
                first9 = candidate_first9
                break
    assert check is not None
    mst10 = f"{first9}{check}"
    if branch is not None:
        if len(branch) != 3 or not branch.isdigit() or branch == "000":
            raise ValueError("branch must be 3 digits in 001..999")
        return f"{mst10}-{branch}"
    return mst10


def normalize_invoice_number(number: str | None) -> str:
    """Strip leading zeros from `SHDon` for comparison while preserving '0' for all-zeros."""
    if number is None:
        return ""
    stripped = number.strip()
    if not stripped:
        return ""
    return stripped.lstrip("0") or "0"
