"""Unit tests for deterministic Vietnamese bank narration parser (`bank/memo_parser.py`)."""

from __future__ import annotations

import pytest

from vn_invoice_mcp.bank import parse_bank_memo


@pytest.mark.unit
def test_parse_memo_empty_and_multi_invoice_lists() -> None:
    """Empty input returns empty clues; multi-invoice lists preserve leading zeros & dedupe."""
    empty = parse_bank_memo("   ")
    assert empty.normalized == ""
    assert empty.invoice_numbers == ()
    assert empty.is_bank_fee is False

    multi = parse_bank_memo(
        "TT HD 000123 000124, 000123 va 000125 ngay 15/03/2026 MST 9901234569-001 FT2607400099"
    )
    assert multi.invoice_numbers == ("000123", "000124", "000125")
    assert multi.tax_codes == ("9901234569-001",)
    assert multi.tx_refs == ("FT2607400099",)
    assert multi.is_bank_fee is False


@pytest.mark.unit
def test_parse_memo_compact_series_and_diacritics() -> None:
    """Handles compact HD/INV forms, series extraction, `đ/Đ` folding, and NFC input."""
    r1 = parse_bank_memo(
        "Thanh toán đơn hàng HD001234 ký hiệu 1C26TAA Công ty TNHH Sao Mai MST: 9901234569"
    )
    assert "001234" in r1.invoice_numbers
    assert r1.invoice_series == ("1C26TAA",)
    assert r1.tax_codes == ("9901234569",)
    assert r1.counterparty_hint == "CONG TY TNHH SAO MAI"

    r2 = parse_bank_memo("Payment for INV-2026-001 MBVCB.8899112233.4455")
    assert "INV-2026-001" in r2.invoice_numbers
    assert r2.tx_refs == ("MBVCB.8899112233.4455",)

    r3 = parse_bank_memo("Hóa đơn số 0000789 ngày 01/04/2026")
    assert r3.invoice_numbers == ("0000789",)

    r4 = parse_bank_memo("SO HD 456 7C25XAA 000789 TRACE98765432")
    assert r4.invoice_numbers == ("456", "000789")
    assert r4.invoice_series == ("7C25XAA",)
    assert r4.tx_refs == ("TRACE98765432",)

    # Mixed text + year-prefix inside labeled list
    r5 = parse_bank_memo("TT HD 2026-0042 FT2600112233")
    assert "INV-2026-0042" in r5.invoice_numbers
    assert r5.tx_refs == ("FT2600112233",)


@pytest.mark.unit
def test_parse_memo_mst_strictly_context_gated_and_long_numbers_ignored() -> None:
    """Bare 10-digit numbers without MST keyword are NOT extracted as MST or invoice_no."""
    bare = parse_bank_memo("Chuyen tien don 1234567890 ngay 10/03/2026")
    assert bare.tax_codes == ()
    assert bare.invoice_numbers == ()

    with_kw = parse_bank_memo("TT HD 00012 9901234567890 MA SO THUE 9901234569")
    assert with_kw.tax_codes == ("9901234569",)
    assert with_kw.invoice_numbers == ("00012",)

    # Stop token after invoice number and non-numeric prose after invoice number
    stop_case = parse_bank_memo("TT HD 000011 ABCXYZ 999")
    assert stop_case.invoice_numbers == ("000011",)

    stop_ref = parse_bank_memo("TT HD 000022,, 000033 FT260099999")
    assert stop_ref.invoice_numbers == ("000022", "000033")

    # Skip empty/trailing separator token + long digits before any invoice collected
    long_first = parse_bank_memo("TT HD 990012345678 000044")
    assert long_first.invoice_numbers == ("000044",)

    # Explicit non-numeric word before any invoice stops only once collected
    colon_empty = parse_bank_memo("HD : 000055")
    assert colon_empty.invoice_numbers == ("000055",)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("memo", "expected_reason"),
    [
        ("PHÍ CHUYỂN TIỀN LIÊN NGÂN HÀNG", "phi_chuyen_tien"),
        ("Thu phí giao dịch tháng 03/2026", "phi_giao_dich"),
        ("VAT PHI chuyen khoan MBVCB123456", "vat_phi"),
        ("Monthly Service Fee", "service_fee"),
        ("PHI QUAN LY TAI KHOAN", "phi_quan_ly"),
        ("SMS Fee 03/2026", "sms_fee"),
    ],
)
def test_parse_memo_bank_fee_detection(memo: str, expected_reason: str) -> None:
    """Identifies Vietnamese and English bank fee lines deterministically."""
    parsed = parse_bank_memo(memo)
    assert parsed.is_bank_fee is True
    assert parsed.fee_reason == expected_reason
