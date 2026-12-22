"""Privacy primitives: Decimal division, normalization, k-anonymity, DP Laplace, & leak scanner.

Invariants:
- Zero binary floating point anywhere (all Decimal division uses `decimal.getcontext().divide`
  inside a `localcontext` with `prec=28, rounding=ROUND_HALF_EVEN`).
- `RealReference` holds real sensitive references ONLY in RAM: every field has `repr=False`,
  `__repr__`/`__str__` redact unconditionally, and pickling/serialization raises `TypeError`.
- Pre-write profile scanner runs BEFORE writing `profile.json` and never leaves a file on failure.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, getcontext, localcontext
from pathlib import Path
from typing import Any, Literal

from vn_invoice_mcp.core.errors import SecurityBoundaryError
from vn_invoice_mcp.core.ids import MST_WEIGHTS, TaxIdKind, validate_tax_id
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.recon.profiles import DEFAULT_FIELD_CATALOG
from vn_invoice_mcp.shadow.models import AmountStats, ColumnKind, ShadowProfile
from vn_invoice_mcp.shadow.rng import Rng

SHADOW_DECIMAL_PREC = 28
SHADOW_DECIMAL_ROUNDING = ROUND_HALF_EVEN

SYNTHETIC_MST_PREFIX = "99"
CCCD_PROVINCE_MIN = 1
CCCD_PROVINCE_MAX = 96
SHADOW_MST_WEIGHTS: tuple[int, ...] = MST_WEIGHTS

FIXED_AMOUNT_BIN_EDGES: tuple[int, ...] = (
    -1_000_000_000,
    -100_000_000,
    -10_000_000,
    -1_000_000,
    0,
    100_000,
    500_000,
    1_000_000,
    2_000_000,
    5_000_000,
    10_000_000,
    20_000_000,
    50_000_000,
    100_000_000,
    200_000_000,
    500_000_000,
    1_000_000_000,
    5_000_000_000,
    10_000_000_000,
)
_FIXED_BIN_EDGE_SET: frozenset[int] = frozenset(FIXED_AMOUNT_BIN_EDGES)

_ZERO = Decimal("0")
_HALF = Decimal("0.5")
_ONE = Decimal("1")
_TWO = Decimal("2")
_HUNDRED = Decimal("100")
_BILLION_INT = 1_000_000_000
_MILLION_DEC = Decimal("1000000")
_THOUSAND_DEC = Decimal("1000")

_MULTI_SPACE_RE = re.compile(r"\s+")
_HEX_64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHEET_DEFAULT_RE = re.compile(r"^Sheet\d+$")
_EXCEL_FORBIDDEN_SHEET_CHARS = frozenset("[]:*?/\\")

# Tight-boundary numeric patterns (forbid matching substrings inside longer numbers).
_DIGITS_10_RE = re.compile(r"(?<!\d)\d{10}(?!\d)")
_DIGITS_12_RE = re.compile(r"(?<!\d)\d{12}(?!\d)")
_DIGITS_13_RE = re.compile(r"(?<!\d)\d{13}(?!\d)")
_MST_BRANCH_RE = re.compile(r"(?<!\d)\d{10}-\d{3}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_VN_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|84|0)(?:3|5|7|8|9)\d{8}(?!\d)")
_ABS_DATE_ISO_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}-\d{2}-\d{2}(?!\d)")
_ABS_DATE_DMY_RE = re.compile(r"(?<!\d)\d{2}/\d{2}/(?:19|20)\d{2}(?!\d)")
_CODE_SHAPE_RE = re.compile(r"^[A-Za-z]{2,6}[-_/]?\d{4,10}$")

_SENSITIVE_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "ten",
        "name",
        "company",
        "customer",
        "buyer",
        "seller",
        "passenger",
        "khach",
        "don vi",
        "mst",
        "tax code",
        "tax id",
        "cccd",
        "cmnd",
        "personal id",
        "dinh danh",
        "address",
        "dia chi",
        "dchi",
        "stk",
        "so tk",
        "tk doi ung",
        "bank",
        "tai khoan",
        "account",
        "iban",
        "tx_ref",
        "tham chieu",
        "so ct",
        "so chung tu",
        "so giao dich",
        "reference",
        "counterparty",
        "doi tac",
        "thu huong",
        "beneficiary",
        "remitter",
        "email",
        "dctdtu",
        "phone",
        "sdt",
        "sdthoai",
        "dien thoai",
        "mobile",
        "pnr",
        "booking",
        "dat cho",
        "ticket",
        "so ve",
        "ma ve",
        "description",
        "mo ta",
        "dien giai",
        "noi dung",
        "memo",
        "narration",
        "thhdvu",
        "note",
        "ghi chu",
        "remark",
        "remarks",
        "title",
        "ma bhxh",
        "ma so bhxh",
        "so bhxh",
        "so so bhxh",
        "bhxh id",
        "bhxh no",
        "social insurance",
        "ho ten",
        "ho va ten",
        "nhan vien",
        "full name",
        "employee",
        "stk nhan luong",
        "tai khoan nhan luong",
        "luong co ban",
        "luong dong bhxh",
        "thuc linh",
        "net pay",
    }
)
_NUMERIC_ID_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "mst",
        "tax code",
        "tax id",
        "cccd",
        "cmnd",
        "personal id",
        "ma bhxh",
        "ma so bhxh",
        "so bhxh",
        "so so bhxh",
        "bhxh id",
        "bhxh no",
        "social insurance",
        "stk",
        "so tk",
        "tk doi ung",
        "stk nhan luong",
        "tai khoan nhan luong",
        "bank account",
        "tai khoan",
        "account",
        "iban",
        "phone",
        "sdt",
        "sdthoai",
        "dien thoai",
        "ticket",
        "so ve",
        "ma ve",
    }
)
_AMOUNT_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "amount",
        "total",
        "tong tien",
        "thanh tien",
        "gia ve",
        "gia ban",
        "don gia",
        "unit price",
        "price",
        "fare",
        "tien thue",
        "tax amount",
        "vat",
        "discount",
        "chiet khau",
        "so tien",
        "total payable",
        "total before tax",
        "total tax",
        "thtien",
        "tgtttbso",
        "tgtcthue",
        "tgtthue",
        "luong co ban",
        "luong dong bhxh",
        "tong luong",
        "thuc linh",
        "net pay",
        "gross salary",
        "insurance salary",
    }
)
_DATE_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "date",
        "ngay",
        "nlap",
        "flight date",
        "invoice date",
        "issue date",
        "request date",
        "created",
        "updated",
    }
)

_EXPLICIT_STRUCTURAL_NAMES: tuple[str, ...] = (
    "invoices",
    "invoice",
    "invoice_lines",
    "invoice_line",
    "line_items",
    "line_item",
    "tax_breakdown",
    "customers",
    "vendors",
    "payments",
    "bookings",
    "tickets",
    "requests",
    "summary",
    "data",
    "detail",
    "details",
    "id",
    "invoice_id",
    "line_no",
    "issue_date",
    "currency",
    "fx_rate",
    "tax_rate",
    "tax_category",
    "status",
    "kind",
    "nature",
    "unit",
    "quantity",
    "unit_price",
    "tax_amount",
    "discount_rate",
    "discount_amount",
    "total_amount",
    "total_payable",
    "total_before_tax",
    "total_tax",
    "total_discount",
    "pban",
    "series",
    "template_code",
    "number",
    "invoice_no",
    "payment_method",
    "vendor_flavor",
    "record_type",
    "category",
    "role",
    "code",
    "type",
    "group_id",
    "parent_id",
    "buyer_tax_code",
    "seller_tax_code",
    "buyer_name",
    "seller_name",
    "buyer_address",
    "seller_address",
    "buyer_email",
    "seller_email",
    "buyer_phone",
    "seller_phone",
    "bank_account",
    "bank_name",
    "description",
    "created_date",
    "stt",
)

_ALIAS_PREFIX: dict[Literal["sheet", "table", "column"], str] = {
    "sheet": "sheet",
    "table": "table",
    "column": "col",
}

_LOW_CARDINALITY_MAX_DISTINCT = 50
_FREE_TEXT_MAX_AVG_WORDS = 3


class ProfileLeakError(SecurityBoundaryError):
    """Raised when pre-write profile scanning detects potential sensitive data leakage."""


def shadow_decimal_context() -> AbstractContextManager[Context]:
    """Return a local Decimal context (`prec=28`, `ROUND_HALF_EVEN`)."""
    return localcontext(Context(prec=SHADOW_DECIMAL_PREC, rounding=SHADOW_DECIMAL_ROUNDING))


def decimal_div(a: Decimal, b: Decimal) -> Decimal:
    """Divide `a` by `b` using `decimal.getcontext().divide` inside `shadow_decimal_context`."""
    with shadow_decimal_context():
        return getcontext().divide(a, b)


def to_decimal_safe(value: object) -> Decimal | None:
    """Convert numeric values from external sources to Decimal without mentioning binary reals."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            with shadow_decimal_context():
                dec = Decimal(stripped)
        except InvalidOperation:
            return None
        return dec if dec.is_finite() else None
    try:
        with shadow_decimal_context():
            dec = Decimal(str(value))
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def normalize(value: object) -> str:
    """Canonical normalization shared by profile scanner and `verify_leak`."""
    text = unicodedata.normalize("NFC", str(value)).casefold()
    return _MULTI_SPACE_RE.sub(" ", text).strip()


