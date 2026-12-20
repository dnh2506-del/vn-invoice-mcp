"""Multi-channel candidate blocking avoiding O(n*m) blowup and boundary misses (§7.6).

Channels:
(a) ``hard_key`` / ``hard_key_fuzzy``: exact normalized keys (``(tax_code_root, invoice_no_norm)``,
    ``(symbol_norm, invoice_no_norm)``, 13-digit ticket, high-confidence PNR) and O/0 I/1 fuzzy
    equivalents.
(b) ``tax_code_root``: same non-empty tax/CCCD root (sub-filtered when a single-MST bucket exceeds
    ``config.max_tax_bucket_pairs``).
(c) ``amount_date``: adjacent amount buckets ``(bucket - 1, bucket, bucket + 1)`` using true
    mathematical floor division (``ROUND_FLOOR``) + ordinal date window crossing month/year edges.
(d) ``name_token``: inverted index over rare ``name_core`` tokens excluding Vietnamese/English
    corporate stopwords, deterministically skipping oversized buckets.

Zero Python ``float`` usage and 100% permutation-invariant output ordering.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from decimal import ROUND_FLOOR, Decimal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.core.money import money_context, round_vnd
from vn_invoice_mcp.core.text import norm_code_fuzzy
from vn_invoice_mcp.models.recon import ReconConfig, Row
from vn_invoice_mcp.recon.normalize import canonical_row_key

NAME_STOPWORDS: frozenset[str] = frozenset(
    {
        "cong",
        "ty",
        "cty",
        "tnhh",
        "mtv",
        "cp",
        "dntn",
        "htx",
        "hkd",
        "vpdd",
        "cn",
        "dich",
        "vu",
        "thuong",
        "mai",
        "dau",
        "tu",
        "san",
        "xuat",
        "xay",
        "dung",
        "phat",
        "trien",
        "nhap",
        "khau",
        "xnk",
        "quoc",
        "te",
        "tong",
        "tap",
        "doan",
        "viet",
        "nam",
        "vn",
        "ha",
        "noi",
        "ho",
        "chi",
        "minh",
        "hcm",
        "tphcm",
        "da",
        "nang",
        "du",
        "lich",
        "lu",
        "hanh",
        "van",
        "tai",
        "hang",
        "khong",
        "ve",
        "may",
        "bay",
        "trach",
        "nhiem",
        "huu",
        "han",
        "co",
        "phan",
        "mot",
        "thanh",
        "vien",
        "doanh",
        "nghiep",
        "nhan",
        "nhanh",
        "phong",
        "dai",
        "dien",
        "company",
        "limited",
        "ltd",
        "llc",
        "jsc",
        "corp",
        "corporation",
        "trading",
        "service",
        "services",
        "investment",
        "group",
        "international",
        "vietnam",
        "and",
        "the",
        "of",
        "va",
        "cua",
        "cho",
    }
)


class BlockingStats(BaseModel):
    """Diagnostics summarizing blocking efficiency and skipped oversized buckets."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows_a: int = 0
    rows_b: int = 0
    cartesian_size: int = 0
    candidate_count: int = 0
    channel_hits: dict[str, int] = Field(default_factory=dict)
    skipped_name_tokens: tuple[str, ...] = ()


