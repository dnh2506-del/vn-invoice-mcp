"""Deterministic synthetic C&B / BHXH shadow bundle generator (M12B).

Generates 5 PII-clean synthetic files under one ``shadow.manifest.json``:
- ``payroll.xlsx`` (employee payroll sheet)
- ``c12_ts.xlsx`` (BHXH C12-TS summary in ``key_value`` or ``flat_table`` layout)
- ``d02_lt.xlsx`` (BHXH D02-LT roster / change notification)
- ``batch_payroll.xlsx`` (bank batch salary transfer instruction)
- ``payroll_bank.csv`` or ``payroll_bank.xlsx`` (compatible with ``bank.loader``)

All synthetic IDs use reserved safe prefixes (``99...`` BHXH ID, ``990...`` CCCD,
``9900...`` bank account). Zero Python binary floating-point.
"""

from __future__ import annotations

import csv
import io
import json
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

import openpyxl

from vn_invoice_mcp.cnb.models import (
    CnBConfig,
    EmployeeInsuranceGroup,
)
from vn_invoice_mcp.core.money import money_context, round_vnd
from vn_invoice_mcp.shadow.gen_excel import SYNTHETIC_XLSX_KEYWORDS
from vn_invoice_mcp.shadow.gen_text import (
    NameBlocklist,
    generate_non_colliding_name,
    generate_person_name,
    generate_synthetic_bank_account,
    generate_synthetic_cccd,
)
from vn_invoice_mcp.shadow.manifest import (
    save_workbook_deterministic,
    sha256_file,
    write_shadow_manifest,
)
from vn_invoice_mcp.shadow.models import ColumnProfile, ShadowProfile, TableProfile
from vn_invoice_mcp.shadow.privacy import RealReference, write_profile_json
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.verify import verify_leak

_ZERO = Decimal("0")
SYNTHETIC_BHXH_PREFIX = "99"


@dataclass(frozen=True, slots=True)
class CnBShadowResult:
    """Output paths and metadata returned by ``generate_shadow_cnb_bundle``."""

    out_dir: Path
    payroll_path: Path
    c12_path: Path
    d02_path: Path
    batch_payroll_path: Path
    bank_statement_path: Path
    ground_truth_path: Path
    manifest_path: Path
    manifest_sha256: str
    period: str
    region: Literal[1, 2, 3, 4]
    employee_count: int
    leak_checked: bool
    leak_passed: bool | None


@dataclass(frozen=True, slots=True)
class _SynthEmp:
    emp_code: str
    full_name: str
    bhxh_id: str
    cccd: str
    bank_account: str
    department: str
    group: EmployeeInsuranceGroup
    ins_salary: Decimal
    gross_salary: Decimal
    emp_bhxh: Decimal
    emp_bhyt: Decimal
    emp_bhtn: Decimal
    dn_bhxh: Decimal
    dn_bhyt: Decimal
    dn_bhtn: Decimal
    net_pay: Decimal
    scenario: str


def generate_synthetic_bhxh_id(rng: Rng) -> str:
    """Generate a 10-digit synthetic BHXH ID prefixed with ``99``."""
    tail = "".join(str(rng.randint(0, 9)) for _ in range(8))
    return f"{SYNTHETIC_BHXH_PREFIX}{tail}"


