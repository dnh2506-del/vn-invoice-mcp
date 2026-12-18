"""Unit tests for `vn_invoice_mcp.core.ids` (10/13-digit MST, 12-digit CCCD, SHDon)."""

from __future__ import annotations

import pytest

from vn_invoice_mcp.core.ids import (
    TaxIdKind,
    compute_mst_check_digit,
    make_synthetic_mst,
    normalize_invoice_number,
    normalize_tax_code,
    tax_code_root,
    validate_tax_id,
)


@pytest.mark.unit
def test_validate_10_digit_enterprise_mst() -> None:
    """10-digit MST validates mod-11 weights and rejects sum%11 == 10 or wrong check digit."""
    # Check digit computation for 030123456: sum=250, 250%11=8 => d10 = 2
    assert compute_mst_check_digit("030123456") == 2
    res = validate_tax_id("0301234562")
    assert res.valid is True
    assert res.kind == TaxIdKind.ENTERPRISE_10
    assert res.root == "0301234562"
    assert res.is_synthetic is False

    bad = validate_tax_id("0301234569")
    assert bad.valid is False
    assert bad.kind == TaxIdKind.ENTERPRISE_10

    # Find a 9-digit prefix whose weighted sum % 11 == 10:
    # 000000010 -> 1*5 = 5; 000000020 -> 2*5 = 10 -> 10 % 11 == 10 (invalid)
    assert compute_mst_check_digit("000000020") is None
    assert validate_tax_id("0000000200").valid is False


@pytest.mark.unit
def test_validate_13_digit_branch_mst() -> None:
    """13-digit branch MST requires valid 10-digit root and suffix in 001..999."""
    res = validate_tax_id("0301234562-001")
    assert res.valid is True
    assert res.kind == TaxIdKind.BRANCH_13
    assert res.normalized == "0301234562-001"
    assert res.root == "0301234562"

    contiguous = validate_tax_id("0301234562002")
    assert contiguous.valid is True
    assert contiguous.normalized == "0301234562-002"
    assert tax_code_root("0301234562002") == "0301234562"

    bad_branch = validate_tax_id("0301234562-000")
    assert bad_branch.valid is False
    assert bad_branch.kind == TaxIdKind.BRANCH_13

    malformed = validate_tax_id("0301234562-01")
    assert malformed.valid is False
    assert malformed.kind == TaxIdKind.INVALID


@pytest.mark.unit
def test_validate_12_digit_personal_cccd() -> None:
    """12-digit CCCD validates province 001..096 without applying MST mod-11."""
    ha_noi = validate_tax_id("001095000123")
    assert ha_noi.valid is True
    assert ha_noi.kind == TaxIdKind.PERSONAL_CCCD_12
    assert ha_noi.root == "001095000123"

    ca_mau = validate_tax_id("096199000999")
    assert ca_mau.valid is True
    assert ca_mau.kind == TaxIdKind.PERSONAL_CCCD_12

    invalid_prov_zero = validate_tax_id("000095000123")
    assert invalid_prov_zero.valid is False
    assert invalid_prov_zero.kind == TaxIdKind.PERSONAL_CCCD_12

    invalid_prov_high = validate_tax_id("097095000123")
    assert invalid_prov_high.valid is False
    assert invalid_prov_high.kind == TaxIdKind.PERSONAL_CCCD_12


@pytest.mark.unit
def test_validate_tax_id_invalid_inputs() -> None:
    """Empty or wrong-length identifiers return INVALID validation record."""
    assert validate_tax_id("").valid is False
    assert validate_tax_id("12345").kind == TaxIdKind.INVALID
    assert normalize_tax_code(" 9901 2345 69 ") == "9901234569"


@pytest.mark.unit
def test_make_synthetic_mst_and_invoice_number_norm() -> None:
    """Synthetic MSTs always start with 99 and pass mod-11 validation."""
    mst10 = make_synthetic_mst("0000001")
    res10 = validate_tax_id(mst10)
    assert res10.valid is True
    assert res10.is_synthetic is True
    assert mst10.startswith("99")

    mst13 = make_synthetic_mst("1234567", branch="003")
    res13 = validate_tax_id(mst13)
    assert res13.valid is True
    assert res13.is_synthetic is True
    assert res13.kind == TaxIdKind.BRANCH_13

    with pytest.raises(ValueError):
        make_synthetic_mst("123", prefix="99", branch="000")
    with pytest.raises(ValueError):
        make_synthetic_mst("123", prefix="999999999")

    assert normalize_invoice_number("0000123") == "123"
    assert normalize_invoice_number("0000") == "0"
    assert normalize_invoice_number(None) == ""
    assert normalize_invoice_number("   ") == ""
