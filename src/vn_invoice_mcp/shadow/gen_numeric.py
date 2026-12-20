"""Deterministic Decimal-only numeric and relative-date generators for shadow data."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from vn_invoice_mcp.shadow.models import AmountStats, RelativeDateStats
from vn_invoice_mcp.shadow.privacy import decimal_div, shadow_decimal_context
from vn_invoice_mcp.shadow.rng import Rng

DEFAULT_REFERENCE_DATE = date(2026, 12, 31)

_MIN_SYNTH_DATE = date(2020, 1, 1)
_ZERO = Decimal("0")
_ONE = Decimal("1")
_THOUSAND = Decimal("1000")


def _should_hit(rng: Rng, rate: Decimal) -> bool:
    if rate <= _ZERO:
        return False
    if rate >= _ONE:
        return True
    return rng.uniform_open_decimal() <= rate


def choose_synthetic_anchor(
    stats: RelativeDateStats,
    *,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    rng: Rng | None = None,
) -> date:
    """Pick an anchor date preserving `anchor_weekday` and fitting `max_offset <= reference_date`.

    Never reads system clock (`date.today()`). Does not clamp generated dates.
    """
    max_off = max(0, stats.max_offset_days)
    latest_anchor = reference_date - timedelta(days=max_off)
    delta_wd = (latest_anchor.weekday() - stats.anchor_weekday) % 7
    anchor = latest_anchor - timedelta(days=delta_wd)
    if rng is not None:
        max_back_weeks = max(0, (anchor - _MIN_SYNTH_DATE).days // 7)
        shift_weeks = rng.randint(0, min(3, max_back_weeks))
        anchor = anchor - timedelta(days=shift_weeks * 7)
    return anchor


def sample_relative_date(
    stats: RelativeDateStats,
    anchor_synth: date,
    rng: Rng,
) -> tuple[date, str]:
    """Sample `(issue_date, signing_time_iso)` preserving relative offsets and tz-shift rate."""
    min_off = stats.min_offset_days
    max_off = max(min_off, stats.max_offset_days)
    edges = stats.offset_bin_edges
    counts = stats.offset_bin_counts

    offset_days: int
    if len(edges) >= 2 and len(counts) == len(edges) - 1 and sum(counts) > 0:
        idx = rng.weighted_choice(list(range(len(counts))), list(counts))
        low = max(min_off, edges[idx])
        high = min(max_off, max(edges[idx], edges[idx + 1] - 1))
        offset_days = rng.randint(low, high) if low <= high else rng.randint(min_off, max_off)
    else:
        offset_days = rng.randint(min_off, max_off)

    sampled_date = anchor_synth + timedelta(days=offset_days)

    if _should_hit(rng, stats.tz_shift_rate):
        tz_label = "23:30:00+00:00" if rng.randint(0, 1) == 0 else "00:30:00+07:00"
    else:
        hour = rng.randint(8, 17)
        minute = rng.randint(0, 59)
        tz_label = f"{hour:02d}:{minute:02d}:00+07:00"

    return sampled_date, f"{sampled_date.isoformat()}T{tz_label}"


def sample_amount(stats: AmountStats, rng: Rng) -> Decimal:
    """Sample a `Decimal` monetary amount from `AmountStats` (zero binary real arithmetic)."""
    if _should_hit(rng, stats.zero_rate):
        return _ZERO

    edges = stats.bin_edges
    counts = stats.bin_counts
    if len(edges) >= 2 and len(counts) == len(edges) - 1 and sum(counts) > 0:
        idx = rng.weighted_choice(list(range(len(counts))), list(counts))
        low = edges[idx]
        high = max(low, edges[idx + 1] - 1)
    else:
        low = min(stats.p1, stats.p99)
        high = max(stats.p1, stats.p99)

    raw_int = rng.randint(low, high)
    value = Decimal(raw_int)

    if _should_hit(rng, stats.negative_rate):
        value = -abs(value) if value != _ZERO else -_THOUSAND

    if _should_hit(rng, stats.round_thousand_rate):
        with shadow_decimal_context():
            q = decimal_div(value, _THOUSAND).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
            value = q * _THOUSAND

    return value