def is_real_mst(digits: str) -> bool:
    """Return True iff `digits` is a valid non-synthetic (`!= '99...'`) 10/13-digit MST."""
    result = validate_tax_id(digits)
    return (
        result.valid
        and result.kind in (TaxIdKind.ENTERPRISE_10, TaxIdKind.BRANCH_13)
        and not result.root.startswith(SYNTHETIC_MST_PREFIX)
    )


def is_real_cccd(digits: str) -> bool:
    """Return True iff `digits` is a valid 12-digit CCCD with province code in 001..096."""
    result = validate_tax_id(digits)
    return result.valid and result.kind == TaxIdKind.PERSONAL_CCCD_12


@dataclass(frozen=True, slots=True)
class RealReference:
    """In-memory-only reference of real sensitive values (never serialized or logged)."""

    sensitive_values: frozenset[str] = field(default_factory=frozenset, repr=False)
    sensitive_tokens: frozenset[str] = field(default_factory=frozenset, repr=False)
    rare_phrases: frozenset[str] = field(default_factory=frozenset, repr=False)
    real_high_entropy_ids: frozenset[str] = field(default_factory=frozenset, repr=False)
    real_code_values: frozenset[str] = field(default_factory=frozenset, repr=False)
    rare_triples: frozenset[tuple[str, str, str]] = field(default_factory=frozenset, repr=False)
    real_names_raw: tuple[str, ...] = field(default_factory=tuple, repr=False)
    k: int = field(default=5, repr=False)

    def __repr__(self) -> str:
        return "RealReference(<redacted>)"

    def __str__(self) -> str:
        return "RealReference(<redacted>)"

    def __getstate__(self) -> object:
        raise TypeError("RealReference cannot be serialized")


