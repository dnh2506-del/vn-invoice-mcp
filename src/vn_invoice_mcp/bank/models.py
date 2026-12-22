"""Frozen Pydantic v2 models and bilingual diagnostics for bank statement ingestion.

All monetary fields strictly use ``Decimal`` (zero Python binary floating-point).
Bank diagnostic codes ``B001``–``B009`` are registered locally here (following the
``shadow/models.py`` pattern) so ``core/errors.py::MESSAGE_REGISTRY`` stays intact.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal


class BankDirection(StrEnum):
    """Normalized cashflow direction for a bank statement line."""

    DEBIT = "DEBIT"
    CREDIT = "CREDIT"
    AUTO = "AUTO"


@dataclass(frozen=True, slots=True)
class BankDiagnosticSpec:
    """Bilingual specification for a bank statement diagnostic code."""

    code: str
    default_severity: Severity
    vi: str
    en: str
    fix_hint_vi: str = ""
    fix_hint_en: str = ""


BANK_MESSAGES: dict[str, BankDiagnosticSpec] = {
    "B001_LEGACY_XLS_UNSUPPORTED": BankDiagnosticSpec(
        code="B001_LEGACY_XLS_UNSUPPORTED",
        default_severity=Severity.ERROR,
        vi=(
            "Không hỗ trợ định dạng nhị phân OLE2 (D0 CF 11 E0): đây có thể là file .xls "
            "BIFF8 cổ HOẶC file .xlsx được bảo vệ bằng mật khẩu."
        ),
        en=(
            "Unsupported OLE2 binary container (D0 CF 11 E0): the file may be a legacy "
            "BIFF8 .xls workbook OR a password-protected .xlsx workbook."
        ),
        fix_hint_vi=(
            "Mở file bằng Microsoft Excel (gỡ mật khẩu nếu có), sau đó chọn File -> Save As "
            "định dạng Excel Workbook (.xlsx) và nạp lại."
        ),
        fix_hint_en=(
            "Open the file in Microsoft Excel (remove password protection if present), "
            "then Save As Excel Workbook (.xlsx) and retry."
        ),
    ),
    "B002_DECODE_FAILED": BankDiagnosticSpec(
        code="B002_DECODE_FAILED",
        default_severity=Severity.ERROR,
        vi="Không thể giải mã nội dung sao kê văn bản theo utf-16, utf-8-sig hoặc cp1258.",
        en="Could not decode text bank statement bytes as utf-16, utf-8-sig, or cp1258.",
        fix_hint_vi="Lưu lại file sao kê theo chuẩn UTF-8 rồi thử lại.",
        fix_hint_en="Re-save the bank statement file in UTF-8 encoding and retry.",
    ),
    "B003_EMPTY_OR_CORRUPT_FILE": BankDiagnosticSpec(
        code="B003_EMPTY_OR_CORRUPT_FILE",
        default_severity=Severity.ERROR,
        vi="File sao kê không tồn tại, rỗng, vượt giới hạn dung lượng hoặc bị hỏng.",
        en="Bank statement file is missing, empty, oversized, or corrupted.",
        fix_hint_vi="Kiểm tra đường dẫn và xuất lại file sao kê gốc từ ngân hàng.",
        fix_hint_en="Check the file path and re-export the statement from your bank portal.",
    ),
    "B004_HEADER_NOT_FOUND": BankDiagnosticSpec(
        code="B004_HEADER_NOT_FOUND",
        default_severity=Severity.ERROR,
        vi="Không tìm thấy dòng tiêu đề hợp lệ trong 40 dòng đầu theo profile ngân hàng.",
        en="Could not detect a valid header row within the first 40 rows for any bank profile.",
        fix_hint_vi="Chỉ định rõ mã ngân hàng (--bank) hoặc kiểm tra file YAML profile.",
        fix_hint_en="Specify the bank profile explicitly or inspect column aliases in YAML.",
    ),
    "B005_INVALID_AMOUNT": BankDiagnosticSpec(
        code="B005_INVALID_AMOUNT",
        default_severity=Severity.ERROR,
        vi="Giá trị số tiền giao dịch không hợp lệ, mơ hồ hoặc điền cả Nợ lẫn Có.",
        en="Transaction amount is invalid, ambiguous, or has both debit and credit populated.",
        fix_hint_vi="Kiểm tra lại định dạng dấu chấm/phẩy ở dòng sao kê bị lỗi.",
        fix_hint_en="Inspect decimal/thousands separators on the flagged statement row.",
    ),
    "B006_INVALID_DATE": BankDiagnosticSpec(
        code="B006_INVALID_DATE",
        default_severity=Severity.WARN,
        vi="Ngày giao dịch trên dòng sao kê không hợp lệ; đã bỏ qua dòng.",
        en="Transaction date on statement row is invalid; row skipped.",
        fix_hint_vi="Kiểm tra định dạng ngày (dd/mm/yyyy hoặc yyyy-mm-dd) trong file gốc.",
        fix_hint_en="Verify date format (dd/mm/yyyy or yyyy-mm-dd) in the source file.",
    ),
    "B007_NUMERIC_REF_PRECISION_WARNING": BankDiagnosticSpec(
        code="B007_NUMERIC_REF_PRECISION_WARNING",
        default_severity=Severity.WARN,
        vi=(
            "Ô số tài khoản hoặc mã tham chiếu được lưu dạng số trong Excel; "
            "không thể khôi phục các chữ số 0 ở đầu nếu đã bị mất."
        ),
        en=(
            "Account number or transaction reference was stored as a numeric cell in Excel; "
            "any dropped leading zeros cannot be recovered."
        ),
        fix_hint_vi="Định dạng cột STK và mã tham chiếu thành Text trước khi lưu file Excel.",
        fix_hint_en="Format account number and reference columns as Text in Excel before saving.",
    ),
    "B008_ENCODING_FALLBACK": BankDiagnosticSpec(
        code="B008_ENCODING_FALLBACK",
        default_severity=Severity.INFO,
        vi="Đã giải mã file sao kê bằng bảng mã dự phòng cp1258 và chuẩn hóa NFC.",
        en="Decoded bank statement using cp1258 fallback encoding and normalized to NFC.",
    ),
    "B009_ROW_SKIPPED": BankDiagnosticSpec(
        code="B009_ROW_SKIPPED",
        default_severity=Severity.WARN,
        vi="Đã bỏ qua dòng sao kê do thiếu chiều giao dịch (Nợ/Có) hoặc phát sinh bằng 0.",
        en="Skipped statement row due to missing/invalid debit-credit indicator or zero amount.",
    ),
}


def build_bank_finding(
    code: str,
    *,
    severity: Severity | None = None,
    evidence: dict[str, str] | None = None,
    source_ref: str = "",
    message_vi: str | None = None,
    message_en: str | None = None,
) -> Finding:
    """Construct an immutable ``Finding`` from ``BANK_MESSAGES``."""
    spec = BANK_MESSAGES[code]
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


class BankColumnAliases(BaseModel):
    """Column header synonyms for both dual-column and single-column bank statements."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    date: tuple[str, ...] = ()
    value_date: tuple[str, ...] = ()
    tx_ref: tuple[str, ...] = ()
    debit: tuple[str, ...] = ()
    credit: tuple[str, ...] = ()
    amount: tuple[str, ...] = ()
    dc_indicator: tuple[str, ...] = ()
    balance: tuple[str, ...] = ()
    memo: tuple[str, ...] = ()
    counterparty_name: tuple[str, ...] = ()
    counterparty_account: tuple[str, ...] = ()
    currency: tuple[str, ...] = ()


