"""Permutation-invariant 3-way matching engine (XML <-> Ledger <-> Bank Statement).

One-way dependency: ``bank`` -> ``recon``/``models``/``core``.
Pure ``Decimal`` and ``int`` arithmetic (ZERO binary floating-point).

Authoritative parameter defaults:
- ``flow_mode``: ``"payable"`` (matches ``DEBIT``), ``"receivable"`` (``CREDIT``), or ``"auto"``.
- ``early_pay_days = 3`` (allows bank posting up to 3 days before invoice date).
- ``payment_lag_days = 45`` (allows bank posting up to 45 days after invoice date).
- ``fee_tol_vnd = Decimal("11000")`` (covers common Vietnamese interbank fee + VAT).
- ``max_group_size = 6`` (N-1 lump-sum invoice bundle cap).
- ``max_installments = 4`` (1-N split payment cap).
- ``max_group_candidates = 24`` (hard candidate pool cap preventing combinatorial blowup).
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.bank.memo_parser import ParsedBankMemo, parse_bank_memo
from vn_invoice_mcp.bank.models import BankDirection, BankStatement, BankTransaction
from vn_invoice_mcp.core.ids import normalize_invoice_number, tax_code_root
from vn_invoice_mcp.core.money import money_context, money_sum, round_vnd
from vn_invoice_mcp.core.text import normalize_text, split_company_name
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal
from vn_invoice_mcp.models.recon import MatchTier, ReasonCode, ReconResult, Row

_ZERO = Decimal("0")
_REFUND_MARKERS = ("refund", "hoan tien", "tra lai tien", "hoan tra", "reversal", "chargeback")
_INTEREST_MARKERS = ("lai tien gui", "lai cuoi thang", "tra lai", "interest", "lai nhap von")


class BankFlowMode(StrEnum):
    """Expected bank cashflow direction matched against invoice obligations."""

    PAYABLE = "payable"
    RECEIVABLE = "receivable"
    AUTO = "auto"


class ThreeWayStatus(StrEnum):
    """Traffic-light status strictly limited to GREEN / YELLOW / RED."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"


class ThreeWayReasonCode(StrEnum):
    """Explainable 3-way reconciliation reason codes."""

    # GREEN
    TW_GREEN_EXACT = "TW_GREEN_EXACT"
    TW_GREEN_BUNDLE_N_TO_1 = "TW_GREEN_BUNDLE_N_TO_1"
    TW_GREEN_INSTALLMENT_1_TO_N = "TW_GREEN_INSTALLMENT_1_TO_N"
    # YELLOW
    TW_UNPAID = "TW_UNPAID"
    TW_PARTIAL_PAYMENT = "TW_PARTIAL_PAYMENT"
    TW_FEE_DIFF = "TW_FEE_DIFF"
    TW_AMOUNT_ONLY_NEEDS_REVIEW = "TW_AMOUNT_ONLY_NEEDS_REVIEW"
    TW_MULTI_CANDIDATE = "TW_MULTI_CANDIDATE"
    # RED (CRITICAL_MISMATCH group)
    TW_BANK_WITHOUT_INVOICE = "TW_BANK_WITHOUT_INVOICE"
    TW_PAID_MISSING_LEDGER = "TW_PAID_MISSING_LEDGER"
    TW_PAID_MISSING_XML = "TW_PAID_MISSING_XML"
    TW_DUPLICATE_PAYMENT = "TW_DUPLICATE_PAYMENT"
    TW_OVERPAYMENT = "TW_OVERPAYMENT"
    TW_AMOUNT_MISMATCH = "TW_AMOUNT_MISMATCH"


class ThreeWayConfig(BaseModel):
    """Configuration for deterministic 3-way reconciliation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    flow_mode: BankFlowMode = BankFlowMode.PAYABLE
    early_pay_days: int = Field(default=3, ge=0)
    payment_lag_days: int = Field(default=45, ge=0)
    fee_tol_vnd: StrictDecimal = Decimal("11000")
    max_group_size: int = Field(default=6, ge=2, le=12)
    max_installments: int = Field(default=4, ge=2, le=12)
    max_group_candidates: int = Field(default=24, ge=2, le=64)


class BankSideItem(BaseModel):
    """Non-obligation bank line separated cleanly from RED (fees, interest, refunds)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tx_id: str
    source_ref: str
    tx_date: date
    direction: BankDirection
    amount_vnd: StrictDecimal
    kind: Literal["BANK_FEE", "INTEREST", "REFUND", "OPPOSITE_FLOW"]
    reason: str
    tx_ref: str | None = None
    memo: str = ""
    raw_memo: str = ""
    counterparty_name: str | None = None
    counterparty_account: str | None = None


