"""Deterministic synthetic bank statement shadow generator (M12A).

Supports all 5 built-in bank profiles (``vcb``, ``tcb``, ``mb``, ``acb``, ``bidv``) and
3 output formats (``.xlsx``, ``.csv``, HTML-disguised ``.xls``). Generates realistic
3-way matching scenarios:
- 1-1 payment with T+1..T+3 settlement lag (``one_to_one``)
- Separate bank fee debit line (``bank_fee``)
- Lump-sum N-1 payment covering 2-3 invoices (``many_to_one``)
- Split 1-N payment across 2 installments (``one_to_many``)
- 1 uninvoiced expense debit (``unmatched_expense``)

All outputs carry ``is_synthetic: true`` via ``shadow.manifest.json`` and use synthetic
``9900...`` bank account numbers and ``99...`` MSTs. Zero Python ``float``.
"""

from __future__ import annotations

import csv
import html
import io
import json
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import openpyxl

from vn_invoice_mcp.bank.profiles import BUILTIN_BANK_CODES, load_bank_profile
from vn_invoice_mcp.core.money import money_context
from vn_invoice_mcp.shadow.gen_excel import SYNTHETIC_XLSX_KEYWORDS
from vn_invoice_mcp.shadow.gen_numeric import DEFAULT_REFERENCE_DATE
from vn_invoice_mcp.shadow.gen_text import (
    NameBlocklist,
    generate_company_name,
    generate_non_colliding_name,
    generate_synthetic_bank_account,
    generate_synthetic_mst,
)
from vn_invoice_mcp.shadow.manifest import (
    save_workbook_deterministic,
    sha256_file,
    write_shadow_manifest,
)
from vn_invoice_mcp.shadow.models import ColumnProfile, ShadowProfile, TableProfile
from vn_invoice_mcp.shadow.privacy import RealReference, normalize, write_profile_json
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.verify import verify_leak

BankOutputFormat = Literal["xlsx", "csv", "html_xls"]


@dataclass(frozen=True, slots=True)
class ShadowInvoiceRef:
    """Minimal invoice description consumed by ``generate_shadow_bank_statement``."""

    invoice_no: str
    series: str
    issue_date: date
    seller_mst: str
    seller_name: str
    amount_vnd: Decimal


@dataclass(frozen=True, slots=True)
class BankShadowResult:
    """Output summary returned by ``generate_shadow_bank_statement``."""

    out_dir: Path
    statement_path: Path
    ground_truth_path: Path
    manifest_path: Path
    manifest_sha256: str
    bank_code: str
    output_format: BankOutputFormat
    transaction_count: int
    scenarios: dict[str, int]
    leak_checked: bool
    leak_passed: bool | None


@dataclass(frozen=True, slots=True)
class _SynthTxRow:
    tx_date: date
    tx_ref: str
    direction: Literal["DEBIT", "CREDIT"]
    amount: Decimal
    memo: str
    counterparty_name: str
    counterparty_account: str
    scenario: str
    invoice_nos: tuple[str, ...]


def _build_default_invoices(
    rng: Rng,
    blocklist: NameBlocklist,
    reference_date: date,
) -> tuple[ShadowInvoiceRef, ...]:
    base_date = date(reference_date.year, 3, 1)
    series = f"1C{reference_date.year % 100:02d}TAA"
    # 6 synthetic invoices covering 1-1, N-1 (3 invoices), and 1-N (2 installments).
    amounts = (
        Decimal("1500000"),  # INV 1 -> 1-1
        Decimal("800000"),  # INV 2 -> N-1 group
        Decimal("1200000"),  # INV 3 -> N-1 group
        Decimal("500000"),  # INV 4 -> N-1 group
        Decimal("4000000"),  # INV 5 -> 1-N split (2 installments)
        Decimal("2750000"),  # INV 6 -> 1-1
    )
    items: list[ShadowInvoiceRef] = []
    for idx, amt in enumerate(amounts, start=1):
        seller_mst = generate_synthetic_mst(rng)
        seller_name = generate_non_colliding_name(
            lambda r: generate_company_name(r, unaccented_rate=Decimal("0")),
            rng,
            blocklist,
        )
        items.append(
            ShadowInvoiceRef(
                invoice_no=f"{idx:06d}",
                series=series,
                issue_date=base_date + timedelta(days=idx),
                seller_mst=seller_mst,
                seller_name=seller_name,
                amount_vnd=amt,
            )
        )
    return tuple(items)


