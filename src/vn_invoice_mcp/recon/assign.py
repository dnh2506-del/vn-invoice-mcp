"""Global 1-to-1 assignment using exact integer Hungarian (Kuhn-Munkres) and greedy fallback.

Invariants:
- ZERO Python ``float`` usage (all Hungarian weights and costs are exact Python ``int``).
- Connected components <= ``hungarian_max_component_size`` (default 12) are solved optimally via
  pure-Python Kuhn-Munkres; dummy-padded and zero/below-threshold edges are strictly filtered out.
- Larger components use deterministic greedy ordered by ``(-tier_rank, -score, canon_a, canon_b)``.
- Two-sided competing ambiguity (``top1 - top2 < multi_candidate_gap`` on either A or B, including
  identical symmetric ties) downgrades ``GREEN``/``YELLOW`` to ``R-YELLOW-MULTI-CANDIDATE`` with
  1..3 deterministically sorted alternative candidates.
- 100% two-way permutation-invariant regardless of input ordering of A or B.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from vn_invoice_mcp.core.money import money_context
from vn_invoice_mcp.models.recon import (
    CandidateScore,
    MatchTier,
    ReasonCode,
    ReconConfig,
    Row,
)
from vn_invoice_mcp.recon.normalize import canonical_row_key
from vn_invoice_mcp.recon.scoring import ScoredCandidate

_TIER_RANK: dict[MatchTier, int] = {
    MatchTier.GREEN: 3,
    MatchTier.YELLOW: 2,
    MatchTier.RED: 1,
}
_TIER_STRIDE = 100_000
_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class AssignedPair:
    """Single globally assigned 1-to-1 match after ambiguity checking."""

    idx_a: int
    idx_b: int
    tier: MatchTier
    reason_code: ReasonCode
    candidate: CandidateScore
    alternatives: tuple[CandidateScore, ...]


@dataclass(frozen=True, slots=True)
class AssignmentOutcome:
    """Complete assignment output separating matched pairs from unmatched row indices."""

    assigned: tuple[AssignedPair, ...]
    unmatched_a: tuple[int, ...]
    unmatched_b: tuple[int, ...]


def hungarian_min_cost(cost: Sequence[Sequence[int]]) -> list[int]:
    """Solve square ``n x n`` integer min-cost assignment via Kuhn-Munkres (O(n^3), 0 float).

    Returns a list ``col_for_row`` of length ``n`` where row ``i`` is assigned to column
    ``col_for_row[i]``.
    """
    n = len(cost)
    if n == 0:
        return []
    inf = sum(max(row) for row in cost) + 1
    u = [0] * (n + 1)
    v = [0] * (n + 1)
    p = [0] * (n + 1)
    way = [0] * (n + 1)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            cost_row = cost[i0 - 1]
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost_row[j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    result = [0] * n
    for j in range(1, n + 1):
        if p[j] != 0:
            result[p[j] - 1] = j - 1
    return result


def hungarian_max_weight(weights: Sequence[Sequence[int]]) -> list[tuple[int, int]]:
    """Solve rectangular non-negative integer max-weight assignment with dummy/zero filtering.

    Pads to a square ``n x n`` matrix with ``0``s, converts to min-cost ``max_w - w``, solves via
    ``hungarian_min_cost``, and strictly discards any assignment targeting a padded dummy index or
    a zero/negative-weight edge.
    """
    nrows = len(weights)
    if nrows == 0:
        return []
    ncols = max((len(row) for row in weights), default=0)
    if ncols == 0:
        return []

    max_w = max((w for row in weights for w in row), default=0)
    if max_w <= 0:
        return []

    n = max(nrows, ncols)
    cost: list[list[int]] = []
    for r in range(n):
        src_row = weights[r] if r < nrows else ()
        cost_row = [max_w - (src_row[c] if c < len(src_row) else 0) for c in range(n)]
        cost.append(cost_row)

    col_for_row = hungarian_min_cost(cost)
    pairs: list[tuple[int, int]] = []
    for r in range(nrows):
        c = col_for_row[r]
        if c < ncols and c < len(weights[r]) and weights[r][c] > 0:
            pairs.append((r, c))
    return pairs


def _edge_int_weight(scored: ScoredCandidate) -> int:
    tier_rank = _TIER_RANK[scored.tier]
    with money_context():
        score_int = int((scored.candidate.total_score * _HUNDRED).to_integral_value(ROUND_HALF_UP))
    return tier_rank * _TIER_STRIDE + score_int


def _connected_components(
    edges: Sequence[ScoredCandidate],
) -> list[tuple[list[int], list[int], list[ScoredCandidate]]]:
    adj_a: dict[int, list[int]] = defaultdict(list)
    adj_b: dict[int, list[int]] = defaultdict(list)
    edges_by_a: dict[int, list[ScoredCandidate]] = defaultdict(list)
    for sc in edges:
        adj_a[sc.idx_a].append(sc.idx_b)
        adj_b[sc.idx_b].append(sc.idx_a)
        edges_by_a[sc.idx_a].append(sc)

    visited_a: set[int] = set()
    visited_b: set[int] = set()
    components: list[tuple[list[int], list[int], list[ScoredCandidate]]] = []

    for start_a in sorted(adj_a):
        if start_a in visited_a:
            continue
        comp_a: list[int] = []
        comp_b: list[int] = []
        queue: deque[tuple[str, int]] = deque([("a", start_a)])
        visited_a.add(start_a)
        while queue:
            side, node = queue.popleft()
            if side == "a":
                comp_a.append(node)
                for nb in adj_a[node]:
                    if nb not in visited_b:
                        visited_b.add(nb)
                        queue.append(("b", nb))
            else:
                comp_b.append(node)
                for na in adj_b[node]:
                    if na not in visited_a:
                        visited_a.add(na)
                        queue.append(("a", na))
        comp_edges: list[ScoredCandidate] = []
        for a_idx in comp_a:
            comp_edges.extend(edges_by_a[a_idx])
        components.append((comp_a, comp_b, comp_edges))
    return components


def assign_global(
    rows_a: Sequence[Row],
    rows_b: Sequence[Row],
    scored_candidates: Sequence[ScoredCandidate],
    config: ReconConfig | None = None,
) -> AssignmentOutcome:
    """Globally assign 1-to-1 pairs with exact Hungarian for small clusters and greedy for large."""
    cfg = config if config is not None else ReconConfig()
    canon_a = [canonical_row_key(r) for r in rows_a]
    canon_b = [canonical_row_key(r) for r in rows_b]

    eligible = [sc for sc in scored_candidates if sc.candidate.total_score >= cfg.min_match_score]
    if not eligible:
        unmatched_a = tuple(sorted(range(len(rows_a)), key=lambda i: canon_a[i]))
        unmatched_b = tuple(sorted(range(len(rows_b)), key=lambda j: canon_b[j]))
        return AssignmentOutcome(assigned=(), unmatched_a=unmatched_a, unmatched_b=unmatched_b)

    by_a: dict[int, list[ScoredCandidate]] = defaultdict(list)
    by_b: dict[int, list[ScoredCandidate]] = defaultdict(list)
    for sc in eligible:
        by_a[sc.idx_a].append(sc)
        by_b[sc.idx_b].append(sc)

    for a_idx in by_a:
        by_a[a_idx].sort(
            key=lambda sc: (
                -sc.candidate.total_score,
                -_TIER_RANK[sc.tier],
                canon_b[sc.idx_b],
                canon_a[sc.idx_a],
            )
        )
    for b_idx in by_b:
        by_b[b_idx].sort(
            key=lambda sc: (
                -sc.candidate.total_score,
                -_TIER_RANK[sc.tier],
                canon_a[sc.idx_a],
                canon_b[sc.idx_b],
            )
        )

    edge_lookup: dict[tuple[int, int], ScoredCandidate] = {}
    for sc in eligible:
        key = (sc.idx_a, sc.idx_b)
        existing = edge_lookup.get(key)
        if existing is None or _edge_int_weight(sc) > _edge_int_weight(existing):
            edge_lookup[key] = sc

    chosen_edges: list[ScoredCandidate] = []
    for comp_a, comp_b, comp_edges in _connected_components(eligible):
        comp_a_sorted = sorted(comp_a, key=lambda i: canon_a[i])
        comp_b_sorted = sorted(comp_b, key=lambda j: canon_b[j])

        if max(len(comp_a_sorted), len(comp_b_sorted)) <= cfg.hungarian_max_component_size:
            weights: list[list[int]] = []
            for a_idx in comp_a_sorted:
                w_row: list[int] = []
                for b_idx in comp_b_sorted:
                    sc_opt = edge_lookup.get((a_idx, b_idx))
                    w_row.append(_edge_int_weight(sc_opt) if sc_opt is not None else 0)
                weights.append(w_row)
            for local_r, local_c in hungarian_max_weight(weights):
                a_idx = comp_a_sorted[local_r]
                b_idx = comp_b_sorted[local_c]
                chosen_edges.append(edge_lookup[(a_idx, b_idx)])
        else:
            sorted_edges = sorted(
                comp_edges,
                key=lambda sc: (
                    -_TIER_RANK[sc.tier],
                    -sc.candidate.total_score,
                    canon_a[sc.idx_a],
                    canon_b[sc.idx_b],
                ),
            )
            used_a: set[int] = set()
            used_b: set[int] = set()
            for sc in sorted_edges:
                if sc.idx_a in used_a or sc.idx_b in used_b:
                    continue
                used_a.add(sc.idx_a)
                used_b.add(sc.idx_b)
                chosen_edges.append(sc)

    assigned_pairs: list[AssignedPair] = []
    matched_a: set[int] = set()
    matched_b: set[int] = set()
    gap = cfg.multi_candidate_gap

    for sc in chosen_edges:
        matched_a.add(sc.idx_a)
        matched_b.add(sc.idx_b)
        cands_a = by_a[sc.idx_a]
        cands_b = by_b[sc.idx_b]
        score = sc.candidate.total_score

        ambiguous_a = len(cands_a) >= 2 and (
            (cands_a[0].candidate.total_score - cands_a[1].candidate.total_score) < gap
            or any(
                abs(score - other.candidate.total_score) < gap
                for other in cands_a
                if other.idx_b != sc.idx_b
            )
        )
        ambiguous_b = len(cands_b) >= 2 and (
            (cands_b[0].candidate.total_score - cands_b[1].candidate.total_score) < gap
            or any(
                abs(score - other.candidate.total_score) < gap
                for other in cands_b
                if other.idx_a != sc.idx_a
            )
        )
        is_ambiguous = ambiguous_a or ambiguous_b

        tier = sc.tier
        reason = sc.reason_code
        if is_ambiguous and tier in (MatchTier.GREEN, MatchTier.YELLOW):
            tier = MatchTier.YELLOW
            reason = ReasonCode.R_YELLOW_MULTI_CANDIDATE

        alt_map: dict[tuple[int, int], ScoredCandidate] = {}
        if tier == MatchTier.YELLOW and cfg.max_alternatives > 0:
            for other in cands_a:
                if other.idx_b != sc.idx_b:
                    alt_map[(other.idx_a, other.idx_b)] = other
            for other in cands_b:
                if other.idx_a != sc.idx_a:
                    alt_map[(other.idx_a, other.idx_b)] = other
        sorted_alts = sorted(
            alt_map.values(),
            key=lambda alt: (
                -alt.candidate.total_score,
                canon_a[alt.idx_a],
                canon_b[alt.idx_b],
            ),
        )[: cfg.max_alternatives]

        assigned_pairs.append(
            AssignedPair(
                idx_a=sc.idx_a,
                idx_b=sc.idx_b,
                tier=tier,
                reason_code=reason,
                candidate=sc.candidate,
                alternatives=tuple(alt.candidate for alt in sorted_alts),
            )
        )

    assigned_pairs.sort(
        key=lambda item: (
            _TIER_RANK[item.tier],
            -item.candidate.total_score,
            item.reason_code.value,
            canon_a[item.idx_a],
            canon_b[item.idx_b],
        )
    )
    unmatched_a = tuple(
        sorted((i for i in range(len(rows_a)) if i not in matched_a), key=lambda i: canon_a[i])
    )
    unmatched_b = tuple(
        sorted((j for j in range(len(rows_b)) if j not in matched_b), key=lambda j: canon_b[j])
    )
    return AssignmentOutcome(
        assigned=tuple(assigned_pairs),
        unmatched_a=unmatched_a,
        unmatched_b=unmatched_b,
    )


__all__ = [
    "AssignedPair",
    "AssignmentOutcome",
    "assign_global",
    "hungarian_max_weight",
    "hungarian_min_cost",
]
