"""Reconciliation difference explainer, missing-company grouping, and bounded MITM (§7.9).

Invariants:
- ZERO Python ``float`` literals, names, or annotations (uses ``time.perf_counter_ns`` int clock).
- Strict effective-VND accounting: foreign-currency rows lacking a positive ``fx_rate`` are
  isolated in ``unconverted_fx`` by currency code and never summed into VND totals.
- Replaced/cancelled invoices (``R-RED-REPLACED-OR-CANCELLED``) are excluded from totals and
  every decomposition bucket.
- Anti double-counting: rows belonging to an active two-sided ``group_matches`` cluster are
  accounted solely at ``group_deltas`` and excluded from all row-level buckets.
- Meet-in-the-Middle supports signed/negative amounts (downward adjustments), filters zero-amount
  items first, uses safe ``max(0, -int(d.normalize().as_tuple().exponent))`` scaling, enforces hard
  caps (``max_items=34``, ``max_half_states=150_000``, injectable ``clock_ns`` timeout), and always
  labels results ``is_suggestion_only=True``.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.core.money import money_context
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal
from vn_invoice_mcp.models.recon import MatchResult, ReasonCode, ReconResult, Row
from vn_invoice_mcp.recon.row_ids import (
    build_row_id_map,
    format_group_row_ids,
    get_group_member_refs,
    is_active_two_sided_group,
    resolve_match_ids,
    to_effective_vnd,
)

_ZERO = Decimal("0")
_DEFAULT_MAX_ITEMS = 34
_DEFAULT_MAX_HALF_STATES = 150_000
_DEFAULT_MAX_SUGGESTIONS = 5
_DEFAULT_TIMEOUT_MS = 2_000
_NS_PER_MS = 1_000_000


class DiffLineItem(BaseModel):
    """Single row-level or group-level contribution to the reconciliation difference."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    match_id: str
    row_id_a: str = ""
    row_id_b: str = ""
    a_ref: str | None = None
    b_ref: str | None = None
    company_key: str = "UNKNOWN"
    company_name: str = ""
    reason_code: str
    a_amount_vnd: OptionalStrictDecimal = None
    b_amount_vnd: OptionalStrictDecimal = None
    delta_vnd: StrictDecimal
    level: Literal["row", "group"] = "row"
    manual_override: bool = False


class UnconvertedFxEntry(BaseModel):
    """Row excluded from VND accounting because a positive FX rate is unavailable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    side: Literal["A", "B"]
    row_id: str
    ref: str
    currency: str
    amount: StrictDecimal
    reason: str = "missing_fx_rate"


class UnconvertedFxBucket(BaseModel):
    """Per-currency summary of rows lacking FX conversion into VND."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    currency: str
    count_a: int = 0
    sum_a: StrictDecimal = _ZERO
    count_b: int = 0
    sum_b: StrictDecimal = _ZERO
    entries: tuple[UnconvertedFxEntry, ...] = ()


class MissingCompanySummary(BaseModel):
    """Aggregated missing rows grouped deterministically by company and missing side."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    company_key: str
    company_name: str
    tax_code_root: str | None = None
    missing_side: Literal["missing_in_a", "missing_in_b"]
    row_count: int
    row_ids: tuple[str, ...]
    refs: tuple[str, ...]
    total_amount_vnd: StrictDecimal


class SubsetSuggestion(BaseModel):
    """Advisory subset-sum suggestion returned by bounded Meet-in-the-Middle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_ids: tuple[str, ...]
    refs: tuple[str, ...]
    signed_amounts_vnd: tuple[StrictDecimal, ...]
    sum_vnd: StrictDecimal
    subset_size: int
    is_suggestion_only: Literal[True] = True
    disclaimer_vi: str = "Gợi ý, không phải kết luận"
    disclaimer_en: str = "Suggestion only, not a conclusion"