def _format_ref(bank_code: str, rng: Rng, seq: int) -> str:
    prefix_map = {
        "VCB": "MBVCB",
        "TCB": "FT26",
        "MB": "FT26",
        "ACB": "TRACE",
        "BIDV": "IBFT",
    }
    prefix = prefix_map.get(bank_code.upper(), "FT26")
    return f"{prefix}{rng.randint(10000, 99999)}{seq:03d}"


def _build_scenario_rows(
    invoices: Sequence[ShadowInvoiceRef],
    *,
    bank_code: str,
    rng: Rng,
    blocklist: NameBlocklist,
) -> tuple[list[_SynthTxRow], dict[str, int]]:
    rows: list[_SynthTxRow] = []
    counts = {
        "one_to_one": 0,
        "bank_fee": 0,
        "many_to_one": 0,
        "one_to_many": 0,
        "unmatched_expense": 0,
    }
    seq = 1

    # Scenario (a): 1-1 payment for first invoice with T+1..T+3 lag
    inv0 = invoices[0]
    lag0 = rng.randint(1, 3)
    cp_acct0 = generate_synthetic_bank_account(rng)
    ref0 = _format_ref(bank_code, rng, seq)
    seq += 1
    rows.append(
        _SynthTxRow(
            tx_date=inv0.issue_date + timedelta(days=lag0),
            tx_ref=ref0,
            direction="DEBIT",
            amount=inv0.amount_vnd,
            memo=(
                f"TT HD {inv0.series} {inv0.invoice_no} MST {inv0.seller_mst} "
                f"{inv0.seller_name} {ref0}"
            ),
            counterparty_name=inv0.seller_name,
            counterparty_account=cp_acct0,
            scenario="one_to_one",
            invoice_nos=(inv0.invoice_no,),
        )
    )
    counts["one_to_one"] += 1

    # Scenario (b): Separate bank fee line associated with payment
    ref_fee = _format_ref(bank_code, rng, seq)
    seq += 1
    rows.append(
        _SynthTxRow(
            tx_date=inv0.issue_date + timedelta(days=lag0),
            tx_ref=ref_fee,
            direction="DEBIT",
            amount=Decimal("11000"),
            memo=f"PHI CHUYEN TIEN VA VAT PHI {ref0}",
            counterparty_name=bank_code.upper(),
            counterparty_account=generate_synthetic_bank_account(rng),
            scenario="bank_fee",
            invoice_nos=(),
        )
    )
    counts["bank_fee"] += 1

    # Scenario (c): Lump-sum N-1 payment covering 2-3 invoices when available
    if len(invoices) >= 4:
        group = list(invoices[1:4])
        with money_context():
            group_total = sum((g.amount_vnd for g in group), start=Decimal("0"))
        group_nos = tuple(g.invoice_no for g in group)
        group_date = max(g.issue_date for g in group) + timedelta(days=rng.randint(1, 3))
        ref_grp = _format_ref(bank_code, rng, seq)
        seq += 1
        nos_str = " ".join(group_nos)
        rows.append(
            _SynthTxRow(
                tx_date=group_date,
                tx_ref=ref_grp,
                direction="DEBIT",
                amount=group_total,
                memo=f"TT HD {nos_str} MST {group[0].seller_mst} {ref_grp}",
                counterparty_name=group[0].seller_name,
                counterparty_account=generate_synthetic_bank_account(rng),
                scenario="many_to_one",
                invoice_nos=group_nos,
            )
        )
        counts["many_to_one"] += 1

    # Scenario (d): Split 1-N payment (2 exact integer installments)
    if len(invoices) >= 5:
        inv_split = invoices[4]
        with money_context():
            part1 = (inv_split.amount_vnd // Decimal("2")).quantize(Decimal("1"))
            part2 = inv_split.amount_vnd - part1
        cp_split = generate_synthetic_bank_account(rng)
        for part_idx, part_amt in enumerate((part1, part2), start=1):
            ref_p = _format_ref(bank_code, rng, seq)
            seq += 1
            rows.append(
                _SynthTxRow(
                    tx_date=inv_split.issue_date + timedelta(days=part_idx),
                    tx_ref=ref_p,
                    direction="DEBIT",
                    amount=part_amt,
                    memo=(
                        f"TT dot {part_idx} HD {inv_split.invoice_no} "
                        f"MST {inv_split.seller_mst} {ref_p}"
                    ),
                    counterparty_name=inv_split.seller_name,
                    counterparty_account=cp_split,
                    scenario="one_to_many",
                    invoice_nos=(inv_split.invoice_no,),
                )
            )
        counts["one_to_many"] += 1

    # Additional 1-1 payments for any remaining invoices
    start_extra = 5 if len(invoices) >= 5 else 1
    for inv_x in invoices[start_extra:]:
        lag_x = rng.randint(1, 3)
        ref_x = _format_ref(bank_code, rng, seq)
        seq += 1
        rows.append(
            _SynthTxRow(
                tx_date=inv_x.issue_date + timedelta(days=lag_x),
                tx_ref=ref_x,
                direction="DEBIT",
                amount=inv_x.amount_vnd,
                memo=f"TT HD {inv_x.invoice_no} MST {inv_x.seller_mst} {inv_x.seller_name}",
                counterparty_name=inv_x.seller_name,
                counterparty_account=generate_synthetic_bank_account(rng),
                scenario="one_to_one",
                invoice_nos=(inv_x.invoice_no,),
            )
        )
        counts["one_to_one"] += 1

    # Scenario (e): Uninvoiced expense debit (triggers RED in Commit 3 3-way matching)
    last_date = max(r.tx_date for r in rows)
    ref_un = _format_ref(bank_code, rng, seq)
    misc_vendor = generate_non_colliding_name(
        lambda r: generate_company_name(r, unaccented_rate=Decimal("0")),
        rng,
        blocklist,
    )
    rows.append(
        _SynthTxRow(
            tx_date=last_date + timedelta(days=1),
            tx_ref=ref_un,
            direction="DEBIT",
            amount=Decimal("650000"),
            memo=f"Chi tiếp khách đột xuất chưa có hóa đơn {ref_un}",
            counterparty_name=misc_vendor,
            counterparty_account=generate_synthetic_bank_account(rng),
            scenario="unmatched_expense",
            invoice_nos=(),
        )
    )
    counts["unmatched_expense"] += 1

    # Scenario (f): Opposite-flow interest credit (must NOT become RED)
    ref_int = _format_ref(bank_code, rng, seq + 1)
    rows.append(
        _SynthTxRow(
            tx_date=last_date + timedelta(days=1),
            tx_ref=ref_int,
            direction="CREDIT",
            amount=Decimal("25000"),
            memo=f"LAI TIEN GUI CUOI THANG {ref_int}",
            counterparty_name=bank_code.upper(),
            counterparty_account=generate_synthetic_bank_account(rng),
            scenario="opposite_flow_interest",
            invoice_nos=(),
        )
    )
    counts["opposite_flow_interest"] = 1

    rows.sort(key=lambda r: (r.tx_date, r.tx_ref))
    return rows, counts


def _build_table_data(
    rows: Sequence[_SynthTxRow],
    *,
    bank_code: str,
    account_no: str,
    single_column_model: bool,
) -> tuple[str, list[str], list[list[object]], list[object], Decimal, Decimal]:
    prof = load_bank_profile(bank_code)
    opening_balance = Decimal("50000000")
    balance = opening_balance
    total_debit = Decimal("0")
    total_credit = Decimal("0")

    date_h = prof.column_aliases.date[0]
    ref_h = prof.column_aliases.tx_ref[0]
    bal_h = prof.column_aliases.balance[0]
    memo_h = prof.column_aliases.memo[0]
    cp_name_h = prof.column_aliases.counterparty_name[0]
    cp_acct_h = prof.column_aliases.counterparty_account[0]

    if single_column_model:
        amt_h = prof.column_aliases.amount[0]
        dc_h = prof.column_aliases.dc_indicator[0]
        headers = [date_h, ref_h, amt_h, dc_h, bal_h, memo_h, cp_name_h, cp_acct_h]
    else:
        dr_h = prof.column_aliases.debit[0]
        cr_h = prof.column_aliases.credit[0]
        headers = [date_h, ref_h, dr_h, cr_h, bal_h, memo_h, cp_name_h, cp_acct_h]

    data_rows: list[list[object]] = []
    for tx in rows:
        with money_context():
            if tx.direction == "DEBIT":
                balance -= tx.amount
                total_debit += tx.amount
            else:
                balance += tx.amount
                total_credit += tx.amount
        date_str = tx.tx_date.strftime("%d/%m/%Y")
        if single_column_model:
            dc_label = "DR" if tx.direction == "DEBIT" else "CR"
            data_rows.append(
                [
                    date_str,
                    tx.tx_ref,
                    int(tx.amount),
                    dc_label,
                    int(balance),
                    tx.memo,
                    tx.counterparty_name,
                    tx.counterparty_account,
                ]
            )
        else:
            dr_cell: object = int(tx.amount) if tx.direction == "DEBIT" else ""
            cr_cell: object = int(tx.amount) if tx.direction == "CREDIT" else ""
            data_rows.append(
                [
                    date_str,
                    tx.tx_ref,
                    dr_cell,
                    cr_cell,
                    int(balance),
                    tx.memo,
                    tx.counterparty_name,
                    tx.counterparty_account,
                ]
            )

    if single_column_model:
        footer: list[object] = [
            "Tổng cộng",
            "",
            int(total_debit + total_credit),
            "",
            int(balance),
            "Số dư cuối kỳ",
            "",
            "",
        ]
    else:
        footer = [
            "Tổng cộng",
            "",
            int(total_debit),
            int(total_credit),
            int(balance),
            "Số dư cuối kỳ",
            "",
            "",
        ]

    banner = f"SAO KÊ {prof.bank_name.upper()} - STK: {account_no}"
    return banner, headers, data_rows, footer, total_debit, total_credit


def _write_xlsx_statement(
    path: Path,
    banner: str,
    headers: Sequence[str],
    data_rows: Sequence[Sequence[object]],
    footer: Sequence[object],
) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "SaoKe"
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    ws.cell(row=1, column=1, value=banner)
    ws.append(list(headers))
    for r in data_rows:
        ws.append(list(r))
        # Store account number & tx_ref as text so leading zeros are preserved.
        curr_row = ws.max_row
        ws.cell(row=curr_row, column=2).number_format = "@"
        ws.cell(row=curr_row, column=len(headers)).number_format = "@"
    ws.append(list(footer))
    wb.properties.keywords = SYNTHETIC_XLSX_KEYWORDS
    save_workbook_deterministic(wb, path)


def _write_csv_statement(
    path: Path,
    banner: str,
    headers: Sequence[str],
    data_rows: Sequence[Sequence[object]],
    footer: Sequence[object],
) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([banner])
    writer.writerow(list(headers))
    for r in data_rows:
        writer.writerow(list(r))
    writer.writerow(list(footer))
    content = unicodedata.normalize("NFC", buf.getvalue())
    path.write_text(content, encoding="utf-8-sig", newline="\n")


def _write_html_xls_statement(
    path: Path,
    banner: str,
    headers: Sequence[str],
    data_rows: Sequence[Sequence[object]],
    footer: Sequence[object],
) -> None:
    lines: list[str] = [
        "<html><body>",
        "<table>",
        f'<tr><td colspan="{len(headers)}">{html.escape(banner)}</td></tr>',
        "<tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headers) + "</tr>",
    ]
    for r in data_rows:
        cells = "".join(f"<td>{html.escape(str(v))}</td>" for v in r)
        lines.append(f"<tr>{cells}</tr>")
    footer_cells = "".join(f"<td>{html.escape(str(v))}</td>" for v in footer)
    lines.append(f"<tr>{footer_cells}</tr>")
    lines.extend(["</table>", "</body></html>"])
    content = unicodedata.normalize("NFC", "\n".join(lines) + "\n")
    path.write_text(content, encoding="utf-8", newline="\n")


def _check_raw_xls_canary(path: Path, real: RealReference) -> bool:
    norm_text = normalize(path.read_text(encoding="utf-8", errors="ignore"))
    for val in real.sensitive_values:
        nv = normalize(val)
        if nv and nv in norm_text:
            return False
    return True


def generate_shadow_bank_statement(
    out_dir: Path,
    *,
    bank: str = "vcb",
    output_format: BankOutputFormat = "xlsx",
    seed: int = 42,
    invoices: Sequence[ShadowInvoiceRef] | None = None,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    single_column_model: bool = False,
    real: RealReference | None = None,
) -> BankShadowResult:
    """Generate a deterministic synthetic bank statement plus `shadow.manifest.json`."""
    bank_key = bank.strip().lower()
    if bank_key not in BUILTIN_BANK_CODES:
        raise ValueError(f"Unsupported bank profile '{bank}'; expected one of {BUILTIN_BANK_CODES}")

    out_dir.mkdir(parents=True, exist_ok=True)
    rng = Rng(seed)
    blocklist = NameBlocklist(real.real_names_raw if real is not None else ())
    inv_list = (
        tuple(invoices) if invoices else _build_default_invoices(rng, blocklist, reference_date)
    )
    account_no = generate_synthetic_bank_account(rng)
    tx_rows, scenario_counts = _build_scenario_rows(
        inv_list,
        bank_code=bank_key,
        rng=rng,
        blocklist=blocklist,
    )
    banner, headers, data_rows, footer, total_debit, total_credit = _build_table_data(
        tx_rows,
        bank_code=bank_key,
        account_no=account_no,
        single_column_model=single_column_model,
    )

    ext_map: dict[BankOutputFormat, str] = {
        "xlsx": ".xlsx",
        "csv": ".csv",
        "html_xls": ".xls",
    }
    statement_name = f"bank_{bank_key}{ext_map[output_format]}"
    statement_path = out_dir / statement_name
    if output_format == "xlsx":
        _write_xlsx_statement(statement_path, banner, headers, data_rows, footer)
    elif output_format == "csv":
        _write_csv_statement(statement_path, banner, headers, data_rows, footer)
    else:
        _write_html_xls_statement(statement_path, banner, headers, data_rows, footer)

    gt_payload = {
        "schema_version": "1.0",
        "is_synthetic": True,
        "seed": seed,
        "bank_code": bank_key.upper(),
        "output_format": output_format,
        "single_column_model": single_column_model,
        "account_number": account_no,
        "total_debit": str(total_debit),
        "total_credit": str(total_credit),
        "scenarios": scenario_counts,
        "transactions": [
            {
                "tx_date": r.tx_date.isoformat(),
                "tx_ref": r.tx_ref,
                "direction": r.direction,
                "amount": str(r.amount),
                "scenario": r.scenario,
                "invoice_nos": list(r.invoice_nos),
            }
            for r in tx_rows
        ],
    }
    gt_path = out_dir / "ground_truth.json"
    gt_path.write_text(
        unicodedata.normalize(
            "NFC",
            json.dumps(gt_payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        ),
        encoding="utf-8",
        newline="\n",
    )

    prof_model = ShadowProfile(
        alias_columns=False,
        tables=(
            TableProfile(
                name=f"bank_{bank_key}",
                source_kind=output_format,
                row_count=len(tx_rows),
                columns=tuple(
                    ColumnProfile(
                        name=h,
                        column_kind="string",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                    )
                    for h in headers
                ),
            ),
        ),
    )
    prof_path = out_dir / "profile.json"
    write_profile_json(prof_model, prof_path, real=real)
    profile_sha = sha256_file(prof_path)

    _, manifest_sha = write_shadow_manifest(
        out_dir,
        seed=seed,
        profile_sha256=profile_sha,
        row_counts={statement_name: len(tx_rows)},
    )
    manifest_path = out_dir / "shadow.manifest.json"

    leak_checked = False
    leak_passed: bool | None = None
    if real is not None:
        leak_checked = True
        report = verify_leak(out_dir, real)
        xls_clean = (
            _check_raw_xls_canary(statement_path, real) if output_format == "html_xls" else True
        )
        leak_passed = report.passed and xls_clean

    return BankShadowResult(
        out_dir=out_dir,
        statement_path=statement_path,
        ground_truth_path=gt_path,
        manifest_path=manifest_path,
        manifest_sha256=manifest_sha,
        bank_code=bank_key.upper(),
        output_format=output_format,
        transaction_count=len(tx_rows),
        scenarios=scenario_counts,
        leak_checked=leak_checked,
        leak_passed=leak_passed,
    )


@dataclass(frozen=True, slots=True)
class ThreeWayShadowResult:
    """Output summary returned by ``generate_three_way_shadow_bundle``."""

    out_dir: Path
    xml_dir: Path
    excel_path: Path
    bank_statement_path: Path
    manifest_path: Path
    manifest_sha256: str
    bank_code: str
    output_format: BankOutputFormat
    invoice_count: int
    bank_tx_count: int
    leak_checked: bool
    leak_passed: bool | None


def generate_three_way_shadow_bundle(
    out_dir: Path,
    *,
    bank: str = "vcb",
    output_format: BankOutputFormat = "xlsx",
    rows: int = 12,
    seed: int = 42,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    real: RealReference | None = None,
) -> ThreeWayShadowResult:
    """Generate synchronized XML + accounting.xlsx + bank statement under one shadow manifest."""
    from vn_invoice_mcp.einvoice.loader import load_invoices
    from vn_invoice_mcp.shadow.gen_excel import generate_recon_pair

    pair = generate_recon_pair(
        out_dir,
        rows=max(6, rows),
        seed=seed,
        reference_date=reference_date,
        real=real,
    )
    loaded = load_invoices([pair.xml_dir])
    shadow_invs: list[ShadowInvoiceRef] = []
    for inv in sorted(
        loaded.invoices,
        key=lambda x: (x.issue_date or reference_date, x.number or ""),
    ):
        if inv.issue_date is None or inv.total_payable is None or inv.number is None:
            continue
        shadow_invs.append(
            ShadowInvoiceRef(
                invoice_no=inv.number,
                series=inv.series or "",
                issue_date=inv.issue_date,
                seller_mst=inv.seller.tax_code or "",
                seller_name=inv.seller.name or "",
                amount_vnd=inv.total_payable,
            )
        )
    # Leave last invoice unpaid so YELLOW TW_UNPAID is also exercised.
    paid_subset = shadow_invs[:-1] if len(shadow_invs) >= 6 else shadow_invs
    bank_res = generate_shadow_bank_statement(
        out_dir,
        bank=bank,
        output_format=output_format,
        seed=seed + 100,
        invoices=paid_subset,
        reference_date=reference_date,
        real=real,
    )
    profile_sha = sha256_file(out_dir / "profile.json")
    _, manifest_sha = write_shadow_manifest(
        out_dir,
        seed=seed,
        profile_sha256=profile_sha,
        row_counts={
            "xml": len(shadow_invs),
            "accounting.xlsx": max(6, rows),
            bank_res.statement_path.name: bank_res.transaction_count,
        },
    )
    leak_checked = False
    leak_passed: bool | None = None
    if real is not None:
        leak_checked = True
        report = verify_leak(out_dir, real)
        xls_clean = (
            _check_raw_xls_canary(bank_res.statement_path, real)
            if output_format == "html_xls"
            else True
        )
        leak_passed = report.passed and xls_clean

    return ThreeWayShadowResult(
        out_dir=out_dir,
        xml_dir=pair.xml_dir,
        excel_path=pair.excel_path,
        bank_statement_path=bank_res.statement_path,
        manifest_path=out_dir / "shadow.manifest.json",
        manifest_sha256=manifest_sha,
        bank_code=bank_res.bank_code,
        output_format=output_format,
        invoice_count=len(shadow_invs),
        bank_tx_count=bank_res.transaction_count,
        leak_checked=leak_checked,
        leak_passed=leak_passed,
    )


__all__ = [
    "BankOutputFormat",
    "BankShadowResult",
    "ShadowInvoiceRef",
    "ThreeWayShadowResult",
    "generate_shadow_bank_statement",
    "generate_three_way_shadow_bundle",
]