class BankProfile(BaseModel):
    """YAML-configured statement layout profile for a Vietnamese commercial bank."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bank_code: str
    bank_name: str
    verification_status: Literal["PENDING_REAL_SAMPLE", "VERIFIED"] = "PENDING_REAL_SAMPLE"
    amount_model: Literal["dual_column", "single_column", "hybrid"] = "hybrid"
    header_scan_rows: int = Field(default=40, ge=1, le=40)
    min_header_matches: int = Field(default=3, ge=2)
    date_formats: tuple[str, ...] = (
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%Y-%m-%d",
        "%d/%m/%y",
        "%d/%m/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    )
    day_first: bool = True
    currency: str = "VND"
    column_aliases: BankColumnAliases
    debit_indicators: tuple[str, ...] = ("dr", "debit", "d", "no", "ghi no", "chi", "-")
    credit_indicators: tuple[str, ...] = ("cr", "credit", "c", "co", "ghi co", "thu", "+")
    opening_balance_markers: tuple[str, ...] = (
        "so du dau ky",
        "so du dau",
        "opening balance",
        "balance brought forward",
        "beginning balance",
    )
    footer_markers: tuple[str, ...] = (
        "tong cong",
        "cong phat sinh",
        "tong phat sinh",
        "so du cuoi ky",
        "so du cuoi",
        "closing balance",
        "ending balance",
        "chu ky",
        "nguoi lap bieu",
        "total debit",
        "total credit",
        "total",
    )
    bank_name_hints: tuple[str, ...] = ()


class BankTransaction(BaseModel):
    """Normalized immutable bank statement transaction line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tx_id: str
    source_ref: str
    row_index: int
    tx_date: date
    value_date: date | None = None
    direction: BankDirection
    amount: StrictDecimal
    debit_amount: OptionalStrictDecimal = None
    credit_amount: OptionalStrictDecimal = None
    balance: OptionalStrictDecimal = None
    currency: str = "VND"
    memo: str = ""
    tx_ref: str | None = None
    counterparty_name: str | None = None
    counterparty_account: str | None = None
    raw_cells: dict[str, str] = Field(default_factory=dict)

    @property
    def signed_amount(self) -> Decimal:
        """Return ``-amount`` for DEBIT outflows and ``+amount`` for CREDIT inflows."""
        if self.direction == BankDirection.DEBIT:
            return -self.amount
        return self.amount


class BankStatement(BaseModel):
    """Parsed bank statement container with totals, metadata, and structured findings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    file_format: Literal["xlsx", "csv", "html_xls", "legacy_xls", "unknown"]
    bank_code: str | None = None
    profile_name: str | None = None
    account_number: str | None = None
    currency: str = "VND"
    encoding_used: str | None = None
    csv_delimiter: str | None = None
    header_row: int | None = None
    column_map: dict[str, str] = Field(default_factory=dict)
    transactions: tuple[BankTransaction, ...] = ()
    total_debit: StrictDecimal = Decimal("0")
    total_credit: StrictDecimal = Decimal("0")
    findings: tuple[Finding, ...] = ()
    rows_skipped: int = 0
