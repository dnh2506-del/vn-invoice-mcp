"""Deterministic synthetic text, identity, blocklist, and regeneration-loop helpers.

All names, addresses, and descriptions draw strictly from static `shadow.vocab` tokens.
All numeric/ID generators use `core.ids` and reserved synthetic prefixes so output passes
`scripts/check_sensitive_data.py` and never collides with real tax/personal identifiers.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

from rapidfuzz import fuzz, process

from vn_invoice_mcp.core.ids import compute_mst_check_digit, make_synthetic_mst
from vn_invoice_mcp.core.text import fold_diacritics, normalize_unicode
from vn_invoice_mcp.shadow.manifest import LEAK_REPORT_FILENAME, sha256_bytes, write_shadow_manifest
from vn_invoice_mcp.shadow.models import CharClassProfile, LeakIssue, LeakReport, RegenCandidate
from vn_invoice_mcp.shadow.privacy import (
    SYNTHETIC_MST_PREFIX,
    RealReference,
    normalize,
)
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.verify import verify_leak
from vn_invoice_mcp.shadow.vocab import (
    PLACE_NAMES,
    VIETNAMESE_GIVEN_NAMES,
    VIETNAMESE_MIDDLE_NAMES,
    VIETNAMESE_SURNAMES,
    VIETNAMESE_SYLLABLES,
)

SYNTHETIC_CCCD_PREFIX = "990"
SYNTHETIC_EMAIL_DOMAIN = "example.invalid"
SYNTHETIC_PHONE_PREFIX = "0990"
SYNTHETIC_BANK_ACCOUNT_PREFIX = "9900"

_UPPER_ASCII = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_DIGITS = "0123456789"
_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")

_LEGAL_FORMS_FULL: dict[str, tuple[str, str]] = {
    "TNHH": ("Công ty TNHH", "Cty TNHH"),
    "TNHH_MTV": ("Công ty TNHH MTV", "Cty TNHH MTV"),
    "CP": ("Công ty Cổ phần", "Cty CP"),
    "DNTN": ("Doanh nghiệp tư nhân", "DNTN"),
}
_SECTORS: tuple[tuple[str, ...], ...] = (
    ("Thương mại", "Dịch vụ"),
    ("Công nghệ", "Phần mềm"),
    ("Vận tải", "Hàng không"),
    ("Du lịch", "Quốc tế"),
    ("Xây dựng", "Đầu tư"),
    ("Sản xuất", "Thiết bị"),
    ("Tư vấn", "Phát triển"),
    ("Thực phẩm", "Xuất nhập khẩu"),
    ("Dược phẩm", "Y tế"),
    ("Giáo dục", "Cơ khí"),
    ("Nông nghiệp", "Vật liệu"),
    ("Điện tử", "Viễn thông"),
    ("Logistics", "Trading"),
    ("Solutions", "Technology"),
    ("Services", "Travel"),
    ("Bảo trì", "Hệ thống"),
)
_SERVICE_DESCRIPTIONS: tuple[str, ...] = (
    "Dịch vụ tư vấn phần mềm",
    "Phí bảo trì hệ thống",
    "Vé máy bay khứ hồi nội địa",
    "Phí quản lý hành khách",
    "Dịch vụ vận tải hàng hóa",
    "Hỗ trợ kỹ thuật hệ thống",
    "Dịch vụ du lịch nội địa",
    "Cung cấp thiết bị công nghệ",
)
_STREET_TYPES: tuple[str, ...] = ("Đường", "Phố", "Đại lộ")
_DEFAULT_LEGAL_WEIGHTS: tuple[tuple[str, int], ...] = (
    ("TNHH", 45),
    ("CP", 35),
    ("DNTN", 10),
    ("TNHH_MTV", 10),
)


def _should_hit(rng: Rng, rate: Decimal) -> bool:
    if rate <= _ZERO:
        return False
    if rate >= _ONE:
        return True
    return rng.uniform_open_decimal() <= rate


def generate_synthetic_mst(rng: Rng, *, branch: bool = False) -> str:
    """Generate a checksum-valid synthetic 10-digit (or 13-digit `10-3`) MST prefixed `99`."""
    digits = "".join(str(rng.randint(0, 9)) for _ in range(7))
    branch_code = f"{rng.randint(1, 999):03d}" if branch else None
    return make_synthetic_mst(digits, prefix=SYNTHETIC_MST_PREFIX, branch=branch_code)


def generate_synthetic_cccd(rng: Rng) -> str:
    """Generate a 12-digit synthetic CCCD outside real province range `001..096`."""
    tail = "".join(str(rng.randint(0, 9)) for _ in range(9))
    return f"{SYNTHETIC_CCCD_PREFIX}{tail}"


def generate_synthetic_email(rng: Rng, index: int) -> str:
    """Generate an RFC 2606 non-routable synthetic email (`@example.invalid`)."""
    suffix = rng.randint(100, 999)
    return f"synth{index:05d}_{suffix}@{SYNTHETIC_EMAIL_DOMAIN}"


def generate_synthetic_phone(rng: Rng) -> str:
    """Generate a 10-digit synthetic phone guaranteed NOT to pass real MST mod-11 check."""
    body = "".join(str(rng.randint(0, 9)) for _ in range(6))
    candidate = f"{SYNTHETIC_PHONE_PREFIX}{body}"
    check = compute_mst_check_digit(candidate[:9])
    if check is not None and int(candidate[9]) == check:
        alt_last = (int(candidate[9]) + 1) % 10
        candidate = f"{candidate[:9]}{alt_last}"
    return candidate


def generate_synthetic_bank_account(rng: Rng) -> str:
    """Generate a 14-digit synthetic bank account (`9900` + 10 digits)."""
    tail = "".join(str(rng.randint(0, 9)) for _ in range(10))
    return f"{SYNTHETIC_BANK_ACCOUNT_PREFIX}{tail}"


def generate_code_from_pattern(pattern: str, rng: Rng) -> str:
    """Generate a synthetic code following a shape mask (`A` -> letter, `9` -> digit)."""
    out: list[str] = []
    for ch in pattern:
        if ch == "A":
            out.append(rng.choice(_UPPER_ASCII))
        elif ch == "9":
            out.append(rng.choice(_DIGITS))
        else:
            out.append(ch)
    return "".join(out)


def _apply_text_style(
    text: str,
    rng: Rng,
    *,
    unaccented_rate: Decimal,
    upper_rate: Decimal,
) -> str:
    result = normalize_unicode(text)
    if _should_hit(rng, unaccented_rate):
        result = fold_diacritics(result)
    if _should_hit(rng, upper_rate):
        result = result.upper()
    return result


def generate_person_name(
    rng: Rng,
    *,
    unaccented_rate: Decimal = _ZERO,
    upper_rate: Decimal = _ZERO,
) -> str:
    """Generate a Vietnamese person name composed solely from static `VOCAB` lists."""
    surname = rng.choice(VIETNAMESE_SURNAMES)
    middle = rng.choice(VIETNAMESE_MIDDLE_NAMES)
    given = rng.choice(VIETNAMESE_GIVEN_NAMES)
    return _apply_text_style(
        f"{surname} {middle} {given}",
        rng,
        unaccented_rate=unaccented_rate,
        upper_rate=upper_rate,
    )


def generate_company_name(
    rng: Rng,
    *,
    legal_weights: Sequence[tuple[str, int]] = _DEFAULT_LEGAL_WEIGHTS,
    abbr_cty_rate: Decimal = Decimal("0.15"),
    unaccented_rate: Decimal = Decimal("0.10"),
    upper_rate: Decimal = Decimal("0.20"),
) -> str:
    """Generate a Vietnamese company name keeping legal-form, abbreviation, and casing rates."""
    forms = [item[0] for item in legal_weights]
    weights = [item[1] for item in legal_weights]
    legal_key = rng.weighted_choice(forms, weights)
    full_prefix, abbr_prefix = _LEGAL_FORMS_FULL[legal_key]
    prefix = abbr_prefix if _should_hit(rng, abbr_cty_rate) else full_prefix
    sector = " ".join(rng.choice(_SECTORS))
    s1 = rng.choice(VIETNAMESE_SYLLABLES)
    s2 = rng.choice(VIETNAMESE_SYLLABLES)
    extra = rng.choice(PLACE_NAMES) if rng.randint(0, 1) == 0 else rng.choice(VIETNAMESE_SYLLABLES)
    return _apply_text_style(
        f"{prefix} {sector} {s1} {s2} {extra}",
        rng,
        unaccented_rate=unaccented_rate,
        upper_rate=upper_rate,
    )


def generate_address(rng: Rng) -> str:
    """Generate a synthetic Vietnamese street address using static `VOCAB` terms."""
    house_no = rng.randint(1, 299)
    street_type = rng.choice(_STREET_TYPES)
    s1 = rng.choice(VIETNAMESE_SYLLABLES)
    s2 = rng.choice(VIETNAMESE_SYLLABLES)
    place = rng.choice(PLACE_NAMES)
    return normalize_unicode(f"Số {house_no} {street_type} {s1} {s2}, {place}")


def generate_description(rng: Rng) -> str:
    """Generate a synthetic line-item description using static `VOCAB` terms."""
    return normalize_unicode(rng.choice(_SERVICE_DESCRIPTIONS))


def apply_unicode_edge_cases(
    text: str,
    rng: Rng,
    char_classes: CharClassProfile | None,
) -> str:
    """Preserve NFD, zero-width, and mojibake edge-case rates from `CharClassProfile`."""
    if not text or char_classes is None:
        return text
    result = text
    if _should_hit(rng, char_classes.zero_width_rate):
        result = f"{result}\u200b"
    if _should_hit(rng, char_classes.mojibake_rate):
        result = f"{result} Ã©"
    if _should_hit(rng, char_classes.nfd_rate):
        result = unicodedata.normalize("NFD", result)
    return result


class NameBlocklist:
    """In-memory-only fuzzy blocklist preventing generated names from nearing real names."""

    __slots__ = ("_targets",)

    def __init__(self, real_names: Sequence[str] = ()) -> None:
        unique_sorted = sorted({norm for name in real_names if (norm := normalize(name))})
        self._targets: tuple[str, ...] = tuple(unique_sorted)

    def __repr__(self) -> str:
        return f"NameBlocklist(count={len(self._targets)})"

    def is_blocked(self, candidate: str, *, threshold: int = 85) -> bool:
        """Return True iff `candidate` has `rapidfuzz` ratio >= `threshold` to any real name."""
        if not self._targets:
            return False
        norm_cand = normalize(candidate)
        if not norm_cand:
            return False
        match = process.extractOne(
            norm_cand,
            self._targets,
            scorer=fuzz.ratio,
            score_cutoff=int(threshold),
        )
        if match is None:
            return False
        return Decimal(str(match[1])) >= Decimal(int(threshold))


def generate_non_colliding_name(
    gen_fn: Callable[[Rng], str],
    rng: Rng,
    blocklist: NameBlocklist,
    *,
    threshold: int = 85,
    max_attempts: int = 30,
) -> str:
    """Retry `gen_fn` until name clears `blocklist`, raising `RuntimeError` if exhausted."""
    for _ in range(max_attempts):
        candidate = gen_fn(rng)
        if not blocklist.is_blocked(candidate, threshold=threshold):
            return candidate
    raise RuntimeError(f"Unable to generate non-colliding name after {max_attempts} attempts")


def _canonical_json(payload: dict[str, object]) -> str:
    return unicodedata.normalize(
        "NFC",
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
    )


def run_regen_loop(
    shadow_dir: Path,
    *,
    real: RealReference,
    seed: int,
    profile_sha256: str,
    row_counts: Mapping[str, int],
    regen_callback: Callable[[Sequence[RegenCandidate], Rng], None],
    k: int = 5,
    max_rounds: int = 20,
) -> LeakReport:
    """Verify leak, regenerate `regen_candidates`, rewrite manifest, and re-verify (<= max_rounds).

    Guarantees `leak_report.json` is written AFTER the final `shadow.manifest.json` so
    `report.manifest_sha256` always matches the current manifest on disk.
    """
    if max_rounds < 1:
        raise ValueError("max_rounds must be >= 1")

    root_rng = Rng(seed)
    write_shadow_manifest(
        shadow_dir,
        seed=seed,
        profile_sha256=profile_sha256,
        row_counts=row_counts,
    )
    report = verify_leak(shadow_dir, real, k=k)

    for round_no in range(1, max_rounds + 1):
        if not report.regen_candidates:
            return report
        regen_callback(report.regen_candidates, root_rng.fork(f"regen-{round_no}"))
        write_shadow_manifest(
            shadow_dir,
            seed=seed,
            profile_sha256=profile_sha256,
            row_counts=row_counts,
        )
        report = verify_leak(shadow_dir, real, k=k)

    if report.regen_candidates:
        limit_issue = LeakIssue(
            code="LK009_REGEN_LIMIT_EXCEEDED",
            severity="ERROR",
            table_or_file="shadow",
            detail=f"Regeneration candidates remained after {max_rounds} rounds",
        )
        failed = report.model_copy(
            update={
                "passed": False,
                "failures": (*report.failures, limit_issue),
            }
        )
        unsigned = failed.model_dump(mode="json")
        unsigned.pop("report_sha256", None)
        report_sha = sha256_bytes(_canonical_json(unsigned).encode("utf-8"))
        final_report = failed.model_copy(update={"report_sha256": report_sha})
        (shadow_dir / LEAK_REPORT_FILENAME).write_text(
            _canonical_json(final_report.model_dump(mode="json")),
            encoding="utf-8",
            newline="\n",
        )
        return final_report

    return report
