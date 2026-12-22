"""Frozen Pydantic v2 models and bilingual diagnostics for C&B / BHXH reconciliation.

All monetary and rate fields strictly use ``Decimal`` (zero Python binary floating-point).
Diagnostic codes ``CNB001``–``CNB009`` and ``CNB_NUMERIC_ID_PRECISION_OR_LEADING_ZERO`` are
registered locally here so ``core/errors.py::MESSAGE_REGISTRY`` stays intact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal

_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# Statutory caps (20 x base salary / 20 x regional minimum wage) per period.
# BHXH cap: 2026-01..2026-06 = 46_800_000 (base 2_340_000); from 2026-07 = 50_600_000.
BHXH_CAP_2026_H1 = Decimal("46800000")
BHXH_CAP_2026_H2_PLUS = Decimal("50600000")

# BHTN cap: NĐ 293/2025/NĐ-CP (year 2026) and NĐ 399/2026/NĐ-CP (from 2027-01).
BHTN_CAPS_2026: dict[int, Decimal] = {
    1: Decimal("106200000"),
    2: Decimal("94600000"),
    3: Decimal("82800000"),
    4: Decimal("74000000"),
}
BHTN_CAPS_2027_PLUS: dict[int, Decimal] = {
    1: Decimal("114000000"),
    2: Decimal("101600000"),
    3: Decimal("89000000"),
    4: Decimal("80800000"),
}


class EmployeeInsuranceGroup(StrEnum):
    """Statutory insurance participation group for an employee row."""

    VN_STANDARD = "vn_standard"
    FOREIGNER = "foreigner"
    MATERNITY_OR_SICK = "maternity_or_sick"
    EXEMPT = "exempt"


class CnBRole(StrEnum):
    """Supported C&B input file roles mapped to YAML profiles in ``profiles/cnb/``."""

    PAYROLL_SHEET = "payroll_sheet"
    C12_TS_SUMMARY = "c12_ts_summary"
    D02_LT_ROSTER = "d02_lt_roster"
    BATCH_PAYROLL = "batch_payroll"


@dataclass(frozen=True, slots=True)
class CnBDiagnosticSpec:
    """Bilingual specification for a C&B diagnostic code."""

    code: str
    default_severity: Severity
    vi: str
    en: str
    fix_hint_vi: str = ""
    fix_hint_en: str = ""


CNB_MESSAGES: dict[str, CnBDiagnosticSpec] = {
    "CNB001_UNSUPPORTED_PERIOD_CAP": CnBDiagnosticSpec(
        code="CNB001_UNSUPPORTED_PERIOD_CAP",
        default_severity=Severity.ERROR,
        vi=(
            "Kỳ đối soát trước 2026-01 chưa có bảng trần BHXH/BHTN mặc định; "
            "vui lòng truyền rõ bhxh_cap_vnd và bhtn_cap_vnd."
        ),
        en=(
            "Period prior to 2026-01 has no built-in BHXH/BHTN cap defaults; "
            "explicitly specify bhxh_cap_vnd and bhtn_cap_vnd."
        ),
        fix_hint_vi="Truyền tham số ghi đè trần đóng BHXH và BHTN theo quy định của kỳ đó.",
        fix_hint_en="Provide explicit BHXH and BHTN salary cap overrides for that period.",
    ),
    "CNB002_EMPTY_OR_CORRUPT_FILE": CnBDiagnosticSpec(
        code="CNB002_EMPTY_OR_CORRUPT_FILE",
        default_severity=Severity.ERROR,
        vi="File dữ liệu C&B không tồn tại, rỗng, vượt giới hạn dung lượng hoặc bị hỏng.",
        en="C&B input file is missing, empty, oversized, or corrupted.",
        fix_hint_vi="Kiểm tra đường dẫn và xuất lại file .xlsx hoặc .csv hợp lệ.",
        fix_hint_en="Verify the file path and re-export a valid .xlsx or .csv file.",
    ),
    "CNB003_DECODE_FAILED": CnBDiagnosticSpec(
        code="CNB003_DECODE_FAILED",
        default_severity=Severity.ERROR,
        vi="Không thể giải mã nội dung file CSV C&B theo utf-16, utf-8-sig hoặc cp1258.",
        en="Could not decode C&B CSV bytes as utf-16, utf-8-sig, or cp1258.",
        fix_hint_vi="Lưu lại file CSV theo chuẩn UTF-8 rồi thử lại.",
        fix_hint_en="Re-save the CSV file using UTF-8 encoding and retry.",
    ),
    "CNB004_ENCODING_FALLBACK": CnBDiagnosticSpec(
        code="CNB004_ENCODING_FALLBACK",
        default_severity=Severity.INFO,
        vi="Đã giải mã file CSV C&B bằng bảng mã dự phòng cp1258 và chuẩn hóa NFC.",
        en="Decoded C&B CSV file using cp1258 fallback encoding and normalized to NFC.",
    ),
    "CNB005_HEADER_NOT_FOUND": CnBDiagnosticSpec(
        code="CNB005_HEADER_NOT_FOUND",
        default_severity=Severity.ERROR,
        vi="Không tìm thấy dòng tiêu đề hoặc chỉ tiêu hợp lệ trong 40 dòng đầu theo profile C&B.",
        en="Could not locate a valid header row or metric rows within the first 40 rows.",
        fix_hint_vi="Kiểm tra tên cột/chỉ tiêu trong file hoặc cập nhật profile YAML tương ứng.",
        fix_hint_en="Check column headers/metric labels or adjust the YAML profile aliases.",
    ),
    "CNB006_INVALID_AMOUNT": CnBDiagnosticSpec(
        code="CNB006_INVALID_AMOUNT",
        default_severity=Severity.WARN,
        vi="Giá trị số tiền trên dòng C&B không hợp lệ; đã bỏ qua hoặc đặt mặc định 0.",
        en="Invalid monetary value on C&B row; value skipped or defaulted to 0.",
    ),
    "CNB007_INVALID_DATE": CnBDiagnosticSpec(
        code="CNB007_INVALID_DATE",
        default_severity=Severity.WARN,
        vi="Ngày không hợp lệ trên dòng C&B.",
        en="Invalid date value on C&B row.",
    ),
    "CNB008_ROW_SKIPPED": CnBDiagnosticSpec(
        code="CNB008_ROW_SKIPPED",
        default_severity=Severity.WARN,
        vi="Đã bỏ qua dòng C&B do thiếu thông tin định danh/số tiền cần thiết.",
        en="Skipped C&B row due to missing required identifier or amount fields.",
    ),
    "CNB009_LEGACY_XLS_UNSUPPORTED": CnBDiagnosticSpec(
        code="CNB009_LEGACY_XLS_UNSUPPORTED",
        default_severity=Severity.ERROR,
        vi=(
            "Không hỗ trợ định dạng nhị phân OLE2 (D0 CF 11 E0): file .xls cũ hoặc .xlsx "
            "có mật khẩu."
        ),
        en="Unsupported OLE2 binary format (D0 CF 11 E0): legacy .xls or password-protected .xlsx.",
        fix_hint_vi="Mở bằng Excel, gỡ mật khẩu nếu có và lưu lại dạng .xlsx.",
        fix_hint_en="Open in Excel, remove password if any, and Save As .xlsx.",
    ),
    "CNB_NUMERIC_ID_PRECISION_OR_LEADING_ZERO": CnBDiagnosticSpec(
        code="CNB_NUMERIC_ID_PRECISION_OR_LEADING_ZERO",
        default_severity=Severity.WARN,
        vi=(
            "Ô Mã số BHXH hoặc CCCD được lưu dạng số trong Excel; đã khôi phục số 0 đầu "
            "theo độ dài chuẩn (10/12 chữ số)."
        ),
        en=(
            "BHXH ID or CCCD cell was stored as a number in Excel; leading zeros were "
            "restored via zfill(10)/zfill(12)."
        ),
        fix_hint_vi="Định dạng cột Mã BHXH/CCCD là Text trước khi lưu file Excel.",
        fix_hint_en="Format BHXH ID/CCCD columns as Text in Excel before saving.",
    ),
}


def build_cnb_finding(
    code: str,
    *,
    severity: Severity | None = None,
    evidence: dict[str, str] | None = None,
    source_ref: str = "",
    message_vi: str | None = None,
    message_en: str | None = None,
) -> Finding:
    """Construct an immutable ``Finding`` from ``CNB_MESSAGES``."""
    spec = CNB_MESSAGES[code]
    return Finding(
        code=spec.code,
        severity=severity if severity is not None else spec.default_severity,
        message_vi=message_vi if message_vi is not None else spec.vi,
        message_en=message_en if message_en is not None else spec.en,
        evidence=dict(evidence) if evidence is not None else {},
        fix_hint_vi=spec.fix_hint_vi,
        fix_hint_en=spec.fix_hint_en,
        source_ref=source_ref,
    )


class InsuranceRates(BaseModel):
    """Employer and employee statutory insurance contribution rates as Decimals."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    employer_bhxh: StrictDecimal
    employer_bhyt: StrictDecimal
    employer_bhtn: StrictDecimal
    employee_bhxh: StrictDecimal
    employee_bhyt: StrictDecimal
    employee_bhtn: StrictDecimal

    @property
    def employer_total(self) -> Decimal:
        """Return total employer contribution rate."""
        return self.employer_bhxh + self.employer_bhyt + self.employer_bhtn

    @property
    def employee_total(self) -> Decimal:
        """Return total employee contribution rate."""
        return self.employee_bhxh + self.employee_bhyt + self.employee_bhtn


