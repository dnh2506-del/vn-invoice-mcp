"""Pure 3-tier reconciliation engine orchestrating normalization, chains, scoring, and grouping.

Handles:
- Normalization of ``Invoice``, ``SourceLoadResult``, and ``Row`` (excluding summary/total rows).
- Replacement, cancellation, and adjustment invoice chains (§7.8 & Điều 10 TT 91/2026/TT-BTC),
  including mixed ADJUST+REPLACE detection (``A019``) and both split & consolidated net rows
  without double-counting.
- Blocking -> 3-tier scoring with Hard Gates -> Global 1-to-1 Hungarian/greedy assignment.
- Internal duplicate detection (``R-RED-DUPLICATE``) vs missing rows (``R-RED-MISSING-IN-A/B``).
- Group-level reconciliation (``group_id``, 1-to-many & many-to-1).
- 100% deterministic, two-way permutation-invariant outputs and ZERO Python ``float`` usage.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from vn_invoice_mcp.core.errors import build_finding, format_message
from vn_invoice_mcp.core.ids import normalize_invoice_number
from vn_invoice_mcp.core.ids import tax_code_root as core_tax_code_root
from vn_invoice_mcp.core.money import money_context, money_sum
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice, RelatedInvoiceKind
from vn_invoice_mcp.models.recon import (
    MatchResult,
    MatchTier,
    ReasonCode,
    ReconConfig,
    ReconResult,
    ReconSummary,
    Row,
)
from vn_invoice_mcp.recon.assign import assign_global
from vn_invoice_mcp.recon.blocking import effective_vnd_amount, generate_candidates
from vn_invoice_mcp.recon.normalize import (
    canonical_row_key,
    detect_adjustment_direction,
    extract_template_from_symbol,
    normalize_invoice_symbol,
    normalize_invoices,
    normalize_rows,
    normalize_source_result,
)
from vn_invoice_mcp.recon.row_ids import compute_recon_input_hash, to_effective_vnd
from vn_invoice_mcp.recon.scoring import score_candidates
from vn_invoice_mcp.recon.sources import SourceLoadResult

_ZERO = Decimal("0")
_ONE = Decimal("1")
_TIER_ORDER: dict[MatchTier, int] = {
    MatchTier.GREEN: 0,
    MatchTier.YELLOW: 1,
    MatchTier.RED: 2,
}
_TIER_PRIORITY_BEST: dict[MatchTier, int] = {
    MatchTier.GREEN: 3,
    MatchTier.YELLOW: 2,
    MatchTier.RED: 1,
}


@dataclass(frozen=True, slots=True)
class _ChainLink:
    own_key: str
    kind: RelatedInvoiceKind
    target_key: str
    source_ref: str


@dataclass(frozen=True, slots=True)
class _ChainResolution:
    active_rows: tuple[Row, ...]
    excluded_results: tuple[MatchResult, ...]
    findings: tuple[Finding, ...]
    chain_groups: dict[str, tuple[int, ...]]


def _extract_chain_links(
    rows: Sequence[Row],
    invoices: Sequence[Invoice],
) -> tuple[list[_ChainLink], dict[str, list[int]]]:
    key_to_row_indices: dict[str, list[int]] = defaultdict(list)
    links: list[_ChainLink] = []
    seen_links: set[tuple[str, str, str]] = set()

    for idx, row in enumerate(rows):
        own_key = row.raw.get("invoice_identity_key", "")
        if own_key:
            key_to_row_indices[own_key].append(idx)
        rel_kind_str = row.raw.get("related_kind", "")
        target_key = row.raw.get("related_target_key", "")
        if own_key and rel_kind_str and target_key:
            try:
                rel_kind = RelatedInvoiceKind(rel_kind_str)
            except ValueError:
                rel_kind = RelatedInvoiceKind.UNKNOWN
            if rel_kind != RelatedInvoiceKind.UNKNOWN:
                sig = (own_key, rel_kind.value, target_key)
                if sig not in seen_links:
                    seen_links.add(sig)
                    links.append(
                        _ChainLink(
                            own_key=own_key,
                            kind=rel_kind,
                            target_key=target_key,
                            source_ref=row.ref,
                        )
                    )

    for inv in invoices:
        rel = inv.related_invoice
        if rel is None or rel.kind == RelatedInvoiceKind.UNKNOWN:
            continue
        seller_root = core_tax_code_root(inv.seller.tax_code) if inv.seller.tax_code else ""
        tpl = (inv.template_code or extract_template_from_symbol(inv.series) or "").strip().upper()
        sym = normalize_invoice_symbol(inv.series, tpl or None) or ""
        num = normalize_invoice_number(inv.number)
        if not (seller_root and num):
            continue
        own_key = f"{seller_root}|{tpl}|{sym}|{num}"
        rel_tpl = (rel.template_code or tpl).strip().upper()
        rel_sym = normalize_invoice_symbol(rel.series or inv.series, rel_tpl or None) or ""
        rel_num = normalize_invoice_number(rel.number)
        if not rel_num:
            continue
        target_key = f"{seller_root}|{rel_tpl}|{rel_sym}|{rel_num}"
        sig = (own_key, rel.kind.value, target_key)
        if sig not in seen_links:
            seen_links.add(sig)
            links.append(
                _ChainLink(
                    own_key=own_key,
                    kind=rel.kind,
                    target_key=target_key,
                    source_ref=inv.file or own_key,
                )
            )

    links.sort(key=lambda item: (item.own_key, item.kind.value, item.target_key, item.source_ref))
    return links, key_to_row_indices


def _trace_root(
    start_key: str,
    parent_map: dict[str, str],
) -> tuple[str, bool]:
    visited: set[str] = {start_key}
    curr = start_key
    while curr in parent_map:
        nxt = parent_map[curr]
        if nxt in visited:
            return nxt, True
        visited.add(nxt)
        curr = nxt
    return curr, False


def _effective_adjustment_amount(row: Row) -> Decimal | None:
    """Apply negative sign to positive-valued downward ``ADJUST`` invoices deterministically."""
    if row.amount is None:
        return None
    if row.amount < _ZERO:
        return row.amount
    if row.amount == _ZERO:
        return row.amount
    if row.raw.get("related_kind") == RelatedInvoiceKind.ADJUST.value:
        direction = row.raw.get("adjustment_direction", "")
        if not direction:
            direction = detect_adjustment_direction(
                [
                    row.raw.get("related_note"),
                    row.raw.get("description"),
                    row.raw.get("note"),
                    row.raw.get("invoice_title"),
                ],
                amount=row.amount,
            )
        if direction == "decrease":
            return -abs(row.amount)
    return row.amount


def _resolve_chains(
    rows: Sequence[Row],
    opposing_rows: Sequence[Row],
    invoices: Sequence[Invoice],
    side: Literal["a", "b"],
    config: ReconConfig,
) -> _ChainResolution:
    links, _ = _extract_chain_links(rows, invoices)
    if not links:
        return _ChainResolution(
            active_rows=tuple(rows),
            excluded_results=(),
            findings=(),
            chain_groups={},
        )

    parent_map: dict[str, str] = {}
    excluded_keys: set[str] = set()
    replaced_by: dict[str, str] = {}
    cancelled_keys: set[str] = set()
    findings: list[Finding] = []

    for link in links:
        parent_map[link.own_key] = link.target_key
        if link.kind == RelatedInvoiceKind.REPLACE:
            excluded_keys.add(link.target_key)
            replaced_by[link.target_key] = link.own_key
        elif link.kind == RelatedInvoiceKind.CANCEL:
            excluded_keys.add(link.target_key)
            excluded_keys.add(link.own_key)
            cancelled_keys.add(link.target_key)
            cancelled_keys.add(link.own_key)

    chain_kinds: dict[str, set[RelatedInvoiceKind]] = defaultdict(set)
    chain_refs: dict[str, list[str]] = defaultdict(list)
    root_of_key: dict[str, str] = {}

    for link in links:
        root_key, has_cycle = _trace_root(link.own_key, parent_map)
        if has_cycle:
            findings.append(
                build_finding(
                    "A019",
                    evidence={
                        "rule": "A019",
                        "issue": "cyclic_reference",
                        "related_kind": link.kind.value,
                        "target_key": link.target_key,
                        "source_ref": link.source_ref,
                    },
                    source_ref=link.source_ref,
                )
            )
            continue
        root_of_key[link.own_key] = root_key
        if link.kind in (RelatedInvoiceKind.ADJUST, RelatedInvoiceKind.REPLACE):
            chain_kinds[root_key].add(link.kind)
            chain_refs[root_key].append(link.source_ref)

    for root_key in sorted(chain_kinds):
        kinds = chain_kinds[root_key]
        if RelatedInvoiceKind.ADJUST in kinds and RelatedInvoiceKind.REPLACE in kinds:
            findings.append(
                build_finding(
                    "A019",
                    evidence={
                        "rule": "A019",
                        "issue": "mixed_correction_chain_tt91",
                        "root_key": root_key,
                        "members": ", ".join(sorted(set(chain_refs[root_key]))),
                    },
                    source_ref=sorted(set(chain_refs[root_key]))[0],
                )
            )

    excluded_results: list[MatchResult] = []
    excluded_indices: set[int] = set()
    updated_rows: list[Row] = list(rows)

    for idx, row in enumerate(rows):
        own_key = row.raw.get("invoice_identity_key", "")
        if own_key and own_key in excluded_keys:
            excluded_indices.add(idx)
            ev: dict[str, str] = {"invoice_identity_key": own_key}
            if own_key in replaced_by:
                ev["replaced_by"] = replaced_by[own_key]
            if own_key in cancelled_keys:
                ev["cancelled"] = "true"
            excluded_results.append(
                MatchResult(
                    tier=MatchTier.RED,
                    reason_code=ReasonCode.R_RED_REPLACED_OR_CANCELLED,
                    reason_detail=format_message("R-RED-REPLACED-OR-CANCELLED", "vi"),
                    a_ref=row.ref if side == "a" else None,
                    b_ref=row.ref if side == "b" else None,
                    a_name=row.name if side == "a" else None,
                    b_name=row.name if side == "b" else None,
                    a_amount=row.amount if side == "a" else None,
                    b_amount=row.amount if side == "b" else None,
                    amount_diff=None,
                    score=_ZERO,
                    evidence=ev,
                    level="row",
                    a_group_id=row.group_id if side == "a" else None,
                    b_group_id=row.group_id if side == "b" else None,
                    currency=row.currency,
                    a_currency=row.currency if side == "a" else None,
                    b_currency=row.currency if side == "b" else None,
                    a_fx_rate=row.fx_rate if side == "a" else None,
                    b_fx_rate=row.fx_rate if side == "b" else None,
                )
            )
            continue
        if own_key and own_key in root_of_key:
            root_key = root_of_key[own_key]
            if root_key not in excluded_keys:
                updated_rows[idx] = row.model_copy(update={"group_id": root_key})

    # Group surviving ADJUST chains by root_key (including the root invoice itself)
    # and apply deterministic effective sign for positive-amount downward ADJUST invoices.
    adj_chain_members: dict[str, list[int]] = defaultdict(list)
    for idx, row in enumerate(updated_rows):
        if idx in excluded_indices:
            continue
        if (
            row.raw.get("related_kind") == RelatedInvoiceKind.ADJUST.value
            and row.amount is not None
        ):
            eff_amt = _effective_adjustment_amount(row)
            if eff_amt is not None and eff_amt < _ZERO and row.amount > _ZERO:
                new_raw = dict(row.raw)
                new_raw.setdefault("raw_amount", format(row.amount, "f"))
                new_raw["adjustment_sign_normalized"] = "decrease"
                row = row.model_copy(update={"amount": eff_amt, "raw": new_raw})
                updated_rows[idx] = row
        own_key = row.raw.get("invoice_identity_key", "")
        if not own_key:
            continue
        root_key = root_of_key.get(own_key, own_key)
        if root_key in excluded_keys:
            continue
        if RelatedInvoiceKind.ADJUST in chain_kinds.get(root_key, set()):
            updated_rows[idx] = row.model_copy(update={"group_id": root_key})
            adj_chain_members[root_key].append(idx)

    # Collapse split ADJUST chain into a single net Row ONLY when opposing side holds
    # a single consolidated net row matching (orig + sum(adj)) and NOT individual adjustments.
    collapsed_drop: set[int] = set()
    with money_context():
        for root_key in sorted(adj_chain_members):
            member_indices = sorted(
                adj_chain_members[root_key], key=lambda i: canonical_row_key(updated_rows[i])
            )
            if len(member_indices) < 2:
                continue
            orig_indices = [
                i
                for i in member_indices
                if updated_rows[i].raw.get("invoice_identity_key", "") == root_key
            ]
            if not orig_indices:
                continue
            orig_idx = orig_indices[0]
            orig_row = updated_rows[orig_idx]
            adj_rows = [updated_rows[i] for i in member_indices if i != orig_idx]
            if any(updated_rows[i].amount is None for i in member_indices):
                continue
            currencies = {updated_rows[i].currency for i in member_indices}
            if len(currencies) != 1:
                continue
            orig_amt = orig_row.amount
            assert orig_amt is not None
            member_amounts: list[Decimal] = []
            for idx_m in member_indices:
                amt_m = updated_rows[idx_m].amount
                if amt_m is not None:
                    member_amounts.append(amt_m)
            net_amt = money_sum(member_amounts)
            adj_inv_keys = {
                (r.tax_code_root or "", r.invoice_no_norm or "")
                for r in adj_rows
                if r.tax_code_root and r.invoice_no_norm
            }
            adj_sym_keys = {
                (r.symbol_norm or "", r.invoice_no_norm or "")
                for r in adj_rows
                if r.symbol_norm and r.invoice_no_norm
            }
            opposing_has_adj_row = False
            opposing_has_net_root = False
            for opp in opposing_rows:
                if (
                    opp.tax_code_root
                    and opp.invoice_no_norm
                    and (opp.tax_code_root, opp.invoice_no_norm) in adj_inv_keys
                ) or (
                    opp.symbol_norm
                    and opp.invoice_no_norm
                    and (opp.symbol_norm, opp.invoice_no_norm) in adj_sym_keys
                ):
                    opposing_has_adj_row = True
                    break
                same_root_ref = bool(
                    orig_row.invoice_no_norm
                    and opp.invoice_no_norm == orig_row.invoice_no_norm
                    and (
                        (orig_row.tax_code_root and opp.tax_code_root == orig_row.tax_code_root)
                        or (orig_row.symbol_norm and opp.symbol_norm == orig_row.symbol_norm)
                    )
                )
                if (
                    same_root_ref
                    and opp.amount is not None
                    and opp.currency == orig_row.currency
                    and abs(opp.amount - net_amt) <= config.tol_yellow_vnd
                    and abs(opp.amount - orig_amt) > config.tol_green_vnd
                ):
                    opposing_has_net_root = True

            if opposing_has_net_root and not opposing_has_adj_row:
                new_raw = dict(orig_row.raw)
                new_raw["original_amount"] = format(orig_amt, "f")
                new_raw["adjusted_chain_refs"] = ", ".join(
                    sorted(updated_rows[i].ref for i in member_indices)
                )
                updated_rows[orig_idx] = orig_row.model_copy(
                    update={"amount": net_amt, "raw": new_raw, "group_id": root_key}
                )
                for idx in member_indices:
                    if idx != orig_idx:
                        collapsed_drop.add(idx)

    active_rows = tuple(
        updated_rows[i]
        for i in range(len(updated_rows))
        if i not in excluded_indices and i not in collapsed_drop
    )
    return _ChainResolution(
        active_rows=active_rows,
        excluded_results=tuple(excluded_results),
        findings=tuple(findings),
        chain_groups={k: tuple(v) for k, v in adj_chain_members.items()},
    )


def _internal_identity_key(row: Row) -> tuple[str, ...] | None:
    if row.tax_code_root and row.invoice_no_norm:
        return ("invoice", row.tax_code_root, row.symbol_norm or "", row.invoice_no_norm)
    if row.symbol_norm and row.invoice_no_norm:
        return ("sym_inv", row.symbol_norm, row.invoice_no_norm)
    ticket = row.keys.get("ticket_no", "")
    if ticket:
        return ("ticket", ticket)
    return None


def _hard_key_signatures(row: Row, min_pnr_conf: Decimal) -> set[tuple[str, ...]]:
    sigs: set[tuple[str, ...]] = set()
    if row.tax_code_root and row.invoice_no_norm:
        sigs.add(("tax_inv", row.tax_code_root, row.invoice_no_norm))
    if row.symbol_norm and row.invoice_no_norm:
        sigs.add(("sym_inv", row.symbol_norm, row.invoice_no_norm))
    ticket = row.keys.get("ticket_no", "")
    if ticket:
        sigs.add(("ticket", ticket))
    pnr = row.keys.get("booking_code", "")
    if pnr and row.key_confidences.get("booking_code", _ONE) >= min_pnr_conf:
        sigs.add(("pnr", pnr))
    return sigs


def _same_amount_within_yellow(row_x: Row, row_y: Row, config: ReconConfig) -> bool:
    if row_x.amount is None or row_y.amount is None:
        return False
    eff_x = effective_vnd_amount(row_x)
    eff_y = effective_vnd_amount(row_y)
    if eff_x is None or eff_y is None or eff_x[0] != eff_y[0]:
        return False
    tol = config.tol_yellow_vnd if eff_x[0] == "VND" else _ONE
    with money_context():
        return abs(eff_x[1] - eff_y[1]) <= tol


def _match_sort_key(result: MatchResult) -> tuple[object, ...]:
    return (
        _TIER_ORDER[result.tier],
        result.reason_code.value,
        -result.score,
        result.a_group_id or "",
        result.b_group_id or "",
        result.a_ref or "",
        result.b_ref or "",
    )


def _aggregate_group_rows(
    rows: Sequence[Row],
    *,
    source_label: str,
) -> tuple[tuple[Row, ...], dict[str, tuple[str, ...]]]:
    grouped: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        gid = row.group_id or f"__row__:{row.ref}"
        grouped[gid].append(row)

    out_rows: list[Row] = []
    member_refs: dict[str, tuple[str, ...]] = {}
    with money_context():
        for gid in sorted(grouped):
            members = sorted(grouped[gid], key=canonical_row_key)
            refs = tuple(m.ref for m in members)
            member_refs[gid] = refs
            if len(members) == 1:
                only = members[0]
                out_rows.append(only.model_copy(update={"group_id": gid}))
                continue

            currencies = {(m.currency or "VND").strip().upper() or "VND" for m in members}
            non_null_amounts = [m for m in members if m.amount is not None]
            if not non_null_amounts:
                total_amt: Decimal | None = None
                agg_cur = next(iter(currencies)) if len(currencies) == 1 else "VND"
            elif len(currencies) == 1:
                agg_cur = next(iter(currencies))
                total_amt = money_sum(m.amount for m in non_null_amounts if m.amount is not None)
            else:
                converted: list[Decimal] = []
                convertible = True
                for m in non_null_amounts:
                    eff = effective_vnd_amount(m)
                    if eff is None or eff[0] != "VND":
                        convertible = False
                        break
                    converted.append(eff[1])
                agg_cur = "VND"
                total_amt = money_sum(converted) if convertible else None

            first = members[0]
            common_tax_roots = {m.tax_code_root for m in members if m.tax_code_root}
            tax_root = next(iter(common_tax_roots)) if len(common_tax_roots) == 1 else None
            common_inv_nos = {m.invoice_no_norm for m in members if m.invoice_no_norm}
            inv_no = next(iter(common_inv_nos)) if len(common_inv_nos) == 1 else None
            common_syms = {m.symbol_norm for m in members if m.symbol_norm}
            sym = next(iter(common_syms)) if len(common_syms) == 1 else None
            dates = [m.row_date for m in members if m.row_date is not None]
            rep_date = min(dates) if dates else None

            # Use root invoice name/keys if gid matches an invoice_identity_key
            root_members = [m for m in members if m.raw.get("invoice_identity_key") == gid]
            rep = root_members[0] if root_members else first
            merged_keys: dict[str, str] = {}
            merged_confs: dict[str, Decimal] = {}
            if tax_root:
                merged_keys["tax_code_root"] = tax_root
            if inv_no:
                merged_keys["invoice_no"] = inv_no
            if sym:
                merged_keys["symbol"] = sym
            tickets = sorted({m.keys["ticket_no"] for m in members if m.keys.get("ticket_no")})
            if tickets:
                merged_keys["ticket_no"] = tickets[0]
                if len(tickets) > 1:
                    merged_keys["ticket_nos"] = "|".join(tickets)
            pnrs = sorted({m.keys["booking_code"] for m in members if m.keys.get("booking_code")})
            if pnrs:
                merged_keys["booking_code"] = pnrs[0]
                merged_confs["booking_code"] = max(
                    m.key_confidences.get("booking_code", _ONE)
                    for m in members
                    if m.keys.get("booking_code")
                )
                if len(pnrs) > 1:
                    merged_keys["booking_codes"] = "|".join(pnrs)

            out_rows.append(
                Row(
                    source_id=first.source_id or source_label,
                    source_role=first.source_role,
                    ref=gid,
                    keys=merged_keys,
                    key_confidences=merged_confs,
                    tax_code_root=tax_root or rep.tax_code_root,
                    invoice_no_norm=inv_no or rep.invoice_no_norm,
                    symbol_norm=sym or rep.symbol_norm,
                    name=rep.name,
                    name_core=rep.name_core,
                    legal_form=rep.legal_form,
                    row_date=rep_date,
                    amount=total_amt,
                    currency=agg_cur,
                    fx_rate=rep.fx_rate if len(currencies) == 1 else None,
                    group_id=gid,
                    raw={"member_count": str(len(members)), "member_refs": ", ".join(refs)},
                )
            )
    return tuple(out_rows), member_refs


def _total_amount_vnd(rows: Sequence[Row]) -> Decimal:
    with money_context():
        total = _ZERO
        for row in rows:
            eff = to_effective_vnd(row.amount, row.currency, row.fx_rate)
            if eff is not None:
                total += eff
        return total


def reconcile_rows(
    rows_a: Sequence[Row],
    rows_b: Sequence[Row],
    *,
    config: ReconConfig | None = None,
    invoices_a: Sequence[Invoice] = (),
    invoices_b: Sequence[Invoice] = (),
) -> ReconResult:
    """Run the full deterministic 3-tier reconciliation pipeline on two ``Row`` sequences."""
    cfg = config if config is not None else ReconConfig()

    norm_a, skipped_a = normalize_rows(rows_a, exclude_summary=True)
    norm_b, skipped_b = normalize_rows(rows_b, exclude_summary=True)

    chain_a = _resolve_chains(norm_a, norm_b, invoices_a, "a", cfg)
    chain_b = _resolve_chains(norm_b, norm_a, invoices_b, "b", cfg)

    active_a = chain_a.active_rows
    active_b = chain_b.active_rows
    canon_a = [canonical_row_key(r) for r in active_a]
    canon_b = [canonical_row_key(r) for r in active_b]

    blocking = generate_candidates(active_a, active_b, cfg)
    scored = score_candidates(active_a, active_b, blocking.pairs, cfg)
    outcome = assign_global(active_a, active_b, scored, cfg)

    # Deduplicate matched pairs sharing the same internal identity key on either side
    ranked_assigned = sorted(
        outcome.assigned,
        key=lambda p: (
            -_TIER_PRIORITY_BEST[p.tier],
            -p.candidate.total_score,
            canon_a[p.idx_a],
            canon_b[p.idx_b],
        ),
    )
    kept_assigned = []
    seen_id_a: dict[tuple[str, ...], str] = {}
    seen_id_b: dict[tuple[str, ...], str] = {}
    duplicate_a_idx: dict[int, str] = {}
    duplicate_b_idx: dict[int, str] = {}
    demoted_unmatched_a: list[int] = list(outcome.unmatched_a)
    demoted_unmatched_b: list[int] = list(outcome.unmatched_b)

    for pair in ranked_assigned:
        id_a = _internal_identity_key(active_a[pair.idx_a])
        id_b = _internal_identity_key(active_b[pair.idx_b])
        dup_a = id_a is not None and id_a in seen_id_a
        dup_b = id_b is not None and id_b in seen_id_b
        if dup_a or dup_b:
            if dup_a and id_a is not None:
                duplicate_a_idx[pair.idx_a] = seen_id_a[id_a]
                demoted_unmatched_a.append(pair.idx_a)
            if dup_b and id_b is not None:
                duplicate_b_idx[pair.idx_b] = seen_id_b[id_b]
                demoted_unmatched_b.append(pair.idx_b)
            if not dup_a:
                demoted_unmatched_a.append(pair.idx_a)
            if not dup_b:
                demoted_unmatched_b.append(pair.idx_b)
            continue
        if id_a is not None:
            seen_id_a[id_a] = active_a[pair.idx_a].ref
        if id_b is not None:
            seen_id_b[id_b] = active_b[pair.idx_b].ref
        kept_assigned.append(pair)

    row_matches: list[MatchResult] = []
    row_matches.extend(chain_a.excluded_results)
    row_matches.extend(chain_b.excluded_results)

    matched_hard_a: dict[tuple[str, ...], list[int]] = defaultdict(list)
    matched_hard_b: dict[tuple[str, ...], list[int]] = defaultdict(list)

    for pair in kept_assigned:
        ra = active_a[pair.idx_a]
        rb = active_b[pair.idx_b]
        for sig in _hard_key_signatures(ra, cfg.pnr_hard_key_min_confidence):
            matched_hard_a[sig].append(pair.idx_a)
        for sig in _hard_key_signatures(rb, cfg.pnr_hard_key_min_confidence):
            matched_hard_b[sig].append(pair.idx_b)
        ev = dict(pair.candidate.evidence)
        if pair.alternatives:
            ev["alternative_count"] = str(len(pair.alternatives))
        row_matches.append(
            MatchResult(
                tier=pair.tier,
                reason_code=pair.reason_code,
                reason_detail=format_message(pair.reason_code.value, "vi"),
                a_ref=ra.ref,
                b_ref=rb.ref,
                a_name=ra.name,
                b_name=rb.name,
                a_amount=ra.amount,
                b_amount=rb.amount,
                amount_diff=pair.candidate.amount_diff,
                date_diff_days=pair.candidate.date_diff_days,
                score=pair.candidate.total_score,
                alternatives=pair.alternatives,
                evidence=ev,
                level="row",
                a_group_id=ra.group_id,
                b_group_id=rb.group_id,
                currency=pair.candidate.compared_currency or ra.currency,
                a_currency=ra.currency,
                b_currency=rb.currency,
                a_fx_rate=ra.fx_rate,
                b_fx_rate=rb.fx_rate,
            )
        )

    # Classify unmatched A rows: R-RED-DUPLICATE vs R-RED-MISSING-IN-B
    for idx_a in sorted(set(demoted_unmatched_a), key=lambda i: canon_a[i]):
        ra = active_a[idx_a]
        id_a = _internal_identity_key(ra)
        dup_of: str | None = duplicate_a_idx.get(idx_a)
        if dup_of is None and id_a is not None:
            if id_a in seen_id_a:
                dup_of = seen_id_a[id_a]
            else:
                seen_id_a[id_a] = ra.ref
        if dup_of is None:
            for sig in sorted(_hard_key_signatures(ra, cfg.pnr_hard_key_min_confidence)):
                for m_idx in matched_hard_a.get(sig, ()):
                    if _same_amount_within_yellow(ra, active_a[m_idx], cfg):
                        dup_of = active_a[m_idx].ref
                        break
                if dup_of is not None:
                    break

        reason = ReasonCode.R_RED_DUPLICATE if dup_of is not None else ReasonCode.R_RED_MISSING_IN_B
        ev = {"duplicate_of": dup_of} if dup_of is not None else {"source_ref": ra.ref}
        row_matches.append(
            MatchResult(
                tier=MatchTier.RED,
                reason_code=reason,
                reason_detail=format_message(reason.value, "vi"),
                a_ref=ra.ref,
                a_name=ra.name,
                a_amount=ra.amount,
                score=_ZERO,
                evidence=ev,
                level="row",
                a_group_id=ra.group_id,
                currency=ra.currency,
                a_currency=ra.currency,
                a_fx_rate=ra.fx_rate,
            )
        )

    # Classify unmatched B rows: R-RED-DUPLICATE vs R-RED-MISSING-IN-A
    for idx_b in sorted(set(demoted_unmatched_b), key=lambda j: canon_b[j]):
        rb = active_b[idx_b]
        id_b = _internal_identity_key(rb)
        dup_of_b: str | None = duplicate_b_idx.get(idx_b)
        if dup_of_b is None and id_b is not None:
            if id_b in seen_id_b:
                dup_of_b = seen_id_b[id_b]
            else:
                seen_id_b[id_b] = rb.ref
        if dup_of_b is None:
            for sig in sorted(_hard_key_signatures(rb, cfg.pnr_hard_key_min_confidence)):
                for m_idx in matched_hard_b.get(sig, ()):
                    if _same_amount_within_yellow(rb, active_b[m_idx], cfg):
                        dup_of_b = active_b[m_idx].ref
                        break
                if dup_of_b is not None:
                    break

        reason_b = (
            ReasonCode.R_RED_DUPLICATE if dup_of_b is not None else ReasonCode.R_RED_MISSING_IN_A
        )
        ev_b = {"duplicate_of": dup_of_b} if dup_of_b is not None else {"source_ref": rb.ref}
        row_matches.append(
            MatchResult(
                tier=MatchTier.RED,
                reason_code=reason_b,
                reason_detail=format_message(reason_b.value, "vi"),
                b_ref=rb.ref,
                b_name=rb.name,
                b_amount=rb.amount,
                score=_ZERO,
                evidence=ev_b,
                level="row",
                b_group_id=rb.group_id,
                currency=rb.currency,
                b_currency=rb.currency,
                b_fx_rate=rb.fx_rate,
            )
        )

    row_matches.sort(key=_match_sort_key)

    # Step D: Group-level reconciliation (1-to-many & many-to-1) on active rows only
    group_matches: list[MatchResult] = []
    counts_a: dict[str, int] = defaultdict(int)
    counts_b: dict[str, int] = defaultdict(int)
    for r in active_a:
        if r.group_id:
            counts_a[r.group_id] += 1
    for r in active_b:
        if r.group_id:
            counts_b[r.group_id] += 1

    has_multi_group = any(c > 1 for c in counts_a.values()) or any(c > 1 for c in counts_b.values())
    if cfg.reconcile_groups and has_multi_group and active_a and active_b:
        grp_a, members_a = _aggregate_group_rows(active_a, source_label="a")
        grp_b, members_b = _aggregate_group_rows(active_b, source_label="b")
        g_blocking = generate_candidates(grp_a, grp_b, cfg)
        g_scored = score_candidates(grp_a, grp_b, g_blocking.pairs, cfg)
        g_outcome = assign_global(grp_a, grp_b, g_scored, cfg)

        for gp in g_outcome.assigned:
            ga = grp_a[gp.idx_a]
            gb = grp_b[gp.idx_b]
            gid_a = ga.group_id or ga.ref
            gid_b = gb.group_id or gb.ref
            ev_g = dict(gp.candidate.evidence)
            ev_g["member_refs_a"] = ", ".join(members_a.get(gid_a, ()))
            ev_g["member_refs_b"] = ", ".join(members_b.get(gid_b, ()))
            group_matches.append(
                MatchResult(
                    tier=gp.tier,
                    reason_code=gp.reason_code,
                    reason_detail=format_message(gp.reason_code.value, "vi"),
                    a_ref=ga.ref,
                    b_ref=gb.ref,
                    a_name=ga.name,
                    b_name=gb.name,
                    a_amount=ga.amount,
                    b_amount=gb.amount,
                    amount_diff=gp.candidate.amount_diff,
                    date_diff_days=gp.candidate.date_diff_days,
                    score=gp.candidate.total_score,
                    alternatives=gp.alternatives,
                    evidence=ev_g,
                    level="group",
                    a_group_id=gid_a,
                    b_group_id=gid_b,
                    currency=gp.candidate.compared_currency or ga.currency,
                    a_currency=ga.currency,
                    b_currency=gb.currency,
                    a_fx_rate=ga.fx_rate,
                    b_fx_rate=gb.fx_rate,
                    a_member_refs=tuple(sorted(members_a.get(gid_a, ()))),
                    b_member_refs=tuple(sorted(members_b.get(gid_b, ()))),
                )
            )
        for ga_idx in g_outcome.unmatched_a:
            ga = grp_a[ga_idx]
            gid_a = ga.group_id or ga.ref
            group_matches.append(
                MatchResult(
                    tier=MatchTier.RED,
                    reason_code=ReasonCode.R_RED_MISSING_IN_B,
                    reason_detail=format_message("R-RED-MISSING-IN-B", "vi"),
                    a_ref=ga.ref,
                    a_name=ga.name,
                    a_amount=ga.amount,
                    score=_ZERO,
                    evidence={"member_refs_a": ", ".join(members_a.get(gid_a, ()))},
                    level="group",
                    a_group_id=gid_a,
                    currency=ga.currency,
                    a_currency=ga.currency,
                    a_fx_rate=ga.fx_rate,
                    a_member_refs=tuple(sorted(members_a.get(gid_a, ()))),
                )
            )
        for gb_idx in g_outcome.unmatched_b:
            gb = grp_b[gb_idx]
            gid_b = gb.group_id or gb.ref
            group_matches.append(
                MatchResult(
                    tier=MatchTier.RED,
                    reason_code=ReasonCode.R_RED_MISSING_IN_A,
                    reason_detail=format_message("R-RED-MISSING-IN-A", "vi"),
                    b_ref=gb.ref,
                    b_name=gb.name,
                    b_amount=gb.amount,
                    score=_ZERO,
                    evidence={"member_refs_b": ", ".join(members_b.get(gid_b, ()))},
                    level="group",
                    b_group_id=gid_b,
                    currency=gb.currency,
                    b_currency=gb.currency,
                    b_fx_rate=gb.fx_rate,
                    b_member_refs=tuple(sorted(members_b.get(gid_b, ()))),
                )
            )
        group_matches.sort(key=_match_sort_key)

    row_matches_with_ids = tuple(
        m.model_copy(update={"match_id": f"M-{idx:06d}"})
        for idx, m in enumerate(row_matches, start=1)
    )
    group_matches_with_ids = tuple(
        g.model_copy(update={"match_id": f"G-{idx:06d}"})
        for idx, g in enumerate(group_matches, start=1)
    )

    stored_rows_a = tuple(sorted(norm_a, key=canonical_row_key))
    stored_rows_b = tuple(sorted(norm_b, key=canonical_row_key))
    input_hash = compute_recon_input_hash(stored_rows_a, stored_rows_b, cfg)

    all_findings = sorted(
        [*chain_a.findings, *chain_b.findings],
        key=lambda f: (f.code, f.severity.value, f.source_ref, f.message_en),
    )

    total_a = _total_amount_vnd(active_a)
    total_b = _total_amount_vnd(active_b)
    with money_context():
        total_diff = total_a - total_b

    summary = ReconSummary(
        rows_a_count=len(active_a),
        rows_b_count=len(active_b),
        skipped_summary_a=skipped_a,
        skipped_summary_b=skipped_b,
        excluded_replaced_a=len(chain_a.excluded_results),
        excluded_replaced_b=len(chain_b.excluded_results),
        green_count=sum(1 for m in row_matches_with_ids if m.tier == MatchTier.GREEN),
        yellow_count=sum(1 for m in row_matches_with_ids if m.tier == MatchTier.YELLOW),
        red_count=sum(1 for m in row_matches_with_ids if m.tier == MatchTier.RED),
        group_green_count=sum(1 for m in group_matches_with_ids if m.tier == MatchTier.GREEN),
        group_yellow_count=sum(1 for m in group_matches_with_ids if m.tier == MatchTier.YELLOW),
        group_red_count=sum(1 for m in group_matches_with_ids if m.tier == MatchTier.RED),
        total_amount_a=total_a,
        total_amount_b=total_b,
        total_diff=total_diff,
        candidate_pairs_evaluated=blocking.stats.candidate_count,
    )
    return ReconResult(
        row_matches=row_matches_with_ids,
        group_matches=group_matches_with_ids,
        findings=tuple(all_findings),
        summary=summary,
        config=cfg,
        rows_a=stored_rows_a,
        rows_b=stored_rows_b,
        input_hash=input_hash,
    )


def reconcile_invoices_and_rows(
    invoices: Sequence[Invoice],
    rows: Sequence[Row],
    *,
    config: ReconConfig | None = None,
    party_side: Literal["buyer", "seller"] = "seller",
    granularity: Literal["invoice", "line"] = "invoice",
    invoices_on_side: Literal["a", "b"] = "a",
) -> ReconResult:
    """Reconcile a batch of XML ``Invoice`` models against normalized spreadsheet ``Row``s."""
    xml_rows = normalize_invoices(invoices, party_side=party_side, granularity=granularity)
    if invoices_on_side == "a":
        return reconcile_rows(xml_rows, rows, config=config, invoices_a=invoices)
    return reconcile_rows(rows, xml_rows, config=config, invoices_b=invoices)


def _coerce_source(
    source: SourceLoadResult | Sequence[Invoice] | Sequence[Row],
    *,
    party_side: Literal["buyer", "seller"],
    granularity: Literal["invoice", "line"],
) -> tuple[tuple[Row, ...], tuple[Invoice, ...]]:
    if isinstance(source, SourceLoadResult):
        return normalize_source_result(source), ()
    if not source:
        return (), ()
    first = source[0]
    if isinstance(first, Invoice):
        inv_seq = tuple(item for item in source if isinstance(item, Invoice))
        return (
            normalize_invoices(inv_seq, party_side=party_side, granularity=granularity),
            inv_seq,
        )
    row_seq = tuple(item for item in source if isinstance(item, Row))
    return row_seq, ()


def reconcile_sources(
    source_a: SourceLoadResult | Sequence[Invoice] | Sequence[Row],
    source_b: SourceLoadResult | Sequence[Invoice] | Sequence[Row],
    *,
    config: ReconConfig | None = None,
    party_side: Literal["buyer", "seller"] = "seller",
    granularity: Literal["invoice", "line"] = "invoice",
) -> ReconResult:
    """Reconcile any mix of ``SourceLoadResult``, ``Invoice[]``, or ``Row[]``."""
    rows_a, invs_a = _coerce_source(source_a, party_side=party_side, granularity=granularity)
    rows_b, invs_b = _coerce_source(source_b, party_side=party_side, granularity=granularity)
    return reconcile_rows(
        rows_a,
        rows_b,
        config=config,
        invoices_a=invs_a,
        invoices_b=invs_b,
    )


__all__ = [
    "reconcile_invoices_and_rows",
    "reconcile_rows",
    "reconcile_sources",
]