def _calc_ins(
    ins_salary: Decimal,
    group: EmployeeInsuranceGroup,
    cfg: CnBConfig,
    bhxh_cap: Decimal,
    bhtn_cap: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
    if group in (EmployeeInsuranceGroup.MATERNITY_OR_SICK, EmployeeInsuranceGroup.EXEMPT):
        return (_ZERO, _ZERO, _ZERO, _ZERO, _ZERO, _ZERO)
    rates = (
        cfg.foreigner_rates if group == EmployeeInsuranceGroup.FOREIGNER else cfg.vn_standard_rates
    )
    with money_context():
        bhxh_base = min(ins_salary, bhxh_cap)
        bhtn_base = min(ins_salary, bhtn_cap)
        emp_bhxh = round_vnd(bhxh_base * rates.employee_bhxh)
        emp_bhyt = round_vnd(bhxh_base * rates.employee_bhyt)
        emp_bhtn = round_vnd(bhtn_base * rates.employee_bhtn)
        dn_bhxh = round_vnd(bhxh_base * rates.employer_bhxh)
        dn_bhyt = round_vnd(bhxh_base * rates.employer_bhyt)
        dn_bhtn = round_vnd(bhtn_base * rates.employer_bhtn)
    return (emp_bhxh, emp_bhyt, emp_bhtn, dn_bhxh, dn_bhyt, dn_bhtn)


def _period_dates(period: str) -> tuple[date, date]:
    year = int(period[:4])
    month = int(period[5:7])
    return date(year, month, 1), date(year, month, 25)


def _save_xlsx(path: Path, title: str, headers: list[str], rows: list[list[object]]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = title
    ws.append(headers)
    for row in rows:
        ws.append(row)
        r_idx = ws.max_row
        for c_idx, val in enumerate(row, start=1):
            if isinstance(val, str) and val.isdigit() and len(val) >= 8:
                ws.cell(row=r_idx, column=c_idx).number_format = "@"
    wb.properties.keywords = SYNTHETIC_XLSX_KEYWORDS
    save_workbook_deterministic(wb, path)


def _write_bank_file(
    path: Path,
    bank_format: Literal["csv", "xlsx"],
    account_no: str,
    headers: list[str],
    data_rows: list[list[object]],
) -> None:
    banner = f"SAO KÊ VIETCOMBANK - STK: {account_no}"
    if bank_format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow([banner])
        writer.writerow(headers)
        for row in data_rows:
            writer.writerow(row)
        path.write_text(
            unicodedata.normalize("NFC", buf.getvalue()), encoding="utf-8-sig", newline="\n"
        )
        return

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "SaoKe"
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    ws.cell(row=1, column=1, value=banner)
    ws.append(headers)
    for row in data_rows:
        ws.append(row)
        ws.cell(row=ws.max_row, column=2).number_format = "@"
        ws.cell(row=ws.max_row, column=len(headers)).number_format = "@"
    wb.properties.keywords = SYNTHETIC_XLSX_KEYWORDS
    save_workbook_deterministic(wb, path)


def generate_shadow_cnb_bundle(
    out_dir: Path,
    *,
    period: str = "2026-08",
    region: Literal[1, 2, 3, 4] = 1,
    seed: int = 42,
    c12_layout: Literal["key_value", "flat_table"] = "key_value",
    bank_format: Literal["csv", "xlsx"] = "csv",
    include_anomalies: bool = True,
    real: RealReference | None = None,
) -> CnBShadowResult:
    """Generate a deterministic 5-file synthetic C&B / BHXH bundle with manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = CnBConfig(period=period, region=region)
    bhxh_cap, bhtn_cap = cfg.effective_caps()
    rng = Rng(seed)
    blocklist = NameBlocklist(real.real_names_raw if real is not None else ())
    _, pay_date = _period_dates(period)

    specs: list[tuple[str, EmployeeInsuranceGroup, Decimal, Decimal, str]] = [
        (
            "Kế toán",
            EmployeeInsuranceGroup.VN_STANDARD,
            Decimal("15000000"),
            Decimal("18000000"),
            "clean_vn",
        ),
        (
            "Kinh doanh",
            EmployeeInsuranceGroup.VN_STANDARD,
            Decimal("60000000"),
            Decimal("65000000"),
            "clean_above_cap",
        ),
        (
            "Kỹ thuật",
            EmployeeInsuranceGroup.FOREIGNER,
            Decimal("40000000"),
            Decimal("45000000"),
            "clean_foreigner",
        ),
        (
            "Hành chính",
            EmployeeInsuranceGroup.MATERNITY_OR_SICK,
            Decimal("12000000"),
            Decimal("0"),
            "maternity_or_sick",
        ),
        ("Tư vấn", EmployeeInsuranceGroup.EXEMPT, Decimal("0"), Decimal("20000000"), "exempt"),
    ]
    if include_anomalies:
        specs.extend(
            [
                (
                    "Sản xuất",
                    EmployeeInsuranceGroup.VN_STANDARD,
                    Decimal("10000000"),
                    Decimal("12000000"),
                    "missing_increase",
                ),
                (
                    "Kinh doanh",
                    EmployeeInsuranceGroup.VN_STANDARD,
                    Decimal("14000000"),
                    Decimal("16000000"),
                    "insurance_base_mismatch",
                ),
                (
                    "Kỹ thuật",
                    EmployeeInsuranceGroup.VN_STANDARD,
                    Decimal("18000000"),
                    Decimal("22000000"),
                    "net_pay_mismatch",
                ),
            ]
        )

    emps: list[_SynthEmp] = []
    for idx, (dept, group, ins_sal, gross, scenario) in enumerate(specs, start=1):
        name = generate_non_colliding_name(
            lambda r: generate_person_name(r, unaccented_rate=Decimal("0")),
            rng,
            blocklist,
        )
        e_bhxh, e_bhyt, e_bhtn, d_bhxh, d_bhyt, d_bhtn = _calc_ins(
            ins_sal, group, cfg, bhxh_cap, bhtn_cap
        )
        with money_context():
            net_pay = max(_ZERO, gross - (e_bhxh + e_bhyt + e_bhtn))
        emps.append(
            _SynthEmp(
                emp_code=f"NV{idx:03d}",
                full_name=name,
                bhxh_id=generate_synthetic_bhxh_id(rng),
                cccd=generate_synthetic_cccd(rng),
                bank_account=generate_synthetic_bank_account(rng),
                department=dept,
                group=group,
                ins_salary=ins_sal,
                gross_salary=gross,
                emp_bhxh=e_bhxh,
                emp_bhyt=e_bhyt,
                emp_bhtn=e_bhtn,
                dn_bhxh=d_bhxh,
                dn_bhyt=d_bhyt,
                dn_bhtn=d_bhtn,
                net_pay=net_pay,
                scenario=scenario,
            )
        )

    # Extra resigned employee present only on D02-LT (forgot_decrease anomaly).
    resigned_emp: _SynthEmp | None = None
    if include_anomalies:
        res_name = generate_non_colliding_name(
            lambda r: generate_person_name(r, unaccented_rate=Decimal("0")),
            rng,
            blocklist,
        )
        resigned_emp = _SynthEmp(
            emp_code="NV901",
            full_name=res_name,
            bhxh_id=generate_synthetic_bhxh_id(rng),
            cccd=generate_synthetic_cccd(rng),
            bank_account=generate_synthetic_bank_account(rng),
            department="Vận hành",
            group=EmployeeInsuranceGroup.VN_STANDARD,
            ins_salary=Decimal("11000000"),
            gross_salary=_ZERO,
            emp_bhxh=_ZERO,
            emp_bhyt=_ZERO,
            emp_bhtn=_ZERO,
            dn_bhxh=_ZERO,
            dn_bhyt=_ZERO,
            dn_bhtn=_ZERO,
            net_pay=_ZERO,
            scenario="forgot_decrease",
        )

    # 1. payroll.xlsx
    payroll_headers = [
        "Mã NV",
        "Họ và tên",
        "Mã số BHXH",
        "CCCD",
        "STK nhận lương",
        "Phòng ban",
        "Nhóm đối tượng",
        "Lương đóng BHXH",
        "Tổng lương",
        "BHXH NLĐ",
        "BHYT NLĐ",
        "BHTN NLĐ",
        "BHXH DN",
        "BHYT DN",
        "BHTN DN",
        "Tổng BH NLĐ",
        "Tổng BH DN",
        "Thực lĩnh",
        "Ghi chú",
    ]
    payroll_rows: list[list[object]] = []
    for e in emps:
        payroll_rows.append(
            [
                e.emp_code,
                e.full_name,
                e.bhxh_id,
                e.cccd,
                e.bank_account,
                e.department,
                e.group.value,
                int(e.ins_salary),
                int(e.gross_salary),
                int(e.emp_bhxh),
                int(e.emp_bhyt),
                int(e.emp_bhtn),
                int(e.dn_bhxh),
                int(e.dn_bhyt),
                int(e.dn_bhtn),
                int(e.emp_bhxh + e.emp_bhyt + e.emp_bhtn),
                int(e.dn_bhxh + e.dn_bhyt + e.dn_bhtn),
                int(e.net_pay),
                e.scenario,
            ]
        )
    payroll_path = out_dir / "payroll.xlsx"
    _save_xlsx(payroll_path, "BangLuong", payroll_headers, payroll_rows)

    # 2. d02_lt.xlsx
    d02_headers = [
        "Mã NV",
        "Họ và tên",
        "Mã số BHXH",
        "CCCD",
        "Mức lương đóng",
        "Mã trạng thái",
        "Nhóm đối tượng",
        "Ghi chú",
    ]
    d02_rows: list[list[object]] = []
    for e in emps:
        if e.group == EmployeeInsuranceGroup.EXEMPT or e.scenario == "missing_increase":
            continue
        status_code = (
            "NGHI_THAI_SAN" if e.group == EmployeeInsuranceGroup.MATERNITY_OR_SICK else "ACTIVE"
        )
        d02_sal = (
            e.ins_salary + Decimal("2000000")
            if e.scenario == "insurance_base_mismatch"
            else e.ins_salary
        )
        d02_rows.append(
            [
                e.emp_code,
                e.full_name,
                e.bhxh_id,
                e.cccd,
                int(d02_sal),
                status_code,
                e.group.value,
                e.scenario,
            ]
        )
    if resigned_emp is not None:
        d02_rows.append(
            [
                resigned_emp.emp_code,
                resigned_emp.full_name,
                resigned_emp.bhxh_id,
                resigned_emp.cccd,
                int(resigned_emp.ins_salary),
                "ACTIVE",
                resigned_emp.group.value,
                "forgot_decrease",
            ]
        )
    d02_path = out_dir / "d02_lt.xlsx"
    _save_xlsx(d02_path, "D02_LT", d02_headers, d02_rows)

    # 3. c12_ts.xlsx
    active_bh = [
        e
        for e in emps
        if e.group in (EmployeeInsuranceGroup.VN_STANDARD, EmployeeInsuranceGroup.FOREIGNER)
    ]
    with money_context():
        fund_bhxh = sum((min(e.ins_salary, bhxh_cap) for e in active_bh), start=_ZERO)
        fund_bhtn = sum(
            (
                min(e.ins_salary, bhtn_cap)
                for e in active_bh
                if e.group == EmployeeInsuranceGroup.VN_STANDARD
            ),
            start=_ZERO,
        )
        due_bhxh = sum((e.emp_bhxh + e.dn_bhxh for e in active_bh), start=_ZERO)
        due_bhyt = sum((e.emp_bhyt + e.dn_bhyt for e in active_bh), start=_ZERO)
        due_bhtn = sum((e.emp_bhtn + e.dn_bhtn for e in active_bh), start=_ZERO)
        due_emp = sum((e.emp_bhxh + e.emp_bhyt + e.emp_bhtn for e in active_bh), start=_ZERO)
        due_dn = sum((e.dn_bhxh + e.dn_bhyt + e.dn_bhtn for e in active_bh), start=_ZERO)
        due_total = due_emp + due_dn
        late_interest = Decimal("45000") if include_anomalies else _ZERO
        paid_bhxh = due_total + late_interest

    c12_path = out_dir / "c12_ts.xlsx"
    if c12_layout == "key_value":
        kv_rows: list[list[object]] = [
            ["Kỳ báo cáo", period],
            ["Mã đơn vị", "SYN99001"],
            ["A. Kỳ trước chuyển sang", 0],
            ["B.1 Số lao động tham gia", len(active_bh)],
            ["B.2 Quỹ lương BHXH", int(fund_bhxh)],
            ["B.3 Quỹ lương BHTN", int(fund_bhtn)],
            ["Phải đóng BHXH", int(due_bhxh)],
            ["Phải đóng BHYT", int(due_bhyt)],
            ["Phải đóng BHTN", int(due_bhtn)],
            ["Phải đóng phần DN", int(due_dn)],
            ["Phải đóng phần NLĐ", int(due_emp)],
            ["B. Phát sinh phải đóng trong kỳ", int(due_total)],
            ["B.4 Lãi chậm đóng", int(late_interest)],
            ["C. Số tiền đã nộp trong kỳ", int(paid_bhxh)],
            ["D. Chuyển kỳ sau", 0],
        ]
        _save_xlsx(c12_path, "C12_TS", ["Chỉ tiêu", "Giá trị"], kv_rows)
    else:
        flat_headers = [
            "Kỳ báo cáo",
            "Mã đơn vị",
            "Số lao động",
            "Quỹ lương BHXH",
            "Quỹ lương BHTN",
            "Kỳ trước chuyển sang",
            "Phải đóng BHXH",
            "Phải đóng BHYT",
            "Phải đóng BHTN",
            "Phải đóng DN",
            "Phải đóng NLĐ",
            "Phát sinh phải đóng",
            "Lãi chậm đóng",
            "Số đã nộp trong kỳ",
            "Chuyển kỳ sau",
        ]
        flat_row: list[object] = [
            period,
            "SYN99001",
            len(active_bh),
            int(fund_bhxh),
            int(fund_bhtn),
            0,
            int(due_bhxh),
            int(due_bhyt),
            int(due_bhtn),
            int(due_dn),
            int(due_emp),
            int(due_total),
            int(late_interest),
            int(paid_bhxh),
            0,
        ]
        _save_xlsx(c12_path, "C12_TS", flat_headers, [flat_row])

    # 4. batch_payroll.xlsx
    batch_headers = [
        "Ngày chi",
        "Mã NV",
        "Họ và tên",
        "CCCD",
        "STK nhận lương",
        "Số tiền",
        "Mã tham chiếu",
        "Nội dung",
    ]
    batch_rows: list[list[object]] = []
    batch_total = _ZERO
    for idx, e in enumerate(emps, start=1):
        if e.net_pay <= _ZERO:
            continue
        pay_amt = e.net_pay - Decimal("500000") if e.scenario == "net_pay_mismatch" else e.net_pay
        with money_context():
            batch_total += pay_amt
        batch_rows.append(
            [
                pay_date.strftime("%d/%m/%Y"),
                e.emp_code,
                e.full_name,
                e.cccd,
                e.bank_account,
                int(pay_amt),
                f"SAL{period.replace('-', '')}{idx:03d}",
                f"CHI LUONG {period} {e.emp_code}",
            ]
        )
    if include_anomalies:
        ghost_name = generate_non_colliding_name(
            lambda r: generate_person_name(r, unaccented_rate=Decimal("0")),
            rng,
            blocklist,
        )
        ghost_amt = Decimal("7500000")
        with money_context():
            batch_total += ghost_amt
        batch_rows.append(
            [
                pay_date.strftime("%d/%m/%Y"),
                "NV999",
                ghost_name,
                generate_synthetic_cccd(rng),
                generate_synthetic_bank_account(rng),
                int(ghost_amt),
                f"SAL{period.replace('-', '')}999",
                f"CHI LUONG NGOAI BANG {period}",
            ]
        )
    batch_path = out_dir / "batch_payroll.xlsx"
    _save_xlsx(batch_path, "BatchPayroll", batch_headers, batch_rows)

    # 5. payroll_bank.csv / .xlsx (VCB profile-compatible)
    company_acct = generate_synthetic_bank_account(rng)
    bank_headers = [
        "Ngày giao dịch",
        "Số CT",
        "Phát sinh nợ",
        "Phát sinh có",
        "Số dư",
        "Nội dung",
        "Đơn vị thụ hưởng",
        "Tài khoản đối ứng",
    ]
    bal = Decimal("500000000") - batch_total
    bank_rows: list[list[object]] = [
        [
            pay_date.strftime("%d/%m/%Y"),
            f"FT{period.replace('-', '')}001",
            int(batch_total),
            "",
            int(bal),
            f"CHI LUONG THEO LO KY {period}",
            "NHAN VIEN CONG TY",
            generate_synthetic_bank_account(rng),
        ],
        [
            pay_date.strftime("%d/%m/%Y"),
            f"FT{period.replace('-', '')}002",
            int(paid_bhxh),
            "",
            int(bal - paid_bhxh),
            f"NOP BHXH BHYT BHTN C12 KY {period} KBNN",
            "CO QUAN BHXH",
            generate_synthetic_bank_account(rng),
        ],
    ]
    bank_name = f"payroll_bank.{bank_format}"
    bank_path = out_dir / bank_name
    _write_bank_file(bank_path, bank_format, company_acct, bank_headers, bank_rows)

    gt_payload = {
        "schema_version": "1.0",
        "is_synthetic": True,
        "seed": seed,
        "period": period,
        "region": region,
        "c12_layout": c12_layout,
        "bank_format": bank_format,
        "include_anomalies": include_anomalies,
        "bhxh_cap_vnd": str(bhxh_cap),
        "bhtn_cap_vnd": str(bhtn_cap),
        "due_total_vnd": str(due_total),
        "late_interest_vnd": str(late_interest),
        "paid_bhxh_vnd": str(paid_bhxh),
        "batch_total_vnd": str(batch_total),
        "scenarios": [e.scenario for e in emps] + (["forgot_decrease"] if resigned_emp else []),
    }
    gt_path = out_dir / "ground_truth.json"
    gt_path.write_text(
        unicodedata.normalize(
            "NFC", json.dumps(gt_payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
        ),
        encoding="utf-8",
        newline="\n",
    )

    prof_model = ShadowProfile(
        alias_columns=False,
        tables=(
            TableProfile(
                name="payroll",
                source_kind="xlsx",
                row_count=len(emps),
                columns=tuple(
                    ColumnProfile(
                        name=h,
                        column_kind="string",
                        is_sensitive=False,
                        null_rate=_ZERO,
                        duplicate_rate=_ZERO,
                    )
                    for h in payroll_headers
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
        row_counts={
            "payroll.xlsx": len(payroll_rows),
            "c12_ts.xlsx": 1 if c12_layout == "flat_table" else len(active_bh),
            "d02_lt.xlsx": len(d02_rows),
            "batch_payroll.xlsx": len(batch_rows),
            bank_name: len(bank_rows),
        },
    )
    leak_checked = False
    leak_passed: bool | None = None
    if real is not None:
        leak_checked = True
        leak_passed = verify_leak(out_dir, real).passed

    return CnBShadowResult(
        out_dir=out_dir,
        payroll_path=payroll_path,
        c12_path=c12_path,
        d02_path=d02_path,
        batch_payroll_path=batch_path,
        bank_statement_path=bank_path,
        ground_truth_path=gt_path,
        manifest_path=out_dir / "shadow.manifest.json",
        manifest_sha256=manifest_sha,
        period=period,
        region=region,
        employee_count=len(emps),
        leak_checked=leak_checked,
        leak_passed=leak_passed,
    )


__all__ = [
    "SYNTHETIC_BHXH_PREFIX",
    "CnBShadowResult",
    "generate_shadow_cnb_bundle",
    "generate_synthetic_bhxh_id",
]