class ThreeWayMatch(BaseModel):
    """Immutable 3-way match record linking XML/Ledger obligations and bank transactions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    match_id: str
    status: ThreeWayStatus
    reason_code: ThreeWayReasonCode
    reason_detail: str
    group_label: str = ""
    obligation_ids: tuple[str, ...] = ()
    invoice_nos: tuple[str, ...] = ()
    xml_refs: tuple[str, ...] = ()
    ledger_refs: tuple[str, ...] = ()
    bank_tx_ids: tuple[str, ...] = ()
    bank_refs: tuple[str, ...] = ()
    tx_refs: tuple[str, ...] = ()
    expected_amount_vnd: StrictDecimal = _ZERO
    paid_amount_vnd: StrictDecimal = _ZERO
    diff_vnd: StrictDecimal = _ZERO
    date_diff_days: int | None = None
    counterparty_name: str | None = None
    counterparty_account: str | None = None
    memo: str = ""
    raw_memo: str = ""
    evidence: dict[str, str] = Field(default_factory=dict)


class ThreeWaySummary(BaseModel):
    """Aggregate metrics for a 3-way reconciliation run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    flow_mode: BankFlowMode
    resolved_direction: BankDirection
    obligations_count: int = 0
    bank_tx_count: int = 0
    green_count: int = 0
    yellow_count: int = 0
    red_count: int = 0
    bank_fee_count: int = 0
    opposite_flow_count: int = 0
    total_expected_vnd: StrictDecimal = _ZERO
    total_paid_vnd: StrictDecimal = _ZERO
    total_diff_vnd: StrictDecimal = _ZERO
    total_bank_fee_vnd: StrictDecimal = _ZERO
    total_opposite_flow_vnd: StrictDecimal = _ZERO
    total_red_exposure_vnd: StrictDecimal = _ZERO


