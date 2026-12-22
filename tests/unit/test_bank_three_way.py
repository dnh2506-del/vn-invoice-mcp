"""Unit tests for 3-way matching engine, DoS guards, permutation invariance, and leak checks."""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.bank import (
    BankDirection,
    BankFlowMode,
    BankStatement,
    BankTransaction,
    ThreeWayConfig,
    ThreeWayReasonCode,
    ThreeWayStatus,
    load_bank_statement,
    reconcile_three_way,
)
from vn_invoice_mcp.models.recon import MatchResult, MatchTier, ReasonCode, ReconResult, Row
from vn_invoice_mcp.shadow import (
    RealReference,
    generate_three_way_shadow_bundle,
    verify_leak,
)


def _row(
    ref: str,
    inv_no: str,
    mst: str,
    name: str,
    dt: date,
    amt: int,
    *,
    side: str = "xml",
) -> Row:
    return Row(
        source_id=side,
        ref=ref,
        invoice_no_norm=inv_no.lstrip("0") or "0",
        tax_code_root=mst,
        name=name,
        name_core=name.lower().replace("công ty tnhh ", "").replace("cong ty tnhh ", ""),
        row_date=dt,
        amount=Decimal(amt),
        raw={"invoice_no": inv_no},
    )


def _tx(
    tx_id: str,
    dt: date,
    amt: int,
    memo: str,
    *,
    direction: BankDirection = BankDirection.DEBIT,
    tx_ref: str = "FT260001",
    cp_name: str | None = None,
) -> BankTransaction:
    return BankTransaction(
        tx_id=tx_id,
        source_ref=f"stmt!{tx_id}",
        row_index=1,
        tx_date=dt,
        direction=direction,
        amount=Decimal(amt),
        debit_amount=Decimal(amt) if direction == BankDirection.DEBIT else None,
        credit_amount=Decimal(amt) if direction == BankDirection.CREDIT else None,
        memo=memo,
        tx_ref=tx_ref,
        counterparty_name=cp_name,
    )


def _recon(
    rows_a: list[Row],
    rows_b: list[Row],
    matches: list[MatchResult],
) -> ReconResult:
    return ReconResult(
        row_matches=tuple(matches),
        rows_a=tuple(rows_a),
        rows_b=tuple(rows_b),
    )


def _stmt(txs: list[BankTransaction]) -> BankStatement:
    return BankStatement(
        file_path="bank.xlsx",
        file_format="xlsx",
        bank_code="VCB",
        account_number="99001234567890",
        transactions=tuple(txs),
    )