class MitmResult(BaseModel):
    """Outcome of bounded Meet-in-the-Middle subset search."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_vnd: StrictDecimal = _ZERO
    candidate_count: int = 0
    suggestions: tuple[SubsetSuggestion, ...] = ()
    truncated: bool = False
    truncated_reason: Literal["max_items", "max_half_states", "timeout"] | None = None


class DiffExplanation(BaseModel):
    """Closed-form accounting explanation of `total_a - total_b` in effective VND."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_a: StrictDecimal = _ZERO
    total_b: StrictDecimal = _ZERO
    total_diff: StrictDecimal = _ZERO
    pair_deltas: tuple[DiffLineItem, ...] = ()
    pair_deltas_sum: StrictDecimal = _ZERO
    group_deltas: tuple[DiffLineItem, ...] = ()
    group_deltas_sum: StrictDecimal = _ZERO
    missing_in_b: tuple[DiffLineItem, ...] = ()
    missing_in_b_sum: StrictDecimal = _ZERO
    missing_in_a: tuple[DiffLineItem, ...] = ()
    missing_in_a_sum: StrictDecimal = _ZERO
    duplicate_in_a: tuple[DiffLineItem, ...] = ()
    duplicate_in_a_sum: StrictDecimal = _ZERO
    duplicate_in_b: tuple[DiffLineItem, ...] = ()
    duplicate_in_b_sum: StrictDecimal = _ZERO
    explained_diff: StrictDecimal = _ZERO
    unexplained_residual: StrictDecimal = _ZERO
    is_fully_explained: bool = True
    excluded_replaced_count: int = 0
    unconverted_fx: dict[str, UnconvertedFxBucket] = Field(default_factory=dict)
    missing_by_company: tuple[MissingCompanySummary, ...] = ()
    mitm: MitmResult = Field(default_factory=MitmResult)


def _decimal_scale_places(values: Sequence[Decimal]) -> int:
    """Compute max fractional decimal places safely across finite Decimals (handles +exponent)."""
    max_places = 0
    for val in values:
        if not val.is_finite():
            raise ValueError(f"Non-finite Decimal passed to MITM: {val}")
        if val == _ZERO:
            continue
        exp = val.normalize().as_tuple().exponent
        if isinstance(exp, int):
            places = max(0, -exp)
            if places > max_places:
                max_places = places
    return max_places


def _to_scaled_int(value: Decimal, scale: int) -> int:
    if not value.is_finite():
        raise ValueError(f"Non-finite Decimal passed to MITM: {value}")
    with money_context():
        scaled = value.scaleb(scale)
        return int(scaled)


def _enumerate_half(
    items: Sequence[tuple[str, str, Decimal, int]],
    *,
    max_half_states: int,
    deadline_ns: int | None,
    clock_ns: Callable[[], int],
    max_keep_per_sum: int,
) -> tuple[dict[int, list[tuple[int, int, tuple[str, ...]]]] | None, str | None]:
    """Iteratively enumerate subset sums for one half without positive-only pruning."""
    # Each entry: (sum_int, bitmask, ref_tuple)
    states: list[tuple[int, int, tuple[str, ...]]] = [(0, 0, ())]
    if len(states) > max_half_states:
        return None, "max_half_states"

    for bit_idx, (_rid, ref, _amt, amt_int) in enumerate(items):
        if deadline_ns is not None and clock_ns() >= deadline_ns:
            return None, "timeout"
        bit = 1 << bit_idx
        current_len = len(states)
        if current_len * 2 > max_half_states:
            return None, "max_half_states"
        new_states: list[tuple[int, int, tuple[str, ...]]] = []
        for s_val, mask, refs in states:
            if deadline_ns is not None and clock_ns() >= deadline_ns:
                return None, "timeout"
            new_states.append((s_val + amt_int, mask | bit, (*refs, ref)))
        states.extend(new_states)

    by_sum: dict[int, list[tuple[int, int, tuple[str, ...]]]] = defaultdict(list)
    for s_val, mask, refs in states:
        bucket = by_sum[s_val]
        bucket.append((len(refs), mask, refs))

    for s_val in by_sum:
        bucket = by_sum[s_val]
        if len(bucket) > max_keep_per_sum:
            bucket.sort(key=lambda item: (item[0], item[2]))
            by_sum[s_val] = bucket[:max_keep_per_sum]
        else:
            bucket.sort(key=lambda item: (item[0], item[2]))
    return by_sum, None