def _matches_any_token(norm_name: str, tokens: frozenset[str]) -> bool:
    parts = set(norm_name.split())
    for tok in tokens:
        if " " in tok:
            if tok in norm_name:
                return True
        elif tok in parts:
            return True
    return False


def _looks_high_entropy_or_pii(values: Sequence[str]) -> bool:
    for text in values[:200]:
        if _EMAIL_RE.search(text) or _VN_PHONE_RE.search(text):
            return True
        if _MST_BRANCH_RE.search(text) or _DIGITS_10_RE.search(text) or _DIGITS_12_RE.search(text):
            return True
        if _CODE_SHAPE_RE.fullmatch(text.strip()):
            return True
    return False


def classify_column(
    name: str,
    values: Sequence[object],
    *,
    declared_sensitive: Collection[str] = (),
    k: int = 5,
) -> tuple[ColumnKind, bool]:
    """Fail-closed column classifier returning `(column_kind, is_sensitive)`."""
    del k  # k-anonymity applies after classification to non-sensitive categorical columns.
    norm_name = normalize_text(name)
    declared_norm = {normalize_text(item) for item in declared_sensitive}
    is_declared = norm_name in declared_norm or normalize(name) in {
        normalize(item) for item in declared_sensitive
    }
    name_is_sensitive = _matches_any_token(norm_name, _SENSITIVE_NAME_TOKENS)
    name_is_numeric_id = _matches_any_token(norm_name, _NUMERIC_ID_NAME_TOKENS)
    name_is_amount = _matches_any_token(norm_name, _AMOUNT_NAME_TOKENS)
    name_is_date = _matches_any_token(norm_name, _DATE_NAME_TOKENS)

    non_null = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_null:
        if is_declared or name_is_sensitive:
            return ("numeric_id", True) if name_is_numeric_id else ("string", True)
        if name_is_amount:
            return ("amount", False)
        if name_is_date:
            return ("date", False)
        return ("unknown", False)

    if all(isinstance(v, bool) for v in non_null):
        return ("boolean", bool(is_declared))

    if name_is_date:
        return ("date", bool(is_declared))

    dec_vals = [to_decimal_safe(v) for v in non_null if not isinstance(v, bool)]
    if dec_vals and all(d is not None for d in dec_vals):
        non_none = [d for d in dec_vals if d is not None]
        if is_declared or name_is_numeric_id:
            return ("numeric_id", True)
        has_long_int = any(
            d == d.to_integral_value() and len(str(abs(int(d)))) >= 10 for d in non_none
        )
        if name_is_amount:
            return ("amount", False)
        if has_long_int and not name_is_amount:
            return ("numeric_id", True)
        return ("numeric", False)

    str_vals = [normalize(v) for v in non_null]
    if is_declared or name_is_sensitive or _looks_high_entropy_or_pii(str_vals):
        return ("string", True)

    distinct = set(str_vals)
    total_words = sum(len(s.split()) for s in str_vals)
    avg_words_ge_limit = total_words > len(str_vals) * _FREE_TEXT_MAX_AVG_WORDS
    has_long_text = any(len(s) > 40 for s in str_vals)
    if (
        len(distinct) <= _LOW_CARDINALITY_MAX_DISTINCT
        and not avg_words_ge_limit
        and not has_long_text
    ):
        return ("categorical", False)

    # Fail-closed default for string columns.
    return ("string", True)