@pytest.mark.unit
def test_three_way_core_scenarios_green_yellow_red_and_side_items() -> None:
    """Covers 1-1 exact, N-1 bundle, 1-N 50/50 split (NOT duplicate!), fee, opposite, RED."""
    d0 = date(2026, 3, 1)
    # 1) Exact 1-1 -> GREEN
    ra1 = _row("a1", "000101", "9901000001", "Cong ty TNHH Alpha", d0, 1_500_000)
    rb1 = _row("b1", "000101", "9901000001", "Cong ty TNHH Alpha", d0, 1_500_000, side="b")
    m1 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a1", b_ref="b1"
    )

    # 2) N-1 bundle (invoices 201 + 202 paid by one 2,000,000 transfer) -> GREEN
    ra2 = _row("a2", "000201", "9901000002", "Cong ty TNHH Beta", d0, 800_000)
    rb2 = _row("b2", "000201", "9901000002", "Cong ty TNHH Beta", d0, 800_000, side="b")
    ra3 = _row("a3", "000202", "9901000002", "Cong ty TNHH Beta", d0, 1_200_000)
    rb3 = _row("b3", "000202", "9901000002", "Cong ty TNHH Beta", d0, 1_200_000, side="b")
    m2 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a2", b_ref="b2"
    )
    m3 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a3", b_ref="b3"
    )

    # 3) 1-N 50/50 split installment (MUST be GREEN installment, NOT TW_DUPLICATE_PAYMENT!)
    ra4 = _row("a4", "000301", "9901000003", "Cong ty TNHH Gamma", d0, 4_000_000)
    rb4 = _row("b4", "000301", "9901000003", "Cong ty TNHH Gamma", d0, 4_000_000, side="b")
    m4 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a4", b_ref="b4"
    )

    # 4) Fee diff within 11,000 VND -> YELLOW TW_FEE_DIFF
    ra5 = _row("a5", "000401", "9901000004", "Cong ty TNHH Delta", d0, 900_000)
    rb5 = _row("b5", "000401", "9901000004", "Cong ty TNHH Delta", d0, 900_000, side="b")
    m5 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a5", b_ref="b5"
    )

    # 5) Partial payment -> YELLOW TW_PARTIAL_PAYMENT
    ra6 = _row("a6", "000501", "9901000005", "Cong ty TNHH Epsilon", d0, 3_000_000)
    rb6 = _row("b6", "000501", "9901000005", "Cong ty TNHH Epsilon", d0, 3_000_000, side="b")
    m6 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a6", b_ref="b6"
    )

    # 6) Unpaid -> YELLOW TW_UNPAID
    ra7 = _row("a7", "000601", "9901000006", "Cong ty TNHH Zeta", d0, 777_000)
    rb7 = _row("b7", "000601", "9901000006", "Cong ty TNHH Zeta", d0, 777_000, side="b")
    m7 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a7", b_ref="b7"
    )

    # 7) Paid missing ledger -> RED TW_PAID_MISSING_LEDGER
    ra8 = _row("a8", "000701", "9901000007", "Cong ty TNHH Eta", d0, 600_000)
    m8 = MatchResult(tier=MatchTier.RED, reason_code=ReasonCode.R_RED_MISSING_IN_B, a_ref="a8")

    # 8) Paid missing XML -> RED TW_PAID_MISSING_XML
    rb9 = _row("b9", "000801", "9901000008", "Cong ty TNHH Theta", d0, 500_000, side="b")
    m9 = MatchResult(tier=MatchTier.RED, reason_code=ReasonCode.R_RED_MISSING_IN_A, b_ref="b9")

    # 9) Duplicate payment (each tx ~= full 1,100,000) -> RED TW_DUPLICATE_PAYMENT
    ra10 = _row("a10", "000901", "9901000009", "Cong ty TNHH Iota", d0, 1_100_000)
    rb10 = _row("b10", "000901", "9901000009", "Cong ty TNHH Iota", d0, 1_100_000, side="b")
    m10 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a10", b_ref="b10"
    )

    # 10) Overpayment -> RED TW_OVERPAYMENT
    ra11 = _row("a11", "001001", "9901000010", "Cong ty TNHH Kappa", d0, 2_000_000)
    rb11 = _row("b11", "001001", "9901000010", "Cong ty TNHH Kappa", d0, 2_000_000, side="b")
    m11 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a11", b_ref="b11"
    )

    # 11) Replaced invoice excluded
    ra_rep = _row("a_rep", "009999", "9901000011", "Old", d0, 111_000)
    m_rep = MatchResult(
        tier=MatchTier.RED,
        reason_code=ReasonCode.R_RED_REPLACED_OR_CANCELLED,
        a_ref="a_rep",
    )

    txs = [
        _tx("t1", d0 + timedelta(days=2), 1_500_000, "TT HD 000101 MST 9901000001"),
        _tx("t2", d0 + timedelta(days=3), 2_000_000, "TT HD 000201 000202 MST 9901000002"),
        _tx("t3a", d0 + timedelta(days=1), 2_000_000, "TT dot 1 HD 000301 MST 9901000003"),
        _tx("t3b", d0 + timedelta(days=5), 2_000_000, "TT dot 2 HD 000301 MST 9901000003"),
        _tx("t4", d0 + timedelta(days=1), 905_500, "TT HD 000401 kem phi"),
        _tx("t5", d0 + timedelta(days=2), 1_000_000, "Tam ung HD 000501"),
        _tx("t6", d0 + timedelta(days=1), 600_000, "TT HD 000701"),
        _tx("t7", d0 + timedelta(days=1), 500_000, "TT HD 000801"),
        _tx("t8a", d0 + timedelta(days=1), 1_100_000, "TT HD 000901 lan 1"),
        _tx("t8b", d0 + timedelta(days=2), 1_100_000, "TT HD 000901 lan 2"),
        _tx("t9", d0 + timedelta(days=1), 2_250_000, "TT HD 001001"),
        _tx("t_un", d0 + timedelta(days=3), 432_000, "Chi vang lai khong co HD"),
        _tx("t_fee", d0 + timedelta(days=2), 11_000, "PHI CHUYEN TIEN VA VAT PHI"),
        _tx(
            "t_int",
            d0 + timedelta(days=10),
            35_000,
            "LAI TIEN GUI CUOI THANG",
            direction=BankDirection.CREDIT,
        ),
        _tx(
            "t_ref",
            d0 + timedelta(days=11),
            120_000,
            "REFUND hoan tien giao dich loi",
            direction=BankDirection.CREDIT,
        ),
        _tx(
            "t_opp",
            d0 + timedelta(days=12),
            50_000,
            "Thu khac",
            direction=BankDirection.CREDIT,
        ),
    ]

    result = reconcile_three_way(
        _recon(
            [ra1, ra2, ra3, ra4, ra5, ra6, ra7, ra8, ra10, ra11, ra_rep],
            [rb1, rb2, rb3, rb4, rb5, rb6, rb7, rb9, rb10, rb11],
            [m1, m2, m3, m4, m5, m6, m7, m8, m9, m10, m11, m_rep],
        ),
        _stmt(txs),
        source_paths={"xml": "/secret/path/xml", "bank": "/secret/path/bank.xlsx"},
    )
    codes = {m.reason_code for m in result.matches}
    assert ThreeWayReasonCode.TW_GREEN_EXACT in codes
    assert ThreeWayReasonCode.TW_GREEN_BUNDLE_N_TO_1 in codes
    assert ThreeWayReasonCode.TW_GREEN_INSTALLMENT_1_TO_N in codes
    assert ThreeWayReasonCode.TW_FEE_DIFF in codes
    assert ThreeWayReasonCode.TW_PARTIAL_PAYMENT in codes
    assert ThreeWayReasonCode.TW_UNPAID in codes
    assert ThreeWayReasonCode.TW_PAID_MISSING_LEDGER in codes
    assert ThreeWayReasonCode.TW_PAID_MISSING_XML in codes
    assert ThreeWayReasonCode.TW_DUPLICATE_PAYMENT in codes
    assert ThreeWayReasonCode.TW_OVERPAYMENT in codes
    assert ThreeWayReasonCode.TW_BANK_WITHOUT_INVOICE in codes

    # Bank fee & opposite flows separated (NEVER RED)
    assert len(result.bank_fees) == 1
    assert result.bank_fees[0].amount_vnd == Decimal("11000")
    opp_kinds = {o.kind for o in result.opposite_flows}
    assert opp_kinds == {"INTEREST", "REFUND", "OPPOSITE_FLOW"}
    assert result.summary.total_bank_fee_vnd == Decimal("11000")
    assert result.summary.total_opposite_flow_vnd == Decimal("205000")