def find_subset_sum_mitm(
    candidates: Sequence[tuple[str, str, Decimal]],
    target: Decimal,
    *,
    max_suggestions: int = _DEFAULT_MAX_SUGGESTIONS,
    max_items: int = _DEFAULT_MAX_ITEMS,
    max_half_states: int = _DEFAULT_MAX_HALF_STATES,
    timeout_ms: int = _DEFAULT_TIMEOUT_MS,
    clock_ns: Callable[[], int] = time.perf_counter_ns,
) -> MitmResult:
    """Find up to `max_suggestions` non-empty subsets summing exactly to `target`.

    Each candidate is `(row_id, ref, signed_amount_vnd)`. Zero-amount items are filtered before
    running MITM. Supports negative amounts with zero positive-only pruning.
    """
    non_zero = [(rid, ref, amt) for rid, ref, amt in candidates if amt != _ZERO]
    non_zero.sort(key=lambda item: (item[1], item[0]))

    if target == _ZERO or not non_zero or max_suggestions <= 0:
        return MitmResult(target_vnd=target, candidate_count=len(non_zero))

    if len(non_zero) > max_items:
        return MitmResult(
            target_vnd=target,
            candidate_count=len(non_zero),
            truncated=True,
            truncated_reason="max_items",
        )

    scale = _decimal_scale_places([target, *(amt for _, _, amt in non_zero)])
    target_int = _to_scaled_int(target, scale)
    scaled_items = [(rid, ref, amt, _to_scaled_int(amt, scale)) for rid, ref, amt in non_zero]

    deadline_ns: int | None = None
    if timeout_ms >= 0:
        deadline_ns = clock_ns() + timeout_ms * _NS_PER_MS

    mid = len(scaled_items) // 2
    left_items = scaled_items[:mid]
    right_items = scaled_items[mid:]

    left_map, err_left = _enumerate_half(
        left_items,
        max_half_states=max_half_states,
        deadline_ns=deadline_ns,
        clock_ns=clock_ns,
        max_keep_per_sum=max_suggestions,
    )
    if err_left is not None or left_map is None:
        reason: Literal["max_items", "max_half_states", "timeout"] = (
            "timeout" if err_left == "timeout" else "max_half_states"
        )
        return MitmResult(
            target_vnd=target,
            candidate_count=len(non_zero),
            truncated=True,
            truncated_reason=reason,
        )

    right_map, err_right = _enumerate_half(
        right_items,
        max_half_states=max_half_states,
        deadline_ns=deadline_ns,
        clock_ns=clock_ns,
        max_keep_per_sum=max_suggestions,
    )
    if err_right is not None or right_map is None:
        reason_r: Literal["max_items", "max_half_states", "timeout"] = (
            "timeout" if err_right == "timeout" else "max_half_states"
        )
        return MitmResult(
            target_vnd=target,
            candidate_count=len(non_zero),
            truncated=True,
            truncated_reason=reason_r,
        )

    # Probe right sums against left sums; store deduplicated suggestions keyed by canonical refs.
    found_map: dict[tuple[str, ...], SubsetSuggestion] = {}
    for r_sum in sorted(right_map):
        if deadline_ns is not None and clock_ns() >= deadline_ns:
            ranked_partial = sorted(found_map.values(), key=lambda s: (s.subset_size, s.refs))[
                :max_suggestions
            ]
            return MitmResult(
                target_vnd=target,
                candidate_count=len(non_zero),
                suggestions=tuple(ranked_partial),
                truncated=True,
                truncated_reason="timeout",
            )
        needed = target_int - r_sum
        left_hits = left_map.get(needed)
        if not left_hits:
            continue
        for _r_len, r_mask, _r_refs in right_map[r_sum]:
            for _l_len, l_mask, _l_refs in left_hits:
                if l_mask == 0 and r_mask == 0:
                    continue
                picked: list[tuple[str, str, Decimal]] = []
                for idx in range(len(left_items)):
                    if l_mask & (1 << idx):
                        picked.append((left_items[idx][0], left_items[idx][1], left_items[idx][2]))
                for idx in range(len(right_items)):
                    if r_mask & (1 << idx):
                        picked.append(
                            (right_items[idx][0], right_items[idx][1], right_items[idx][2])
                        )
                picked.sort(key=lambda item: (item[1], item[0]))
                refs_key = tuple(item[1] for item in picked)
                if refs_key in found_map:
                    continue
                with money_context():
                    subset_sum = sum((item[2] for item in picked), _ZERO)
                found_map[refs_key] = SubsetSuggestion(
                    row_ids=tuple(item[0] for item in picked),
                    refs=refs_key,
                    signed_amounts_vnd=tuple(item[2] for item in picked),
                    sum_vnd=subset_sum,
                    subset_size=len(picked),
                )

    ranked = sorted(found_map.values(), key=lambda s: (s.subset_size, s.refs))[:max_suggestions]
    return MitmResult(
        target_vnd=target,
        candidate_count=len(non_zero),
        suggestions=tuple(ranked),
        truncated=False,
    )