class BlockingResult(BaseModel):
    """Deterministic candidate index pairs and triggering channels."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pairs: tuple[tuple[int, int], ...] = ()
    channels: dict[tuple[int, int], tuple[str, ...]] = Field(default_factory=dict)
    stats: BlockingStats = Field(default_factory=BlockingStats)


def extract_rare_name_tokens(name_core: str | None) -> tuple[str, ...]:
    """Return sorted unique rare tokens from ``name_core`` excluding corporate stopwords."""
    if not name_core:
        return ()
    tokens: set[str] = set()
    for raw_tok in name_core.lower().split():
        tok = raw_tok.strip()
        if len(tok) < 2:
            continue
        if tok in NAME_STOPWORDS:
            continue
        tokens.add(tok)
    return tuple(sorted(tokens))


def effective_vnd_amount(row: Row) -> tuple[str, Decimal] | None:
    """Return ``("VND", amount)`` (converting FX via ``fx_rate`` when valid) or native currency."""
    if row.amount is None:
        return None
    currency = (row.currency or "VND").strip().upper() or "VND"
    if currency == "VND":
        return ("VND", row.amount)
    if row.fx_rate is not None and row.fx_rate > Decimal("0"):
        return ("VND", round_vnd(row.amount * row.fx_rate))
    return (currency, row.amount)


def amount_bucket_key(row: Row, step: Decimal) -> tuple[str, int] | None:
    """Compute ``(currency, floor(amount / step))`` using exact ``ROUND_FLOOR`` division."""
    eff = effective_vnd_amount(row)
    if eff is None:
        return None
    cur, amt = eff
    eff_step = step if (cur == "VND" and step > Decimal("0")) else Decimal("1")
    with money_context():
        bucket = int((amt / eff_step).to_integral_value(rounding=ROUND_FLOOR))
    return (cur, bucket)


def _row_tickets(row: Row) -> tuple[str, ...]:
    vals: set[str] = set()
    primary = row.keys.get("ticket_no", "")
    if primary:
        vals.add(primary)
    multi = row.keys.get("ticket_nos", "")
    if multi:
        for item in multi.split("|"):
            if item:
                vals.add(item)
    return tuple(sorted(vals))


def _row_pnrs(row: Row, min_conf: Decimal) -> tuple[str, ...]:
    primary_conf = row.key_confidences.get("booking_code", Decimal("1"))
    if primary_conf < min_conf:
        return ()
    vals: set[str] = set()
    primary = row.keys.get("booking_code", "")
    if primary:
        vals.add(primary)
    multi = row.keys.get("booking_codes", "")
    if multi:
        for item in multi.split("|"):
            if item:
                vals.add(item)
    return tuple(sorted(vals))


def _hard_and_fuzzy_keys(
    row: Row,
    *,
    pnr_min_conf: Decimal,
) -> tuple[list[tuple[str, ...]], list[tuple[str, ...]]]:
    hard: list[tuple[str, ...]] = []
    fuzzy: list[tuple[str, ...]] = []
    tax_root = row.tax_code_root or ""
    sym = row.symbol_norm or ""
    inv_no = row.invoice_no_norm or ""

    if tax_root and inv_no:
        hard.append(("tax_inv", tax_root, inv_no))
        fuzzy.append(("f_tax_inv", tax_root, norm_code_fuzzy(inv_no)))
    if sym and inv_no:
        hard.append(("sym_inv", sym, inv_no))
        fuzzy.append(("f_sym_inv", sym, norm_code_fuzzy(inv_no)))
    for ticket in _row_tickets(row):
        hard.append(("ticket", ticket))
        fuzzy.append(("f_ticket", norm_code_fuzzy(ticket)))
    for pnr in _row_pnrs(row, pnr_min_conf):
        hard.append(("pnr", pnr))
        fuzzy.append(("f_pnr", norm_code_fuzzy(pnr)))

    return hard, fuzzy


def generate_candidates(
    rows_a: Sequence[Row],
    rows_b: Sequence[Row],
    config: ReconConfig | None = None,
) -> BlockingResult:
    """Generate candidate ``(idx_a, idx_b)`` pairs across all 4 deterministic blocking channels."""
    cfg = config if config is not None else ReconConfig()
    n_a = len(rows_a)
    n_b = len(rows_b)
    if n_a == 0 or n_b == 0:
        return BlockingResult(stats=BlockingStats(rows_a=n_a, rows_b=n_b, cartesian_size=n_a * n_b))

    pair_channels: dict[tuple[int, int], set[str]] = defaultdict(set)
    skipped_tokens: set[str] = set()

    def _add(idx_a: int, idx_b: int, channel: str) -> None:
        pair_channels[(idx_a, idx_b)].add(channel)

    with money_context():
        amt_step = max(cfg.amount_bucket_step_vnd, cfg.tol_yellow_vnd, Decimal("1"))
        date_step = max(cfg.date_tol_days, 1)

        # Precompute B indices once
        hard_b: dict[tuple[str, ...], list[int]] = defaultdict(list)
        fuzzy_b: dict[tuple[str, ...], list[int]] = defaultdict(list)
        tax_a: dict[str, list[int]] = defaultdict(list)
        tax_b: dict[str, list[int]] = defaultdict(list)
        amt_date_b: dict[tuple[str, int, int], list[int]] = defaultdict(list)
        amt_nodate_b: dict[tuple[str, int], list[int]] = defaultdict(list)
        amt_nodate_a: dict[tuple[str, int], list[int]] = defaultdict(list)
        token_a: dict[str, list[int]] = defaultdict(list)
        token_b: dict[str, list[int]] = defaultdict(list)

        amt_key_a: list[tuple[str, int] | None] = [None] * n_a
        amt_key_b: list[tuple[str, int] | None] = [None] * n_b
        ord_a: list[int | None] = [None] * n_a
        ord_b: list[int | None] = [None] * n_b

        for j, rb in enumerate(rows_b):
            h_keys, f_keys = _hard_and_fuzzy_keys(rb, pnr_min_conf=cfg.pnr_hard_key_min_confidence)
            for hk in h_keys:
                hard_b[hk].append(j)
            for fk in f_keys:
                fuzzy_b[fk].append(j)
            if rb.tax_code_root:
                tax_b[rb.tax_code_root].append(j)
            ak = amount_bucket_key(rb, amt_step)
            amt_key_b[j] = ak
            if rb.row_date is not None:
                d_ord = rb.row_date.toordinal()
                ord_b[j] = d_ord
                if ak is not None:
                    amt_date_b[(ak[0], ak[1], d_ord // date_step)].append(j)
            elif ak is not None:
                amt_nodate_b[ak].append(j)
            for tok in extract_rare_name_tokens(rb.name_core):
                token_b[tok].append(j)

        # Probe A against B for Channels (a), (c), and index A for (b), (d)
        for i, ra in enumerate(rows_a):
            h_keys, f_keys = _hard_and_fuzzy_keys(ra, pnr_min_conf=cfg.pnr_hard_key_min_confidence)
            for hk in h_keys:
                for j in hard_b.get(hk, ()):
                    _add(i, j, "hard_key")
            for fk in f_keys:
                for j in fuzzy_b.get(fk, ()):
                    _add(i, j, "hard_key_fuzzy")

            if ra.tax_code_root:
                tax_a[ra.tax_code_root].append(i)

            ak = amount_bucket_key(ra, amt_step)
            amt_key_a[i] = ak
            if ra.row_date is not None:
                d_ord = ra.row_date.toordinal()
                ord_a[i] = d_ord
                if ak is not None:
                    base_d_bucket = d_ord // date_step
                    for da in (-1, 0, 1):
                        for dd in (-1, 0, 1):
                            for j in amt_date_b.get((ak[0], ak[1] + da, base_d_bucket + dd), ()):
                                d_b = ord_b[j]
                                if d_b is not None and abs(d_ord - d_b) <= cfg.date_tol_days:
                                    _add(i, j, "amount_date")
            elif ak is not None:
                amt_nodate_a[ak].append(i)

            for tok in extract_rare_name_tokens(ra.name_core):
                token_a[tok].append(i)

        # Channel (c) fallback when date is missing on one/both sides (cardinality-capped)
        for ak_a, a_indices in amt_nodate_a.items():
            if len(a_indices) > cfg.max_name_token_bucket:
                continue
            for da in (-1, 0, 1):
                b_indices = amt_nodate_b.get((ak_a[0], ak_a[1] + da), ())
                if not b_indices or len(b_indices) > cfg.max_name_token_bucket:
                    continue
                for i in a_indices:
                    for j in b_indices:
                        _add(i, j, "amount_date")

        # Channel (b): tax_code_root (sub-filtered when single-MST bucket is too large)
        for root in sorted(tax_a):
            b_indices_opt = tax_b.get(root)
            if not b_indices_opt:
                continue
            a_indices = tax_a[root]
            if len(a_indices) * len(b_indices_opt) <= cfg.max_tax_bucket_pairs:
                for i in a_indices:
                    for j in b_indices_opt:
                        _add(i, j, "tax_code_root")
            else:
                local_amt_b: dict[tuple[str, int], list[int]] = defaultdict(list)
                local_date_b: dict[int, list[int]] = defaultdict(list)
                for j in b_indices_opt:
                    ak_j = amt_key_b[j]
                    if ak_j is not None:
                        local_amt_b[ak_j].append(j)
                    d_j = ord_b[j]
                    if d_j is not None:
                        local_date_b[d_j // date_step].append(j)
                for i in a_indices:
                    ak_i = amt_key_a[i]
                    if ak_i is not None:
                        for da in (-1, 0, 1):
                            for j in local_amt_b.get((ak_i[0], ak_i[1] + da), ()):
                                _add(i, j, "tax_code_root")
                    d_i = ord_a[i]
                    if d_i is not None:
                        base_db = d_i // date_step
                        for dd in (-1, 0, 1):
                            for j in local_date_b.get(base_db + dd, ()):
                                d_j = ord_b[j]
                                if d_j is not None and abs(d_i - d_j) <= cfg.date_tol_days:
                                    _add(i, j, "tax_code_root")

        # Channel (d): rare name_core token inverted index with deterministic bucket cap
        for tok in sorted(token_a):
            b_indices_opt = token_b.get(tok)
            if not b_indices_opt:
                continue
            a_indices = token_a[tok]
            if len(a_indices) > cfg.max_name_token_bucket or len(b_indices_opt) > (
                cfg.max_name_token_bucket
            ):
                skipped_tokens.add(tok)
                continue
            for i in a_indices:
                for j in b_indices_opt:
                    _add(i, j, "name_token")

    canon_a = [canonical_row_key(r) for r in rows_a]
    canon_b = [canonical_row_key(r) for r in rows_b]
    sorted_pairs = tuple(
        sorted(pair_channels.keys(), key=lambda pair: (canon_a[pair[0]], canon_b[pair[1]]))
    )

    channel_hits: dict[str, int] = defaultdict(int)
    frozen_channels: dict[tuple[int, int], tuple[str, ...]] = {}
    for pair in sorted_pairs:
        chans = tuple(sorted(pair_channels[pair]))
        frozen_channels[pair] = chans
        for ch in chans:
            channel_hits[ch] += 1

    return BlockingResult(
        pairs=sorted_pairs,
        channels=frozen_channels,
        stats=BlockingStats(
            rows_a=n_a,
            rows_b=n_b,
            cartesian_size=n_a * n_b,
            candidate_count=len(sorted_pairs),
            channel_hits=dict(sorted(channel_hits.items())),
            skipped_name_tokens=tuple(sorted(skipped_tokens)),
        ),
    )


__all__ = [
    "NAME_STOPWORDS",
    "BlockingResult",
    "BlockingStats",
    "amount_bucket_key",
    "effective_vnd_amount",
    "extract_rare_name_tokens",
    "generate_candidates",
]
