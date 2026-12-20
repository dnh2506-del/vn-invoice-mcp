"""3-tier fuzzy scoring, currency safety, and Hard Gates (§7.6–§7.7, D010).

Invariants:
- ZERO Python ``float`` literals, names, or annotations anywhere in this module.
- ``rapidfuzz`` output is converted to ``Decimal`` inside ONE boundary function
  (``_rapidfuzz_to_unit_decimal``).
- Hard Gates always dominate composite score:
  - ``|Δ_amount| > tol_green`` is NEVER ``GREEN``, even with a 100% hard-key match.
  - ``|Δ_amount| > tol_yellow`` (or currency mismatch without FX rate / missing amount) is
    ALWAYS ``RED`` (``R-RED-AMOUNT-MISMATCH``).
  - ``|Δ_date| > date_tol_green`` (within ``date_tol_days``) is at most ``YELLOW``
    (``R-YELLOW-DATE-SHIFT``).
  - Differing legal forms (e.g. ``TNHH`` vs ``CP``) are NEVER ``GREEN`` (``R-YELLOW-LEGAL-FORM``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from rapidfuzz import fuzz

from vn_invoice_mcp.core.money import money_context, round_money, round_vnd
from vn_invoice_mcp.core.text import norm_code_fuzzy
from vn_invoice_mcp.models.recon import (
    CandidateScore,
    MatchTier,
    ReasonCode,
    ReconConfig,
    Row,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
_FUZZY_KEY_SCORE = Decimal("0.9")
_UNIT_QUANTUM = Decimal("0.0001")
_SCORE_QUANTUM = Decimal("0.01")
_FX_YELLOW_UNIT = Decimal("1")


def _rapidfuzz_to_unit_decimal(raw_score: object) -> Decimal:
    """Single boundary converting a ``rapidfuzz`` 0..100 score into ``Decimal`` in ``[0, 1]``."""
    dec = Decimal(str(raw_score)) / _HUNDRED
    if dec < _ZERO:
        return _ZERO
    if dec > _ONE:
        return _ONE
    return dec.quantize(_UNIT_QUANTUM)


@dataclass(frozen=True, slots=True)
class AmountComparison:
    """Result of comparing two row amounts with strict currency/FX safety."""

    comparable: bool
    currency_mismatch: bool
    compared_currency: str | None
    effective_a: Decimal | None
    effective_b: Decimal | None
    signed_diff: Decimal | None
    threshold_abs_diff: Decimal | None
    tol_green: Decimal
    tol_yellow: Decimal
    evidence: dict[str, str]


@dataclass(frozen=True, slots=True)
class ScoredCandidate:
    """Candidate score paired with its Hard-Gate classification."""

    idx_a: int
    idx_b: int
    candidate: CandidateScore
    tier: MatchTier
    reason_code: ReasonCode
    same_tax_root: bool


def compare_amounts(
    row_a: Row,
    row_b: Row,
    config: ReconConfig,
) -> AmountComparison:
    """Compare amounts safely on the same currency, converting FX via ``fx_rate`` when valid."""
    cur_a = (row_a.currency or "VND").strip().upper() or "VND"
    cur_b = (row_b.currency or "VND").strip().upper() or "VND"
    amt_a = row_a.amount
    amt_b = row_b.amount

    if amt_a is None or amt_b is None:
        return AmountComparison(
            comparable=False,
            currency_mismatch=False,
            compared_currency=cur_a if cur_a == cur_b else None,
            effective_a=amt_a,
            effective_b=amt_b,
            signed_diff=None,
            threshold_abs_diff=None,
            tol_green=config.tol_green_vnd,
            tol_yellow=config.tol_yellow_vnd,
            evidence={"reason": "missing_amount"},
        )

    if cur_a == cur_b == "VND":
        diff = amt_a - amt_b
        return AmountComparison(
            comparable=True,
            currency_mismatch=False,
            compared_currency="VND",
            effective_a=amt_a,
            effective_b=amt_b,
            signed_diff=diff,
            threshold_abs_diff=abs(diff),
            tol_green=config.tol_green_vnd,
            tol_yellow=config.tol_yellow_vnd,
            evidence={"currency": "VND"},
        )

    if cur_a == cur_b:
        diff = amt_a - amt_b
        fx_rate = row_a.fx_rate if (row_a.fx_rate is not None and row_a.fx_rate > _ZERO) else None
        if fx_rate is None and row_b.fx_rate is not None and row_b.fx_rate > _ZERO:
            fx_rate = row_b.fx_rate
        if fx_rate is not None:
            vnd_abs_diff = abs(round_vnd(diff * fx_rate))
            return AmountComparison(
                comparable=True,
                currency_mismatch=False,
                compared_currency=cur_a,
                effective_a=round_money(amt_a, currency=cur_a, fx_decimals=config.fx_decimals),
                effective_b=round_money(amt_b, currency=cur_b, fx_decimals=config.fx_decimals),
                signed_diff=diff,
                threshold_abs_diff=vnd_abs_diff,
                tol_green=config.tol_green_vnd,
                tol_yellow=config.tol_yellow_vnd,
                evidence={
                    "currency": cur_a,
                    "fx_rate": format(fx_rate, "f"),
                    "diff_vnd": format(vnd_abs_diff, "f"),
                },
            )
        return AmountComparison(
            comparable=True,
            currency_mismatch=False,
            compared_currency=cur_a,
            effective_a=amt_a,
            effective_b=amt_b,
            signed_diff=diff,
            threshold_abs_diff=abs(diff),
            tol_green=_ZERO,
            tol_yellow=_FX_YELLOW_UNIT,
            evidence={"currency": cur_a, "fx_unit_tolerance": "1"},
        )

    # Different currencies: attempt VND conversion via explicit positive fx_rate
    if cur_a == "VND" and row_b.fx_rate is not None and row_b.fx_rate > _ZERO:
        eff_b = round_vnd(amt_b * row_b.fx_rate)
        diff = amt_a - eff_b
        return AmountComparison(
            comparable=True,
            currency_mismatch=False,
            compared_currency="VND",
            effective_a=amt_a,
            effective_b=eff_b,
            signed_diff=diff,
            threshold_abs_diff=abs(diff),
            tol_green=config.tol_green_vnd,
            tol_yellow=config.tol_yellow_vnd,
            evidence={
                "currency_a": cur_a,
                "currency_b": cur_b,
                "fx_rate_b": format(row_b.fx_rate, "f"),
                "converted_b_vnd": format(eff_b, "f"),
            },
        )
    if cur_b == "VND" and row_a.fx_rate is not None and row_a.fx_rate > _ZERO:
        eff_a = round_vnd(amt_a * row_a.fx_rate)
        diff = eff_a - amt_b
        return AmountComparison(
            comparable=True,
            currency_mismatch=False,
            compared_currency="VND",
            effective_a=eff_a,
            effective_b=amt_b,
            signed_diff=diff,
            threshold_abs_diff=abs(diff),
            tol_green=config.tol_green_vnd,
            tol_yellow=config.tol_yellow_vnd,
            evidence={
                "currency_a": cur_a,
                "currency_b": cur_b,
                "fx_rate_a": format(row_a.fx_rate, "f"),
                "converted_a_vnd": format(eff_a, "f"),
            },
        )
    if (
        row_a.fx_rate is not None
        and row_a.fx_rate > _ZERO
        and row_b.fx_rate is not None
        and row_b.fx_rate > _ZERO
    ):
        eff_a = round_vnd(amt_a * row_a.fx_rate)
        eff_b = round_vnd(amt_b * row_b.fx_rate)
        diff = eff_a - eff_b
        return AmountComparison(
            comparable=True,
            currency_mismatch=False,
            compared_currency="VND",
            effective_a=eff_a,
            effective_b=eff_b,
            signed_diff=diff,
            threshold_abs_diff=abs(diff),
            tol_green=config.tol_green_vnd,
            tol_yellow=config.tol_yellow_vnd,
            evidence={
                "currency_a": cur_a,
                "currency_b": cur_b,
                "fx_rate_a": format(row_a.fx_rate, "f"),
                "fx_rate_b": format(row_b.fx_rate, "f"),
                "converted_a_vnd": format(eff_a, "f"),
                "converted_b_vnd": format(eff_b, "f"),
            },
        )

    return AmountComparison(
        comparable=False,
        currency_mismatch=True,
        compared_currency=None,
        effective_a=amt_a,
        effective_b=amt_b,
        signed_diff=None,
        threshold_abs_diff=None,
        tol_green=config.tol_green_vnd,
        tol_yellow=config.tol_yellow_vnd,
        evidence={
            "currency_a": cur_a,
            "currency_b": cur_b,
            "reason": "missing_fx_rate",
        },
    )


def _key_set(row: Row, primary_key: str, multi_key: str) -> set[str]:
    vals: set[str] = set()
    p = row.keys.get(primary_key, "")
    if p:
        vals.add(p)
    m = row.keys.get(multi_key, "")
    if m:
        for item in m.split("|"):
            if item:
                vals.add(item)
    return vals


def _high_conf_pnrs(row: Row, min_conf: Decimal) -> set[str]:
    if row.key_confidences.get("booking_code", _ONE) < min_conf:
        return set()
    return _key_set(row, "booking_code", "booking_codes")


def _evaluate_keys(
    row_a: Row,
    row_b: Row,
    config: ReconConfig,
) -> tuple[Decimal, bool, str | None, bool]:
    tax_a = row_a.tax_code_root or ""
    tax_b = row_b.tax_code_root or ""
    same_tax = bool(tax_a and tax_b and tax_a == tax_b)

    sym_a = row_a.symbol_norm or ""
    sym_b = row_b.symbol_norm or ""
    tpl_a = row_a.keys.get("template_code", "")
    tpl_b = row_b.keys.get("template_code", "")
    inv_a = row_a.invoice_no_norm or ""
    inv_b = row_b.invoice_no_norm or ""

    no_sym_conflict = not (sym_a and sym_b and sym_a != sym_b)
    no_tpl_conflict = not (tpl_a and tpl_b and tpl_a != tpl_b)
    no_tax_conflict = not (tax_a and tax_b and tax_a != tax_b)

    tickets_a = _key_set(row_a, "ticket_no", "ticket_nos")
    tickets_b = _key_set(row_b, "ticket_no", "ticket_nos")
    if tickets_a & tickets_b:
        return (_ONE, True, "ticket_no", same_tax)

    pnrs_a = _high_conf_pnrs(row_a, config.pnr_hard_key_min_confidence)
    pnrs_b = _high_conf_pnrs(row_b, config.pnr_hard_key_min_confidence)
    if pnrs_a & pnrs_b:
        return (_ONE, True, "booking_code", same_tax)

    if same_tax and inv_a and inv_b and inv_a == inv_b and no_sym_conflict and no_tpl_conflict:
        return (_ONE, True, "tax_invoice", True)

    if (
        sym_a
        and sym_b
        and sym_a == sym_b
        and inv_a
        and inv_b
        and inv_a == inv_b
        and no_tax_conflict
        and no_tpl_conflict
    ):
        return (_ONE, True, "symbol_invoice", same_tax)

    fuzzy_tickets_a = {norm_code_fuzzy(t) for t in tickets_a}
    fuzzy_tickets_b = {norm_code_fuzzy(t) for t in tickets_b}
    if fuzzy_tickets_a & fuzzy_tickets_b:
        return (_FUZZY_KEY_SCORE, False, "fuzzy_key", same_tax)

    fuzzy_pnrs_a = {norm_code_fuzzy(p) for p in pnrs_a}
    fuzzy_pnrs_b = {norm_code_fuzzy(p) for p in pnrs_b}
    if fuzzy_pnrs_a & fuzzy_pnrs_b:
        return (_FUZZY_KEY_SCORE, False, "fuzzy_key", same_tax)

    if inv_a and inv_b and norm_code_fuzzy(inv_a) == norm_code_fuzzy(inv_b):
        if same_tax and no_sym_conflict and no_tpl_conflict:
            return (_FUZZY_KEY_SCORE, False, "fuzzy_key", True)
        if sym_a and sym_b and sym_a == sym_b and no_tax_conflict and no_tpl_conflict:
            return (_FUZZY_KEY_SCORE, False, "fuzzy_key", same_tax)

    if same_tax:
        return (_ONE, False, "tax_code_root", True)

    return (_ZERO, False, None, same_tax)


def _evaluate_name(
    row_a: Row,
    row_b: Row,
    config: ReconConfig,
) -> tuple[Decimal, bool]:
    legal_form_diff = (
        row_a.legal_form is not None
        and row_b.legal_form is not None
        and row_a.legal_form != row_b.legal_form
    )
    core_a = row_a.name_core or ""
    core_b = row_b.name_core or ""
    if not core_a or not core_b:
        return (_ZERO, legal_form_diff)

    token_set = _rapidfuzz_to_unit_decimal(fuzz.token_set_ratio(core_a, core_b))
    wratio = _rapidfuzz_to_unit_decimal(fuzz.WRatio(core_a, core_b))
    best = max(token_set, wratio)
    if legal_form_diff:
        best = max(_ZERO, best - config.legal_form_penalty)
    return (best.quantize(_UNIT_QUANTUM), legal_form_diff)


def _evaluate_amount_score(cmp: AmountComparison) -> Decimal:
    if not cmp.comparable or cmp.threshold_abs_diff is None:
        return _ZERO
    abs_diff = cmp.threshold_abs_diff
    if abs_diff <= cmp.tol_green:
        return _ONE
    if abs_diff >= cmp.tol_yellow or cmp.tol_yellow == cmp.tol_green:
        return _ZERO
    span = cmp.tol_yellow - cmp.tol_green
    remaining = cmp.tol_yellow - abs_diff
    return (remaining / span).quantize(_UNIT_QUANTUM)


def _evaluate_date_score(
    row_a: Row,
    row_b: Row,
    config: ReconConfig,
) -> tuple[Decimal, int | None]:
    if row_a.row_date is None or row_b.row_date is None:
        return (_ZERO, None)
    diff_days = (row_a.row_date - row_b.row_date).days
    abs_days = abs(diff_days)
    if abs_days <= config.date_tol_green_days:
        return (_ONE, diff_days)
    if abs_days >= config.date_tol_days or config.date_tol_days == config.date_tol_green_days:
        return (_ZERO, diff_days)
    span = Decimal(config.date_tol_days - config.date_tol_green_days)
    remaining = Decimal(config.date_tol_days - abs_days)
    return ((remaining / span).quantize(_UNIT_QUANTUM), diff_days)


def classify_candidate(
    candidate: CandidateScore,
    amt_cmp: AmountComparison,
    *,
    same_tax_root: bool,
    config: ReconConfig,
) -> tuple[MatchTier, ReasonCode]:
    """Apply Hard Gates (§7.6–§7.7) — composite score ranks, gates decide traffic-light tier."""
    # Gate 1: Currency mismatch, missing amount, or |Δ_amount| > tol_yellow -> ALWAYS RED
    if (
        amt_cmp.currency_mismatch
        or not amt_cmp.comparable
        or amt_cmp.threshold_abs_diff is None
        or amt_cmp.threshold_abs_diff > amt_cmp.tol_yellow
    ):
        return (MatchTier.RED, ReasonCode.R_RED_AMOUNT_MISMATCH)

    abs_diff = amt_cmp.threshold_abs_diff
    date_ok = (
        candidate.date_diff_days is not None
        and abs(candidate.date_diff_days) <= config.date_tol_green_days
    )
    amount_green = abs_diff <= amt_cmp.tol_green
    green_eligible = candidate.used_hard_key or (
        same_tax_root and candidate.name_score >= config.name_green_threshold
    )

    # Gate 2: GREEN requires EVERY condition simultaneously
    if (
        candidate.total_score >= config.green_min_score
        and amount_green
        and date_ok
        and not candidate.legal_form_diff
        and green_eligible
    ):
        reason = ReasonCode.R_GREEN_KEY if candidate.used_hard_key else ReasonCode.R_GREEN_NAME_TAX
        return (MatchTier.GREEN, reason)

    # Gate 3: Score below yellow floor -> RED
    if candidate.total_score < config.yellow_min_score:
        return (MatchTier.RED, ReasonCode.R_RED_LOW_SCORE)

    # Gate 4: YELLOW with most specific primary reason
    if not amount_green:
        return (MatchTier.YELLOW, ReasonCode.R_YELLOW_AMOUNT_SMALL)
    if candidate.legal_form_diff:
        return (MatchTier.YELLOW, ReasonCode.R_YELLOW_LEGAL_FORM)
    if not date_ok:
        return (MatchTier.YELLOW, ReasonCode.R_YELLOW_DATE_SHIFT)
    return (MatchTier.YELLOW, ReasonCode.R_YELLOW_NAME_FUZZY)


def _score_pair_in_context(
    idx_a: int,
    idx_b: int,
    row_a: Row,
    row_b: Row,
    config: ReconConfig,
) -> ScoredCandidate:
    key_score, used_hard_key, matched_key_kind, same_tax = _evaluate_keys(row_a, row_b, config)
    name_score, legal_form_diff = _evaluate_name(row_a, row_b, config)
    amt_cmp = compare_amounts(row_a, row_b, config)
    amount_score = _evaluate_amount_score(amt_cmp)
    date_score, date_diff_days = _evaluate_date_score(row_a, row_b, config)

    if used_hard_key:
        w = config.weights_with_key
        both_have_name = bool(row_a.name_core and row_b.name_core)
        if both_have_name:
            composite = (
                w.key * key_score
                + w.amount * amount_score
                + w.date * date_score
                + w.name * name_score
            )
        else:
            denom = w.key + w.amount + w.date
            composite = (w.key * key_score + w.amount * amount_score + w.date * date_score) / denom
    else:
        w2 = config.weights_without_key
        composite = (
            w2.name * name_score
            + w2.amount * amount_score
            + w2.date * date_score
            + w2.key_fuzzy * key_score
        )

    total_score = (_HUNDRED * composite).quantize(_SCORE_QUANTUM)
    if total_score < _ZERO:
        total_score = _ZERO
    elif total_score > _HUNDRED:
        total_score = _HUNDRED

    evidence = dict(amt_cmp.evidence)
    if matched_key_kind is not None:
        evidence["matched_key_kind"] = matched_key_kind
    if legal_form_diff:
        evidence["legal_form_a"] = row_a.legal_form or ""
        evidence["legal_form_b"] = row_b.legal_form or ""

    candidate = CandidateScore(
        a_ref=row_a.ref,
        b_ref=row_b.ref,
        key_score=key_score,
        name_score=name_score,
        amount_score=amount_score,
        date_score=date_score,
        total_score=total_score,
        amount_diff=amt_cmp.signed_diff,
        date_diff_days=date_diff_days,
        used_hard_key=used_hard_key,
        legal_form_diff=legal_form_diff,
        matched_key_kind=matched_key_kind,
        currency_mismatch=amt_cmp.currency_mismatch,
        compared_currency=amt_cmp.compared_currency,
        evidence=evidence,
    )
    tier, reason_code = classify_candidate(
        candidate,
        amt_cmp,
        same_tax_root=same_tax,
        config=config,
    )
    return ScoredCandidate(
        idx_a=idx_a,
        idx_b=idx_b,
        candidate=candidate,
        tier=tier,
        reason_code=reason_code,
        same_tax_root=same_tax,
    )


def score_pair(
    row_a: Row,
    row_b: Row,
    config: ReconConfig | None = None,
    *,
    idx_a: int = 0,
    idx_b: int = 0,
) -> ScoredCandidate:
    """Score and gate-classify a single candidate pair ``(row_a, row_b)``."""
    cfg = config if config is not None else ReconConfig()
    with money_context():
        return _score_pair_in_context(idx_a, idx_b, row_a, row_b, cfg)


def score_candidates(
    rows_a: Sequence[Row],
    rows_b: Sequence[Row],
    pairs: Sequence[tuple[int, int]],
    config: ReconConfig | None = None,
) -> tuple[ScoredCandidate, ...]:
    """Score and gate-classify all candidate pairs inside a single ``money_context()``."""
    cfg = config if config is not None else ReconConfig()
    with money_context():
        return tuple(_score_pair_in_context(i, j, rows_a[i], rows_b[j], cfg) for i, j in pairs)


__all__ = [
    "AmountComparison",
    "ScoredCandidate",
    "classify_candidate",
    "compare_amounts",
    "score_candidates",
    "score_pair",
]