DEFAULT_VN_STANDARD_RATES = InsuranceRates(
    employer_bhxh=Decimal("0.175"),
    employer_bhyt=Decimal("0.030"),
    employer_bhtn=Decimal("0.010"),
    employee_bhxh=Decimal("0.080"),
    employee_bhyt=Decimal("0.015"),
    employee_bhtn=Decimal("0.010"),
)

DEFAULT_FOREIGNER_RATES = InsuranceRates(
    employer_bhxh=Decimal("0.175"),
    employer_bhyt=Decimal("0.030"),
    employer_bhtn=Decimal("0"),
    employee_bhxh=Decimal("0.080"),
    employee_bhyt=Decimal("0.015"),
    employee_bhtn=Decimal("0"),
)


class CnBConfig(BaseModel):
    """Validated C&B reconciliation configuration (100% ``Decimal``, period-aware caps)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    period: str
    region: Literal[1, 2, 3, 4] = 1
    bhxh_cap_vnd: OptionalStrictDecimal = None
    bhtn_cap_vnd: OptionalStrictDecimal = None
    vn_standard_rates: InsuranceRates = DEFAULT_VN_STANDARD_RATES
    foreigner_rates: InsuranceRates = DEFAULT_FOREIGNER_RATES
    amount_tol_vnd: StrictDecimal = Decimal("1000")
    payment_early_days: int = Field(default=5, ge=0)
    payment_lag_days: int = Field(default=20, ge=0)

    @field_validator("period")
    @classmethod
    def _validate_period(cls, value: str) -> str:
        cleaned = value.strip()
        if not _PERIOD_RE.fullmatch(cleaned):
            raise ValueError(f"period must be YYYY-MM, got '{value}'")
        return cleaned

    def resolve_caps(self) -> tuple[Decimal | None, Decimal | None, tuple[Finding, ...]]:
        """Resolve `(bhxh_cap_vnd, bhtn_cap_vnd, findings)` strictly by period and overrides.

        Never guesses caps for periods before ``2026-01`` when overrides are omitted.
        """
        bhxh_cap = self.bhxh_cap_vnd
        bhtn_cap = self.bhtn_cap_vnd
        findings: list[Finding] = []

        if self.period >= "2026-01":
            if bhxh_cap is None:
                bhxh_cap = BHXH_CAP_2026_H1 if self.period <= "2026-06" else BHXH_CAP_2026_H2_PLUS
            if bhtn_cap is None:
                table = BHTN_CAPS_2026 if self.period <= "2026-12" else BHTN_CAPS_2027_PLUS
                bhtn_cap = table[self.region]
        elif bhxh_cap is None or bhtn_cap is None:
            missing: list[str] = []
            if bhxh_cap is None:
                missing.append("bhxh_cap_vnd")
            if bhtn_cap is None:
                missing.append("bhtn_cap_vnd")
            findings.append(
                build_cnb_finding(
                    "CNB001_UNSUPPORTED_PERIOD_CAP",
                    evidence={
                        "period": self.period,
                        "region": str(self.region),
                        "missing": ",".join(missing),
                    },
                    source_ref="CnBConfig",
                )
            )
        return bhxh_cap, bhtn_cap, tuple(findings)

    def effective_caps(self) -> tuple[Decimal, Decimal]:
        """Return resolved `(bhxh_cap_vnd, bhtn_cap_vnd)` or raise ``ConfigurationError``."""
        bhxh_cap, bhtn_cap, findings = self.resolve_caps()
        if findings or bhxh_cap is None or bhtn_cap is None:
            raise ConfigurationError(
                f"CNB001_UNSUPPORTED_PERIOD_CAP: cannot resolve default caps for '{self.period}'"
            )
        return bhxh_cap, bhtn_cap


class CnBProfile(BaseModel):
    """YAML-configured layout profile for C&B spreadsheets (flat table or key-value C12-TS)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: CnBRole
    profile_name: str
    verification_status: Literal["PENDING_REAL_SAMPLE", "VERIFIED"] = "PENDING_REAL_SAMPLE"
    layout_mode: Literal["flat_table", "key_value", "hybrid"] = "flat_table"
    header_scan_rows: int = Field(default=40, ge=1, le=40)
    min_header_matches: int = Field(default=2, ge=1)
    date_formats: tuple[str, ...] = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y")
    day_first: bool = True
    column_aliases: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    metric_row_aliases: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    footer_markers: tuple[str, ...] = ()


