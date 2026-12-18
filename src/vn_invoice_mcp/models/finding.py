"""Structured, immutable Finding model for parser, source, audit, and recon diagnostics."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Severity(StrEnum):
    """Diagnostic severity levels across parsing, auditing, and source loading."""

    ERROR = "ERROR"
    WARN = "WARN"
    INFO = "INFO"


class Finding(BaseModel):
    """Immutable business/data diagnostic record carrying bilingual messages and evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    severity: Severity
    message_vi: str
    message_en: str
    evidence: dict[str, str] = Field(default_factory=dict)
    fix_hint_vi: str = ""
    fix_hint_en: str = ""
    source_ref: str = ""