@pytest.mark.unit
def test_three_way_amount_only_yellow_ties_flow_modes_and_unmatched_sides() -> None:
    """Amount-only never auto-GREENs; ties -> YELLOW; flow_mode auto/receivable; caps respected."""
    d0 = date(2026, 4, 1)
    ra = _row("a1", "000010", "9902000001", "Cong ty Omega", d0, 1_000_000)
    rb = _row("b1", "000010", "9902000001", "Cong ty Omega", d0, 1_000_000, side="b")
    ma = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a1", b_ref="b1"
    )

    # Amount-only fallback (no invoice_no, MST, or company name in memo) -> YELLOW
    res_amt = reconcile_three_way(
        _recon([ra], [rb], [ma]),
        _stmt([_tx("tx_amt", d0 + timedelta(days=1), 1_000_000, "Chuyen khoan noi bo")]),
    )
    assert res_amt.matches[0].status == ThreeWayStatus.YELLOW
    assert res_amt.matches[0].reason_code == ThreeWayReasonCode.TW_AMOUNT_ONLY_NEEDS_REVIEW

    # Receivable / auto flow_mode with CREDIT dominant
    res_auto = reconcile_three_way(
        _recon([ra], [rb], [ma]),
        _stmt(
            [
                _tx(
                    "tx_cr",
                    d0,
                    1_000_000,
                    "Thu tien HD 000010",
                    direction=BankDirection.CREDIT,
                )
            ]
        ),
        config=ThreeWayConfig(flow_mode=BankFlowMode.AUTO),
    )
    assert res_auto.summary.resolved_direction == BankDirection.CREDIT
    assert res_auto.matches[0].status == ThreeWayStatus.GREEN

    # Tied 1-1 multi-candidate -> YELLOW TW_MULTI_CANDIDATE
    ra_t1 = _row("at1", "000050", "9902000009", "Cong ty Tie", d0, 500_000)
    rb_t1 = _row("bt1", "000050", "9902000009", "Cong ty Tie", d0, 500_000, side="b")
    ra_t2 = _row("at2", "000051", "9902000009", "Cong ty Tie", d0, 500_000)
    rb_t2 = _row("bt2", "000051", "9902000009", "Cong ty Tie", d0, 500_000, side="b")
    mt1 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="at1", b_ref="bt1"
    )
    mt2 = MatchResult(
        tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="at2", b_ref="bt2"
    )
    res_tie = reconcile_three_way(
        _recon([ra_t1, ra_t2], [rb_t1, rb_t2], [mt1, mt2]),
        _stmt([_tx("tt", d0, 500_000, "TT MST 9902000009")]),
    )
    assert any(m.reason_code == ThreeWayReasonCode.TW_MULTI_CANDIDATE for m in res_tie.matches)

    # Unmatched one-sided XML -> RED TW_AMOUNT_MISMATCH
    ra_only = _row("ao", "000777", "9902000005", "Solo", d0, 300_000)
    m_only = MatchResult(tier=MatchTier.RED, reason_code=ReasonCode.R_RED_MISSING_IN_B, a_ref="ao")
    res_only = reconcile_three_way(_recon([ra_only], [], [m_only]), _stmt([]))
    assert res_only.matches[0].reason_code == ThreeWayReasonCode.TW_AMOUNT_MISMATCH

    # Candidate pool cap test (CHỐT THÊM #7: NO wall-clock assert!)
    obs_rows_a = [
        _row(f"ac{i}", f"{i:06d}", "9902000088", "Big Vendor", d0, 100_000 + i * 1000)
        for i in range(1, 30)
    ]
    obs_rows_b = [
        _row(f"bc{i}", f"{i:06d}", "9902000088", "Big Vendor", d0, 100_000 + i * 1000, side="b")
        for i in range(1, 30)
    ]
    ms = [
        MatchResult(
            tier=MatchTier.GREEN,
            reason_code=ReasonCode.R_GREEN_KEY,
            a_ref=f"ac{i}",
            b_ref=f"bc{i}",
        )
        for i in range(1, 30)
    ]
    res_cap = reconcile_three_way(
        _recon(obs_rows_a, obs_rows_b, ms),
        _stmt([_tx("tbig", d0, 999_999_999, "TT MST 9902000088")]),
        config=ThreeWayConfig(max_group_candidates=6, max_group_size=3),
    )
    assert res_cap.summary.red_count == 1
    assert res_cap.summary.yellow_count == 29


