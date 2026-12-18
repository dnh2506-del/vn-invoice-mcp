"""Unit tests for `vn_invoice_mcp.core.text`."""

from __future__ import annotations

import unicodedata

import pytest

from vn_invoice_mcp.core.text import (
    fold_diacritics,
    norm_code,
    norm_code_fuzzy,
    normalize_text,
    normalize_unicode,
    split_company_name,
    strip_invisible,
)


@pytest.mark.unit
def test_strip_invisible_and_normalize_unicode() -> None:
    """Invisible chars are removed and exotic spaces become ASCII spaces in NFC."""
    raw = "\ufeffCông\u200b ty\u00a0TNHH\u00ad Đạt\u202fThành"
    assert strip_invisible(raw) == "Công ty TNHH Đạt Thành"
    decomposed = unicodedata.normalize("NFD", "Đà Nẵng")
    assert normalize_unicode(decomposed) == unicodedata.normalize("NFC", "Đà Nẵng")


@pytest.mark.unit
def test_fold_diacritics_handles_vietnamese_d_stroke() -> None:
    """fold_diacritics strips all combining marks and maps đ/Đ -> d/D idempotently."""
    text = "Công ty Cổ phần Đầu tư Đường sắt Đông Dương"
    folded = fold_diacritics(text)
    assert folded == "Cong ty Co phan Dau tu Duong sat Dong Duong"
    assert fold_diacritics(folded) == folded
    assert fold_diacritics("đĐ") == "dD"


@pytest.mark.unit
def test_normalize_text() -> None:
    """normalize_text folds diacritics, lowercases, and strips punctuation."""
    assert normalize_text("  C.ty TNHH   Hoàn-Mỹ! ") == "c ty tnhh hoan my"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_name", "expected_core", "expected_form"),
    [
        ("Công ty TNHH Du lịch Hoàn Mỹ", "du lich hoan my", "TNHH"),
        ("Cty Trách nhiệm hữu hạn Một thành viên Sao Mai", "sao mai", "TNHH_MTV"),
        ("Công ty CP Hàng không Tre Việt", "hang khong tre viet", "CP"),
        ("Vietjet Air JSC", "vietjet air", "CP"),
        ("ABC Travel Co., Ltd.", "abc travel", "TNHH"),
        ("Doanh nghiệp tư nhân Minh Anh", "minh anh", "DNTN"),
        ("Hợp tác xã Vận tải Miền Đông", "van tai mien dong", "HTX"),
        ("Hộ kinh doanh Nguyễn Văn An", "nguyen van an", "HKD"),
        ("Chi nhánh Công ty ABC tại Hà Nội", "abc tai ha noi", "CN"),
        ("Văn phòng đại diện XYZ", "xyz", "VPDD"),
        ("Global Travel Corp", "global travel", "CORP"),
        ("Công ty Ánh Dương", "anh duong", None),
        ("   ", "", None),
    ],
)
def test_split_company_name(
    raw_name: str,
    expected_core: str,
    expected_form: str | None,
) -> None:
    """split_company_name separates core name from canonical legal form."""
    parts = split_company_name(raw_name)
    assert parts.raw == raw_name
    assert parts.core_name == expected_core
    assert parts.legal_form == expected_form


@pytest.mark.unit
def test_norm_code_and_fuzzy() -> None:
    """norm_code strips separators; norm_code_fuzzy only maps O/0 and I/1."""
    assert norm_code(" 738-1234.567/890 ") == "7381234567890"
    assert norm_code("ab-o1i") == "ABO1I"
    assert norm_code_fuzzy("ab-o1i") == "AB011"