class ThreeWayResult(BaseModel):
    """Complete deterministic output of ``reconcile_three_way()``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    matches: tuple[ThreeWayMatch, ...] = ()
    bank_fees: tuple[BankSideItem, ...] = ()
    opposite_flows: tuple[BankSideItem, ...] = ()
    findings: tuple[Finding, ...] = ()
    summary: ThreeWaySummary
    config: ThreeWayConfig
    account_number: str | None = None
    bank_code: str | None = None
    source_paths: dict[str, str] = Field(default_factory=dict)
    input_hash: str = ""


@dataclass(frozen=True, slots=True)
class _Obligation:
    ob_id: str
    has_xml: bool
    has_ledger: bool
    xml_ref: str | None
    ledger_ref: str | None
    invoice_no_raw: str | None
    invoice_no_norm: str | None
    tax_root: str | None
    counterparty_name: str | None
    name_core: str
    ob_date: date | None
    expected_amount: Decimal
    two_way_tier: MatchTier


@dataclass(frozen=True, slots=True)
class _TxCtx:
    tx: BankTransaction
    parsed: ParsedBankMemo
    amount_vnd: Decimal
    invoice_nos_norm: frozenset[str]
    tax_roots: frozenset[str]
    cp_core: str
    memo_norm: str


def _ref_leaf(ref: str | None) -> str:
    if not ref:
        return ""
    return ref.replace("\\", "/").rsplit("/", 1)[-1]


def _canonical_ob_id(
    has_xml: bool,
    has_ledger: bool,
    xml_ref: str | None,
    ledger_ref: str | None,
    inv_no: str | None,
    tax_root: str | None,
    ob_date: date | None,
    amount: Decimal,
) -> str:
    payload = json.dumps(
        [
            has_xml,
            has_ledger,
            _ref_leaf(xml_ref),
            _ref_leaf(ledger_ref),
            inv_no or "",
            tax_root or "",
            ob_date.isoformat() if ob_date else "",
            str(amount),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"OB-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]}"


def _row_effective_vnd(row: Row | None, fallback: OptionalStrictDecimal) -> Decimal:
    if row is not None and row.amount is not None:
        with money_context():
            amt = row.amount
            if row.currency.upper() != "VND" and row.fx_rate is not None and row.fx_rate > _ZERO:
                amt = amt * row.fx_rate
            return round_vnd(abs(amt))
    if fallback is not None:
        return round_vnd(abs(fallback))
    return _ZERO


def _build_obligations(recon: ReconResult) -> list[_Obligation]:
    rows_a = {r.ref: r for r in recon.rows_a}
    rows_b = {r.ref: r for r in recon.rows_b}
    items: list[_Obligation] = []
    seen_counts: dict[str, int] = {}

    for m in recon.row_matches:
        if m.reason_code == ReasonCode.R_RED_REPLACED_OR_CANCELLED:
            continue
        ra = rows_a.get(m.a_ref) if m.a_ref else None
        rb = rows_b.get(m.b_ref) if m.b_ref else None
        has_xml = ra is not None
        has_ledger = rb is not None
        if not has_xml and not has_ledger:
            continue

        primary = ra if ra is not None else rb
        assert primary is not None
        inv_raw = (
            primary.raw.get("invoice_no") or primary.raw.get("number") or primary.invoice_no_norm
        )
        if inv_raw is None and rb is not None:
            inv_raw = rb.raw.get("invoice_no") or rb.invoice_no_norm
        inv_norm = (
            normalize_invoice_number(inv_raw)
            if inv_raw
            else (primary.invoice_no_norm or (rb.invoice_no_norm if rb else None))
        )
        troot = primary.tax_code_root or (rb.tax_code_root if rb else None)
        cp_name = primary.name or (rb.name if rb else None)
        name_core = (
            primary.name_core
            or (rb.name_core if rb else None)
            or (split_company_name(cp_name).core_name if cp_name else "")
        )
        ob_date = primary.row_date or (rb.row_date if rb else None)
        expected = (
            _row_effective_vnd(ra, m.a_amount) if has_xml else _row_effective_vnd(rb, m.b_amount)
        )

        base_id = _canonical_ob_id(
            has_xml,
            has_ledger,
            m.a_ref,
            m.b_ref,
            inv_norm,
            troot,
            ob_date,
            expected,
        )
        occ = seen_counts.get(base_id, 0) + 1
        seen_counts[base_id] = occ
        ob_id = f"{base_id}-{occ:02d}"
        items.append(
            _Obligation(
                ob_id=ob_id,
                has_xml=has_xml,
                has_ledger=has_ledger,
                xml_ref=m.a_ref,
                ledger_ref=m.b_ref,
                invoice_no_raw=str(inv_raw) if inv_raw else None,
                invoice_no_norm=inv_norm or None,
                tax_root=troot,
                counterparty_name=cp_name,
                name_core=name_core,
                ob_date=ob_date,
                expected_amount=expected,
                two_way_tier=m.tier,
            )
        )

    items.sort(key=lambda o: (o.ob_date or date.min, o.expected_amount, o.ob_id))
    return items


def _resolve_target_direction(
    mode: BankFlowMode,
    tx_ctxs: Sequence[_TxCtx],
) -> BankDirection:
    if mode == BankFlowMode.PAYABLE:
        return BankDirection.DEBIT
    if mode == BankFlowMode.RECEIVABLE:
        return BankDirection.CREDIT
    debits = sum(
        1 for c in tx_ctxs if not c.parsed.is_bank_fee and c.tx.direction == BankDirection.DEBIT
    )
    credits = sum(
        1 for c in tx_ctxs if not c.parsed.is_bank_fee and c.tx.direction == BankDirection.CREDIT
    )
    return BankDirection.CREDIT if credits > debits else BankDirection.DEBIT


def _classify_opposite_kind(
    parsed: ParsedBankMemo,
) -> tuple[Literal["INTEREST", "REFUND", "OPPOSITE_FLOW"], str]:
    low = normalize_text(parsed.raw)
    if any(m in low for m in _INTEREST_MARKERS):
        return "INTEREST", "interest_credit"
    if any(m in low for m in _REFUND_MARKERS):
        return "REFUND", "refund_or_reversal"
    return "OPPOSITE_FLOW", "opposite_cashflow_direction"


def _in_date_window(ob_date: date | None, tx_date: date, cfg: ThreeWayConfig) -> tuple[bool, int]:
    if ob_date is None:
        return True, 0
    delta = (tx_date - ob_date).days
    return (-cfg.early_pay_days <= delta <= cfg.payment_lag_days), delta


def _clue_rank(ob: _Obligation, ctx: _TxCtx) -> tuple[int, str]:
    if ob.invoice_no_norm and ob.invoice_no_norm in ctx.invoice_nos_norm:
        return 3, "invoice_no"
    if ob.tax_root and ob.tax_root in ctx.tax_roots:
        return 2, "tax_code"
    if ob.name_core and len(ob.name_core) >= 4:
        if ctx.cp_core and (ob.name_core == ctx.cp_core or ob.name_core in ctx.cp_core):
            return 1, "counterparty_name"
        if ob.name_core in ctx.memo_norm:
            return 1, "memo_company_name"
    return 0, "amount_only"


def _make_match(
    *,
    status: ThreeWayStatus,
    reason_code: ThreeWayReasonCode,
    reason_detail: str,
    obligations: Sequence[_Obligation] = (),
    txs: Sequence[_TxCtx] = (),
    date_diff_days: int | None = None,
    evidence: dict[str, str] | None = None,
) -> ThreeWayMatch:
    expected = money_sum(o.expected_amount for o in obligations)
    paid = money_sum(t.amount_vnd for t in txs)
    with money_context():
        diff = paid - expected
    ob_ids = tuple(sorted(o.ob_id for o in obligations))
    inv_nos = tuple(sorted({o.invoice_no_raw for o in obligations if o.invoice_no_raw}))
    xml_refs = tuple(sorted({o.xml_ref for o in obligations if o.xml_ref}))
    ledger_refs = tuple(sorted({o.ledger_ref for o in obligations if o.ledger_ref}))
    tx_ids = tuple(sorted(t.tx.tx_id for t in txs))
    bank_refs = tuple(sorted(t.tx.source_ref for t in txs))
    tx_refs = tuple(sorted({t.tx.tx_ref for t in txs if t.tx.tx_ref}))

    cp_name = next((o.counterparty_name for o in obligations if o.counterparty_name), None)
    if cp_name is None:
        cp_name = next((t.tx.counterparty_name for t in txs if t.tx.counterparty_name), None)
    cp_acct = next((t.tx.counterparty_account for t in txs if t.tx.counterparty_account), None)
    memo_joined = " | ".join(t.tx.memo for t in txs if t.tx.memo)

    sig = json.dumps([reason_code.value, list(ob_ids), list(tx_ids)], separators=(",", ":"))
    match_id = f"TW-{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:10]}"
    group_label = "CRITICAL_MISMATCH" if status == ThreeWayStatus.RED else status.value

    return ThreeWayMatch(
        match_id=match_id,
        status=status,
        reason_code=reason_code,
        reason_detail=reason_detail,
        group_label=group_label,
        obligation_ids=ob_ids,
        invoice_nos=inv_nos,
        xml_refs=xml_refs,
        ledger_refs=ledger_refs,
        bank_tx_ids=tx_ids,
        bank_refs=bank_refs,
        tx_refs=tx_refs,
        expected_amount_vnd=expected,
        paid_amount_vnd=paid,
        diff_vnd=diff,
        date_diff_days=date_diff_days,
        counterparty_name=cp_name,
        counterparty_account=cp_acct,
        memo=memo_joined,
        raw_memo=memo_joined,
        evidence=dict(evidence) if evidence else {},
    )


def _status_for_matched_obligations(
    obligations: Sequence[_Obligation],
    txs: Sequence[_TxCtx],
    exact_reason: ThreeWayReasonCode,
    fee_tol: Decimal,
    date_diff_days: int | None,
    clue_kind: str,
) -> ThreeWayMatch:
    expected = money_sum(o.expected_amount for o in obligations)
    paid = money_sum(t.amount_vnd for t in txs)
    diff = abs(paid - expected)
    any_missing_ledger = any(not o.has_ledger for o in obligations)
    any_missing_xml = any(not o.has_xml for o in obligations)
    ev = {"clue": clue_kind, "abs_diff_vnd": str(diff)}

    if any_missing_ledger:
        return _make_match(
            status=ThreeWayStatus.RED,
            reason_code=ThreeWayReasonCode.TW_PAID_MISSING_LEDGER,
            reason_detail="Đã thanh toán trên sao kê và có HĐ XML nhưng thiếu trên sổ công nợ.",
            obligations=obligations,
            txs=txs,
            date_diff_days=date_diff_days,
            evidence=ev,
        )
    if any_missing_xml:
        return _make_match(
            status=ThreeWayStatus.RED,
            reason_code=ThreeWayReasonCode.TW_PAID_MISSING_XML,
            reason_detail="Đã thanh toán trên sao kê và có trên sổ công nợ nhưng thiếu HĐ XML.",
            obligations=obligations,
            txs=txs,
            date_diff_days=date_diff_days,
            evidence=ev,
        )
    if diff == _ZERO:
        return _make_match(
            status=ThreeWayStatus.GREEN,
            reason_code=exact_reason,
            reason_detail="Khớp đủ 3 chiều (XML + Sổ công nợ + Sao kê ngân hàng).",
            obligations=obligations,
            txs=txs,
            date_diff_days=date_diff_days,
            evidence=ev,
        )
    if diff <= fee_tol:
        return _make_match(
            status=ThreeWayStatus.YELLOW,
            reason_code=ThreeWayReasonCode.TW_FEE_DIFF,
            reason_detail="Khớp 3 chiều nhưng chênh lệch số tiền trong ngưỡng phí ngân hàng.",
            obligations=obligations,
            txs=txs,
            date_diff_days=date_diff_days,
            evidence=ev,
        )
    return _make_match(
        status=ThreeWayStatus.RED,
        reason_code=ThreeWayReasonCode.TW_AMOUNT_MISMATCH,
        reason_detail="Chênh lệch số tiền vượt ngưỡng phí ngân hàng cho phép.",
        obligations=obligations,
        txs=txs,
        date_diff_days=date_diff_days,
        evidence=ev,
    )


def _find_best_subset_int(
    items: Sequence[tuple[str, int, int]],
    target_int: int,
    tol_int: int,
    *,
    min_size: int,
    max_size: int,
) -> tuple[list[tuple[str, int, int]], bool]:
    """Bounded integer subset-sum returning `(best_subset, is_ambiguous_tie)`."""
    if len(items) < min_size:
        return [], False
    upper = min(max_size, len(items))
    best_rank: tuple[int, int, int] | None = None
    best_ids: tuple[str, ...] | None = None
    best_subset: list[tuple[str, int, int]] = []
    tied = False

    for k in range(min_size, upper + 1):
        for combo in itertools.combinations(items, k):
            total = sum(c[1] for c in combo)
            diff = abs(total - target_int)
            if diff > tol_int:
                continue
            max_day = max(abs(c[2]) for c in combo)
            rank = (diff, max_day, k)
            ids_sorted = tuple(sorted(c[0] for c in combo))
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_ids = ids_sorted
                best_subset = list(combo)
                tied = False
            elif rank == best_rank and ids_sorted != best_ids:
                tied = True

    return best_subset, tied


def reconcile_three_way(
    recon_result: ReconResult,
    bank_statement: BankStatement,
    *,
    config: ThreeWayConfig | None = None,
    source_paths: dict[str, str] | None = None,
) -> ThreeWayResult:
    """Run deterministic, permutation-invariant 3-way reconciliation (XML <-> Ledger <-> Bank)."""
    cfg = config if config is not None else ThreeWayConfig()
    tol_int = int(round_vnd(cfg.fee_tol_vnd))

    tx_ctxs: list[_TxCtx] = []
    for tx in bank_statement.transactions:
        parsed = parse_bank_memo(tx.memo)
        inv_norms = frozenset(normalize_invoice_number(n) for n in parsed.invoice_numbers if n)
        t_roots = frozenset(tax_code_root(t) for t in parsed.tax_codes if t)
        cp_text = tx.counterparty_name or parsed.counterparty_hint or ""
        cp_core = split_company_name(cp_text).core_name if cp_text else ""
        tx_ctxs.append(
            _TxCtx(
                tx=tx,
                parsed=parsed,
                amount_vnd=round_vnd(abs(tx.amount)),
                invoice_nos_norm=inv_norms,
                tax_roots=t_roots,
                cp_core=cp_core,
                memo_norm=normalize_text(tx.memo),
            )
        )
    tx_ctxs.sort(key=lambda c: (c.tx.tx_date, c.amount_vnd, c.tx.tx_id))

    resolved_dir = _resolve_target_direction(cfg.flow_mode, tx_ctxs)
    obligations = _build_obligations(recon_result)

    bank_fees: list[BankSideItem] = []
    opposite_flows: list[BankSideItem] = []
    active_txs: list[_TxCtx] = []

    for ctx in tx_ctxs:
        if ctx.parsed.is_bank_fee:
            bank_fees.append(
                BankSideItem(
                    tx_id=ctx.tx.tx_id,
                    source_ref=ctx.tx.source_ref,
                    tx_date=ctx.tx.tx_date,
                    direction=ctx.tx.direction,
                    amount_vnd=ctx.amount_vnd,
                    kind="BANK_FEE",
                    reason=ctx.parsed.fee_reason or "bank_fee",
                    tx_ref=ctx.tx.tx_ref,
                    memo=ctx.tx.memo,
                    raw_memo=ctx.tx.memo,
                    counterparty_name=ctx.tx.counterparty_name,
                    counterparty_account=ctx.tx.counterparty_account,
                )
            )
        elif ctx.tx.direction != resolved_dir:
            opp_kind, opp_reason = _classify_opposite_kind(ctx.parsed)
            opposite_flows.append(
                BankSideItem(
                    tx_id=ctx.tx.tx_id,
                    source_ref=ctx.tx.source_ref,
                    tx_date=ctx.tx.tx_date,
                    direction=ctx.tx.direction,
                    amount_vnd=ctx.amount_vnd,
                    kind=opp_kind,
                    reason=opp_reason,
                    tx_ref=ctx.tx.tx_ref,
                    memo=ctx.tx.memo,
                    raw_memo=ctx.tx.memo,
                    counterparty_name=ctx.tx.counterparty_name,
                    counterparty_account=ctx.tx.counterparty_account,
                )
            )
        else:
            active_txs.append(ctx)

    rem_obs: dict[str, _Obligation] = {o.ob_id: o for o in obligations}
    rem_txs: dict[str, _TxCtx] = {t.tx.tx_id: t for t in active_txs}
    matches: list[ThreeWayMatch] = []

    def _ob_order_key(ob_id: str) -> tuple[date, str, Decimal, str]:
        ob = rem_obs[ob_id]
        return (ob.ob_date or date.min, ob.invoice_no_norm or "", ob.expected_amount, ob.ob_id)

    # Phase 1: Duplicate payment detection (CHỐT THÊM #2):
    # >= 2 txs with clue where EACH tx ~= full invoice amount AND sum > expected + fee_tol.
    for ob_id in sorted(list(rem_obs), key=_ob_order_key):
        ob = rem_obs[ob_id]
        if ob.expected_amount <= _ZERO:
            continue
        dup_candidates: list[_TxCtx] = []
        for tx_id in sorted(rem_txs):
            ctx = rem_txs[tx_id]
            in_win, _ = _in_date_window(ob.ob_date, ctx.tx.tx_date, cfg)
            if not in_win:
                continue
            c_rank, _ = _clue_rank(ob, ctx)
            if c_rank >= 1 and abs(ctx.amount_vnd - ob.expected_amount) <= cfg.fee_tol_vnd:
                dup_candidates.append(ctx)
        if len(dup_candidates) >= 2:
            total_dup = money_sum(c.amount_vnd for c in dup_candidates)
            if total_dup > ob.expected_amount + cfg.fee_tol_vnd:
                matches.append(
                    _make_match(
                        status=ThreeWayStatus.RED,
                        reason_code=ThreeWayReasonCode.TW_DUPLICATE_PAYMENT,
                        reason_detail=(
                            f"Phát hiện thanh toán trùng: {len(dup_candidates)} giao dịch đều "
                            "xấp xỉ đủ tiền hóa đơn."
                        ),
                        obligations=(ob,),
                        txs=dup_candidates,
                        evidence={"duplicate_count": str(len(dup_candidates))},
                    )
                )
                rem_obs.pop(ob_id, None)
                for dc in dup_candidates:
                    rem_txs.pop(dc.tx.tx_id, None)

    # Phase 2: 1-1 clue-based matching (deterministic tie-break & multi-candidate downgrade).
    scored_1to1: list[tuple[tuple[int, int, int, str, str], str, str, int, str]] = []
    for ob_id, ob in sorted(rem_obs.items()):
        for tx_id, ctx in sorted(rem_txs.items()):
            in_win, d_delta = _in_date_window(ob.ob_date, ctx.tx.tx_date, cfg)
            if not in_win:
                continue
            c_rank, c_kind = _clue_rank(ob, ctx)
            if c_rank < 1:
                continue
            abs_diff = int(abs(ctx.amount_vnd - ob.expected_amount))
            if abs_diff > tol_int:
                continue
            key = (-c_rank, abs_diff, abs(d_delta), ob_id, tx_id)
            scored_1to1.append((key, ob_id, tx_id, d_delta, c_kind))

    scored_1to1.sort(key=lambda item: item[0])
    # Count exact ties on (clue_rank, abs_diff, abs_day_diff) per obligation or tx.
    ob_best_tier: dict[str, list[tuple[int, int, int]]] = {}
    tx_best_tier: dict[str, list[tuple[int, int, int]]] = {}
    for key, ob_id, tx_id, _, _ in scored_1to1:
        tier = (key[0], key[1], key[2])
        ob_best_tier.setdefault(ob_id, []).append(tier)
        tx_best_tier.setdefault(tx_id, []).append(tier)

    for key, ob_id, tx_id, d_delta, c_kind in scored_1to1:
        if ob_id not in rem_obs or tx_id not in rem_txs:
            continue
        ob = rem_obs.pop(ob_id)
        ctx = rem_txs.pop(tx_id)
        tier = (key[0], key[1], key[2])
        is_tied = ob_best_tier[ob_id].count(tier) > 1 or tx_best_tier[tx_id].count(tier) > 1
        if is_tied and ob.has_xml and ob.has_ledger:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.YELLOW,
                    reason_code=ThreeWayReasonCode.TW_MULTI_CANDIDATE,
                    reason_detail="Có nhiều ứng viên khớp ngang điểm; cần kiểm tra chọn tay.",
                    obligations=(ob,),
                    txs=(ctx,),
                    date_diff_days=d_delta,
                    evidence={"clue": c_kind},
                )
            )
        else:
            matches.append(
                _status_for_matched_obligations(
                    (ob,),
                    (ctx,),
                    ThreeWayReasonCode.TW_GREEN_EXACT,
                    cfg.fee_tol_vnd,
                    d_delta,
                    c_kind,
                )
            )

    # Phase 3: N-1 lump-sum matching (1 bank tx covers 2..max_group_size obligations).
    for tx_id in sorted(list(rem_txs)):
        if tx_id not in rem_txs:
            continue
        ctx = rem_txs[tx_id]
        pool: list[tuple[_Obligation, int, int]] = []
        for ob_id in sorted(rem_obs):
            ob = rem_obs[ob_id]
            in_win, d_delta = _in_date_window(ob.ob_date, ctx.tx.tx_date, cfg)
            if not in_win:
                continue
            c_rank, _ = _clue_rank(ob, ctx)
            if c_rank >= 1:
                pool.append((ob, c_rank, d_delta))
        if len(pool) < 2:
            continue
        pool.sort(key=lambda p: (-p[1], abs(p[2]), p[0].ob_id))
        capped_pool = pool[: cfg.max_group_candidates]
        ob_lookup = {p[0].ob_id: p[0] for p in capped_pool}
        subset_input = [(p[0].ob_id, int(p[0].expected_amount), p[2]) for p in capped_pool]
        best_sub, tied = _find_best_subset_int(
            subset_input,
            int(ctx.amount_vnd),
            tol_int,
            min_size=2,
            max_size=cfg.max_group_size,
        )
        if not best_sub:
            continue
        matched_obs = [ob_lookup[item[0]] for item in best_sub]
        max_d = max((item[2] for item in best_sub), key=abs)
        if tied:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.YELLOW,
                    reason_code=ThreeWayReasonCode.TW_MULTI_CANDIDATE,
                    reason_detail="Nhiều tổ hợp hóa đơn gộp N-1 cùng khớp lệnh chuyển khoản.",
                    obligations=matched_obs,
                    txs=(ctx,),
                    date_diff_days=max_d,
                    evidence={"clue": "bundle_n_to_1_tie"},
                )
            )
        else:
            matches.append(
                _status_for_matched_obligations(
                    matched_obs,
                    (ctx,),
                    ThreeWayReasonCode.TW_GREEN_BUNDLE_N_TO_1,
                    cfg.fee_tol_vnd,
                    max_d,
                    "bundle_n_to_1",
                )
            )
        rem_txs.pop(tx_id, None)
        for mo in matched_obs:
            rem_obs.pop(mo.ob_id, None)

    # Phase 4: 1-N installment / partial payment / overpayment.
    for ob_id in sorted(list(rem_obs), key=_ob_order_key):
        if ob_id not in rem_obs:
            continue
        ob = rem_obs[ob_id]
        tx_pool: list[tuple[_TxCtx, int, int]] = []
        for tx_id in sorted(rem_txs):
            ctx = rem_txs[tx_id]
            in_win, d_delta = _in_date_window(ob.ob_date, ctx.tx.tx_date, cfg)
            if not in_win:
                continue
            c_rank, _ = _clue_rank(ob, ctx)
            if c_rank >= 1:
                tx_pool.append((ctx, c_rank, d_delta))
        if not tx_pool:
            continue
        tx_pool.sort(key=lambda p: (-p[1], abs(p[2]), p[0].tx.tx_id))
        capped_tx = tx_pool[: cfg.max_group_candidates]
        tx_lookup = {p[0].tx.tx_id: p[0] for p in capped_tx}

        if len(capped_tx) >= 2:
            sub_input = [(p[0].tx.tx_id, int(p[0].amount_vnd), p[2]) for p in capped_tx]
            best_txs, tied = _find_best_subset_int(
                sub_input,
                int(ob.expected_amount),
                tol_int,
                min_size=2,
                max_size=cfg.max_installments,
            )
            if best_txs:
                matched_txs = [tx_lookup[item[0]] for item in best_txs]
                max_d = max((item[2] for item in best_txs), key=abs)
                if tied:
                    matches.append(
                        _make_match(
                            status=ThreeWayStatus.YELLOW,
                            reason_code=ThreeWayReasonCode.TW_MULTI_CANDIDATE,
                            reason_detail="Nhiều tổ hợp trả nhiều đợt 1-N cùng khớp hóa đơn.",
                            obligations=(ob,),
                            txs=matched_txs,
                            date_diff_days=max_d,
                            evidence={"clue": "installment_tie"},
                        )
                    )
                else:
                    matches.append(
                        _status_for_matched_obligations(
                            (ob,),
                            matched_txs,
                            ThreeWayReasonCode.TW_GREEN_INSTALLMENT_1_TO_N,
                            cfg.fee_tol_vnd,
                            max_d,
                            "installment_1_to_n",
                        )
                    )
                rem_obs.pop(ob_id, None)
                for mt in matched_txs:
                    rem_txs.pop(mt.tx.tx_id, None)
                continue

        # Partial payment or overpayment when bank memo explicitly cites this invoice number.
        inv_hits = [p for p in capped_tx if p[1] == 3]
        if inv_hits and len(inv_hits) <= cfg.max_installments:
            hit_txs = [p[0] for p in inv_hits]
            hit_sum = money_sum(t.amount_vnd for t in hit_txs)
            max_d = max((p[2] for p in inv_hits), key=abs)
            if hit_sum < ob.expected_amount - cfg.fee_tol_vnd:
                matches.append(
                    _make_match(
                        status=ThreeWayStatus.YELLOW,
                        reason_code=ThreeWayReasonCode.TW_PARTIAL_PAYMENT,
                        reason_detail="Đã thanh toán một phần theo số hóa đơn; còn dư nợ.",
                        obligations=(ob,),
                        txs=hit_txs,
                        date_diff_days=max_d,
                        evidence={"clue": "invoice_no_partial"},
                    )
                )
            else:
                matches.append(
                    _make_match(
                        status=ThreeWayStatus.RED,
                        reason_code=ThreeWayReasonCode.TW_OVERPAYMENT,
                        reason_detail="Tổng thanh toán theo số hóa đơn vượt quá số tiền phải trả.",
                        obligations=(ob,),
                        txs=hit_txs,
                        date_diff_days=max_d,
                        evidence={"clue": "invoice_no_overpayment"},
                    )
                )
            rem_obs.pop(ob_id, None)
            for ht in hit_txs:
                rem_txs.pop(ht.tx.tx_id, None)

    # Phase 5: Amount-only fallback -> NEVER auto-GREEN (CHỐT THÊM #4).
    amt_only: list[tuple[tuple[int, int, str, str], str, str, int]] = []
    for ob_id, ob in sorted(rem_obs.items()):
        for tx_id, ctx in sorted(rem_txs.items()):
            in_win, d_delta = _in_date_window(ob.ob_date, ctx.tx.tx_date, cfg)
            if not in_win:
                continue
            abs_diff = int(abs(ctx.amount_vnd - ob.expected_amount))
            if abs_diff <= tol_int:
                amt_only.append(((abs_diff, abs(d_delta), ob_id, tx_id), ob_id, tx_id, d_delta))
    amt_only.sort(key=lambda item: item[0])
    for _, ob_id, tx_id, d_delta in amt_only:
        if ob_id not in rem_obs or tx_id not in rem_txs:
            continue
        ob = rem_obs.pop(ob_id)
        ctx = rem_txs.pop(tx_id)
        if not ob.has_ledger:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.RED,
                    reason_code=ThreeWayReasonCode.TW_PAID_MISSING_LEDGER,
                    reason_detail="Khớp số tiền (không có khóa) và có XML nhưng thiếu sổ công nợ.",
                    obligations=(ob,),
                    txs=(ctx,),
                    date_diff_days=d_delta,
                    evidence={"clue": "amount_only"},
                )
            )
        elif not ob.has_xml:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.RED,
                    reason_code=ThreeWayReasonCode.TW_PAID_MISSING_XML,
                    reason_detail="Khớp số tiền (không có khóa) và có sổ nhưng thiếu HĐ XML.",
                    obligations=(ob,),
                    txs=(ctx,),
                    date_diff_days=d_delta,
                    evidence={"clue": "amount_only"},
                )
            )
        else:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.YELLOW,
                    reason_code=ThreeWayReasonCode.TW_AMOUNT_ONLY_NEEDS_REVIEW,
                    reason_detail=(
                        "Chỉ khớp bằng số tiền (thiếu số HĐ/MST/tên đối tác); cần kiểm tra tay."
                    ),
                    obligations=(ob,),
                    txs=(ctx,),
                    date_diff_days=d_delta,
                    evidence={"clue": "amount_only"},
                )
            )

    # Phase 6: Unmatched remainders.
    for ob_id in sorted(rem_obs, key=_ob_order_key):
        ob = rem_obs[ob_id]
        if ob.has_xml and ob.has_ledger:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.YELLOW,
                    reason_code=ThreeWayReasonCode.TW_UNPAID,
                    reason_detail="Khớp HĐ XML & Sổ công nợ nhưng chưa ghi nhận thanh toán.",
                    obligations=(ob,),
                )
            )
        else:
            matches.append(
                _make_match(
                    status=ThreeWayStatus.RED,
                    reason_code=ThreeWayReasonCode.TW_AMOUNT_MISMATCH,
                    reason_detail="Nghĩa vụ chỉ tồn tại một bên (XML hoặc Sổ) và chưa thanh toán.",
                    obligations=(ob,),
                )
            )

    for tx_id in sorted(rem_txs):
        ctx = rem_txs[tx_id]
        matches.append(
            _make_match(
                status=ThreeWayStatus.RED,
                reason_code=ThreeWayReasonCode.TW_BANK_WITHOUT_INVOICE,
                reason_detail="Phát sinh sao kê ngân hàng nhưng không có hóa đơn XML hay công nợ.",
                txs=(ctx,),
            )
        )

    matches.sort(key=lambda m: (m.status.value, m.reason_code.value, m.match_id))

    green_n = sum(1 for m in matches if m.status == ThreeWayStatus.GREEN)
    yellow_n = sum(1 for m in matches if m.status == ThreeWayStatus.YELLOW)
    red_n = sum(1 for m in matches if m.status == ThreeWayStatus.RED)
    total_exp = money_sum(m.expected_amount_vnd for m in matches)
    total_paid = money_sum(m.paid_amount_vnd for m in matches)
    total_fee = money_sum(f.amount_vnd for f in bank_fees)
    total_opp = money_sum(o.amount_vnd for o in opposite_flows)
    total_red = money_sum(
        max(m.expected_amount_vnd, m.paid_amount_vnd)
        for m in matches
        if m.status == ThreeWayStatus.RED
    )
    with money_context():
        total_diff = total_paid - total_exp

    hash_payload = json.dumps(
        {
            "ob_ids": sorted(o.ob_id for o in obligations),
            "tx_ids": sorted(c.tx.tx_id for c in tx_ctxs),
            "cfg": cfg.model_dump(mode="json"),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    input_hash = hashlib.sha256(hash_payload.encode("utf-8")).hexdigest()

    summary = ThreeWaySummary(
        flow_mode=cfg.flow_mode,
        resolved_direction=resolved_dir,
        obligations_count=len(obligations),
        bank_tx_count=len(tx_ctxs),
        green_count=green_n,
        yellow_count=yellow_n,
        red_count=red_n,
        bank_fee_count=len(bank_fees),
        opposite_flow_count=len(opposite_flows),
        total_expected_vnd=total_exp,
        total_paid_vnd=total_paid,
        total_diff_vnd=total_diff,
        total_bank_fee_vnd=total_fee,
        total_opposite_flow_vnd=total_opp,
        total_red_exposure_vnd=total_red,
    )
    combined_findings = (*recon_result.findings, *bank_statement.findings)
    return ThreeWayResult(
        matches=tuple(matches),
        bank_fees=tuple(bank_fees),
        opposite_flows=tuple(opposite_flows),
        findings=combined_findings,
        summary=summary,
        config=cfg,
        account_number=bank_statement.account_number,
        bank_code=bank_statement.bank_code,
        source_paths=dict(source_paths) if source_paths else {},
        input_hash=input_hash,
    )


__all__ = [
    "BankFlowMode",
    "BankSideItem",
    "ThreeWayConfig",
    "ThreeWayMatch",
    "ThreeWayReasonCode",
    "ThreeWayResult",
    "ThreeWayStatus",
    "ThreeWaySummary",
    "reconcile_three_way",
]
