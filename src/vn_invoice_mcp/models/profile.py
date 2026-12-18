"""Frozen Pydantic v2 models for configurable Excel/CSV column mapping profiles (§7.2)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vn_invoice_mcp.models.recon import SourceRole

_DEFAULT_DATE_FORMATS: tuple[str, ...] = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%Y-%m-%d",
    "%d/%m/%y",
    "%Y/%m/%d",
)


class ColumnType(StrEnum):
    """Logical column value types supported by Excel/CSV profile extraction."""

    STR = "str"
    MONEY = "money"
    INT = "int"
    DATE = "date"


class ColumnSpec(BaseModel):
    """Mapping specification for a single logical field inside a spreadsheet profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    synonyms: tuple[str, ...] = Field(min_length=1)
    required: bool = False
    type: ColumnType = ColumnType.STR


class HeaderDetectConfig(BaseModel):
    """Settings for automatic header row discovery."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scan_rows: int = Field(default=30, ge=1, le=500)
    min_match: int = Field(default=3, ge=1)


class RowRulesConfig(BaseModel):
    """Rules controlling total-marker invoice blocks, blank rows, and merged cells."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_row_markers: tuple[str, ...] = ("tổng cộng", "tong cong", "total")
    skip_blank_rows: bool = True
    group_by: Literal["invoice_block", "none", "column"] = "invoice_block"
    group_column: str | None = None
    fill_merged_group_columns_only: bool = True
    merged_fill_columns: tuple[str, ...] = ()
    header_row: int | None = Field(default=None, ge=1)


class SourceProfile(BaseModel):
    """Declarative YAML profile mapping arbitrary Excel/CSV layouts to `Row` records."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    role: SourceRole = SourceRole.GENERIC
    sheet: str | int = "auto"
    header_detect: HeaderDetectConfig = Field(default_factory=HeaderDetectConfig)
    columns: dict[str, ColumnSpec] = Field(min_length=1)
    row_rules: RowRulesConfig = Field(default_factory=RowRulesConfig)
    date_formats: tuple[str, ...] = _DEFAULT_DATE_FORMATS
    day_first: bool = True
    strict_date_format: bool = False
    number_locale: Literal["vi", "en", "xml"] = "vi"
    currency: str = "VND"

    @model_validator(mode="after")
    def _validate_group_column(self) -> SourceProfile:
        if self.row_rules.group_by == "column" and not self.row_rules.group_column:
            raise ValueError("row_rules.group_column is required when group_by='column'")
        return self