def _company_identity(row: Row | None, fallback_name: str | None) -> tuple[str, str, str | None]:
    if row is not None:
        if row.tax_code_root and row.tax_code_root.strip():
            return (
                row.tax_code_root.strip(),
                (row.name or fallback_name or "").strip(),
                (row.tax_code_root.strip()),
            )
        if row.name_core and row.name_core.strip():
            return row.name_core.strip(), (row.name or fallback_name or "").strip(), None
        if row.name and row.name.strip():
            return row.name.strip(), row.name.strip(), None
    if fallback_name and fallback_name.strip():
        return fallback_name.strip(), fallback_name.strip(), None
    return "UNKNOWN", "", None


def _resolve_currency_fx(
    match: MatchResult,
    row: Row | None,
    side: Literal["a", "b"],
) -> tuple[Decimal | None, str, Decimal | None]:
    if row is not None:
        cur = (row.currency or "VND").strip().upper() or "VND"
        return row.amount, cur, row.fx_rate
    raw_amt = match.a_amount if side == "a" else match.b_amount
    raw_cur = (match.a_currency if side == "a" else match.b_currency) or match.currency or "VND"
    raw_fx = match.a_fx_rate if side == "a" else match.b_fx_rate
    return raw_amt, raw_cur.strip().upper() or "VND", raw_fx


def _record_unconverted(
    buckets: dict[str, list[UnconvertedFxEntry]],
    *,
    side: Literal["A", "B"],
    row_id: str,
    ref: str,
    currency: str,
    amount: Decimal,
    reason: str = "missing_fx_rate",
) -> None:
    cur = currency.strip().upper() or "UNKNOWN"
    buckets[cur].append(
        UnconvertedFxEntry(
            side=side,
            row_id=row_id,
            ref=ref,
            currency=cur,
            amount=amount,
            reason=reason,
        )
    )


def _group_missing_by_company(
    missing_in_b: Sequence[DiffLineItem],
    missing_in_a: Sequence[DiffLineItem],
    rows_a_by_ref: dict[str, Row],
    rows_b_by_ref: dict[str, Row],
) -> tuple[MissingCompanySummary, ...]:
    grouped: dict[tuple[str, Literal["missing_in_a", "missing_in_b"]], list[DiffLineItem]] = (
        defaultdict(list)
    )
    for item in missing_in_b:
        grouped[(item.company_key, "missing_in_b")].append(item)
    for item in missing_in_a:
        grouped[(item.company_key, "missing_in_a")].append(item)

    summaries: list[MissingCompanySummary] = []
    with money_context():
        for (company_key, side), items in grouped.items():
            ordered = sorted(items, key=lambda x: (x.a_ref or x.b_ref or "", x.match_id))
            total = sum((x.delta_vnd for x in ordered), _ZERO)
            sample = ordered[0]
            tax_root: str | None = None
            if side == "missing_in_b" and sample.a_ref:
                r = rows_a_by_ref.get(sample.a_ref)
                tax_root = r.tax_code_root if r else None
            elif side == "missing_in_a" and sample.b_ref:
                r = rows_b_by_ref.get(sample.b_ref)
                tax_root = r.tax_code_root if r else None
            row_ids = tuple(x.row_id_a if side == "missing_in_b" else x.row_id_b for x in ordered)
            refs = tuple(
                (x.a_ref or "") if side == "missing_in_b" else (x.b_ref or "") for x in ordered
            )
            summaries.append(
                MissingCompanySummary(
                    company_key=company_key,
                    company_name=sample.company_name,
                    tax_code_root=tax_root,
                    missing_side=side,
                    row_count=len(ordered),
                    row_ids=row_ids,
                    refs=refs,
                    total_amount_vnd=total,
                )
            )
    summaries.sort(
        key=lambda s: (
            -abs(s.total_amount_vnd),
            s.missing_side,
            s.company_key,
            s.company_name,
            s.row_ids,
        )
    )
    return tuple(summaries)


