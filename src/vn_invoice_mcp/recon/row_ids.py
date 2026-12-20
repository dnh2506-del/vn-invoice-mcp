"""Shared canonical Row ID, Match ID, effective-VND, and SHA-256 hash helpers.

Imported by `engine.py`, `explain_diff.py`, and `report_xlsx.py` to prevent circular imports
while enforcing identical deterministic IDs and currency conversion across all M5/M6 outputs.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from vn_invoice_mcp.core.money import money_context, round_vnd
from vn_invoice_mcp.models.recon import MatchResult, ReconConfig, ReconResult, Row
from vn_invoice_mcp.recon.normalize import canonical_row_key

_ZERO = Decimal("0")
_ROW_ID_RE = re.compile(r"^([AB])-(\d+)$")


@dataclass(frozen=True, slots=True)
class RowIdMap:
    """Bijective deterministic mapping between canonical source refs and `A-000001`/`B-000001`."""

    a_ref_to_id: dict[str, str]
    b_ref_to_id: dict[str, str]
    a_id_to_ref: dict[str, str]
    b_id_to_ref: dict[str, str]


def to_effective_vnd(
    amount: Decimal | None,
    currency: str | None,
    fx_rate: Decimal | None,
) -> Decimal | None:
    """Convert `amount` to effective VND via positive `fx_rate`, or `None` if unconvertible."""
    if amount is None:
        return None
    cur = (currency or "VND").strip().upper() or "VND"
    if cur == "VND":
        return amount
    if fx_rate is not None and fx_rate > _ZERO:
        with money_context():
            return round_vnd(amount * fx_rate)
    return None


def strip_spreadsheet_escape(value: str) -> str:
    """Remove a single leading spreadsheet formula-escape apostrophe and trim whitespace."""
    stripped = value.strip()
    if stripped.startswith("'"):
        return stripped[1:].strip()
    return stripped


def format_row_id(side: Literal["A", "B"], index: int) -> str:
    """Format a 1-based canonical Row ID (`A-000001` or `B-000001`)."""
    if index < 1:
        raise ValueError(f"Row ID index must be >= 1, got {index}")
    return f"{side}-{index:06d}"


def normalize_row_id(raw: str) -> str | None:
    """Normalize user-entered Row ID (`'b-3` -> `B-000003`), returning `None` if invalid."""
    cleaned = strip_spreadsheet_escape(raw).upper()
    if not cleaned:
        return None
    match = _ROW_ID_RE.fullmatch(cleaned)
    if match is None:
        return None
    side_str, digits = match.group(1), match.group(2)
    num = int(digits)
    if num < 1:
        return None
    side: Literal["A", "B"] = "A" if side_str == "A" else "B"
    return format_row_id(side, num)


def get_group_member_refs(match: MatchResult, side: Literal["a", "b"]) -> tuple[str, ...]:
    """Return canonical sorted member refs for one side of a group `MatchResult`."""
    explicit = match.a_member_refs if side == "a" else match.b_member_refs
    if explicit:
        return tuple(sorted(set(explicit)))
    ev_key = "member_refs_a" if side == "a" else "member_refs_b"
    raw_ev = match.evidence.get(ev_key, "")
    if raw_ev.strip():
        parts = [p.strip() for p in raw_ev.split(",") if p.strip()]
        if parts:
            return tuple(sorted(set(parts)))
    fallback = match.a_ref if side == "a" else match.b_ref
    return (fallback,) if fallback else ()


def build_row_id_map(result: ReconResult) -> RowIdMap:
    """Build deterministic Row IDs sorted strictly by canonical `ref` order on each side."""
    refs_a: set[str] = {r.ref for r in result.rows_a if r.ref}
    refs_b: set[str] = {r.ref for r in result.rows_b if r.ref}

    for m in result.row_matches:
        if m.a_ref:
            refs_a.add(m.a_ref)
        if m.b_ref:
            refs_b.add(m.b_ref)

    for g in result.group_matches:
        for ref in get_group_member_refs(g, "a"):
            if ref != g.a_group_id:
                refs_a.add(ref)
        for ref in get_group_member_refs(g, "b"):
            if ref != g.b_group_id:
                refs_b.add(ref)

    a_ref_to_id: dict[str, str] = {}
    a_id_to_ref: dict[str, str] = {}
    for idx, ref in enumerate(sorted(refs_a), start=1):
        rid = format_row_id("A", idx)
        a_ref_to_id[ref] = rid
        a_id_to_ref[rid] = ref

    b_ref_to_id: dict[str, str] = {}
    b_id_to_ref: dict[str, str] = {}
    for idx, ref in enumerate(sorted(refs_b), start=1):
        rid = format_row_id("B", idx)
        b_ref_to_id[ref] = rid
        b_id_to_ref[rid] = ref

    return RowIdMap(
        a_ref_to_id=a_ref_to_id,
        b_ref_to_id=b_ref_to_id,
        a_id_to_ref=a_id_to_ref,
        b_id_to_ref=b_id_to_ref,
    )


def format_group_row_ids(refs: Sequence[str], ref_to_id: Mapping[str, str]) -> str:
    """Format group member refs as canonical sorted Row IDs joined by `;`."""
    mapped = sorted({ref_to_id.get(ref, ref) for ref in refs if ref})
    return ";".join(mapped)


def is_active_two_sided_group(
    match: MatchResult,
    row_matches: Sequence[MatchResult],
) -> bool:
    """Return True iff `match` is a genuine two-sided group match not duplicated by 1-1 rows."""
    if match.level != "group" or match.a_ref is None or match.b_ref is None:
        return False
    members_a = get_group_member_refs(match, "a")
    members_b = get_group_member_refs(match, "b")
    if len(members_a) > 1 or len(members_b) > 1:
        return True
    gid_a = match.a_group_id or ""
    gid_b = match.b_group_id or ""
    if gid_a.startswith("__row__:") and gid_b.startswith("__row__:"):
        return False
    if len(members_a) == 1 and len(members_b) == 1:
        pair_set = {(m.a_ref, m.b_ref) for m in row_matches if m.a_ref and m.b_ref}
        if (members_a[0], members_b[0]) in pair_set:
            return False
    return bool(members_a and members_b)


def resolve_match_ids(result: ReconResult) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return deterministic `M-000001`.. and `G-000001`.. IDs for row and group matches."""
    row_ids: list[str] = []
    for idx, m in enumerate(result.row_matches, start=1):
        row_ids.append(m.match_id if m.match_id else f"M-{idx:06d}")
    grp_ids: list[str] = []
    for idx, g in enumerate(result.group_matches, start=1):
        grp_ids.append(g.match_id if g.match_id else f"G-{idx:06d}")
    return tuple(row_ids), tuple(grp_ids)


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def compute_recon_input_hash(
    rows_a: Sequence[Row],
    rows_b: Sequence[Row],
    config: ReconConfig,
) -> str:
    """Compute a permutation-invariant SHA-256 hex digest over normalized rows and config."""
    sorted_a = [r.model_dump(mode="json") for r in sorted(rows_a, key=canonical_row_key)]
    sorted_b = [r.model_dump(mode="json") for r in sorted(rows_b, key=canonical_row_key)]
    payload = {
        "schema": "vninv-recon-input-v1",
        "rows_a": sorted_a,
        "rows_b": sorted_b,
        "config": config.model_dump(mode="json"),
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def compute_result_input_hash(result: ReconResult) -> str:
    """Return `result.input_hash` if set, otherwise compute canonically from result fields."""
    if result.input_hash:
        return result.input_hash
    if result.rows_a or result.rows_b:
        return compute_recon_input_hash(result.rows_a, result.rows_b, result.config)
    payload = {
        "schema": "vninv-recon-result-fallback-v1",
        "row_matches": [m.model_dump(mode="json") for m in result.row_matches],
        "group_matches": [g.model_dump(mode="json") for g in result.group_matches],
        "config": result.config.model_dump(mode="json"),
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


__all__ = [
    "RowIdMap",
    "build_row_id_map",
    "compute_recon_input_hash",
    "compute_result_input_hash",
    "format_group_row_ids",
    "format_row_id",
    "get_group_member_refs",
    "is_active_two_sided_group",
    "normalize_row_id",
    "resolve_match_ids",
    "strip_spreadsheet_escape",
    "to_effective_vnd",
]
