"""Permutation-invariant 2-tier C&B / BHXH reconciliation engine (100% ``Decimal``).

Tier 1 (Unit-level):
- Payroll totals <-> C12-TS summary (participants, capped BHXH/BHTN salary funds,
  period due split DN/NLĐ, prior balance carried forward, late interest warning).
- Bank BHXH DEBIT transfers in period window (excluding bank fees; supports summed
  multi-transfer payments) <-> C12-TS paid/due.

Tier 2 (Employee-level):
- Key hierarchy: ``bhxh_id`` -> ``cccd`` -> ``emp_code`` -> ``bank_account`` ->
  ``normalized_name_nfc``.
- Ambiguous name guard: >= 2 records sharing ``normalized_name_nfc`` without a stronger
  key are downgraded to YELLOW ``CNB_AMBIGUOUS_NAME`` (never matched by row order).
- Covers all 3 payroll disbursement modes:
  1. ``bank`` + ``batch_payroll`` (total batch <-> bank DEBIT + employee net_pay <-> batch).
  2. Individual bank DEBIT transfers per employee (no ``batch_payroll``).
  3. Single lump-sum bank DEBIT matching total net_pay without ``batch_payroll``
     (``BATCH_TOTAL_MATCHED_NO_DETAIL`` instead of false YELLOW unpaid).
- Every canonical ID and tie-breaker derives purely from record content (zero ``row_index``).
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.bank.memo_parser import parse_bank_memo
from vn_invoice_mcp.bank.models import BankDirection, BankStatement, BankTransaction
from vn_invoice_mcp.cnb.models import (
    BatchPayrollRow,
    C12Summary,
    CnBConfig,
    D02Row,
    EmployeeInsuranceGroup,
    PayrollRow,
    build_cnb_finding,
)
from vn_invoice_mcp.core.money import money_context, money_sum, round_vnd
from vn_invoice_mcp.core.text import fold_diacritics
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import StrictDecimal

_ZERO = Decimal("0")
_BHXH_BANK_KEYWORDS = ("BHXH", "BAO HIEM XA HOI", "KHO BAC", "KBNN", "C12")
_SALARY_BANK_KEYWORDS = ("LUONG", "SALARY", "PAYROLL", "THUC LINH", "CHI LUONG")
_D02_DECREASE_MARKERS = ("GIAM", "GH", "NGHI", "THAI_SAN", "THAI SAN", "OM_DAU", "OM DAU", "KL")


class CnBStatus(StrEnum):
    """Traffic-light status strictly limited to GREEN / YELLOW / RED."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"


class CnBReasonCode(StrEnum):
    """Explainable reason codes for 2-tier C&B reconciliation."""

    CNB_T1_MATCHED = "CNB_T1_MATCHED"
    CNB_T1_PARTICIPANT_MISMATCH = "CNB_T1_PARTICIPANT_MISMATCH"
    CNB_T1_SALARY_FUND_MISMATCH = "CNB_T1_SALARY_FUND_MISMATCH"
    CNB_T1_DUE_MISMATCH = "CNB_T1_DUE_MISMATCH"
    CNB_T1_LATE_INTEREST_PRESENT = "CNB_T1_LATE_INTEREST_PRESENT"
    CNB_T1_BANK_BHXH_MATCHED = "CNB_T1_BANK_BHXH_MATCHED"
    CNB_T1_BANK_BHXH_MISMATCH = "CNB_T1_BANK_BHXH_MISMATCH"
    CNB_T1_BANK_BHXH_MISSING = "CNB_T1_BANK_BHXH_MISSING"
    CNB_T1_PAYROLL_BATCH_MATCHED = "CNB_T1_PAYROLL_BATCH_MATCHED"
    CNB_T1_PAYROLL_BATCH_MISMATCH = "CNB_T1_PAYROLL_BATCH_MISMATCH"
    CNB_T1_NO_C12_SUMMARY = "CNB_T1_NO_C12_SUMMARY"
    CNB_GREEN_MATCHED = "CNB_GREEN_MATCHED"
    CNB_EXEMPT_OR_MATERNITY_OK = "CNB_EXEMPT_OR_MATERNITY_OK"
    CNB_FORGOT_DECREASE = "CNB_FORGOT_DECREASE"
    CNB_MISSING_INCREASE = "CNB_MISSING_INCREASE"
    CNB_INSURANCE_BASE_MISMATCH = "CNB_INSURANCE_BASE_MISMATCH"
    CNB_AMBIGUOUS_NAME = "CNB_AMBIGUOUS_NAME"
    CNB_NET_PAY_MATCHED = "CNB_NET_PAY_MATCHED"
    CNB_NET_PAY_MISMATCH = "CNB_NET_PAY_MISMATCH"
    CNB_NET_PAY_UNPAID = "CNB_NET_PAY_UNPAID"
    CNB_GHOST_PAYMENT = "CNB_GHOST_PAYMENT"
    CNB_DUPLICATE_PAYMENT = "CNB_DUPLICATE_PAYMENT"
    BATCH_TOTAL_MATCHED_NO_DETAIL = "BATCH_TOTAL_MATCHED_NO_DETAIL"
    CNB001_UNSUPPORTED_PERIOD_CAP = "CNB001_UNSUPPORTED_PERIOD_CAP"


class EmployeeInsuranceCalc(BaseModel):
    """Statutory insurance contribution breakdown computed for one employee."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bhxh_base_vnd: StrictDecimal = _ZERO
    bhtn_base_vnd: StrictDecimal = _ZERO
    employer_bhxh_vnd: StrictDecimal = _ZERO
    employer_bhyt_vnd: StrictDecimal = _ZERO
    employer_bhtn_vnd: StrictDecimal = _ZERO
    employee_bhxh_vnd: StrictDecimal = _ZERO
    employee_bhyt_vnd: StrictDecimal = _ZERO
    employee_bhtn_vnd: StrictDecimal = _ZERO
    employer_total_vnd: StrictDecimal = _ZERO
    employee_total_vnd: StrictDecimal = _ZERO
    grand_total_vnd: StrictDecimal = _ZERO


class Tier1CheckItem(BaseModel):
    """Unit-level reconciliation check between payroll, C12-TS, and bank."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_id: str
    metric: str
    status: CnBStatus
    reason_code: CnBReasonCode
    expected_vnd: StrictDecimal = _ZERO
    actual_vnd: StrictDecimal = _ZERO
    diff_vnd: StrictDecimal = _ZERO
    detail: str
    evidence: dict[str, str] = Field(default_factory=dict)