@pytest.mark.unit
def test_three_way_permutation_invariance_with_duplicate_identical_rows(tmp_path: Path) -> None:
    """Shuffling bank rows (including two identical duplicate lines) gives identical summary."""
    csv_a = tmp_path / "perm_a.csv"
    csv_b = tmp_path / "perm_b.csv"
    header = "Ngày giao dịch,Số CT,Phát sinh nợ,Phát sinh có,Nội dung"
    data = [
        "02/03/2026,FT01,500000,,TT HD 000001 MST 9903000001",
        "02/03/2026,FT01,500000,,TT HD 000001 MST 9903000001",
        "03/03/2026,FT02,800000,,TT HD 000002 MST 9903000002",
        "04/03/2026,FT03,11000,,PHI CHUYEN TIEN",
        "05/03/2026,FT04,,25000,LAI TIEN GUI CUOI THANG",
    ]
    csv_a.write_text("\n".join([header, *data]), encoding="utf-8")
    shuffled = list(data)
    random.Random(7).shuffle(shuffled)
    csv_b.write_text("\n".join([header, *shuffled]), encoding="utf-8")

    st_a = load_bank_statement(csv_a, bank="vcb")
    st_b = load_bank_statement(csv_b, bank="vcb")
    assert sorted(t.tx_id for t in st_a.transactions) == sorted(t.tx_id for t in st_b.transactions)

    d0 = date(2026, 3, 1)
    r1a = _row("a1", "000001", "9903000001", "Vendor One", d0, 500_000)
    r1b = _row("b1", "000001", "9903000001", "Vendor One", d0, 500_000, side="b")
    r2a = _row("a2", "000002", "9903000002", "Vendor Two", d0, 800_000)
    r2b = _row("b2", "000002", "9903000002", "Vendor Two", d0, 800_000, side="b")
    recon = _recon(
        [r1a, r2a],
        [r1b, r2b],
        [
            MatchResult(
                tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a1", b_ref="b1"
            ),
            MatchResult(
                tier=MatchTier.GREEN, reason_code=ReasonCode.R_GREEN_KEY, a_ref="a2", b_ref="b2"
            ),
        ],
    )
    res_a = reconcile_three_way(recon, st_a)
    res_b = reconcile_three_way(recon, st_b)
    assert res_a.input_hash == res_b.input_hash
    assert res_a.summary == res_b.summary
    # Exclude bank_refs (contains filename + row number) when asserting permutation invariance.
    assert [m.model_copy(update={"bank_refs": ()}) for m in res_a.matches] == [
        m.model_copy(update={"bank_refs": ()}) for m in res_b.matches
    ]
    assert [f.model_copy(update={"source_ref": ""}) for f in res_a.bank_fees] == [
        f.model_copy(update={"source_ref": ""}) for f in res_b.bank_fees
    ]
    assert [o.model_copy(update={"source_ref": ""}) for o in res_a.opposite_flows] == [
        o.model_copy(update={"source_ref": ""}) for o in res_b.opposite_flows
    ]


