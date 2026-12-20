"""Unit tests for frozen Pydantic models and bilingual error registry."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from vn_invoice_mcp.core.errors import (
    MESSAGE_REGISTRY,
    ConfigurationError,
    build_finding,
    format_message,
    get_message_spec,
)
from vn_invoice_mcp.models import (
    AuditToleranceConfig,
    ColumnSpec,
    ColumnType,
    Invoice,
    LineItem,
    LineNature,
    Party,
    ReasonCode,
    ReconConfig,
    ReconWeightsWithKey,
    ReconWeightsWithoutKey,
    Severity,
    SourceProfile,
    SourceRole,
    TaxCategory,
)


@pytest.mark.unit
def test_invoice_immutability_json_roundtrip_and_identity_keys() -> None:
    """Invoice and child models are frozen, reject floats/bools, and preserve raw SHDon."""
    inv = Invoice(
        file="sample.xml",
        template_code="1",
        series="C26TAA",
        number="0000123",
        issue_date=date(2026, 8, 27),
        currency="VND",
        fx_rate=Decimal("1"),
        seller=Party(name="Công ty TNHH Mẫu", tax_code="9901234569"),
        buyer=Party(name="Nguyễn Văn A", tax_code="001095000123"),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                description="Vé máy bay HAN-SGN",
                quantity=Decimal("2"),
                unit_price=Decimal("1500000"),
                amount=Decimal("3000000"),
                tax_rate_raw="8%",
                tax_rate=Decimal("8"),
                tax_category=TaxCategory.RATE,
                source_path="/HDon/DLHDon/NDHDon/DSHHDVu/HHDVu[1]",
            ),
        ),
        total_before_tax=Decimal("3000000"),
        total_tax=Decimal("240000"),
        total_payable=Decimal("3240000"),
        total_payable_words="Ba triệu hai trăm bốn mươi nghìn đồng",
    )

    assert inv.identity_key == ("9901234569", "1", "C26TAA", "0000123")
    assert inv.normalized_identity_key == ("9901234569", "1", "C26TAA", "123")
    assert inv.number == "0000123"

    with pytest.raises(ValidationError):
        inv.number = "999"  # type: ignore[misc]

    json_payload = inv.model_dump_json()
    restored = Invoice.model_validate_json(json_payload)
    assert restored == inv


@pytest.mark.unit
@pytest.mark.parametrize("bad_val", [1.5, True])
def test_models_reject_float_and_bool_for_decimal_fields(bad_val: object) -> None:
    """Decimal fields in models reject Python float and bool."""
    with pytest.raises(ValidationError):
        LineItem(quantity=bad_val)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AuditToleranceConfig(line_amount_vnd=bad_val)  # type: ignore[arg-type]


@pytest.mark.unit
def test_d010_default_tolerances_and_weight_validation() -> None:
    """D010 tolerance defaults and weight sum=1 invariants hold."""
    audit_tol = AuditToleranceConfig()
    assert audit_tol.line_amount_vnd == Decimal("1")
    assert audit_tol.total_payable_vnd == Decimal("5")
    assert audit_tol.strict_mode is False

    recon_cfg = ReconConfig()
    assert recon_cfg.tol_green_vnd == Decimal("0")
    assert recon_cfg.tol_yellow_vnd == Decimal("5000")
    assert recon_cfg.date_tol_green_days == 0
    assert recon_cfg.date_tol_days == 3

    with pytest.raises(ValidationError):
        ReconWeightsWithKey(
            key=Decimal("0.60"),
            amount=Decimal("0.30"),
            date=Decimal("0.10"),
            name=Decimal("0.10"),
        )
    with pytest.raises(ValidationError):
        ReconWeightsWithoutKey(
            name=Decimal("0.50"),
            amount=Decimal("0.35"),
            date=Decimal("0.20"),
            key_fuzzy=Decimal("0.05"),
        )
    with pytest.raises(ValidationError):
        ReconConfig(tol_green_vnd=Decimal("6000"), tol_yellow_vnd=Decimal("5000"))
    with pytest.raises(ValidationError):
        AuditToleranceConfig(line_amount_vnd=Decimal("-1"))


@pytest.mark.unit
def test_source_profile_model() -> None:
    """SourceProfile validates YAML-like profile definitions."""
    profile = SourceProfile(
        name="monthly_sheet_v3",
        role=SourceRole.MONTHLY_SHEET,
        columns={
            "booking_code": ColumnSpec(synonyms=("mã đặt chỗ", "pnr"), required=True),
            "amount": ColumnSpec(
                synonyms=("giá vé", "thành tiền"), required=True, type=ColumnType.MONEY
            ),
        },
    )
    assert profile.number_locale == "vi"
    assert profile.day_first is True


@pytest.mark.unit
def test_message_registry_completeness_and_bilingual_findings() -> None:
    """All P001-P010, S001-S004, A001-A020, and R-* codes exist with vi & en text."""
    expected_codes: list[str] = [
        "P001_XML_SYNTAX_ERROR",
        "P002_XML_SECURITY_BLOCKED",
        "P003_ROOT_NOT_FOUND",
        "P004_REQUIRED_FIELD_MISSING",
        "P005_AMBIGUOUS_NUMBER",
        "P006_INVALID_DATE",
        "P007_ENCODING_GUESSED",
        "P008_ZIP_SECURITY_BLOCKED",
        "P009_FILE_READ_ERROR",
        "P010_AMBIGUOUS_DATE",
        "L001_SKIPPED_NON_XML",
        "C001_CRYPTO_EXTRA_MISSING",
        "C002_SIGNATURE_CRYPTO_FAILED",
        "C003_SIGNATURE_CRYPTO_OK",
        "S001_UNCALCULATED_FORMULA",
        "S002_HEADER_NOT_FOUND",
        "S003_MISSING_REQUIRED_COLUMN",
        "S004_MISSING_DATA_EXPLICIT",
        "S005_EXCEL_FORMULA_ERROR",
        "S006_NUMERIC_ID_COERCED",
        "S007_UNSUPPORTED_FORMAT",
        "S008_BLOCK_TOTAL_MISMATCH",
        *[f"A{idx:03d}" for idx in range(1, 21)],
        *[rc.value for rc in ReasonCode],
        "RV01_REVIEW_HASH_MISMATCH",
        "RV02_REVIEW_INVALID_DECISION",
        "RV03_REVIEW_INVALID_MATCH_ID",
        "RV04_REVIEW_MANUAL_FIX_REJECTED",
        "RV05_REVIEW_FILE_INVALID",
    ]
    for code in expected_codes:
        spec = get_message_spec(code)
        assert spec.vi.strip()
        assert spec.en.strip()
        assert format_message(code, "vi") == spec.vi
        assert format_message(code, "en") == spec.en

    assert len(MESSAGE_REGISTRY) == len(expected_codes)

    finding = build_finding(
        "A001",
        severity=Severity.ERROR,
        evidence={"xpath": "/HDon/DLHDon/NDHDon/DSHHDVu/HHDVu[1]"},
        source_ref="inv.xml",
    )
    assert finding.code == "A001"
    assert finding.evidence["xpath"].endswith("HHDVu[1]")

    with pytest.raises(ConfigurationError):
        get_message_spec("UNKNOWN_CODE")