class PayrollRow(BaseModel):
    """Normalized employee payroll row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    source_ref: str
    row_index: int
    emp_code: str | None = None
    full_name: str = ""
    bhxh_id: str | None = None
    cccd: str | None = None
    bank_account: str | None = None
    department: str | None = None
    insurance_group: EmployeeInsuranceGroup = EmployeeInsuranceGroup.VN_STANDARD
    insurance_salary_vnd: StrictDecimal = Decimal("0")
    gross_salary_vnd: StrictDecimal = Decimal("0")
    employee_bhxh_vnd: OptionalStrictDecimal = None
    employee_bhyt_vnd: OptionalStrictDecimal = None
    employee_bhtn_vnd: OptionalStrictDecimal = None
    employer_bhxh_vnd: OptionalStrictDecimal = None
    employer_bhyt_vnd: OptionalStrictDecimal = None
    employer_bhtn_vnd: OptionalStrictDecimal = None
    employee_total_ins_vnd: OptionalStrictDecimal = None
    employer_total_ins_vnd: OptionalStrictDecimal = None
    net_pay_vnd: StrictDecimal = Decimal("0")
    working_days: OptionalStrictDecimal = None
    unpaid_leave_days: OptionalStrictDecimal = None
    note: str = ""


class C12Summary(BaseModel):
    """Normalized BHXH C12-TS unit summary notification."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_ref: str
    layout_used: Literal["flat_table", "key_value"] = "key_value"
    period: str | None = None
    unit_code: str | None = None
    participant_count: int = 0
    bhxh_salary_fund_vnd: StrictDecimal = Decimal("0")
    bhtn_salary_fund_vnd: StrictDecimal = Decimal("0")
    prior_balance_vnd: StrictDecimal = Decimal("0")
    period_due_total_vnd: StrictDecimal = Decimal("0")
    period_due_bhxh_vnd: OptionalStrictDecimal = None
    period_due_bhyt_vnd: OptionalStrictDecimal = None
    period_due_bhtn_vnd: OptionalStrictDecimal = None
    period_due_employer_vnd: OptionalStrictDecimal = None
    period_due_employee_vnd: OptionalStrictDecimal = None
    late_interest_vnd: StrictDecimal = Decimal("0")
    paid_in_period_vnd: StrictDecimal = Decimal("0")
    closing_balance_vnd: StrictDecimal = Decimal("0")


