"""Batch and sequence audit rules (`A007`, `A011` sequence, `A015`, `A018`, `A019`).

All checks are pure functions that normalize `SHDon` via `normalize_invoice_number`
(`lstrip('0') or '0'`) for matching/ordering while preserving raw `SHDon` in outputs.
Results are canonically ordered and invariant to input list permutation.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from vn_invoice_mcp.audit.rules import AuditConfig, sort_findings
from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.core.ids import normalize_invoice_number, normalize_tax_code
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice, RelatedInvoiceKind

NormalizedIdentity = tuple[str, str, str, str]
SeriesKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class SeriesAuditOutcome:
    """Batch-level findings mapped per invoice index plus replaced root identity keys."""

    findings_by_index: dict[int, tuple[Finding, ...]]
    batch_findings: tuple[Finding, ...]
    replaced_keys: frozenset[NormalizedIdentity]


def _series_key(invoice: Invoice) -> SeriesKey | None:
    seller = normalize_tax_code(invoice.seller.tax_code or "")
    template = (invoice.template_code or "").strip().upper()
    series = (invoice.series or "").strip().upper()
    if not (seller and template and series):
        return None
    return (seller, template, series)


def _invoice_ref(invoice: Invoice, suffix: str = "") -> str:
    base = invoice.file or "|".join(invoice.normalized_identity_key) or "invoice"
    return f"{base}{suffix}" if suffix else base


def _target_identity_key(invoice: Invoice) -> NormalizedIdentity | None:
    rel = invoice.related_invoice
    if rel is None:
        return None
    seller = normalize_tax_code(invoice.seller.tax_code or "")
    template = (rel.template_code or invoice.template_code or "").strip().upper()
    series = (rel.series or invoice.series or "").strip().upper()
    number = normalize_invoice_number(rel.number)
    return (seller, template, series, number)


def check_a007_duplicate_identities(
    invoices: Sequence[Invoice],
) -> dict[int, list[Finding]]:
    """A007: Flag duplicate normalized `(seller_mst, template, series, number)` keys."""
    groups: dict[NormalizedIdentity, list[int]] = defaultdict(list)
    for idx, inv in enumerate(invoices):
        key = inv.normalized_identity_key
        if all(key):
            groups[key].append(idx)

    out: dict[int, list[Finding]] = defaultdict(list)
    for key in sorted(groups):
        indices = groups[key]
        if len(indices) < 2:
            continue
        all_files = sorted(invoices[i].file or f"index#{i}" for i in indices)
        key_label = "|".join(key)
        for idx in indices:
            inv = invoices[idx]
            others = [invoices[j].file or f"index#{j}" for j in indices if j != idx]
            out[idx].append(
                build_finding(
                    "A007",
                    evidence={
                        "rule": "A007",
                        "normalized_key": key_label,
                        "raw_number": inv.number or "",
                        "actual": f"duplicate ({len(indices)}): {', '.join(all_files)}",
                        "expected": "unique invoice identity key",
                        "other_files": ", ".join(sorted(others)),
                        "xpath": "/DLHDon/TTChung/SHDon",
                    },
                    source_ref=_invoice_ref(inv, ":/TTChung/SHDon"),
                )
            )
    return out


def check_a015_and_date_sequence(
    invoices: Sequence[Invoice],
    *,
    check_date_sequence: bool = True,
) -> dict[int, list[Finding]]:
    """A015 (number gaps) & A011 (date-sequence inversion) within `(seller, template, series)`."""
    by_series: dict[SeriesKey, dict[int, list[tuple[int, Invoice]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for idx, inv in enumerate(invoices):
        skey = _series_key(inv)
        if skey is None:
            continue
        norm_num = normalize_invoice_number(inv.number)
        if not norm_num.isdigit():
            continue
        num_int = int(norm_num)
        if num_int <= 0:
            continue
        by_series[skey][num_int].append((idx, inv))

    out: dict[int, list[Finding]] = defaultdict(list)
    for skey in sorted(by_series):
        num_map = by_series[skey]
        sorted_nums = sorted(num_map)
        series_label = "|".join(skey)

        for num_list in num_map.values():
            num_list.sort(key=lambda item: (item[1].file, item[0]))

        for prev_num, curr_num in itertools.pairwise(sorted_nums):
            if curr_num - prev_num > 1:
                prev_inv = num_map[prev_num][0][1]
                curr_idx, curr_inv = num_map[curr_num][0]
                gap_start = prev_num + 1
                gap_end = curr_num - 1
                expected_range = (
                    str(gap_start) if gap_start == gap_end else f"{gap_start}..{gap_end}"
                )
                out[curr_idx].append(
                    build_finding(
                        "A015",
                        evidence={
                            "rule": "A015",
                            "series_key": series_label,
                            "prev_raw_number": prev_inv.number or str(prev_num),
                            "curr_raw_number": curr_inv.number or str(curr_num),
                            "actual": (
                                f"{prev_inv.number or prev_num} -> {curr_inv.number or curr_num}"
                            ),
                            "expected": f"continuous sequence (missing {expected_range})",
                            "missing_count": str(curr_num - prev_num - 1),
                            "xpath": "/DLHDon/TTChung/SHDon",
                        },
                        source_ref=_invoice_ref(curr_inv, ":/TTChung/SHDon"),
                    )
                )

        if check_date_sequence:
            max_date_seen: date | None = None
            max_date_raw_num = ""
            for num_int in sorted_nums:
                entries = num_map[num_int]
                for curr_idx, curr_inv in entries:
                    if (
                        curr_inv.issue_date is not None
                        and max_date_seen is not None
                        and curr_inv.issue_date < max_date_seen
                    ):
                        out[curr_idx].append(
                            build_finding(
                                "A011",
                                evidence={
                                    "rule": "A011",
                                    "check": "date_sequence_inversion",
                                    "series_key": series_label,
                                    "raw_number": curr_inv.number or str(num_int),
                                    "prev_raw_number": max_date_raw_num,
                                    "actual": curr_inv.issue_date.isoformat(),
                                    "expected": f">= {max_date_seen.isoformat()}",
                                    "xpath": "/DLHDon/TTChung/NLap",
                                },
                                source_ref=_invoice_ref(curr_inv, ":/TTChung/NLap"),
                            )
                        )
                dated_in_bucket = [
                    (inv.issue_date, inv.number or str(num_int))
                    for _, inv in entries
                    if inv.issue_date is not None
                ]
                if dated_in_bucket:
                    bucket_max_date, bucket_raw_num = max(dated_in_bucket, key=lambda pair: pair[0])
                    if max_date_seen is None or bucket_max_date > max_date_seen:
                        max_date_seen = bucket_max_date
                        max_date_raw_num = bucket_raw_num

    return out


def check_a018_duplicate_content_hash(
    invoices: Sequence[Invoice],
) -> dict[int, list[Finding]]:
    """A018: Flag distinct invoice identities sharing identical normalized `content_hash`."""
    by_hash: dict[str, list[int]] = defaultdict(list)
    for idx, inv in enumerate(invoices):
        if inv.content_hash:
            by_hash[inv.content_hash].append(idx)

    out: dict[int, list[Finding]] = defaultdict(list)
    for content_hash in sorted(by_hash):
        indices = by_hash[content_hash]
        distinct_keys = {invoices[i].normalized_identity_key for i in indices}
        if len(distinct_keys) < 2:
            continue
        all_numbers = sorted(
            invoices[i].number or "|".join(invoices[i].normalized_identity_key) for i in indices
        )
        for idx in indices:
            inv = invoices[idx]
            others = sorted(
                invoices[j].file or invoices[j].number or f"index#{j}" for j in indices if j != idx
            )
            out[idx].append(
                build_finding(
                    "A018",
                    evidence={
                        "rule": "A018",
                        "content_hash": content_hash,
                        "raw_number": inv.number or "",
                        "actual": (
                            f"{len(distinct_keys)} invoices share hash: {', '.join(all_numbers)}"
                        ),
                        "expected": "distinct business content per invoice number",
                        "other_files": ", ".join(others),
                        "xpath": "/DLHDon",
                    },
                    source_ref=_invoice_ref(inv),
                )
            )
    return out


def _trace_root_key(
    start_idx: int,
    invoices: Sequence[Invoice],
    key_to_indices: dict[NormalizedIdentity, list[int]],
) -> tuple[NormalizedIdentity, bool]:
    """Trace transitive `related_invoice` pointers to the root key; return `(root, has_cycle)`."""
    visited: set[NormalizedIdentity] = set()
    start_inv = invoices[start_idx]
    start_key = start_inv.normalized_identity_key
    if all(start_key):
        visited.add(start_key)

    curr_inv = start_inv
    while curr_inv.related_invoice is not None:
        target = _target_identity_key(curr_inv)
        if target is None or not all(target):
            return curr_inv.normalized_identity_key, False
        if target in visited:
            return target, True
        visited.add(target)
        parent_indices = key_to_indices.get(target)
        if not parent_indices:
            return target, False
        curr_inv = invoices[parent_indices[0]]
    return curr_inv.normalized_identity_key, False


def check_a019_related_chains(
    invoices: Sequence[Invoice],
) -> tuple[dict[int, list[Finding]], frozenset[NormalizedIdentity]]:
    """A019: Validate replacement/adjustment references and TT 91/2026 Art. 10 consistency."""
    key_to_indices: dict[NormalizedIdentity, list[int]] = defaultdict(list)
    for idx, inv in enumerate(invoices):
        key = inv.normalized_identity_key
        if all(key):
            key_to_indices[key].append(idx)

    out: dict[int, list[Finding]] = defaultdict(list)
    replaced_keys: set[NormalizedIdentity] = set()
    chain_kinds: dict[NormalizedIdentity, set[RelatedInvoiceKind]] = defaultdict(set)
    chain_members: dict[NormalizedIdentity, list[int]] = defaultdict(list)

    for idx, inv in enumerate(invoices):
        rel = inv.related_invoice
        if rel is None:
            continue
        target = _target_identity_key(inv)
        ref = _invoice_ref(inv, ":/TTChung/TTHDLQuan")

        if target is None or not all(target):
            out[idx].append(
                build_finding(
                    "A019",
                    evidence={
                        "rule": "A019",
                        "issue": "incomplete_related_reference",
                        "related_kind": rel.kind.value,
                        "actual": rel.number or "",
                        "expected": "complete TTHDLQuan (template, series, number)",
                        "xpath": "/DLHDon/TTChung/TTHDLQuan",
                    },
                    source_ref=ref,
                )
            )
            continue

        target_label = "|".join(target)
        if rel.kind == RelatedInvoiceKind.REPLACE:
            replaced_keys.add(target)

        root_key, has_cycle = _trace_root_key(idx, invoices, key_to_indices)
        if has_cycle:
            out[idx].append(
                build_finding(
                    "A019",
                    evidence={
                        "rule": "A019",
                        "issue": "cyclic_reference",
                        "related_kind": rel.kind.value,
                        "target_key": target_label,
                        "actual": f"cyclic TTHDLQuan pointing to {target_label}",
                        "expected": "acyclic correction chain",
                        "xpath": "/DLHDon/TTChung/TTHDLQuan",
                    },
                    source_ref=ref,
                )
            )
            continue

        if target not in key_to_indices:
            out[idx].append(
                build_finding(
                    "A019",
                    evidence={
                        "rule": "A019",
                        "issue": "missing_root_invoice",
                        "related_kind": rel.kind.value,
                        "target_key": target_label,
                        "raw_target_number": rel.number or "",
                        "actual": f"target {target_label} not found in batch",
                        "expected": "referenced original invoice present in batch",
                        "xpath": "/DLHDon/TTChung/TTHDLQuan",
                    },
                    source_ref=ref,
                )
            )

        if rel.kind in (RelatedInvoiceKind.ADJUST, RelatedInvoiceKind.REPLACE):
            chain_kinds[root_key].add(rel.kind)
            chain_members[root_key].append(idx)

    for target_key in sorted(replaced_keys):
        for orig_idx in key_to_indices.get(target_key, ()):
            orig = invoices[orig_idx]
            if orig.total_payable is not None and orig.total_payable != Decimal("0"):
                out[orig_idx].append(
                    build_finding(
                        "A019",
                        evidence={
                            "rule": "A019",
                            "issue": "replaced_root_active",
                            "normalized_key": "|".join(target_key),
                            "raw_number": orig.number or "",
                            "actual": f"total_payable={format(orig.total_payable, 'f')} active",
                            "expected": "replaced invoice excluded from payable totals",
                            "xpath": "/DLHDon/NDHDon/TToan/TgTTTBSo",
                        },
                        source_ref=_invoice_ref(orig, ":/NDHDon/TToan/TgTTTBSo"),
                    )
                )

    for root_key in sorted(chain_kinds):
        kinds = chain_kinds[root_key]
        if RelatedInvoiceKind.ADJUST in kinds and RelatedInvoiceKind.REPLACE in kinds:
            root_label = "|".join(root_key)
            for member_idx in chain_members[root_key]:
                member = invoices[member_idx]
                out[member_idx].append(
                    build_finding(
                        "A019",
                        evidence={
                            "rule": "A019",
                            "issue": "mixed_correction_chain_tt91",
                            "root_key": root_label,
                            "actual": "mixed ADJUST and REPLACE on same root",
                            "expected": (
                                "consistent TT 91/2026 Art. 10 chain (ADJUST-only or REPLACE-only)"
                            ),
                            "xpath": "/DLHDon/TTChung/TTHDLQuan",
                        },
                        source_ref=_invoice_ref(member, ":/TTChung/TTHDLQuan"),
                    )
                )

    return out, frozenset(replaced_keys)


def run_series_rules(
    invoices: Sequence[Invoice],
    config: AuditConfig | None = None,
) -> SeriesAuditOutcome:
    """Run all batch/series rules (`A007`, `A011` seq, `A015`, `A018`, `A019`)."""
    cfg = config if config is not None else AuditConfig()
    merged: dict[int, list[Finding]] = defaultdict(list)

    for source in (
        check_a007_duplicate_identities(invoices),
        check_a015_and_date_sequence(invoices, check_date_sequence=cfg.check_date_sequence),
        check_a018_duplicate_content_hash(invoices),
    ):
        for idx, items in source.items():
            merged[idx].extend(items)

    a019_findings, replaced_keys = check_a019_related_chains(invoices)
    for idx, items in a019_findings.items():
        merged[idx].extend(items)

    frozen_by_idx = {idx: sort_findings(items) for idx, items in sorted(merged.items())}
    return SeriesAuditOutcome(
        findings_by_index=frozen_by_idx,
        batch_findings=(),
        replaced_keys=replaced_keys,
    )


__all__ = [
    "NormalizedIdentity",
    "SeriesAuditOutcome",
    "SeriesKey",
    "check_a007_duplicate_identities",
    "check_a015_and_date_sequence",
    "check_a018_duplicate_content_hash",
    "check_a019_related_chains",
    "run_series_rules",
]
