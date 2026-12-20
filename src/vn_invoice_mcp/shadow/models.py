"""Frozen Pydantic v2 models and bilingual diagnostic messages for shadow profiling & leaks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import OptionalStrictDecimal, StrictDecimal

ColumnKind = Literal[
    "string",
    "categorical",
    "amount",
    "numeric",
    "numeric_id",
    "date",
    "boolean",
    "unknown",
]


@dataclass(frozen=True, slots=True)
class ShadowMessageSpec:
    """Bilingual specification for a shadow diagnostic code."""

    code: str
    default_severity: Severity
    vi: str
    en: str


SHADOW_MESSAGES: dict[str, ShadowMessageSpec] = {
    "SH001_INVALID_SQLITE": ShadowMessageSpec(
        code="SH001_INVALID_SQLITE",
        default_severity=Severity.ERROR,
        vi="File không có tiêu đề magic SQLite hợp lệ hoặc rỗng.",
        en="File lacks a valid SQLite magic header or is empty.",
    ),
    "SH002_SQLITE_OPEN_ERROR": ShadowMessageSpec(
        code="SH002_SQLITE_OPEN_ERROR",
        default_severity=Severity.ERROR,
        vi="Không thể mở file SQLite ở chế độ chỉ đọc (có thể do WAL hoặc hỏng).",
        en="Cannot open SQLite database in read-only mode (possibly WAL or corrupt).",
    ),
    "SH003_SQL_ENCODING_GUESSED": ShadowMessageSpec(
        code="SH003_SQL_ENCODING_GUESSED",
        default_severity=Severity.WARN,
        vi="File dump .sql không có BOM UTF-8; đã suy đoán bảng mã.",
        en="SQL dump lacks a UTF-8 BOM; fallback encoding detection was used.",
    ),
    "SH004_SQL_NON_SQLITE_DIALECT": ShadowMessageSpec(
        code="SH004_SQL_NON_SQLITE_DIALECT",
        default_severity=Severity.WARN,
        vi="Phát hiện cú pháp MySQL/PostgreSQL trong dump .sql; có thể không tương thích SQLite.",
        en="Detected MySQL/PostgreSQL dialect syntax in SQL dump; may not load in SQLite.",
    ),
    "SH005_SQL_LIMIT_EXCEEDED": ShadowMessageSpec(
        code="SH005_SQL_LIMIT_EXCEEDED",
        default_severity=Severity.ERROR,
        vi="File dump .sql vượt giới hạn kích thước hoặc số câu lệnh tối đa.",
        en="SQL dump exceeds maximum allowed file size or statement count.",
    ),
    "SH006_SQL_AUTHORIZER_BLOCKED": ShadowMessageSpec(
        code="SH006_SQL_AUTHORIZER_BLOCKED",
        default_severity=Severity.WARN,
        vi="Câu lệnh hoặc hàm SQL bị từ chối bởi authorizer an toàn.",
        en="SQL statement or function was denied by the security authorizer.",
    ),
    "SH007_SQL_PRAGMA_IGNORED": ShadowMessageSpec(
        code="SH007_SQL_PRAGMA_IGNORED",
        default_severity=Severity.INFO,
        vi="Đã bỏ qua câu lệnh PRAGMA thông dụng của dump SQLite.",
        en="Ignored benign PRAGMA directive from SQLite dump.",
    ),
    "SH008_SQL_STATEMENT_ERROR": ShadowMessageSpec(
        code="SH008_SQL_STATEMENT_ERROR",
        default_severity=Severity.WARN,
        vi="Lỗi khi thực thi một câu lệnh SQL; đã bỏ qua và tiếp tục câu lệnh kế.",
        en="Error executing SQL statement; skipped and continued with remaining statements.",
    ),
    "SH009_OPTIONAL_BACKEND_MISSING": ShadowMessageSpec(
        code="SH009_OPTIONAL_BACKEND_MISSING",
        default_severity=Severity.ERROR,
        vi="Thiếu gói tùy chọn để đọc định dạng DuckDB/Parquet.",
        en="Optional dependency missing for DuckDB/Parquet format.",
    ),
    "SH010_UNSUPPORTED_SOURCE": ShadowMessageSpec(
        code="SH010_UNSUPPORTED_SOURCE",
        default_severity=Severity.ERROR,
        vi="Định dạng nguồn không được bộ tạo profile shadow hỗ trợ.",
        en="Source format is not supported by the shadow profiler.",
    ),
}


def build_shadow_finding(
    code: str,
    *,
    severity: Severity | None = None,
    evidence: dict[str, str] | None = None,
    source_ref: str = "",
) -> Finding:
    """Create an immutable `Finding` from `SHADOW_MESSAGES` without touching `core/errors.py`."""
    spec = SHADOW_MESSAGES[code]
    return Finding(
        code=spec.code,
        severity=severity if severity is not None else spec.default_severity,
        message_vi=spec.vi,
        message_en=spec.en,
        evidence=dict(evidence) if evidence is not None else {},
        source_ref=source_ref,
    )


class AmountStats(BaseModel):
    """Privacy-safe monetary distribution with fixed integer bin edges and rounded p1/p99."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    p1: int
    p99: int
    bin_edges: tuple[int, ...]
    bin_counts: tuple[int, ...]
    round_thousand_rate: StrictDecimal
    zero_rate: StrictDecimal
    negative_rate: StrictDecimal