def explain_diff(
    result: ReconResult,
    *,
    declared_diff: Decimal | None = None,
    max_suggestions: int = _DEFAULT_MAX_SUGGESTIONS,
    max_items: int = _DEFAULT_MAX_ITEMS,
    max_half_states: int = _DEFAULT_MAX_HALF_STATES,
    timeout_ms: int = _DEFAULT_TIMEOUT_MS,
    clock_ns: Callable[[], int] = time.perf_counter_ns,
) -> DiffExplanation:
    """Decompose `total_a - total_b` in effective VND with zero double-counting and MITM hints."""
    id_map = build_row_id_map(result)
    row_mids, grp_mids = resolve_match_ids(result)
    rows_a_by_ref: dict[str, Row] = {r.ref: r for r in result.rows_a}
    rows_b_by_ref: dict[str, Row] = {r.ref: r for r in result.rows_b}

    fx_entries: dict[str, list[UnconvertedFxEntry]] = defaultdict(list)
    pair_deltas: list[DiffLineItem] = []
    group_deltas: list[DiffLineItem] = []
    missing_in_b: list[DiffLineItem] = []
    missing_in_a: list[DiffLineItem] = []
    duplicate_in_a: list[DiffLineItem] = []
    duplicate_in_b: list[DiffLineItem] = []
    mitm_candidates: list[tuple[str, str, Decimal]] = []

    covered_a: set[str] = set()
    covered_b: set[str] = set()
    excluded_replaced_count = 0

    total_a_acc = _ZERO
    total_b_acc = _ZERO
    pair_deltas_sum = _ZERO
    group_deltas_sum = _ZERO
    missing_in_b_sum = _ZERO
    missing_in_a_sum = _ZERO
    duplicate_in_a_sum = _ZERO
    duplicate_in_b_sum = _ZERO

    with money_context():
        # Step 1: Active two-sided group matches take precedence to prevent double-counting.
        for g_idx, g in enumerate(result.group_matches):
            if not is_active_two_sided_group(g, result.row_matches):
                continue
            gid_label = grp_mids[g_idx]
            members_a = get_group_member_refs(g, "a")
            members_b = get_group_member_refs(g, "b")
            covered_a.update(members_a)
            covered_b.update(members_b)

            conv_a = True
            sum_a = _ZERO
            if members_a and all(ref in rows_a_by_ref for ref in members_a):
                for ref in members_a:
                    ra = rows_a_by_ref[ref]
                    eff = to_effective_vnd(ra.amount, ra.currency, ra.fx_rate)
                    if ra.amount is not None and eff is None:
                        conv_a = False
                        _record_unconverted(
                            fx_entries,
                            side="A",
                            row_id=id_map.a_ref_to_id.get(ref, ref),
                            ref=ref,
                            currency=ra.currency,
                            amount=ra.amount,
                        )
                    elif eff is not None:
                        sum_a += eff
            else:
                eff_ga = to_effective_vnd(g.a_amount, g.a_currency or g.currency, g.a_fx_rate)
                if g.a_amount is not None and eff_ga is None:
                    conv_a = False
                    _record_unconverted(
                        fx_entries,
                        side="A",
                        row_id=format_group_row_ids(members_a, id_map.a_ref_to_id),
                        ref=g.a_ref or gid_label,
                        currency=g.a_currency or g.currency,
                        amount=g.a_amount,
                    )
                elif eff_ga is not None:
                    sum_a = eff_ga

            conv_b = True
            sum_b = _ZERO
            if members_b and all(ref in rows_b_by_ref for ref in members_b):
                for ref in members_b:
                    rb = rows_b_by_ref[ref]
                    eff_b = to_effective_vnd(rb.amount, rb.currency, rb.fx_rate)
                    if rb.amount is not None and eff_b is None:
                        conv_b = False
                        _record_unconverted(
                            fx_entries,
                            side="B",
                            row_id=id_map.b_ref_to_id.get(ref, ref),
                            ref=ref,
                            currency=rb.currency,
                            amount=rb.amount,
                        )
                    elif eff_b is not None:
                        sum_b += eff_b
            else:
                eff_gb = to_effective_vnd(g.b_amount, g.b_currency or g.currency, g.b_fx_rate)
                if g.b_amount is not None and eff_gb is None:
                    conv_b = False
                    _record_unconverted(
                        fx_entries,
                        side="B",
                        row_id=format_group_row_ids(members_b, id_map.b_ref_to_id),
                        ref=g.b_ref or gid_label,
                        currency=g.b_currency or g.currency,
                        amount=g.b_amount,
                    )
                elif eff_gb is not None:
                    sum_b = eff_gb

            if conv_a and conv_b:
                delta_g = sum_a - sum_b
                total_a_acc += sum_a
                total_b_acc += sum_b
                group_deltas_sum += delta_g
                if delta_g != _ZERO:
                    rep_a = rows_a_by_ref.get(members_a[0]) if members_a else None
                    comp_key, comp_name, _ = _company_identity(rep_a, g.a_name or g.b_name)
                    group_deltas.append(
                        DiffLineItem(
                            match_id=gid_label,
                            row_id_a=format_group_row_ids(members_a, id_map.a_ref_to_id),
                            row_id_b=format_group_row_ids(members_b, id_map.b_ref_to_id),
                            a_ref=g.a_ref,
                            b_ref=g.b_ref,
                            company_key=comp_key,
                            company_name=comp_name,
                            reason_code=g.reason_code.value,
                            a_amount_vnd=sum_a,
                            b_amount_vnd=sum_b,
                            delta_vnd=delta_g,
                            level="group",
                            manual_override=g.manual_override,
                        )
                    )
            else:
                if conv_a:
                    total_a_acc += sum_a
                if conv_b:
                    total_b_acc += sum_b

        # Helper for uncovered single-sided rows (normal missing/dup or cross-wired group residue)
        def _handle_single_a(
            match_id: str,
            m: MatchResult,
            ref_a: str,
            *,
            force_missing: bool = False,
        ) -> None:
            nonlocal total_a_acc, missing_in_b_sum, duplicate_in_a_sum
            row_a = rows_a_by_ref.get(ref_a)
            raw_a, cur_a, fx_a = _resolve_currency_fx(m, row_a, "a")
            eff_a = to_effective_vnd(raw_a, cur_a, fx_a)
            rid_a = id_map.a_ref_to_id.get(ref_a, ref_a)
            if raw_a is not None and eff_a is None:
                _record_unconverted(
                    fx_entries, side="A", row_id=rid_a, ref=ref_a, currency=cur_a, amount=raw_a
                )
                return
            amt_a = eff_a if eff_a is not None else _ZERO
            total_a_acc += amt_a
            comp_key, comp_name, _ = _company_identity(row_a, m.a_name)
            is_dup = (not force_missing) and m.reason_code == ReasonCode.R_RED_DUPLICATE
            item = DiffLineItem(
                match_id=match_id,
                row_id_a=rid_a,
                a_ref=ref_a,
                company_key=comp_key,
                company_name=comp_name,
                reason_code=(
                    ReasonCode.R_RED_MISSING_IN_B.value if force_missing else m.reason_code.value
                ),
                a_amount_vnd=amt_a,
                delta_vnd=amt_a,
                level="row",
                manual_override=m.manual_override,
            )
            if is_dup:
                duplicate_in_a.append(item)
                duplicate_in_a_sum += amt_a
            else:
                missing_in_b.append(item)
                missing_in_b_sum += amt_a
            mitm_candidates.append((rid_a, ref_a, amt_a))

        def _handle_single_b(
            match_id: str,
            m: MatchResult,
            ref_b: str,
            *,
            force_missing: bool = False,
        ) -> None:
            nonlocal total_b_acc, missing_in_a_sum, duplicate_in_b_sum
            row_b = rows_b_by_ref.get(ref_b)
            raw_b, cur_b, fx_b = _resolve_currency_fx(m, row_b, "b")
            eff_b = to_effective_vnd(raw_b, cur_b, fx_b)
            rid_b = id_map.b_ref_to_id.get(ref_b, ref_b)
            if raw_b is not None and eff_b is None:
                _record_unconverted(
                    fx_entries, side="B", row_id=rid_b, ref=ref_b, currency=cur_b, amount=raw_b
                )
                return
            amt_b = eff_b if eff_b is not None else _ZERO
            total_b_acc += amt_b
            comp_key, comp_name, _ = _company_identity(row_b, m.b_name)
            is_dup = (not force_missing) and m.reason_code == ReasonCode.R_RED_DUPLICATE
            item = DiffLineItem(
                match_id=match_id,
                row_id_b=rid_b,
                b_ref=ref_b,
                company_key=comp_key,
                company_name=comp_name,
                reason_code=(
                    ReasonCode.R_RED_MISSING_IN_A.value if force_missing else m.reason_code.value
                ),
                b_amount_vnd=amt_b,
                delta_vnd=-amt_b,
                level="row",
                manual_override=m.manual_override,
            )
            if is_dup:
                duplicate_in_b.append(item)
                duplicate_in_b_sum += amt_b
            else:
                missing_in_a.append(item)
                missing_in_a_sum += amt_b
            mitm_candidates.append((rid_b, ref_b, -amt_b))

        # Step 2: Process row_matches excluding replaced/cancelled and covered group members.
        for r_idx, m in enumerate(result.row_matches):
            mid = row_mids[r_idx]
            if m.reason_code == ReasonCode.R_RED_REPLACED_OR_CANCELLED:
                excluded_replaced_count += 1
                continue
            if m.a_ref is not None and m.b_ref is not None:
                a_cov = m.a_ref in covered_a
                b_cov = m.b_ref in covered_b
                if a_cov and b_cov:
                    continue
                if a_cov and not b_cov:
                    _handle_single_b(mid, m, m.b_ref, force_missing=True)
                    continue
                if b_cov and not a_cov:
                    _handle_single_a(mid, m, m.a_ref, force_missing=True)
                    continue
                row_a = rows_a_by_ref.get(m.a_ref)
                row_b = rows_b_by_ref.get(m.b_ref)
                raw_a, cur_a, fx_a = _resolve_currency_fx(m, row_a, "a")
                raw_b, cur_b, fx_b = _resolve_currency_fx(m, row_b, "b")
                eff_a = to_effective_vnd(raw_a, cur_a, fx_a)
                eff_b = to_effective_vnd(raw_b, cur_b, fx_b)
                rid_a = id_map.a_ref_to_id.get(m.a_ref, m.a_ref)
                rid_b = id_map.b_ref_to_id.get(m.b_ref, m.b_ref)
                a_unconv = raw_a is not None and eff_a is None
                b_unconv = raw_b is not None and eff_b is None
                if a_unconv or b_unconv:
                    if a_unconv and raw_a is not None:
                        _record_unconverted(
                            fx_entries,
                            side="A",
                            row_id=rid_a,
                            ref=m.a_ref,
                            currency=cur_a,
                            amount=raw_a,
                        )
                    elif eff_a is not None:
                        total_a_acc += eff_a
                    if b_unconv and raw_b is not None:
                        _record_unconverted(
                            fx_entries,
                            side="B",
                            row_id=rid_b,
                            ref=m.b_ref,
                            currency=cur_b,
                            amount=raw_b,
                        )
                    elif eff_b is not None:
                        total_b_acc += eff_b
                    continue
                amt_a = eff_a if eff_a is not None else _ZERO
                amt_b = eff_b if eff_b is not None else _ZERO
                delta = amt_a - amt_b
                total_a_acc += amt_a
                total_b_acc += amt_b
                pair_deltas_sum += delta
                if delta != _ZERO:
                    comp_key, comp_name, _ = _company_identity(row_a or row_b, m.a_name or m.b_name)
                    pair_deltas.append(
                        DiffLineItem(
                            match_id=mid,
                            row_id_a=rid_a,
                            row_id_b=rid_b,
                            a_ref=m.a_ref,
                            b_ref=m.b_ref,
                            company_key=comp_key,
                            company_name=comp_name,
                            reason_code=m.reason_code.value,
                            a_amount_vnd=amt_a,
                            b_amount_vnd=amt_b,
                            delta_vnd=delta,
                            level="row",
                            manual_override=m.manual_override,
                        )
                    )
            elif m.a_ref is not None:
                if m.a_ref not in covered_a:
                    _handle_single_a(mid, m, m.a_ref)
            elif m.b_ref is not None and m.b_ref not in covered_b:
                _handle_single_b(mid, m, m.b_ref)

        total_diff = total_a_acc - total_b_acc
        explained_diff = (
            pair_deltas_sum
            + group_deltas_sum
            + missing_in_b_sum
            + duplicate_in_a_sum
            - missing_in_a_sum
            - duplicate_in_b_sum
        )
        unexplained_residual = total_diff - explained_diff

        # Build sorted unconverted FX buckets
        unconverted_fx: dict[str, UnconvertedFxBucket] = {}
        for cur in sorted(fx_entries):
            entries = sorted(fx_entries[cur], key=lambda e: (e.side, e.row_id, e.ref))
            sum_fx_a = sum((e.amount for e in entries if e.side == "A"), _ZERO)
            sum_fx_b = sum((e.amount for e in entries if e.side == "B"), _ZERO)
            unconverted_fx[cur] = UnconvertedFxBucket(
                currency=cur,
                count_a=sum(1 for e in entries if e.side == "A"),
                sum_a=sum_fx_a,
                count_b=sum(1 for e in entries if e.side == "B"),
                sum_b=sum_fx_b,
                entries=tuple(entries),
            )

    missing_by_company = _group_missing_by_company(
        missing_in_b, missing_in_a, rows_a_by_ref, rows_b_by_ref
    )

    mitm_target = declared_diff if declared_diff is not None else total_diff
    mitm_result = find_subset_sum_mitm(
        mitm_candidates,
        mitm_target,
        max_suggestions=max_suggestions,
        max_items=max_items,
        max_half_states=max_half_states,
        timeout_ms=timeout_ms,
        clock_ns=clock_ns,
    )

    return DiffExplanation(
        total_a=total_a_acc,
        total_b=total_b_acc,
        total_diff=total_diff,
        pair_deltas=tuple(sorted(pair_deltas, key=lambda x: (-abs(x.delta_vnd), x.match_id))),
        pair_deltas_sum=pair_deltas_sum,
        group_deltas=tuple(sorted(group_deltas, key=lambda x: (-abs(x.delta_vnd), x.match_id))),
        group_deltas_sum=group_deltas_sum,
        missing_in_b=tuple(sorted(missing_in_b, key=lambda x: (-abs(x.delta_vnd), x.match_id))),
        missing_in_b_sum=missing_in_b_sum,
        missing_in_a=tuple(sorted(missing_in_a, key=lambda x: (-abs(x.delta_vnd), x.match_id))),
        missing_in_a_sum=missing_in_a_sum,
        duplicate_in_a=tuple(sorted(duplicate_in_a, key=lambda x: (-abs(x.delta_vnd), x.match_id))),
        duplicate_in_a_sum=duplicate_in_a_sum,
        duplicate_in_b=tuple(sorted(duplicate_in_b, key=lambda x: (-abs(x.delta_vnd), x.match_id))),
        duplicate_in_b_sum=duplicate_in_b_sum,
        explained_diff=explained_diff,
        unexplained_residual=unexplained_residual,
        is_fully_explained=(unexplained_residual == _ZERO),
        excluded_replaced_count=excluded_replaced_count,
        unconverted_fx=unconverted_fx,
        missing_by_company=missing_by_company,
        mitm=mitm_result,
    )


__all__ = [
    "DiffExplanation",
    "DiffLineItem",
    "MissingCompanySummary",
    "MitmResult",
    "SubsetSuggestion",
    "UnconvertedFxBucket",
    "UnconvertedFxEntry",
    "explain_diff",
    "find_subset_sum_mitm",
]
