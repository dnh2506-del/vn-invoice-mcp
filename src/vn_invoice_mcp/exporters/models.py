"""Frozen Pydantic v2 models and local diagnostics for accounting exporters (MISA/Fast/VAT).

Diagnostic codes ``EXP001``–``EXP007`` live strictly here so ``core/errors.py::MESSAGE_REGISTRY``
stays unchanged. Default non-cash threshold is ``Decimal("5000000")`` per NĐ 181/2025/NĐ-CP.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import StrictDecimal

DEFAULT_NON_CASH_THRESHOLD_VND = Decimal("5000000")


@dataclass(frozen=True, slots=True)
class ExporterDiagnosticSpec:
    """Bilingual specification for an accounting exporter diagnostic code."""

    code: str
    default_severity: Severity
    vi: str
    en: str


EXPORTER_MESSAGES: dict[str, ExporterDiagnosticSpec] = {
    "EXP001_EMPTY_INVOICE_LIST": ExporterDiagnosticSpec(
        code="EXP001_EMPTY_INVOICE_LIST",
        default_severity=Severity.WARN,
        vi="Không có hóa đơn nào để kết xuất; file Excel chỉ chứa tiêu đề và hướng dẫn.",
        en="No invoices provided; exported workbook contains headers and instructions only.",
    ),
    "EXP002_NEGATIVE_ADJUSTMENT": ExporterDiagnosticSpec(
        code="EXP002_NEGATIVE_ADJUSTMENT",
        default_severity=Severity.INFO,
        vi="Đã giữ nguyên dấu âm cho hóa đơn điều chỉnh giảm hoặc dòng chiết khấu thương mại.",
        en="Preserved negative signs for downward adjustment or commercial discount lines.",
    ),
    "EXP003_UNKNOWN_TAX_RATE": ExporterDiagnosticSpec(
        code="EXP003_UNKNOWN_TAX_RATE",
        default_severity=Severity.WARN,
        vi="Phát hiện mã thuế suất chưa nhận diện; giữ nguyên giá trị gốc dạng chuỗi.",
        en="Unrecognized tax rate code encountered; raw value preserved as text.",
    ),
    "EXP004_MISSING_ISSUE_DATE": ExporterDiagnosticSpec(
        code="EXP004_MISSING_ISSUE_DATE",
        default_severity=Severity.WARN,
        vi="Hóa đơn thiếu ngày lập nên không thể gom nhóm cùng ngày kiểm tra TTKDTM.",
        en="Invoice lacks issue date and cannot participate in same-day non-cash aggregation.",
    ),
    "EXP005_NON_CASH_REVIEW_REQUIRED": ExporterDiagnosticSpec(
        code="EXP005_NON_CASH_REVIEW_REQUIRED",
        default_severity=Severity.WARN,
        vi=(
            "Tổng giá trị thanh toán (hoặc cộng dồn cùng người bán, cùng ngày) >= ngưỡng "
            "TTKDTM; cần kiểm tra chứng từ thanh toán không dùng tiền mặt."
        ),
        en=(
            "VAT-inclusive total (or same-seller same-day aggregate) >= non-cash threshold; "
            "review non-cash payment proof."
        ),
    ),
    "EXP006_UNSUPPORTED_TARGET": ExporterDiagnosticSpec(
        code="EXP006_UNSUPPORTED_TARGET",
        default_severity=Severity.ERROR,
        vi="Hệ thống kế toán đích không được hỗ trợ; chỉ nhận 'misa' hoặc 'fast'.",
        en="Unsupported accounting export target; expected 'misa' or 'fast'.",
    ),
    "EXP007_INVALID_BANK_RECON_JSON": ExporterDiagnosticSpec(
        code="EXP007_INVALID_BANK_RECON_JSON",
        default_severity=Severity.ERROR,
        vi=(
            "File JSON đối soát ngân hàng không đúng định dạng ThreeWayResult "
            "do lệnh recon-3way xuất ra."
        ),
        en=(
            "Bank reconciliation JSON file does not match the ThreeWayResult schema "
            "produced by recon-3way."
        ),
    ),
}


def build_exporter_finding(
    code: str,
    *,
    severity: Severity | None = None,
    evidence: dict[str, str] | None = None,
    source_ref: str = "",
) -> Finding:
    """Construct an immutable ``Finding`` from ``EXPORTER_MESSAGES``."""
    spec = EXPORTER_MESSAGES[code]
    return Finding(
        code=spec.code,
        severity=severity if severity is not None else spec.default_severity,
        message_vi=spec.vi,
        message_en=spec.en,
        evidence=dict(evidence) if evidence is not None else {},
        source_ref=source_ref,
    )


class ExportConfig(BaseModel):
    """Configuration for MISA/Fast import workbooks and input VAT schedule export."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: Literal["misa", "fast"] = "misa"
    granularity: Literal["line", "invoice"] = "line"
    non_cash_threshold_vnd: StrictDecimal = DEFAULT_NON_CASH_THRESHOLD_VND
    verification_status: Literal["PENDING_REAL_SAMPLE", "VERIFIED"] = "PENDING_REAL_SAMPLE"


class ExportResult(BaseModel):
    """Immutable metadata summary returned by accounting exporters."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    out_path: Path | None = None
    target: Literal["misa", "fast", "vat_schedule"]
    granularity: Literal["line", "invoice"] = "line"
    verification_status: str = "PENDING_REAL_SAMPLE"
    invoice_count: int = 0
    row_count: int = 0
    flagged_non_cash_count: int = 0
    total_before_tax_vnd: StrictDecimal = Decimal("0")
    total_tax_vnd: StrictDecimal = Decimal("0")
    total_payable_vnd: StrictDecimal = Decimal("0")
    findings: tuple[Finding, ...] = ()
    metadata: dict[str, str] = Field(default_factory=dict)


__all__ = [
    "DEFAULT_NON_CASH_THRESHOLD_VND",
    "EXPORTER_MESSAGES",
    "ExportConfig",
    "ExportResult",
    "ExporterDiagnosticSpec",
    "build_exporter_finding",
]