class D02Row(BaseModel):
    """Normalized BHXH D02-LT employee roster / change notification row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    source_ref: str
    row_index: int
    emp_code: str | None = None
    full_name: str = ""
    bhxh_id: str | None = None
    cccd: str | None = None
    insurance_salary_vnd: StrictDecimal = Decimal("0")
    status_code: str = "ACTIVE"
    insurance_group: EmployeeInsuranceGroup = EmployeeInsuranceGroup.VN_STANDARD
    effective_from: date | None = None
    effective_to: date | None = None
    note: str = ""


class BatchPayrollRow(BaseModel):
    """Normalized bank batch-payroll transfer instruction row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    source_ref: str
    row_index: int
    payment_date: date | None = None
    emp_code: str | None = None
    full_name: str = ""
    cccd: str | None = None
    bank_account: str | None = None
    bank_name: str | None = None
    amount_vnd: StrictDecimal = Decimal("0")
    tx_ref: str | None = None
    memo: str = ""


class CnBLoadResult(BaseModel):
    """Fail-soft loader envelope returned by all C&B loaders."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    role: CnBRole
    file_format: Literal["xlsx", "csv", "legacy_xls", "unknown"]
    encoding_used: str | None = None
    csv_delimiter: str | None = None
    layout_used: Literal["flat_table", "key_value", "unknown"] = "unknown"
    payroll_rows: tuple[PayrollRow, ...] = ()
    c12_summary: C12Summary | None = None
    d02_rows: tuple[D02Row, ...] = ()
    batch_rows: tuple[BatchPayrollRow, ...] = ()
    findings: tuple[Finding, ...] = ()
    warnings: tuple[Finding, ...] = ()
    rows_skipped: int = 0


__all__ = [
    "BHTN_CAPS_2026",
    "BHTN_CAPS_2027_PLUS",
    "BHXH_CAP_2026_H1",
    "BHXH_CAP_2026_H2_PLUS",
    "CNB_MESSAGES",
    "DEFAULT_FOREIGNER_RATES",
    "DEFAULT_VN_STANDARD_RATES",
    "BatchPayrollRow",
    "C12Summary",
    "CnBConfig",
    "CnBDiagnosticSpec",
    "CnBLoadResult",
    "CnBProfile",
    "CnBRole",
    "D02Row",
    "EmployeeInsuranceGroup",
    "InsuranceRates",
    "PayrollRow",
    "build_cnb_finding",
]