def build_structural_allowlist() -> frozenset[str]:
    """Return normalized allowlist built from `recon/profiles.py` synonyms + structural names."""
    allowed: set[str] = set()
    for field_name, spec in DEFAULT_FIELD_CATALOG.items():
        allowed.add(normalize_text(field_name))
        allowed.add(normalize(field_name))
        for syn in spec.synonyms:
            allowed.add(normalize_text(syn))
            allowed.add(normalize(syn))
    for name in _EXPLICIT_STRUCTURAL_NAMES:
        allowed.add(normalize_text(name))
        allowed.add(normalize(name))
    return frozenset(item for item in allowed if item)


STRUCTURAL_ALLOWLIST: frozenset[str] = build_structural_allowlist()


def is_allowlisted_name(name: str, kind: Literal["sheet", "table", "column"]) -> bool:
    """Return True if a sheet, table, or column name belongs to the explicit allowlist."""
    if kind == "sheet" and _SHEET_DEFAULT_RE.fullmatch(name.strip()):
        return True
    norm_txt = normalize_text(name)
    norm_raw = normalize(name)
    return norm_txt in STRUCTURAL_ALLOWLIST or norm_raw in STRUCTURAL_ALLOWLIST


def _validate_excel_sheet_name(name: str) -> str:
    if not name or len(name) > 31:
        raise ValueError(f"Invalid Excel sheet alias length: {len(name)}")
    if any(ch in _EXCEL_FORBIDDEN_SHEET_CHARS for ch in name):
        raise ValueError(f"Invalid Excel sheet alias characters in {name!r}")
    return name