class RelativeDateStats(BaseModel):
    """Relative date distribution without any absolute calendar date."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    anchor_weekday: int = Field(ge=0, le=6)
    min_offset_days: int
    max_offset_days: int
    offset_bin_edges: tuple[int, ...]
    offset_bin_counts: tuple[int, ...]
    tz_shift_rate: StrictDecimal
    tz_offset_distribution: dict[str, StrictDecimal] = Field(default_factory=dict)


class CharClassProfile(BaseModel):
    """Character class and Unicode edge-case rates for a string column."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    upper_rate: StrictDecimal
    lower_rate: StrictDecimal
    digit_rate: StrictDecimal
    vi_diacritic_rate: StrictDecimal
    other_rate: StrictDecimal
    nfd_rate: StrictDecimal
    zero_width_rate: StrictDecimal
    mojibake_rate: StrictDecimal


class ColumnProfile(BaseModel):
    """Privacy-safe statistical profile for a single column."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    column_kind: ColumnKind
    is_sensitive: bool
    null_rate: StrictDecimal
    duplicate_rate: StrictDecimal
    length_hist: dict[str, int] = Field(default_factory=dict)
    char_classes: CharClassProfile | None = None
    code_patterns: dict[str, StrictDecimal] = Field(default_factory=dict)
    categories: dict[str, int] = Field(default_factory=dict)
    amount_stats: AmountStats | None = None
    date_stats: RelativeDateStats | None = None


class ForeignKeyProfile(BaseModel):
    """Foreign-key cardinality and orphan statistics between tables."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    children_per_parent_hist: dict[str, int] = Field(default_factory=dict)
    orphan_rate: StrictDecimal


class TableProfile(BaseModel):
    """Statistical profile for a spreadsheet sheet, CSV file, or SQL table."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    source_kind: str
    row_count: int
    columns: tuple[ColumnProfile, ...] = ()
    primary_keys: tuple[str, ...] = ()
    foreign_keys: tuple[ForeignKeyProfile, ...] = ()


class XmlStructureProfile(BaseModel):
    """Structural and audit-error profile of a batch of e-invoice XML documents."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invoice_count: int
    tag_presence_rates: dict[str, StrictDecimal] = Field(default_factory=dict)
    tag_order: tuple[str, ...] = ()
    namespaces: tuple[str, ...] = ()
    ttkhac_keys: dict[str, int] = Field(default_factory=dict)
    pban_distribution: dict[str, StrictDecimal] = Field(default_factory=dict)
    vendor_distribution: dict[str, StrictDecimal] = Field(default_factory=dict)
    line_count_hist: dict[str, int] = Field(default_factory=dict)
    tax_rate_distribution: dict[str, StrictDecimal] = Field(default_factory=dict)
    audit_code_rates: dict[str, StrictDecimal] = Field(default_factory=dict)
    signature_present_rate: StrictDecimal
    signature_format_distribution: dict[str, StrictDecimal] = Field(default_factory=dict)
    related_kind_distribution: dict[str, StrictDecimal] = Field(default_factory=dict)
    amount_stats: AmountStats | None = None
    date_stats: RelativeDateStats | None = None


class ShadowProfile(BaseModel):
    """Top-level privacy-safe shadow profile persisted as `profile.json`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = "1.0"
    k_anonymity: int = Field(default=5, ge=1)
    dp_epsilon: OptionalStrictDecimal = None
    alias_columns: bool = False
    tables: tuple[TableProfile, ...] = ()
    xml_structure: XmlStructureProfile | None = None
    findings: tuple[Finding, ...] = ()


class ShadowManifest(BaseModel):
    """Integrity manifest written to `shadow.manifest.json`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = "1.0"
    is_synthetic: Literal[True] = True
    seed: int
    profile_sha256: str
    row_counts: dict[str, int] = Field(default_factory=dict)
    files: dict[str, str] = Field(default_factory=dict)


class LeakIssue(BaseModel):
    """Redacted leak finding containing only code, location, and optional rate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    severity: Literal["ERROR", "WARN"]
    table_or_file: str
    column: str | None = None
    row_index: int | None = None
    rate: OptionalStrictDecimal = None
    detail: str = ""


class RegenCandidate(BaseModel):
    """Row/column coordinate scheduled for deterministic regeneration (no raw values)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    table_or_file: str
    row_index: int
    column: str | None = None
    reason_code: str


class LeakReport(BaseModel):
    """Canonical leak verification report written to `leak_report.json`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = "1.0"
    passed: bool
    manifest_sha256: str
    warnings: tuple[LeakIssue, ...] = ()
    failures: tuple[LeakIssue, ...] = ()
    regen_candidates: tuple[RegenCandidate, ...] = ()
    report_sha256: str = ""