class Tier2InsuranceItem(BaseModel):
    """Employee-level BHXH reconciliation item (Payroll <-> D02-LT)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str
    status: CnBStatus
    reason_code: CnBReasonCode
    match_key: str = ""
    emp_code: str = ""
    full_name: str = ""
    bhxh_id: str = ""
    insurance_group: str = ""
    payroll_ins_salary_vnd: StrictDecimal = _ZERO
    d02_ins_salary_vnd: StrictDecimal = _ZERO
    expected_ins_total_vnd: StrictDecimal = _ZERO
    reported_ins_total_vnd: StrictDecimal = _ZERO
    diff_vnd: StrictDecimal = _ZERO
    detail: str
    evidence: dict[str, str] = Field(default_factory=dict)


class PayrollPaymentItem(BaseModel):
    """Employee-level salary disbursement item (Payroll Net Pay <-> Batch / Bank)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str
    status: CnBStatus
    reason_code: CnBReasonCode
    match_key: str = ""
    emp_code: str = ""
    full_name: str = ""
    bank_account: str = ""
    expected_net_vnd: StrictDecimal = _ZERO
    paid_amount_vnd: StrictDecimal = _ZERO
    diff_vnd: StrictDecimal = _ZERO
    tx_refs: tuple[str, ...] = ()
    detail: str
    evidence: dict[str, str] = Field(default_factory=dict)


class CnBSummary(BaseModel):
    """Aggregate summary statistics for a 2-tier C&B reconciliation run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    period: str
    region: Literal[1, 2, 3, 4]
    bhxh_cap_vnd: StrictDecimal = _ZERO
    bhtn_cap_vnd: StrictDecimal = _ZERO
    disbursement_mode: str = "no_bank"
    payroll_count: int = 0
    active_participant_count: int = 0
    d02_count: int = 0
    total_bhxh_fund_vnd: StrictDecimal = _ZERO
    total_bhtn_fund_vnd: StrictDecimal = _ZERO
    total_employer_due_vnd: StrictDecimal = _ZERO
    total_employee_due_vnd: StrictDecimal = _ZERO
    total_due_vnd: StrictDecimal = _ZERO
    total_net_pay_vnd: StrictDecimal = _ZERO
    bank_bhxh_paid_vnd: StrictDecimal = _ZERO
    bank_salary_paid_vnd: StrictDecimal = _ZERO
    green_count: int = 0
    yellow_count: int = 0
    red_count: int = 0


class CnBReconciliationResult(BaseModel):
    """Complete deterministic output of ``reconcile_cnb()``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier1_checks: tuple[Tier1CheckItem, ...] = ()
    tier2_insurance: tuple[Tier2InsuranceItem, ...] = ()
    payroll_payments: tuple[PayrollPaymentItem, ...] = ()
    findings: tuple[Finding, ...] = ()
    summary: CnBSummary
    config: CnBConfig
    source_paths: dict[str, str] = Field(default_factory=dict)
    input_hash: str = ""


@dataclass(frozen=True, slots=True)
class _KeyBundle:
    bhxh_id: str
    cccd: str
    emp_code: str
    bank_account: str
    norm_name_nfc: str


def _norm_id(value: str | None) -> str:
    if not value:
        return ""
    return value.strip().upper().replace(" ", "").replace("-", "").replace(".", "")


def _norm_name_nfc(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _folded_upper(text: str) -> str:
    return " ".join(fold_diacritics(unicodedata.normalize("NFC", text)).upper().split())


def _stable_id(prefix: str, parts: Sequence[str]) -> str:
    payload = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))
    return f"{prefix}-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:10]}"


def _keys_for_payroll(r: PayrollRow) -> _KeyBundle:
    return _KeyBundle(
        bhxh_id=_norm_id(r.bhxh_id),
        cccd=_norm_id(r.cccd),
        emp_code=_norm_id(r.emp_code),
        bank_account=_norm_id(r.bank_account),
        norm_name_nfc=_norm_name_nfc(r.full_name),
    )


def _keys_for_d02(r: D02Row) -> _KeyBundle:
    return _KeyBundle(
        bhxh_id=_norm_id(r.bhxh_id),
        cccd=_norm_id(r.cccd),
        emp_code=_norm_id(r.emp_code),
        bank_account="",
        norm_name_nfc=_norm_name_nfc(r.full_name),
    )


def _keys_for_batch(r: BatchPayrollRow) -> _KeyBundle:
    return _KeyBundle(
        bhxh_id="",
        cccd=_norm_id(r.cccd),
        emp_code=_norm_id(r.emp_code),
        bank_account=_norm_id(r.bank_account),
        norm_name_nfc=_norm_name_nfc(r.full_name),
    )


def _is_d02_inactive_or_leave(row: D02Row) -> bool:
    if row.insurance_group in (
        EmployeeInsuranceGroup.MATERNITY_OR_SICK,
        EmployeeInsuranceGroup.EXEMPT,
    ):
        return True
    code = _folded_upper(row.status_code)
    note = _folded_upper(row.note)
    return any(m in code or m in note for m in _D02_DECREASE_MARKERS)


def compute_employee_insurance(
    insurance_salary_vnd: Decimal,
    group: EmployeeInsuranceGroup,
    config: CnBConfig,
    *,
    bhxh_cap_vnd: Decimal,
    bhtn_cap_vnd: Decimal,
) -> EmployeeInsuranceCalc:
    """Compute statutory employee & employer contributions for one employee row."""
    if group in (EmployeeInsuranceGroup.MATERNITY_OR_SICK, EmployeeInsuranceGroup.EXEMPT):
        return EmployeeInsuranceCalc()

    rates = (
        config.foreigner_rates
        if group == EmployeeInsuranceGroup.FOREIGNER
        else config.vn_standard_rates
    )
    with money_context():
        bhxh_base = min(max(insurance_salary_vnd, _ZERO), bhxh_cap_vnd)
        bhtn_base = (
            _ZERO
            if group == EmployeeInsuranceGroup.FOREIGNER
            else min(max(insurance_salary_vnd, _ZERO), bhtn_cap_vnd)
        )
        dn_bhxh = round_vnd(bhxh_base * rates.employer_bhxh)
        dn_bhyt = round_vnd(bhxh_base * rates.employer_bhyt)
        dn_bhtn = round_vnd(bhtn_base * rates.employer_bhtn)
        em_bhxh = round_vnd(bhxh_base * rates.employee_bhxh)
        em_bhyt = round_vnd(bhxh_base * rates.employee_bhyt)
        em_bhtn = round_vnd(bhtn_base * rates.employee_bhtn)
        dn_tot = dn_bhxh + dn_bhyt + dn_bhtn
        em_tot = em_bhxh + em_bhyt + em_bhtn
        return EmployeeInsuranceCalc(
            bhxh_base_vnd=bhxh_base,
            bhtn_base_vnd=bhtn_base,
            employer_bhxh_vnd=dn_bhxh,
            employer_bhyt_vnd=dn_bhyt,
            employer_bhtn_vnd=dn_bhtn,
            employee_bhxh_vnd=em_bhxh,
            employee_bhyt_vnd=em_bhyt,
            employee_bhtn_vnd=em_bhtn,
            employer_total_vnd=dn_tot,
            employee_total_vnd=em_tot,
            grand_total_vnd=dn_tot + em_tot,
        )