def alias_name(
    name: str,
    index: int,
    kind: Literal["sheet", "table", "column"],
    *,
    alias_columns: bool = False,
) -> str:
    """Keep name iff allowlisted and `alias_columns` is False; else emit deterministic alias."""
    if not alias_columns and is_allowlisted_name(name, kind):
        if kind == "sheet":
            return _validate_excel_sheet_name(name)
        return name
    prefix = _ALIAS_PREFIX[kind]
    candidate = f"{prefix}_{index:02d}"
    return _validate_excel_sheet_name(candidate)


def apply_k_anonymity(counts: Mapping[str, int], k: int = 5) -> dict[str, int]:
    """Collapse categories with count < `k` into `__OTHER__` with deterministic sorted keys."""
    if k < 1:
        raise ValueError("k must be >= 1")
    kept: dict[str, int] = {}
    other_total = 0
    for key in sorted(counts):
        val = int(counts[key])
        if val <= 0:
            continue
        if val < k:
            other_total += val
        else:
            kept[key] = val
    if other_total > 0:
        kept["__OTHER__"] = kept.get("__OTHER__", 0) + other_total
    return dict(sorted(kept.items()))


def _bin_index(value: Decimal, edges: tuple[int, ...]) -> int:
    for idx in range(len(edges) - 1):
        if value < Decimal(edges[idx + 1]):
            return idx
    return len(edges) - 2


def amount_bucket_label(value: Decimal) -> str:
    """Return a deterministic fixed-bin label string for triple re-identification checks."""
    idx = _bin_index(value, FIXED_AMOUNT_BIN_EDGES)
    return f"bin_{idx:02d}"


def round_percentile_amount(value: Decimal) -> int:
    """Round `p1`/`p99` to multiple of `10**6` if `|v| >= 10**9`, else multiple of `10**3`."""
    step = _MILLION_DEC if abs(value) >= Decimal(_BILLION_INT) else _THOUSAND_DEC
    with shadow_decimal_context():
        quotient = decimal_div(value, step).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        return int(quotient * step)


def laplace_noise_decimal(rng: Rng, eps_col: Decimal) -> Decimal:
    """Sample Laplace(0, 1/eps_col) using `localcontext(prec=28, ROUND_HALF_EVEN)`."""
    if eps_col <= _ZERO:
        raise ValueError("eps_col must be > 0")
    with shadow_decimal_context():
        u = rng.uniform_open_decimal()
        u_c = u - _HALF
        if u_c == _ZERO:
            return _ZERO
        sign = _ONE if u_c > _ZERO else -_ONE
        scale = decimal_div(_ONE, eps_col)
        inner = _ONE - _TWO * abs(u_c)
        return -scale * sign * inner.ln()


def apply_dp_histogram(
    counts: Sequence[int],
    *,
    eps_col: Decimal,
    rng: Rng,
) -> tuple[int, ...]:
    """Add Laplace noise per bin, clamp >= 0, round to int, uniform fallback if sum == 0."""
    noisy: list[int] = []
    with shadow_decimal_context():
        for raw_count in counts:
            val = Decimal(raw_count) + laplace_noise_decimal(rng, eps_col)
            clamped = val if val > _ZERO else _ZERO
            rounded = int(clamped.quantize(Decimal("1"), rounding=ROUND_HALF_EVEN))
            noisy.append(max(0, rounded))
    if sum(noisy) == 0:
        return tuple(1 for _ in counts)
    return tuple(noisy)


def _quantile_from_histogram(
    edges: tuple[int, ...],
    counts: Sequence[int],
    quantile_pct: int,
) -> int:
    total = sum(counts)
    if total <= 0:
        return 0
    # Compute target rank strictly with integer math: ceil(quantile_pct * total / 100)
    target = (quantile_pct * total + 99) // 100
    cumulative = 0
    for idx, cnt in enumerate(counts):
        cumulative += cnt
        if cumulative >= target:
            low = Decimal(edges[idx])
            high = Decimal(edges[idx + 1])
            with shadow_decimal_context():
                return int(decimal_div(low + high, _TWO))
    return edges[-1]


