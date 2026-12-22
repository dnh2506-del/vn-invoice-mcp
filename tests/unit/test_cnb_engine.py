"""Unit tests for the 2-tier permutation-invariant C&B / BHXH reconciliation engine."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.bank.loader import load_bank_statement
from vn_invoice_mcp.bank.models import BankDirection, BankStatement, BankTransaction
from vn_invoice_mcp.cnb.engine import (
    CnBReasonCode,
    CnBStatus,
    compute_employee_insurance,
    reconcile_cnb,
)
from vn_invoice_mcp.cnb.loader import (
    load_batch_payroll,
    load_c12_summary,
    load_d02_roster,
    load_payroll_sheet,
)
from vn_invoice_mcp.cnb.models import (
    BatchPayrollRow,
    C12Summary,
    CnBConfig,
    D02Row,
    EmployeeInsuranceGroup,
    PayrollRow,
)
from vn_invoice_mcp.shadow.gen_cnb import generate_shadow_cnb_bundle


def _make_bank_stmt(txs: tuple[BankTransaction, ...]) -> BankStatement:
    return BankStatement(
        file_path="bank.csv",
        file_format="csv",
        bank_code="VCB",
        transactions=txs,
    )


def _tx(
    tx_id: str,
    tx_date: date,
    amount: str,
    memo: str,
    *,
    cp_name: str | None = None,
    cp_acct: str | None = None,
    direction: BankDirection = BankDirection.DEBIT,
) -> BankTransaction:
    return BankTransaction(
        tx_id=tx_id,
        source_ref=f"bank.csv!{tx_id}",
        row_index=1,
        tx_date=tx_date,
        direction=direction,
        amount=Decimal(amount),
        memo=memo,
        tx_ref=tx_id,
        counterparty_name=cp_name,
        counterparty_account=cp_acct,
    )


@pytest.mark.unit
def test_cnb_engine_shadow_bundle_all_scenarios_and_5seed_permutation_invariance(
    tmp_path: Path,
) -> None:
    """Shadow bundle exercises all 6 cases and stays invariant across 5 independent shuffles."""
    bundle = generate_shadow_cnb_bundle(
        tmp_path / "shadow_cnb",
        period="2026-08",
        region=1,
        seed=42,
        c12_layout="key_value",
        bank_format="csv",
        include_anomalies=True,
    )
    payroll = load_payroll_sheet(bundle.payroll_path).payroll_rows
    c12 = load_c12_summary(bundle.c12_path).c12_summary
    d02 = load_d02_roster(bundle.d02_path).d02_rows
    batch = load_batch_payroll(bundle.batch_payroll_path).batch_rows
    bank = load_bank_statement(bundle.bank_statement_path)
    cfg = CnBConfig(period="2026-08", region=1)

    base = reconcile_cnb(
        payroll,
        config=cfg,
        c12_summary=c12,
        d02_rows=d02,
        batch_rows=batch,
        bank_statement=bank,
        source_paths={"payroll": str(bundle.payroll_path)},
    )

    t1_codes = {x.reason_code for x in base.tier1_checks}
    t2_codes = {x.reason_code for x in base.tier2_insurance}
    pay_codes = {x.reason_code for x in base.payroll_payments}
    assert base.summary.disbursement_mode == "bank_and_batch"
    assert CnBReasonCode.CNB_T1_LATE_INTEREST_PRESENT in t1_codes
    assert CnBReasonCode.CNB_T1_BANK_BHXH_MATCHED in t1_codes
    assert CnBReasonCode.CNB_T1_PAYROLL_BATCH_MATCHED in t1_codes
    assert CnBReasonCode.CNB_GREEN_MATCHED in t2_codes
    assert CnBReasonCode.CNB_EXEMPT_OR_MATERNITY_OK in t2_codes
    assert CnBReasonCode.CNB_FORGOT_DECREASE in t2_codes
    assert CnBReasonCode.CNB_MISSING_INCREASE in t2_codes
    assert CnBReasonCode.CNB_INSURANCE_BASE_MISMATCH in t2_codes
    assert CnBReasonCode.CNB_NET_PAY_MATCHED in pay_codes
    assert CnBReasonCode.CNB_NET_PAY_MISMATCH in pay_codes
    assert CnBReasonCode.CNB_GHOST_PAYMENT in pay_codes

    # 5-seed permutation invariance across all 4 list inputs.
    for seed in (1, 7, 42, 99, 2026):
        rng = random.Random(seed)
        p_shuf = list(payroll)
        d_shuf = list(d02)
        b_shuf = list(batch)
        t_shuf = list(bank.transactions)
        rng.shuffle(p_shuf)
        rng.shuffle(d_shuf)
        rng.shuffle(b_shuf)
        rng.shuffle(t_shuf)
        bank_shuf = bank.model_copy(update={"transactions": tuple(t_shuf)})

        perm = reconcile_cnb(
            p_shuf,
            config=cfg,
            c12_summary=c12,
            d02_rows=d_shuf,
            batch_rows=b_shuf,
            bank_statement=bank_shuf,
        )
        assert perm.input_hash == base.input_hash
        assert perm.summary == base.summary
        assert perm.tier1_checks == base.tier1_checks
        assert perm.tier2_insurance == base.tier2_insurance
        assert perm.payroll_payments == base.payroll_payments


@pytest.mark.unit
def test_cnb_engine_three_disbursement_modes_and_duplicate_payout() -> None:
    """Cover Mode 1 (duplicate/unpaid/mismatch), Mode 2 (individual), and Mode 3 (lump-sum)."""
    cfg = CnBConfig(period="2026-12", region=1)
    p1 = PayrollRow(
        row_id="PR-1",
        source_ref="p!1",
        row_index=1,
        emp_code="NV01",
        full_name="Nguyễn Văn An",
        bhxh_id="9900000001",
        cccd="990000000001",
        bank_account="990011112222",
        insurance_salary_vnd=Decimal("10000000"),
        net_pay_vnd=Decimal("8950000"),
    )
    p2 = PayrollRow(
        row_id="PR-2",
        source_ref="p!2",
        row_index=2,
        emp_code="NV02",
        full_name="Trần Thị Bình",
        bhxh_id="9900000002",
        cccd="990000000002",
        bank_account="990033334444",
        insurance_salary_vnd=Decimal("12000000"),
        net_pay_vnd=Decimal("10740000"),
    )
    # Mode 1: batch with duplicate payment for NV01, unpaid NV02, batch != bank
    b_dup1 = BatchPayrollRow(
        row_id="BP-1",
        source_ref="b!1",
        row_index=1,
        emp_code="NV01",
        full_name="Nguyễn Văn An",
        bank_account="990011112222",
        amount_vnd=Decimal("8950000"),
        tx_ref="DUP1",
    )
    b_dup2 = BatchPayrollRow(
        row_id="BP-2",
        source_ref="b!2",
        row_index=2,
        emp_code="NV01",
        full_name="Nguyễn Văn An",
        bank_account="990011112222",
        amount_vnd=Decimal("8950000"),
        tx_ref="DUP2",
    )
    bank_m1 = _make_bank_stmt(
        (_tx("TX-SAL", date(2026, 12, 25), "10000000", "CHI LUONG THANG 12"),)
    )
    r_m1 = reconcile_cnb((p1, p2), config=cfg, batch_rows=(b_dup1, b_dup2), bank_statement=bank_m1)
    assert r_m1.summary.disbursement_mode == "bank_and_batch"
    assert any(x.reason_code == CnBReasonCode.CNB_DUPLICATE_PAYMENT for x in r_m1.payroll_payments)
    assert any(x.reason_code == CnBReasonCode.CNB_NET_PAY_UNPAID for x in r_m1.payroll_payments)
    assert any(
        x.reason_code == CnBReasonCode.CNB_T1_PAYROLL_BATCH_MISMATCH for x in r_m1.tier1_checks
    )
    assert any(x.reason_code == CnBReasonCode.CNB_T1_NO_C12_SUMMARY for x in r_m1.tier1_checks)

    # Mode 2: individual bank DEBIT transfers per employee (no batch_payroll)
    bank_m2 = _make_bank_stmt(
        (
            _tx(
                "TX-1",
                date(2026, 12, 25),
                "8950000",
                "CHI LUONG NV01",
                cp_name="Nguyễn Văn An",
                cp_acct="990011112222",
            ),
            _tx(
                "TX-2",
                date(2026, 12, 25),
                "10740000",
                "CHI LUONG NV02",
                cp_name="Trần Thị Bình",
                cp_acct="990033334444",
            ),
            _tx("TX-OUT", date(2026, 10, 1), "999000", "CHI LUONG NGOAI KY"),
        )
    )
    r_m2 = reconcile_cnb((p1, p2), config=cfg, bank_statement=bank_m2)
    assert r_m2.summary.disbursement_mode == "individual_bank_transfers"
    assert all(x.reason_code == CnBReasonCode.CNB_NET_PAY_MATCHED for x in r_m2.payroll_payments)

    # Mode 2 with single payable employee & counterparty_account must stay individual mode
    bank_single = _make_bank_stmt(
        (
            _tx(
                "TX-S1",
                date(2026, 12, 25),
                "8950000",
                "CHI LUONG NV01",
                cp_name="Nguyễn Văn An",
                cp_acct="990011112222",
            ),
        )
    )
    r_single = reconcile_cnb((p1,), config=cfg, bank_statement=bank_single)
    assert r_single.summary.disbursement_mode == "individual_bank_transfers"

    # Mode 3: single lump-sum bank DEBIT matching total net pay without batch_payroll
    bank_m3 = _make_bank_stmt(
        (_tx("TX-BULK", date(2026, 12, 25), "19690000", "CHI LUONG THEO LO THANG 12"),)
    )
    r_m3 = reconcile_cnb((p1, p2), config=cfg, bank_statement=bank_m3)
    assert r_m3.summary.disbursement_mode == "lump_sum_no_detail"
    assert len(r_m3.payroll_payments) == 2
    assert all(
        x.status == CnBStatus.GREEN and x.reason_code == CnBReasonCode.BATCH_TOTAL_MATCHED_NO_DETAIL
        for x in r_m3.payroll_payments
    )


@pytest.mark.unit
def test_cnb_engine_ambiguous_name_multi_bhxh_and_pre2026_failsoft() -> None:
    """Cover CNB_AMBIGUOUS_NAME, multi-transfer BHXH sum, leave D02, and pre-2026 fail-soft."""
    # Pre-2026-01 without cap overrides -> fail-soft RED CNB001
    r_pre = reconcile_cnb((), config=CnBConfig(period="2025-12", region=1))
    assert r_pre.tier1_checks[0].reason_code == CnBReasonCode.CNB001_UNSUPPORTED_PERIOD_CAP
    assert r_pre.tier1_checks[0].status == CnBStatus.RED
    assert r_pre.findings[0].code == "CNB001_UNSUPPORTED_PERIOD_CAP"

    cfg = CnBConfig(period="2026-08", region=1)
    # Two employees sharing the exact same normalized name with no strong keys -> ambiguous
    p_a1 = PayrollRow(
        row_id="PR-A1",
        source_ref="p!1",
        row_index=1,
        full_name="Nguyễn  Văn  Trùng",
        insurance_salary_vnd=Decimal("10000000"),
        net_pay_vnd=Decimal("8000000"),
        employee_bhxh_vnd=Decimal("800000"),
        employee_bhyt_vnd=Decimal("150000"),
        employee_bhtn_vnd=Decimal("100000"),
        employer_bhxh_vnd=Decimal("1750000"),
        employer_bhyt_vnd=Decimal("300000"),
        employer_bhtn_vnd=Decimal("100000"),
    )
    p_a2 = PayrollRow(
        row_id="PR-A2",
        source_ref="p!2",
        row_index=2,
        full_name="nguyễn văn trùng",
        insurance_salary_vnd=Decimal("10000000"),
        net_pay_vnd=Decimal("8000000"),
    )
    d_a1 = D02Row(
        row_id="D-A1",
        source_ref="d!1",
        row_index=1,
        full_name="Nguyễn Văn Trùng",
        insurance_salary_vnd=Decimal("10000000"),
    )
    d_leave = D02Row(
        row_id="D-LV",
        source_ref="d!2",
        row_index=2,
        emp_code="NV99",
        full_name="Lê Nghỉ Thai Sản",
        status_code="NGHI_THAI_SAN",
        insurance_group=EmployeeInsuranceGroup.MATERNITY_OR_SICK,
        insurance_salary_vnd=Decimal("9000000"),
    )
    b_a1 = BatchPayrollRow(
        row_id="BP-A1",
        source_ref="b!1",
        row_index=1,
        full_name="Nguyễn Văn Trùng",
        amount_vnd=Decimal("8000000"),
    )
    b_a2 = BatchPayrollRow(
        row_id="BP-A2",
        source_ref="b!2",
        row_index=2,
        full_name="Nguyễn Văn Trùng",
        amount_vnd=Decimal("8000000"),
    )
    # Two BHXH bank transfers summing cleanly to C12-TS target + fee ignored + credit ignored
    c12 = C12Summary(
        source_ref="c12.xlsx",
        period="2026-08",
        participant_count=2,
        bhxh_salary_fund_vnd=Decimal("20000000"),
        bhtn_salary_fund_vnd=Decimal("20000000"),
        period_due_total_vnd=Decimal("6400000"),
        paid_in_period_vnd=Decimal("6400000"),
    )
    bank_multi = _make_bank_stmt(
        (
            _tx("BH1", date(2026, 8, 20), "4000000", "NOP BHXH DOT 1 KBNN"),
            _tx("BH2", date(2026, 8, 28), "2400000", "NOP BHXH DOT 2 C12"),
            _tx("FEE", date(2026, 8, 28), "11000", "PHI CHUYEN TIEN BHXH"),
            _tx(
                "CR1",
                date(2026, 8, 28),
                "500000",
                "HOAN TIEN BHXH",
                direction=BankDirection.CREDIT,
            ),
        )
    )
    res = reconcile_cnb(
        (p_a1, p_a2),
        config=cfg,
        c12_summary=c12,
        d02_rows=(d_a1, d_leave),
        batch_rows=(b_a1, b_a2),
        bank_statement=bank_multi,
    )
    assert any(x.reason_code == CnBReasonCode.CNB_AMBIGUOUS_NAME for x in res.tier2_insurance)
    assert any(x.reason_code == CnBReasonCode.CNB_AMBIGUOUS_NAME for x in res.payroll_payments)
    assert any(
        x.reason_code == CnBReasonCode.CNB_EXEMPT_OR_MATERNITY_OK for x in res.tier2_insurance
    )
    assert any(x.reason_code == CnBReasonCode.CNB_T1_BANK_BHXH_MATCHED for x in res.tier1_checks)

    # Missing BHXH bank transfer -> YELLOW, and mismatched BHXH transfer -> RED
    empty_bank = _make_bank_stmt(())
    r_miss = reconcile_cnb((p_a1, p_a2), config=cfg, c12_summary=c12, bank_statement=empty_bank)
    assert any(x.reason_code == CnBReasonCode.CNB_T1_BANK_BHXH_MISSING for x in r_miss.tier1_checks)
    assert any(f.code == "CNB008_ROW_SKIPPED" for f in r_miss.findings)

    bad_bhxh_bank = _make_bank_stmt((_tx("BHX", date(2026, 8, 20), "5000000", "NOP BHXH C12"),))
    r_bad = reconcile_cnb((p_a1, p_a2), config=cfg, c12_summary=c12, bank_statement=bad_bhxh_bank)
    assert any(x.reason_code == CnBReasonCode.CNB_T1_BANK_BHXH_MISMATCH for x in r_bad.tier1_checks)

    # Direct check of foreigner insurance (0 BHTN) and caps
    f_calc = compute_employee_insurance(
        Decimal("60000000"),
        EmployeeInsuranceGroup.FOREIGNER,
        cfg,
        bhxh_cap_vnd=Decimal("50600000"),
        bhtn_cap_vnd=Decimal("106200000"),
    )
    assert f_calc.bhxh_base_vnd == Decimal("50600000")
    assert f_calc.bhtn_base_vnd == Decimal("0")
    assert f_calc.employee_bhtn_vnd == Decimal("0")
    assert f_calc.employer_bhtn_vnd == Decimal("0")