def _reported_ins_total(row: PayrollRow, calc: EmployeeInsuranceCalc) -> Decimal:
    has_emp_parts = any(
        v is not None for v in (row.employee_bhxh_vnd, row.employee_bhyt_vnd, row.employee_bhtn_vnd)
    )
    has_dn_parts = any(
        v is not None for v in (row.employer_bhxh_vnd, row.employer_bhyt_vnd, row.employer_bhtn_vnd)
    )
    if row.employee_total_ins_vnd is not None or row.employer_total_ins_vnd is not None:
        return (row.employee_total_ins_vnd or _ZERO) + (row.employer_total_ins_vnd or _ZERO)
    if has_emp_parts or has_dn_parts:
        return money_sum(
            [
                row.employee_bhxh_vnd or _ZERO,
                row.employee_bhyt_vnd or _ZERO,
                row.employee_bhtn_vnd or _ZERO,
                row.employer_bhxh_vnd or _ZERO,
                row.employer_bhyt_vnd or _ZERO,
                row.employer_bhtn_vnd or _ZERO,
            ]
        )
    return calc.grand_total_vnd


def _period_window(config: CnBConfig) -> tuple[date, date]:
    year = int(config.period[:4])
    month = int(config.period[5:7])
    start = date(year, month, 1)
    end = date(year, 12, 31) if month == 12 else date(year, month + 1, 1) - timedelta(days=1)
    return start - timedelta(days=config.payment_early_days), end + timedelta(
        days=config.payment_lag_days
    )


def _is_bhxh_bank_tx(tx: BankTransaction) -> bool:
    if tx.direction != BankDirection.DEBIT:
        return False
    if parse_bank_memo(tx.memo).is_bank_fee:
        return False
    haystack = _folded_upper(f"{tx.memo} {tx.counterparty_name or ''}")
    return any(kw in haystack for kw in _BHXH_BANK_KEYWORDS)


def _is_salary_bank_tx(tx: BankTransaction) -> bool:
    if tx.direction != BankDirection.DEBIT:
        return False
    if parse_bank_memo(tx.memo).is_bank_fee or _is_bhxh_bank_tx(tx):
        return False
    haystack = _folded_upper(f"{tx.memo} {tx.counterparty_name or ''}")
    return any(kw in haystack for kw in _SALARY_BANK_KEYWORDS)


def _match_by_hierarchy(
    left_keys: list[tuple[str, _KeyBundle]],
    right_keys: list[tuple[str, _KeyBundle]],
    *,
    key_order: Sequence[str],
) -> tuple[list[tuple[str, str, str]], set[str], set[str], set[str], set[str]]:
    """Match left & right IDs strictly by key hierarchy with ambiguous-name protection.

    Returns ``(pairs[(lid, rid, key_name)], amb_left, amb_right, rem_left, rem_right)``.
    """
    rem_left = {lid for lid, _ in left_keys}
    rem_right = {rid for rid, _ in right_keys}
    left_map = dict(left_keys)
    right_map = dict(right_keys)
    pairs: list[tuple[str, str, str]] = []
    amb_left: set[str] = set()
    amb_right: set[str] = set()

    for key_name in key_order:
        if key_name == "norm_name_nfc":
            l_by_name: dict[str, list[str]] = defaultdict(list)
            r_by_name: dict[str, list[str]] = defaultdict(list)
            for lid in sorted(rem_left):
                nv = getattr(left_map[lid], key_name)
                if nv:
                    l_by_name[nv].append(lid)
            for rid in sorted(rem_right):
                nv = getattr(right_map[rid], key_name)
                if nv:
                    r_by_name[nv].append(rid)
            for name_val in sorted(set(l_by_name) & set(r_by_name)):
                ls = l_by_name[name_val]
                rs = r_by_name[name_val]
                if len(ls) >= 2 or len(rs) >= 2:
                    amb_left.update(ls)
                    amb_right.update(rs)
                    rem_left.difference_update(ls)
                    rem_right.difference_update(rs)
                else:
                    pairs.append((ls[0], rs[0], "normalized_name_nfc"))
                    rem_left.discard(ls[0])
                    rem_right.discard(rs[0])
            continue

        l_idx: dict[str, list[str]] = defaultdict(list)
        r_idx: dict[str, list[str]] = defaultdict(list)
        for lid in sorted(rem_left):
            kv = getattr(left_map[lid], key_name)
            if kv:
                l_idx[kv].append(lid)
        for rid in sorted(rem_right):
            kv = getattr(right_map[rid], key_name)
            if kv:
                r_idx[kv].append(rid)
        for kv in sorted(set(l_idx) & set(r_idx)):
            ls = sorted(l_idx[kv])
            rs = sorted(r_idx[kv])
            if len(ls) == 1 and len(rs) == 1:
                pairs.append((ls[0], rs[0], key_name))
                rem_left.discard(ls[0])
                rem_right.discard(rs[0])

    return pairs, amb_left, amb_right, rem_left, rem_right


