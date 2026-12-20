"""Unit tests for shadow privacy primitives, DP Laplace, k-anonymity, and pre-write scanner."""

from __future__ import annotations

import json
import pickle
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.shadow.models import ColumnProfile, ShadowProfile, TableProfile
from vn_invoice_mcp.shadow.privacy import (
    FIXED_AMOUNT_BIN_EDGES,
    ProfileLeakError,
    RealReference,
    alias_name,
    amount_bucket_label,
    apply_dp_histogram,
    apply_k_anonymity,
    classify_column,
    compute_amount_stats,
    decimal_div,
    is_allowlisted_name,
    is_real_cccd,
    is_real_mst,
    laplace_noise_decimal,
    normalize,
    round_percentile_amount,
    scan_profile_for_leaks,
    to_decimal_safe,
    write_profile_json,
)
from vn_invoice_mcp.shadow.rng import Rng


@pytest.mark.unit
def test_decimal_div_and_safe_conversion() -> None:
    assert decimal_div(Decimal("1"), Decimal("4")) == Decimal("0.25")
    assert to_decimal_safe(None) is None
    assert to_decimal_safe(True) is None
    assert to_decimal_safe(Decimal("12.5")) == Decimal("12.5")
    assert to_decimal_safe(Decimal("NaN")) is None
    assert to_decimal_safe(100) == Decimal(100)
    assert to_decimal_safe(" 42.5 ") == Decimal("42.5")
    assert to_decimal_safe("   ") is None
    assert to_decimal_safe("bad") is None
    # Simulate external real numeric via Decimal(str(...)) without naming binary real type.
    external_real = Decimal("1.5").__float__()
    assert to_decimal_safe(external_real) == Decimal("1.5")
    assert to_decimal_safe(object()) is None


@pytest.mark.unit
def test_real_reference_redacts_and_blocks_pickle() -> None:
    ref = RealReference(
        sensitive_values=frozenset({"SECRET_COMPANY"}),
        sensitive_tokens=frozenset({"secret_token"}),
        real_names_raw=("SUPER SECRET NAME",),
    )
    assert "SECRET" not in repr(ref)
    assert "SECRET" not in str(ref)
    with pytest.raises(TypeError, match="cannot be serialized"):
        pickle.dumps(ref)


@pytest.mark.unit
def test_classify_column_fail_closed_and_allowlist() -> None:
    assert classify_column("ten_cong_ty", ["Công ty A", "Công ty B"]) == ("string", True)
    assert classify_column(
        "custom_status", ["Alpha", "Beta", "Gamma"], declared_sensitive=("x",)
    ) == (
        "categorical",
        False,
    )
    assert classify_column(
        "free_text_col",
        ["Đây là một đoạn mô tả rất dài vượt quá nhiều từ khác nhau", "Thêm một đoạn dài nữa"],
    ) == ("string", True)
    assert classify_column("col_email", ["a@example.com"]) == ("string", True)
    assert classify_column("status", ["ok", "fail", "ok"]) == ("categorical", False)
    assert classify_column("stk", [1234567890, 9876543210]) == ("numeric_id", True)
    assert classify_column("amount", [100000, 200000]) == ("amount", False)
    assert classify_column("issue_date", ["2026-01-01"]) == ("date", False)
    assert classify_column("flag", [True, False]) == ("boolean", False)
    assert classify_column("empty_col", []) == ("unknown", False)
    assert classify_column(
        "empty_amt",
        [],
    ) == ("unknown", False)
    assert classify_column("empty_total", []) == ("amount", False)
    assert classify_column("empty_date", []) == ("date", False)
    assert classify_column("empty_stk", []) == ("numeric_id", True)
    assert classify_column("qty", [1, 2, 3]) == ("numeric", False)
    assert classify_column("unknown_long_int", [12345678901]) == ("numeric_id", True)
    assert classify_column("custom", ["a"], declared_sensitive=("custom",)) == ("string", True)

    assert is_allowlisted_name("Sheet1", "sheet")
    assert is_allowlisted_name("invoice_no", "column")
    assert not is_allowlisted_name("KhachHangBiMat", "column")
    assert alias_name("KhachHangBiMat", 1, "column") == "col_01"
    assert alias_name("invoice_no", 1, "column", alias_columns=True) == "col_01"
    assert alias_name("Sheet2", 2, "sheet", alias_columns=False) == "Sheet2"
    assert alias_name("BiMat", 3, "sheet", alias_columns=False) == "sheet_03"
    assert alias_name("tbl_secret", 4, "table", alias_columns=False) == "table_04"


