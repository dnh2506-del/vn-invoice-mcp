"""Performance benchmark test for 5,000 x 5,000 reconciliation blocking and engine."""

from __future__ import annotations

import time
from datetime import date, timedelta
from decimal import Decimal

import pytest

from vn_invoice_mcp.models import Row
from vn_invoice_mcp.recon.blocking import generate_candidates
from vn_invoice_mcp.recon.engine import reconcile_rows
from vn_invoice_mcp.recon.normalize import normalize_row


@pytest.mark.perf
def test_perf_blocking_and_reconcile_5000_x_5000() -> None:
    """5,000 x 5,000 synthetic reconciliation stays far below 25M pairs and completes fast."""
    n = 5_000
    base_date = date(2026, 1, 1)
    rows_a: list[Row] = []
    rows_b: list[Row] = []

    for i in range(n):
        d = base_date + timedelta(days=i % 365)
        amt = Decimal(str(1_000_000 + i * 10_000))
        pnr = f"P{i:05d}"
        name = f"Công ty TNHH Doanh Nghiệp Khối {i // 100}"
        rows_a.append(
            normalize_row(
                Row(
                    source_id="a",
                    ref=f"a#{i:05d}",
                    name=name,
                    keys={"booking_code": pnr},
                    row_date=d,
                    amount=amt,
                )
            )
        )
        rows_b.append(
            normalize_row(
                Row(
                    source_id="b",
                    ref=f"b#{i:05d}",
                    name=name,
                    keys={"booking_code": pnr},
                    row_date=d,
                    amount=amt,
                )
            )
        )

    t0 = time.perf_counter()
    blocking = generate_candidates(rows_a, rows_b)
    t_block = time.perf_counter() - t0
    assert blocking.stats.cartesian_size == 25_000_000
    assert blocking.stats.candidate_count < 500_000
    assert t_block < 10.0

    t1 = time.perf_counter()
    res = reconcile_rows(rows_a, rows_b)
    t_total = time.perf_counter() - t1
    assert t_total < 30.0
    assert res.summary.green_count == n
    assert res.summary.yellow_count == 0
    assert res.summary.red_count == 0
    assert res.summary.candidate_pairs_evaluated < 500_000