def _match_payment_records(
    pay_rows: Sequence[PayrollRow],
    pay_targets: Sequence[tuple[str, _KeyBundle, Decimal, str, str]],
    tol: Decimal,
) -> tuple[list[PayrollPaymentItem], Decimal]:
    """Match payroll Net Pay rows against payment targets (batch rows or individual bank txs)."""
    items: list[PayrollPaymentItem] = []
    p_by_id = {p.row_id: p for p in pay_rows}
    t_by_id = {t[0]: t for t in pay_targets}
    total_paid = money_sum(t[2] for t in pay_targets)

    key_order = ("cccd", "emp_code", "bank_account", "norm_name_nfc")
    # Build multi-match grouping for duplicate payout detection first on strong unique keys.
    matched_p: set[str] = set()
    matched_t: set[str] = set()

    for key_name in ("cccd", "emp_code", "bank_account"):
        p_grp: dict[str, list[PayrollRow]] = defaultdict(list)
        t_grp: dict[str, list[tuple[str, _KeyBundle, Decimal, str, str]]] = defaultdict(list)
        for p in sorted(pay_rows, key=lambda x: x.row_id):
            if p.row_id in matched_p:
                continue
            kv = getattr(_keys_for_payroll(p), key_name)
            if kv:
                p_grp[kv].append(p)
        for t in sorted(pay_targets, key=lambda x: x[0]):
            if t[0] in matched_t:
                continue
            kv = getattr(t[1], key_name)
            if kv:
                t_grp[kv].append(t)
        for kv in sorted(set(p_grp) & set(t_grp)):
            ps = p_grp[kv]
            ts = t_grp[kv]
            if len(ps) == 1 and len(ts) >= 2:
                p = ps[0]
                sum_paid = money_sum(x[2] for x in ts)
                tx_refs = tuple(sorted({x[3] for x in ts if x[3]}))
                items.append(
                    PayrollPaymentItem(
                        item_id=_stable_id("PAY", [p.row_id, *[x[0] for x in ts]]),
                        status=CnBStatus.RED,
                        reason_code=CnBReasonCode.CNB_DUPLICATE_PAYMENT,
                        match_key=key_name,
                        emp_code=p.emp_code or "",
                        full_name=p.full_name,
                        bank_account=p.bank_account or "",
                        expected_net_vnd=p.net_pay_vnd,
                        paid_amount_vnd=sum_paid,
                        diff_vnd=sum_paid - p.net_pay_vnd,
                        tx_refs=tx_refs,
                        detail=f"Phát hiện chi trùng {len(ts)} lần cho cùng một nhân sự.",
                        evidence={"count": str(len(ts)), "key": key_name},
                    )
                )
                matched_p.add(p.row_id)
                for x in ts:
                    matched_t.add(x[0])

    # Run hierarchical 1-1 matching for remaining payable employees & payment targets.
    rem_p_keys = [
        (p.row_id, _keys_for_payroll(p))
        for p in sorted(pay_rows, key=lambda x: x.row_id)
        if p.row_id not in matched_p and p.net_pay_vnd > _ZERO
    ]
    rem_t_keys = [
        (t[0], t[1]) for t in sorted(pay_targets, key=lambda x: x[0]) if t[0] not in matched_t
    ]
    pairs, amb_l, amb_r, left_unmatched, right_unmatched = _match_by_hierarchy(
        rem_p_keys, rem_t_keys, key_order=key_order
    )

    for pid, tid, key_name in pairs:
        p = p_by_id[pid]
        t = t_by_id[tid]
        diff = t[2] - p.net_pay_vnd
        is_ok = abs(diff) <= tol
        items.append(
            PayrollPaymentItem(
                item_id=_stable_id("PAY", [pid, tid]),
                status=CnBStatus.GREEN if is_ok else CnBStatus.RED,
                reason_code=(
                    CnBReasonCode.CNB_NET_PAY_MATCHED
                    if is_ok
                    else CnBReasonCode.CNB_NET_PAY_MISMATCH
                ),
                match_key=key_name,
                emp_code=p.emp_code or "",
                full_name=p.full_name,
                bank_account=p.bank_account or "",
                expected_net_vnd=p.net_pay_vnd,
                paid_amount_vnd=t[2],
                diff_vnd=diff,
                tx_refs=(t[3],) if t[3] else (),
                detail=(
                    "Khớp thực lĩnh nhân viên với chứng từ chi lương."
                    if is_ok
                    else "Lệch số tiền thực lĩnh vượt ngưỡng dung sai."
                ),
                evidence={"key": key_name, "abs_diff_vnd": str(abs(diff))},
            )
        )

    for pid in sorted(amb_l):
        p = p_by_id[pid]
        items.append(
            PayrollPaymentItem(
                item_id=_stable_id("PAY-AMB", [pid]),
                status=CnBStatus.YELLOW,
                reason_code=CnBReasonCode.CNB_AMBIGUOUS_NAME,
                emp_code=p.emp_code or "",
                full_name=p.full_name,
                bank_account=p.bank_account or "",
                expected_net_vnd=p.net_pay_vnd,
                detail="Trùng họ tên nhân viên và thiếu khóa định danh mạnh; cần kiểm tra tay.",
            )
        )
    for tid in sorted(amb_r):
        t = t_by_id[tid]
        items.append(
            PayrollPaymentItem(
                item_id=_stable_id("PAY-AMB-T", [tid]),
                status=CnBStatus.YELLOW,
                reason_code=CnBReasonCode.CNB_AMBIGUOUS_NAME,
                full_name=t[4],
                bank_account=t[1].bank_account,
                paid_amount_vnd=t[2],
                tx_refs=(t[3],) if t[3] else (),
                detail="Trùng họ tên ở danh sách chi lương và thiếu khóa mạnh; cần kiểm tra tay.",
            )
        )
    for pid in sorted(left_unmatched):
        p = p_by_id[pid]
        items.append(
            PayrollPaymentItem(
                item_id=_stable_id("PAY-UNP", [pid]),
                status=CnBStatus.YELLOW,
                reason_code=CnBReasonCode.CNB_NET_PAY_UNPAID,
                emp_code=p.emp_code or "",
                full_name=p.full_name,
                bank_account=p.bank_account or "",
                expected_net_vnd=p.net_pay_vnd,
                diff_vnd=-p.net_pay_vnd,
                detail="Nhân viên có thực lĩnh > 0 nhưng chưa thấy giao dịch chi lương tương ứng.",
            )
        )
    for tid in sorted(right_unmatched):
        t = t_by_id[tid]
        items.append(
            PayrollPaymentItem(
                item_id=_stable_id("PAY-GHOST", [tid]),
                status=CnBStatus.RED,
                reason_code=CnBReasonCode.CNB_GHOST_PAYMENT,
                emp_code=t[1].emp_code,
                full_name=t[4],
                bank_account=t[1].bank_account,
                paid_amount_vnd=t[2],
                diff_vnd=t[2],
                tx_refs=(t[3],) if t[3] else (),
                detail="Chi lương ngoài bảng lương hoặc sai thông tin định danh/STK.",
            )
        )
    return items, total_paid