@pytest.mark.unit
def test_k_anonymity_and_dp_histogram() -> None:
    grouped = apply_k_anonymity({"A": 10, "B": 4, "C": 1, "ZERO": 0}, k=5)
    assert grouped == {"A": 10, "__OTHER__": 5}

    with pytest.raises(ValueError):
        apply_k_anonymity({"A": 1}, k=0)
    with pytest.raises(ValueError):
        laplace_noise_decimal(Rng(1), Decimal("0"))

    noise1 = laplace_noise_decimal(Rng(10), Decimal("0.5"))
    noise2 = laplace_noise_decimal(Rng(10), Decimal("0.5"))
    assert noise1 == noise2

    noisy = apply_dp_histogram([5, 10, 0], eps_col=Decimal("1"), rng=Rng(42))
    assert len(noisy) == 3
    assert all(isinstance(x, int) and x >= 0 for x in noisy)

    # Zero-sum fallback when noise is tiny/negative or counts are all zero with huge eps.
    fallback = apply_dp_histogram([0, 0, 0], eps_col=Decimal("1000000"), rng=Rng(1))
    assert fallback == (1, 1, 1)

    stats = compute_amount_stats(
        [Decimal("100000"), Decimal("200000"), Decimal("1500000000")],
        dp_epsilon_col=Decimal("1"),
        rng=Rng(5),
    )
    assert stats.bin_edges == FIXED_AMOUNT_BIN_EDGES
    assert stats.p1 % 1000 == 0
    assert amount_bucket_label(Decimal("150000")) == "bin_05"
    assert round_percentile_amount(Decimal("1250400000")) == 1_250_000_000
    assert round_percentile_amount(Decimal("123456")) == 123_000


@pytest.mark.unit
def test_scanner_allows_fixed_bin_edges_digest_and_amount_p99() -> None:
    amount_stats = compute_amount_stats([Decimal("1250000000"), Decimal("1000000")])
    # Verify p99 on amount column is allowed even when >= 10 digits.
    profile = ShadowProfile(
        tables=(
            TableProfile(
                name="invoices",
                source_kind="csv",
                row_count=2,
                columns=(
                    ColumnProfile(
                        name="amount",
                        column_kind="amount",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                        amount_stats=amount_stats.model_copy(update={"p99": 1_250_000_000}),
                    ),
                ),
            ),
        )
    )
    payload = profile.model_dump(mode="json")
    payload["profile_sha256"] = "a" * 64
    scan_profile_for_leaks(payload)  # MUST NOT raise!


@pytest.mark.unit
def test_scanner_blocks_sensitive_int_pii_dates_and_leaves_no_file(tmp_path: Path) -> None:
    # 1) Long int in STK / numeric_id column -> FAIL
    bad_stk_profile = {
        "tables": [
            {
                "name": "payments",
                "columns": [
                    {
                        "name": "stk",
                        "column_kind": "numeric_id",
                        "is_sensitive": True,
                        "amount_stats": {"p1": 0, "p99": 1_234_567_890, "bin_edges": []},
                    }
                ],
            }
        ]
    }
    with pytest.raises(ProfileLeakError, match="PL010_LONG_INT_IN_PROFILE"):
        scan_profile_for_leaks(bad_stk_profile)

    # 2) Long int outside amount_stats -> FAIL
    with pytest.raises(ProfileLeakError, match="PL010_LONG_INT_IN_PROFILE"):
        scan_profile_for_leaks({"leak": 1_234_567_890})

    # 3) Email, phone, MST, absolute date, 12/13 digits -> FAIL
    for sample, expected_rule in (
        ("a@example.com", "PL001_EMAIL_IN_PROFILE"),
        ("0912345678", "PL002_PHONE_IN_PROFILE"),
        ("0101234567-001", "PL003_TAX_ID_BRANCH_IN_PROFILE"),
        ("1234567890123", "PL004_DIGITS13_IN_PROFILE"),
        ("001099012345", "PL005_DIGITS12_IN_PROFILE"),
        ("2026-07-15", "PL007_ABSOLUTE_DATE_IN_PROFILE"),
    ):
        with pytest.raises(ProfileLeakError, match=expected_rule):
            scan_profile_for_leaks({"note": sample})

    # 4) Raw sensitive value: <8 exact match only, >=8 substring match
    ref = RealReference(sensitive_values=frozenset({"ABC123", "VINHOMES CORP"}))
    scan_profile_for_leaks({"note": "prefix ABC123 suffix"}, real=ref)
    with pytest.raises(ProfileLeakError, match="PL008_SENSITIVE_EXACT_MATCH"):
        scan_profile_for_leaks({"note": "ABC123"}, real=ref)
    with pytest.raises(ProfileLeakError, match="PL009_SENSITIVE_SUBSTRING_MATCH"):
        scan_profile_for_leaks({"note": "paid to vinhomes corp yesterday"}, real=ref)

    # 5) write_profile_json must leave NO file on leak detection
    out = tmp_path / "profile.json"
    bad_model = ShadowProfile(
        tables=(
            TableProfile(
                name="2026-07-15",
                source_kind="csv",
                row_count=0,
            ),
        )
    )
    with pytest.raises(ProfileLeakError):
        write_profile_json(bad_model, out, real=ref)
    assert not out.exists()

    # 6) Valid profile writes clean UTF-8 NFC JSON
    ok_model = ShadowProfile(
        tables=(TableProfile(name="invoices", source_kind="csv", row_count=0),)
    )
    write_profile_json(ok_model, out, real=ref)
    assert out.exists()
    parsed = json.loads(out.read_text(encoding="utf-8"))
    assert parsed["schema_version"] == "1.0"


@pytest.mark.unit
def test_real_mst_and_cccd_helpers() -> None:
    assert is_real_cccd("001099012345")
    assert not is_real_cccd("099099012345")
    assert not is_real_mst("9910010006")
    assert normalize("  Đà   Nẵng ") == "đà nẵng"