@pytest.mark.security
def test_html_bomb_dos_caps_and_script_stripping(tmp_path: Path) -> None:
    """Loader strips script/style/iframe/link/object and enforces max_rows / max_cells."""
    html_path = tmp_path / "dirty.xls"
    html_path.write_text(
        "<html><head><style>body{color:red}</style><link rel='stylesheet' href='x'></head>"
        "<body><script>alert(1)</script><iframe src='x'></iframe><object data='x'></object>"
        "<table>"
        "<tr><th>Ngày giao dịch</th><th>Phát sinh nợ</th>"
        "<th>Phát sinh có</th><th>Nội dung</th></tr>"
        "<tr><td>01/03/2026</td><td>100000</td><td></td><td>Safe<script>BAD</script></td></tr>"
        "<tr><td>02/03/2026</td><td>200000</td><td></td><td>Row2</td></tr>"
        "</table></body></html>",
        encoding="utf-8",
    )
    ok_stmt = load_bank_statement(html_path, bank="vcb")
    assert len(ok_stmt.transactions) == 2
    assert "BAD" not in ok_stmt.transactions[0].memo
    assert "alert" not in ok_stmt.transactions[0].memo

    assert load_bank_statement(html_path, bank="vcb", max_rows=2).findings[0].code == (
        "B003_EMPTY_OR_CORRUPT_FILE"
    )
    assert load_bank_statement(html_path, bank="vcb", max_cells=6).findings[0].code == (
        "B003_EMPTY_OR_CORRUPT_FILE"
    )

    csv_path = tmp_path / "many.csv"
    csv_path.write_text(
        "Ngày giao dịch,Phát sinh nợ,Nội dung\n01/03/2026,1000,A\n02/03/2026,2000,B\n",
        encoding="utf-8",
    )
    assert load_bank_statement(csv_path, bank="vcb", max_rows=2).findings[0].code == (
        "B003_EMPTY_OR_CORRUPT_FILE"
    )
    assert load_bank_statement(csv_path, bank="vcb", max_cells=4).findings[0].code == (
        "B003_EMPTY_OR_CORRUPT_FILE"
    )


@pytest.mark.security
def test_shadow_verify_leak_catches_real_bank_account_and_bundle(tmp_path: Path) -> None:
    """`shadow/verify.py` scans HTML-.xls/.csv/.xlsx bank statements and blocks real STK leaks."""
    bundle_dir = tmp_path / "bundle_xls"
    canary = "_".join(("MEMO", "CANARY", "K8P3X9"))
    real = RealReference(sensitive_values=frozenset({canary}), real_names_raw=(canary,))
    res = generate_three_way_shadow_bundle(
        bundle_dir, bank="vcb", output_format="html_xls", rows=8, seed=11, real=real
    )
    assert res.leak_checked is True
    assert res.leak_passed is True
    assert res.manifest_path.is_file()

    # Inject a non-synthetic STK into HTML-.xls counterparty account column -> caught!
    real_stk = "".join(("190", "345", "678", "901"))
    orig_html = res.bank_statement_path.read_text(encoding="utf-8")
    res.bank_statement_path.write_text(
        orig_html.replace("9900", real_stk[:4], 1),
        encoding="utf-8",
    )
    # Better: inject an explicit full row with real STK and canary memo
    leaked_html = orig_html.replace(
        "</table>",
        f"<tr><td>05/03/2026</td><td>FT99</td><td>1000</td><td></td><td>0</td>"
        f"<td>{canary}</td><td>Owner</td><td>{real_stk}</td></tr></table>",
    )
    res.bank_statement_path.write_text(leaked_html, encoding="utf-8")
    rep = verify_leak(bundle_dir, real)
    assert rep.passed is False
    codes = {i.code for i in rep.failures}
    assert "LK010_REAL_BANK_ACCOUNT_OR_REF" in codes
    assert "LK001_RAW_SENSITIVE_VALUE" in codes
    assert real_stk not in str(rep.model_dump())
    assert canary not in str(rep.model_dump())