def reconcile_cnb(
    payroll_rows: Sequence[PayrollRow],
    *,
    config: CnBConfig,
    c12_summary: C12Summary | None = None,
    d02_rows: Sequence[D02Row] = (),
    batch_rows: Sequence[BatchPayrollRow] = (),
    bank_statement: BankStatement | None = None,
    source_paths: dict[str, str] | None = None,
) -> CnBReconciliationResult:
    """Run deterministic, permutation-invariant 2-tier C&B / BHXH reconciliation."""
    bhxh_cap, bhtn_cap, cap_findings = config.resolve_caps()
    findings: list[Finding] = list(cap_findings)
    if bank_statement is not None:
        findings.extend(bank_statement.findings)

    if bhxh_cap is None or bhtn_cap is None:
        t1_err = Tier1CheckItem(
            check_id="T1-CAP-ERROR",
            metric="period_caps",
            status=CnBStatus.RED,
            reason_code=CnBReasonCode.CNB001_UNSUPPORTED_PERIOD_CAP,
            detail=f"Không thể xác định trần BHXH/BHTN mặc định cho kỳ {config.period}.",
        )
        return CnBReconciliationResult(
            tier1_checks=(t1_err,),
            findings=tuple(findings),
            summary=CnBSummary(
                period=config.period,
                region=config.region,
                payroll_count=len(payroll_rows),
                d02_count=len(d02_rows),
                red_count=1,
            ),
            config=config,
            source_paths=dict(source_paths) if source_paths else {},
            input_hash=_stable_id("CNB", [config.period, str(config.region), "cap_error"]),
        )

    tol = config.amount_tol_vnd
    sorted_payroll = sorted(
        payroll_rows,
        key=lambda r: (
            _norm_id(r.bhxh_id),
            _norm_id(r.cccd),
            _norm_id(r.emp_code),
            _norm_name_nfc(r.full_name),
            r.row_id,
        ),
    )
    sorted_d02 = sorted(
        d02_rows,
        key=lambda r: (
            _norm_id(r.bhxh_id),
            _norm_id(r.cccd),
            _norm_id(r.emp_code),
            _norm_name_nfc(r.full_name),
            r.row_id,
        ),
    )

    calc_by_pid: dict[str, EmployeeInsuranceCalc] = {
        r.row_id: compute_employee_insurance(
            r.insurance_salary_vnd,
            r.insurance_group,
            config,
            bhxh_cap_vnd=bhxh_cap,
            bhtn_cap_vnd=bhtn_cap,
        )
        for r in sorted_payroll
    }

    active_payroll = [
        r
        for r in sorted_payroll
        if r.insurance_group
        in (EmployeeInsuranceGroup.VN_STANDARD, EmployeeInsuranceGroup.FOREIGNER)
    ]
    total_bhxh_fund = money_sum(calc_by_pid[r.row_id].bhxh_base_vnd for r in active_payroll)
    total_bhtn_fund = money_sum(calc_by_pid[r.row_id].bhtn_base_vnd for r in active_payroll)
    total_dn_due = money_sum(calc_by_pid[r.row_id].employer_total_vnd for r in active_payroll)
    total_em_due = money_sum(calc_by_pid[r.row_id].employee_total_vnd for r in active_payroll)
    total_due = total_dn_due + total_em_due
    total_net_pay = money_sum(r.net_pay_vnd for r in sorted_payroll if r.net_pay_vnd > _ZERO)

    # ---- Tier 1: Unit-level Payroll <-> C12-TS <-> Bank BHXH ----
    tier1: list[Tier1CheckItem] = []
    if c12_summary is None:
        tier1.append(
            Tier1CheckItem(
                check_id="T1-NO-C12",
                metric="c12_summary",
                status=CnBStatus.YELLOW,
                reason_code=CnBReasonCode.CNB_T1_NO_C12_SUMMARY,
                expected_vnd=total_due,
                detail="Chưa cung cấp thông báo C12-TS để đối chiếu tổng đơn vị.",
            )
        )
    else:
        p_diff = Decimal(c12_summary.participant_count - len(active_payroll))
        tier1.append(
            Tier1CheckItem(
                check_id="T1-PARTICIPANTS",
                metric="participant_count",
                status=CnBStatus.GREEN if p_diff == _ZERO else CnBStatus.RED,
                reason_code=(
                    CnBReasonCode.CNB_T1_MATCHED
                    if p_diff == _ZERO
                    else CnBReasonCode.CNB_T1_PARTICIPANT_MISMATCH
                ),
                expected_vnd=Decimal(len(active_payroll)),
                actual_vnd=Decimal(c12_summary.participant_count),
                diff_vnd=p_diff,
                detail="Đối chiếu số lao động tham gia BHXH giữa Bảng lương và C12-TS.",
            )
        )
        bhxh_fund_diff = c12_summary.bhxh_salary_fund_vnd - total_bhxh_fund
        tier1.append(
            Tier1CheckItem(
                check_id="T1-BHXH-FUND",
                metric="bhxh_salary_fund_vnd",
                status=CnBStatus.GREEN if abs(bhxh_fund_diff) <= tol else CnBStatus.RED,
                reason_code=(
                    CnBReasonCode.CNB_T1_MATCHED
                    if abs(bhxh_fund_diff) <= tol
                    else CnBReasonCode.CNB_T1_SALARY_FUND_MISMATCH
                ),
                expected_vnd=total_bhxh_fund,
                actual_vnd=c12_summary.bhxh_salary_fund_vnd,
                diff_vnd=bhxh_fund_diff,
                detail="Đối chiếu tổng quỹ lương đóng BHXH (đã áp trần).",
                evidence={"bhxh_cap_vnd": str(bhxh_cap)},
            )
        )
        bhtn_fund_diff = c12_summary.bhtn_salary_fund_vnd - total_bhtn_fund
        tier1.append(
            Tier1CheckItem(
                check_id="T1-BHTN-FUND",
                metric="bhtn_salary_fund_vnd",
                status=CnBStatus.GREEN if abs(bhtn_fund_diff) <= tol else CnBStatus.RED,
                reason_code=(
                    CnBReasonCode.CNB_T1_MATCHED
                    if abs(bhtn_fund_diff) <= tol
                    else CnBReasonCode.CNB_T1_SALARY_FUND_MISMATCH
                ),
                expected_vnd=total_bhtn_fund,
                actual_vnd=c12_summary.bhtn_salary_fund_vnd,
                diff_vnd=bhtn_fund_diff,
                detail="Đối chiếu tổng quỹ lương đóng BHTN (đã áp trần theo vùng).",
                evidence={"bhtn_cap_vnd": str(bhtn_cap), "region": str(config.region)},
            )
        )
        due_diff = c12_summary.period_due_total_vnd - total_due
        tier1.append(
            Tier1CheckItem(
                check_id="T1-DUE-TOTAL",
                metric="period_due_total_vnd",
                status=CnBStatus.GREEN if abs(due_diff) <= tol else CnBStatus.RED,
                reason_code=(
                    CnBReasonCode.CNB_T1_MATCHED
                    if abs(due_diff) <= tol
                    else CnBReasonCode.CNB_T1_DUE_MISMATCH
                ),
                expected_vnd=total_due,
                actual_vnd=c12_summary.period_due_total_vnd,
                diff_vnd=due_diff,
                detail="Đối chiếu số phải đóng phát sinh kỳ này (DN + NLĐ).",
                evidence={
                    "employer_due_vnd": str(total_dn_due),
                    "employee_due_vnd": str(total_em_due),
                    "prior_balance_vnd": str(c12_summary.prior_balance_vnd),
                },
            )
        )
        if c12_summary.late_interest_vnd > _ZERO:
            tier1.append(
                Tier1CheckItem(
                    check_id="T1-LATE-INTEREST",
                    metric="late_interest_vnd",
                    status=CnBStatus.YELLOW,
                    reason_code=CnBReasonCode.CNB_T1_LATE_INTEREST_PRESENT,
                    expected_vnd=_ZERO,
                    actual_vnd=c12_summary.late_interest_vnd,
                    diff_vnd=c12_summary.late_interest_vnd,
                    detail="C12-TS phát sinh lãi chậm đóng; cần kiểm tra nguyên nhân nộp trễ.",
                )
            )

    # Bank BHXH DEBIT transfers in period window
    win_start, win_end = _period_window(config)
    bank_bhxh_txs: list[BankTransaction] = []
    bank_sal_txs: list[BankTransaction] = []
    if bank_statement is not None:
        for tx in sorted(bank_statement.transactions, key=lambda x: (x.tx_date, x.amount, x.tx_id)):
            if not (win_start <= tx.tx_date <= win_end):
                continue
            if _is_bhxh_bank_tx(tx):
                bank_bhxh_txs.append(tx)
            elif _is_salary_bank_tx(tx):
                bank_sal_txs.append(tx)

    bank_bhxh_paid = money_sum(tx.amount for tx in bank_bhxh_txs)
    if bank_statement is not None and c12_summary is not None:
        c12_target = (
            c12_summary.paid_in_period_vnd
            if c12_summary.paid_in_period_vnd > _ZERO
            else c12_summary.period_due_total_vnd
            + c12_summary.prior_balance_vnd
            + c12_summary.late_interest_vnd
        )
        if not bank_bhxh_txs:
            tier1.append(
                Tier1CheckItem(
                    check_id="T1-BANK-BHXH",
                    metric="bank_bhxh_payment",
                    status=CnBStatus.YELLOW,
                    reason_code=CnBReasonCode.CNB_T1_BANK_BHXH_MISSING,
                    expected_vnd=c12_target,
                    actual_vnd=_ZERO,
                    diff_vnd=-c12_target,
                    detail="Chưa tìm thấy lệnh DEBIT nộp BHXH trên sao kê trong cửa sổ kỳ.",
                )
            )
        else:
            b_diff = bank_bhxh_paid - c12_target
            tier1.append(
                Tier1CheckItem(
                    check_id="T1-BANK-BHXH",
                    metric="bank_bhxh_payment",
                    status=CnBStatus.GREEN if abs(b_diff) <= tol else CnBStatus.RED,
                    reason_code=(
                        CnBReasonCode.CNB_T1_BANK_BHXH_MATCHED
                        if abs(b_diff) <= tol
                        else CnBReasonCode.CNB_T1_BANK_BHXH_MISMATCH
                    ),
                    expected_vnd=c12_target,
                    actual_vnd=bank_bhxh_paid,
                    diff_vnd=b_diff,
                    detail="Đối chiếu tổng các lệnh DEBIT nộp BHXH với C12-TS.",
                    evidence={"tx_count": str(len(bank_bhxh_txs))},
                )
            )

    # ---- Tier 2: Employee-level Payroll <-> D02-LT ----
    tier2_ins: list[Tier2InsuranceItem] = []
    d02_by_id = {d.row_id: d for d in sorted_d02}
    p_by_id = {p.row_id: p for p in sorted_payroll}
    p_keys = [(p.row_id, _keys_for_payroll(p)) for p in sorted_payroll]
    d_keys = [(d.row_id, _keys_for_d02(d)) for d in sorted_d02]
    d_pairs, d_amb_l, d_amb_r, d_left_rem, d_right_rem = _match_by_hierarchy(
        p_keys,
        d_keys,
        key_order=("bhxh_id", "cccd", "emp_code", "norm_name_nfc"),
    )

    for pid, did, key_name in d_pairs:
        p = p_by_id[pid]
        d = d02_by_id[did]
        calc = calc_by_pid[pid]
        rep_total = _reported_ins_total(p, calc)
        sal_diff = p.insurance_salary_vnd - d.insurance_salary_vnd
        ins_diff = rep_total - calc.grand_total_vnd
        if p.insurance_group in (
            EmployeeInsuranceGroup.MATERNITY_OR_SICK,
            EmployeeInsuranceGroup.EXEMPT,
        ):
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS", [pid, did]),
                    status=CnBStatus.GREEN,
                    reason_code=CnBReasonCode.CNB_EXEMPT_OR_MATERNITY_OK,
                    match_key=key_name,
                    emp_code=p.emp_code or d.emp_code or "",
                    full_name=p.full_name or d.full_name,
                    bhxh_id=p.bhxh_id or d.bhxh_id or "",
                    insurance_group=p.insurance_group.value,
                    payroll_ins_salary_vnd=p.insurance_salary_vnd,
                    d02_ins_salary_vnd=d.insurance_salary_vnd,
                    expected_ins_total_vnd=calc.grand_total_vnd,
                    reported_ins_total_vnd=rep_total,
                    diff_vnd=_ZERO,
                    detail="Nhân sự thuộc diện nghỉ thai sản/ốm đau hoặc miễn đóng; hợp lệ.",
                )
            )
        elif abs(sal_diff) > tol or abs(ins_diff) > tol:
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS", [pid, did]),
                    status=CnBStatus.RED,
                    reason_code=CnBReasonCode.CNB_INSURANCE_BASE_MISMATCH,
                    match_key=key_name,
                    emp_code=p.emp_code or d.emp_code or "",
                    full_name=p.full_name or d.full_name,
                    bhxh_id=p.bhxh_id or d.bhxh_id or "",
                    insurance_group=p.insurance_group.value,
                    payroll_ins_salary_vnd=p.insurance_salary_vnd,
                    d02_ins_salary_vnd=d.insurance_salary_vnd,
                    expected_ins_total_vnd=calc.grand_total_vnd,
                    reported_ins_total_vnd=rep_total,
                    diff_vnd=sal_diff if abs(sal_diff) > tol else ins_diff,
                    detail="Lệch mức lương đóng BHXH hoặc số trích nộp vượt dung sai.",
                    evidence={"key": key_name, "salary_diff_vnd": str(sal_diff)},
                )
            )
        else:
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS", [pid, did]),
                    status=CnBStatus.GREEN,
                    reason_code=CnBReasonCode.CNB_GREEN_MATCHED,
                    match_key=key_name,
                    emp_code=p.emp_code or d.emp_code or "",
                    full_name=p.full_name or d.full_name,
                    bhxh_id=p.bhxh_id or d.bhxh_id or "",
                    insurance_group=p.insurance_group.value,
                    payroll_ins_salary_vnd=p.insurance_salary_vnd,
                    d02_ins_salary_vnd=d.insurance_salary_vnd,
                    expected_ins_total_vnd=calc.grand_total_vnd,
                    reported_ins_total_vnd=rep_total,
                    diff_vnd=_ZERO,
                    detail="Khớp hoàn toàn bảng lương và D02-LT.",
                    evidence={"key": key_name},
                )
            )

    for pid in sorted(d_amb_l):
        p = p_by_id[pid]
        tier2_ins.append(
            Tier2InsuranceItem(
                item_id=_stable_id("INS-AMB", [pid]),
                status=CnBStatus.YELLOW,
                reason_code=CnBReasonCode.CNB_AMBIGUOUS_NAME,
                emp_code=p.emp_code or "",
                full_name=p.full_name,
                bhxh_id=p.bhxh_id or "",
                insurance_group=p.insurance_group.value,
                payroll_ins_salary_vnd=p.insurance_salary_vnd,
                detail="Trùng họ tên nhân sự trên bảng lương và thiếu khóa mạnh; cấm ghép thứ tự.",
            )
        )
    for did in sorted(d_amb_r):
        d = d02_by_id[did]
        tier2_ins.append(
            Tier2InsuranceItem(
                item_id=_stable_id("INS-AMB-D", [did]),
                status=CnBStatus.YELLOW,
                reason_code=CnBReasonCode.CNB_AMBIGUOUS_NAME,
                emp_code=d.emp_code or "",
                full_name=d.full_name,
                bhxh_id=d.bhxh_id or "",
                insurance_group=d.insurance_group.value,
                d02_ins_salary_vnd=d.insurance_salary_vnd,
                detail="Trùng họ tên trên D02-LT và thiếu khóa mạnh; cấm ghép theo thứ tự dòng.",
            )
        )
    for pid in sorted(d_left_rem):
        p = p_by_id[pid]
        if p.insurance_group in (
            EmployeeInsuranceGroup.MATERNITY_OR_SICK,
            EmployeeInsuranceGroup.EXEMPT,
        ):
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS-EX", [pid]),
                    status=CnBStatus.GREEN,
                    reason_code=CnBReasonCode.CNB_EXEMPT_OR_MATERNITY_OK,
                    emp_code=p.emp_code or "",
                    full_name=p.full_name,
                    bhxh_id=p.bhxh_id or "",
                    insurance_group=p.insurance_group.value,
                    payroll_ins_salary_vnd=p.insurance_salary_vnd,
                    detail="Đối tượng miễn đóng / thai sản không bắt buộc trên danh sách đóng.",
                )
            )
        else:
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS-MI", [pid]),
                    status=CnBStatus.RED,
                    reason_code=CnBReasonCode.CNB_MISSING_INCREASE,
                    emp_code=p.emp_code or "",
                    full_name=p.full_name,
                    bhxh_id=p.bhxh_id or "",
                    insurance_group=p.insurance_group.value,
                    payroll_ins_salary_vnd=p.insurance_salary_vnd,
                    expected_ins_total_vnd=calc_by_pid[pid].grand_total_vnd,
                    detail=(
                        "Chưa báo tăng: có trên bảng lương diện bắt buộc nhưng thiếu trên D02-LT."
                    ),
                )
            )
    for did in sorted(d_right_rem):
        d = d02_by_id[did]
        if _is_d02_inactive_or_leave(d):
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS-LV", [did]),
                    status=CnBStatus.GREEN,
                    reason_code=CnBReasonCode.CNB_EXEMPT_OR_MATERNITY_OK,
                    emp_code=d.emp_code or "",
                    full_name=d.full_name,
                    bhxh_id=d.bhxh_id or "",
                    insurance_group=d.insurance_group.value,
                    d02_ins_salary_vnd=d.insurance_salary_vnd,
                    detail="Nhân sự báo nghỉ thai sản/ốm đau/đã báo giảm trên D02-LT; hợp lệ.",
                )
            )
        else:
            tier2_ins.append(
                Tier2InsuranceItem(
                    item_id=_stable_id("INS-FD", [did]),
                    status=CnBStatus.RED,
                    reason_code=CnBReasonCode.CNB_FORGOT_DECREASE,
                    emp_code=d.emp_code or "",
                    full_name=d.full_name,
                    bhxh_id=d.bhxh_id or "",
                    insurance_group=d.insurance_group.value,
                    d02_ins_salary_vnd=d.insurance_salary_vnd,
                    detail="Quên báo giảm: đang đóng trên D02-LT nhưng không còn trên bảng lương.",
                )
            )

    # ---- Tier 2: Salary Disbursement (3 modes) ----
    pay_items: list[PayrollPaymentItem] = []
    disbursement_mode = "no_bank"
    bank_sal_paid = money_sum(tx.amount for tx in bank_sal_txs)

    if batch_rows:
        disbursement_mode = "bank_and_batch" if bank_statement is not None else "batch_only"
        targets = [
            (
                b.row_id,
                _keys_for_batch(b),
                b.amount_vnd,
                b.tx_ref or b.row_id,
                b.full_name,
            )
            for b in sorted(batch_rows, key=lambda x: x.row_id)
        ]
        pay_items, batch_total = _match_payment_records(sorted_payroll, targets, tol)
        if bank_statement is not None:
            s_diff = bank_sal_paid - batch_total
            tier1.append(
                Tier1CheckItem(
                    check_id="T1-SALARY-BATCH-BANK",
                    metric="salary_batch_vs_bank",
                    status=CnBStatus.GREEN if abs(s_diff) <= tol else CnBStatus.RED,
                    reason_code=(
                        CnBReasonCode.CNB_T1_PAYROLL_BATCH_MATCHED
                        if abs(s_diff) <= tol
                        else CnBReasonCode.CNB_T1_PAYROLL_BATCH_MISMATCH
                    ),
                    expected_vnd=batch_total,
                    actual_vnd=bank_sal_paid,
                    diff_vnd=s_diff,
                    detail=(
                        "Đối chiếu tổng danh sách chi lương lô (batch) với lệnh DEBIT ngân hàng."
                    ),
                    evidence={"bank_tx_count": str(len(bank_sal_txs))},
                )
            )
    elif bank_statement is not None and bank_sal_txs:
        payable_emp_count = sum(1 for p in sorted_payroll if p.net_pay_vnd > _ZERO)
        is_lump_sum = (
            len(bank_sal_txs) == 1
            and abs(bank_sal_paid - total_net_pay) <= tol
            and (payable_emp_count >= 2 or not bank_sal_txs[0].counterparty_account)
        )
        if is_lump_sum:
            disbursement_mode = "lump_sum_no_detail"
            tx0 = bank_sal_txs[0]
            tier1.append(
                Tier1CheckItem(
                    check_id="T1-SALARY-LUMP-SUM",
                    metric="salary_total_vs_bank",
                    status=CnBStatus.GREEN,
                    reason_code=CnBReasonCode.CNB_T1_PAYROLL_BATCH_MATCHED,
                    expected_vnd=total_net_pay,
                    actual_vnd=bank_sal_paid,
                    diff_vnd=bank_sal_paid - total_net_pay,
                    detail="Khớp lệnh chi lương tổng duy nhất trên sao kê với tổng thực lĩnh.",
                    evidence={"tx_ref": tx0.tx_ref or tx0.tx_id},
                )
            )
            for p in sorted_payroll:
                if p.net_pay_vnd <= _ZERO:
                    continue
                pay_items.append(
                    PayrollPaymentItem(
                        item_id=_stable_id("PAY-BULK", [p.row_id, tx0.tx_id]),
                        status=CnBStatus.GREEN,
                        reason_code=CnBReasonCode.BATCH_TOTAL_MATCHED_NO_DETAIL,
                        emp_code=p.emp_code or "",
                        full_name=p.full_name,
                        bank_account=p.bank_account or "",
                        expected_net_vnd=p.net_pay_vnd,
                        paid_amount_vnd=p.net_pay_vnd,
                        diff_vnd=_ZERO,
                        tx_refs=(tx0.tx_ref or tx0.tx_id,),
                        detail=(
                            "Đã khớp tổng chi lương trên sao kê nhưng chưa có file lô chi tiết "
                            "(BATCH_TOTAL_MATCHED_NO_DETAIL)."
                        ),
                    )
                )
        else:
            disbursement_mode = "individual_bank_transfers"
            tx_targets = [
                (
                    tx.tx_id,
                    _KeyBundle(
                        bhxh_id="",
                        cccd="",
                        emp_code="",
                        bank_account=_norm_id(tx.counterparty_account),
                        norm_name_nfc=_norm_name_nfc(tx.counterparty_name or ""),
                    ),
                    tx.amount,
                    tx.tx_ref or tx.tx_id,
                    tx.counterparty_name or tx.memo,
                )
                for tx in bank_sal_txs
            ]
            pay_items, _ = _match_payment_records(sorted_payroll, tx_targets, tol)

    tier1.sort(key=lambda x: x.check_id)
    tier2_ins.sort(key=lambda x: (x.status.value, x.reason_code.value, x.item_id))
    pay_items.sort(key=lambda x: (x.status.value, x.reason_code.value, x.item_id))

    all_statuses = [
        *(x.status for x in tier1),
        *(x.status for x in tier2_ins),
        *(x.status for x in pay_items),
    ]
    counts = Counter(all_statuses)

    hash_payload = json.dumps(
        {
            "cfg": config.model_dump(mode="json"),
            "payroll": sorted(r.row_id for r in sorted_payroll),
            "d02": sorted(r.row_id for r in sorted_d02),
            "batch": sorted(r.row_id for r in batch_rows),
            "bank": sorted(
                tx.tx_id for tx in (bank_statement.transactions if bank_statement else ())
            ),
            "c12": c12_summary.model_dump(mode="json") if c12_summary else None,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    input_hash = hashlib.sha256(hash_payload.encode("utf-8")).hexdigest()

    if bank_statement is not None and not bank_sal_txs and not batch_rows:
        findings.append(
            build_cnb_finding(
                "CNB008_ROW_SKIPPED",
                evidence={"note": "no_salary_debit_found_in_window"},
                source_ref="bank_statement",
                message_vi="Không tìm thấy giao dịch chi lương DEBIT nào trong cửa sổ kỳ.",
                message_en="No salary DEBIT transaction found inside the period window.",
            )
        )

    summary = CnBSummary(
        period=config.period,
        region=config.region,
        bhxh_cap_vnd=bhxh_cap,
        bhtn_cap_vnd=bhtn_cap,
        disbursement_mode=disbursement_mode,
        payroll_count=len(sorted_payroll),
        active_participant_count=len(active_payroll),
        d02_count=len(sorted_d02),
        total_bhxh_fund_vnd=total_bhxh_fund,
        total_bhtn_fund_vnd=total_bhtn_fund,
        total_employer_due_vnd=total_dn_due,
        total_employee_due_vnd=total_em_due,
        total_due_vnd=total_due,
        total_net_pay_vnd=total_net_pay,
        bank_bhxh_paid_vnd=bank_bhxh_paid,
        bank_salary_paid_vnd=bank_sal_paid,
        green_count=counts[CnBStatus.GREEN],
        yellow_count=counts[CnBStatus.YELLOW],
        red_count=counts[CnBStatus.RED],
    )
    return CnBReconciliationResult(
        tier1_checks=tuple(tier1),
        tier2_insurance=tuple(tier2_ins),
        payroll_payments=tuple(pay_items),
        findings=tuple(findings),
        summary=summary,
        config=config,
        source_paths=dict(source_paths) if source_paths else {},
        input_hash=input_hash,
    )


__all__ = [
    "CnBReasonCode",
    "CnBReconciliationResult",
    "CnBStatus",
    "CnBSummary",
    "EmployeeInsuranceCalc",
    "PayrollPaymentItem",
    "Tier1CheckItem",
    "Tier2InsuranceItem",
    "compute_employee_insurance",
    "reconcile_cnb",
]