def compute_amount_stats(
    values: Sequence[Decimal],
    *,
    dp_epsilon_col: Decimal | None = None,
    rng: Rng | None = None,
) -> AmountStats:
    """Compute privacy-safe `AmountStats` on fixed VND bin edges with optional DP noise."""
    num_bins = len(FIXED_AMOUNT_BIN_EDGES) - 1
    counts = [0] * num_bins
    round_1k = 0
    zeros = 0
    negatives = 0
    for val in values:
        counts[_bin_index(val, FIXED_AMOUNT_BIN_EDGES)] += 1
        if val == _ZERO:
            zeros += 1
        if val < _ZERO:
            negatives += 1
        if val == val.to_integral_value() and int(val) % 1000 == 0:
            round_1k += 1

    if dp_epsilon_col is not None:
        if rng is None:
            raise ValueError("rng is required when dp_epsilon_col is provided")
        final_counts = apply_dp_histogram(counts, eps_col=dp_epsilon_col, rng=rng)
        raw_p1 = Decimal(_quantile_from_histogram(FIXED_AMOUNT_BIN_EDGES, final_counts, 1))
        raw_p99 = Decimal(_quantile_from_histogram(FIXED_AMOUNT_BIN_EDGES, final_counts, 99))
    else:
        final_counts = tuple(counts)
        if values:
            sorted_vals = sorted(values)
            n = len(sorted_vals)
            raw_p1 = sorted_vals[((n - 1) * 1) // 100]
            raw_p99 = sorted_vals[((n - 1) * 99) // 100]
        else:
            raw_p1 = _ZERO
            raw_p99 = _ZERO

    total_n = len(values)
    if total_n == 0:
        r_1k = _ZERO
        r_zero = _ZERO
        r_neg = _ZERO
    else:
        denom = Decimal(total_n)
        r_1k = decimal_div(Decimal(round_1k), denom)
        r_zero = decimal_div(Decimal(zeros), denom)
        r_neg = decimal_div(Decimal(negatives), denom)

    return AmountStats(
        p1=round_percentile_amount(raw_p1),
        p99=round_percentile_amount(raw_p99),
        bin_edges=FIXED_AMOUNT_BIN_EDGES,
        bin_counts=final_counts,
        round_thousand_rate=r_1k,
        zero_rate=r_zero,
        negative_rate=r_neg,
    )


def _is_digest_key(key: str) -> bool:
    return key == "profile_sha256" or key.endswith("_sha256")


def _check_string_for_leak(
    text: str,
    path: str,
    *,
    short_sensitive: frozenset[str],
    long_sensitive: tuple[str, ...],
    is_key: bool,
) -> list[str]:
    if not text or _HEX_64_RE.fullmatch(text):
        return []
    violations: list[str] = []
    label = "key" if is_key else "value"
    if _EMAIL_RE.search(text):
        violations.append(f"PL001_EMAIL_IN_PROFILE:{path}:{label}")
    if _VN_PHONE_RE.search(text):
        violations.append(f"PL002_PHONE_IN_PROFILE:{path}:{label}")
    if _MST_BRANCH_RE.search(text):
        violations.append(f"PL003_TAX_ID_BRANCH_IN_PROFILE:{path}:{label}")
    if _DIGITS_13_RE.search(text):
        violations.append(f"PL004_DIGITS13_IN_PROFILE:{path}:{label}")
    if _DIGITS_12_RE.search(text):
        violations.append(f"PL005_DIGITS12_IN_PROFILE:{path}:{label}")
    if _DIGITS_10_RE.search(text):
        violations.append(f"PL006_DIGITS10_IN_PROFILE:{path}:{label}")
    if _ABS_DATE_ISO_RE.search(text) or _ABS_DATE_DMY_RE.search(text):
        violations.append(f"PL007_ABSOLUTE_DATE_IN_PROFILE:{path}:{label}")

    norm_leaf = normalize(text)
    if norm_leaf in short_sensitive:
        violations.append(f"PL008_SENSITIVE_EXACT_MATCH:{path}:{label}")
    elif any(sub in norm_leaf for sub in long_sensitive):
        violations.append(f"PL009_SENSITIVE_SUBSTRING_MATCH:{path}:{label}")
    return violations


def _is_amount_stats_path(path: str) -> bool:
    return (
        path.endswith(".amount_stats.p1")
        or path.endswith(".amount_stats.p99")
        or ".amount_stats.bin_edges[" in path
    )


def _walk_profile(
    obj: Any,
    path: str,
    *,
    short_sensitive: frozenset[str],
    long_sensitive: tuple[str, ...],
    is_amount_column: bool,
    violations: list[str],
) -> None:
    if isinstance(obj, dict):
        col_ctx = is_amount_column
        if "column_kind" in obj and "is_sensitive" in obj:
            col_ctx = obj.get("column_kind") == "amount" and obj.get("is_sensitive") is False
        elif path.endswith("xml_structure"):
            col_ctx = True
        for key in sorted(obj):
            val = obj[key]
            child_path = f"{path}.{key}" if path else str(key)
            if isinstance(key, str) and _is_digest_key(key):
                continue
            if isinstance(key, str):
                violations.extend(
                    _check_string_for_leak(
                        key,
                        child_path,
                        short_sensitive=short_sensitive,
                        long_sensitive=long_sensitive,
                        is_key=True,
                    )
                )
            _walk_profile(
                val,
                child_path,
                short_sensitive=short_sensitive,
                long_sensitive=long_sensitive,
                is_amount_column=col_ctx,
                violations=violations,
            )
        return

    if isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _walk_profile(
                item,
                f"{path}[{idx}]",
                short_sensitive=short_sensitive,
                long_sensitive=long_sensitive,
                is_amount_column=is_amount_column,
                violations=violations,
            )
        return

    if isinstance(obj, str):
        violations.extend(
            _check_string_for_leak(
                obj,
                path,
                short_sensitive=short_sensitive,
                long_sensitive=long_sensitive,
                is_key=False,
            )
        )
        return

    if isinstance(obj, int) and not isinstance(obj, bool) and abs(obj) >= _BILLION_INT:
        if ".amount_stats.bin_edges[" in path and obj in _FIXED_BIN_EDGE_SET:
            return
        if is_amount_column and _is_amount_stats_path(path):
            return
        violations.append(f"PL010_LONG_INT_IN_PROFILE:{path}")


def scan_profile_for_leaks(
    profile: ShadowProfile | Mapping[str, Any],
    real: RealReference | None = None,
) -> None:
    """Scan serialized profile payload for PII, absolute dates, and raw sensitive values."""
    payload: Mapping[str, Any] = (
        profile.model_dump(mode="json") if isinstance(profile, ShadowProfile) else profile
    )

    short_sens: set[str] = set()
    long_sens: list[str] = []
    if real is not None:
        for item in sorted(real.sensitive_values):
            norm = normalize(item)
            if not norm:
                continue
            if len(norm) < 8:
                short_sens.add(norm)
            else:
                long_sens.append(norm)

    violations: list[str] = []
    _walk_profile(
        dict(payload),
        "",
        short_sensitive=frozenset(short_sens),
        long_sensitive=tuple(long_sens),
        is_amount_column=False,
        violations=violations,
    )
    if violations:
        summary = ", ".join(sorted(set(violations))[:10])
        raise ProfileLeakError(f"Pre-write profile leak scanner blocked write: {summary}")


def write_profile_json(
    profile: ShadowProfile,
    out_path: Path,
    *,
    real: RealReference | None = None,
) -> str:
    """Scan `profile` for leaks, then write canonical UTF-8 NFC JSON without leaving bad files."""
    payload = profile.model_dump(mode="json")
    scan_profile_for_leaks(payload, real=real)
    text = unicodedata.normalize(
        "NFC",
        json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8", newline="\n")
    return text
