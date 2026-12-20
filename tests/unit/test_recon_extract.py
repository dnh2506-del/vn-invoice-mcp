"""Unit tests for recon/extract.py domain key extraction and anti-noise rules."""

from __future__ import annotations

from decimal import Decimal

import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import Invoice, LineItem, LineNature, Party
from vn_invoice_mcp.recon.extract import (
    extract_airline_codes,
    extract_from_invoice,
    extract_from_row_data,
    extract_from_text,
    extract_itineraries,
    extract_pnrs,
    extract_ticket_numbers,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "expected_pnr"),
    [
        ("PNR: ABC123", "ABC123"),
        ("Mã đặt chỗ: XYZ789", "XYZ789"),
        ("Booking Code: QHP12A", "QHP12A"),
        ("Booking=VUP45B", "VUP45B"),
        ("Code: KLM89C", "KLM89C"),
        ("Ref: 12AB34", "12AB34"),
        ("Record Locator: Z9X8C7", "Z9X8C7"),
    ],
)
def test_extract_pnr_with_explicit_context(text: str, expected_pnr: str) -> None:
    """PNR is extracted accurately when preceded by an explicit contextual label."""
    res = extract_pnrs(text, source_field="THHDVu")
    assert len(res) == 1
    assert res[0].value == expected_pnr
    assert res[0].source_field == "THHDVu"
    assert isinstance(res[0].confidence, Decimal)
    assert Decimal("0.85") <= res[0].confidence <= Decimal("1")


@pytest.mark.unit
def test_extract_pnr_rejects_unlabelled_and_false_word_boundaries() -> None:
    """6-char tokens without PNR context, or after refund/barcode/encode, are rejected."""
    noisy_texts = [
        "Thanh toán dịch vụ AB12CD ngày 15/07/2026",
        "refund ABC123 cho khách hàng",
        "barcode XYZ789 in trên phiếu",
        "encode UTF800 dữ liệu nội bộ",
        "Hóa đơn số 123456 ngày 01/08/2026",
        "Booking ticket online",
    ]
    for text in noisy_texts:
        assert extract_pnrs(text, source_field="note") == (), f"Unexpected PNR in: {text}"


@pytest.mark.unit
def test_extract_pnr_mapped_column() -> None:
    """Mapped PNR column accepts bare 6-char codes and labelled strings."""
    bare = extract_pnrs("ab12cd", source_field="booking_code", from_mapped_column=True)
    assert bare[0].value == "AB12CD"
    assert bare[0].confidence == Decimal("1.00")

    digits_only = extract_pnrs("123456", source_field="booking_code", from_mapped_column=True)
    assert digits_only[0].value == "123456"
    assert digits_only[0].confidence == Decimal("0.95")

    labelled = extract_pnrs("PNR: QWE987", source_field="booking_code", from_mapped_column=True)
    assert labelled[0].value == "QWE987"

    assert extract_pnrs("TOOLONG1", source_field="booking_code", from_mapped_column=True) == ()


@pytest.mark.unit
def test_extract_ticket_numbers_and_reject_branch_mst() -> None:
    """13-digit ticket numbers normalize cleanly; 10-3 branch MSTs are never tickets."""
    t1 = extract_ticket_numbers("Số vé: 738-9900000001", source_field="THHDVu")
    assert len(t1) == 1
    assert t1[0].value == "7389900000001"
    assert t1[0].confidence == Decimal("0.98")

    t2 = extract_ticket_numbers("Ve 978 1234 567890", source_field="note")
    assert len(t2) == 1
    assert t2[0].value == "9781234567890"

    t3 = extract_ticket_numbers("7389900000002", source_field="note")
    assert t3[0].value == "7389900000002"
    assert t3[0].confidence == Decimal("0.90")

    t4 = extract_ticket_numbers("738-9900000003", source_field="ticket_no", from_mapped_column=True)
    assert t4[0].value == "7389900000003"
    assert t4[0].confidence == Decimal("1.00")

    branch_mst = make_synthetic_mst("1234", branch="001")
    assert extract_ticket_numbers(f"MST: {branch_mst}", source_field="THHDVu") == ()
    assert extract_ticket_numbers(branch_mst, source_field="THHDVu") == ()
    assert extract_ticket_numbers("STK: 1234567890123", source_field="note") == ()
    assert extract_ticket_numbers("MST 9901234569001", source_field="note") == ()


@pytest.mark.unit
def test_extract_itineraries_iata_validation_and_anti_noise() -> None:
    """Itineraries normalize to AAA-BBB and reject department codes & accented Vietnamese."""
    assert extract_itineraries("HAN-SGN", source_field="desc")[0].value == "HAN-SGN"
    assert extract_itineraries("HAN/SGN", source_field="desc")[0].value == "HAN-SGN"
    assert extract_itineraries("Vé bay HAN SGN khứ hồi", source_field="desc")[0].value == "HAN-SGN"
    assert extract_itineraries("HANSGN", source_field="desc")[0].value == "HAN-SGN"
    assert extract_itineraries("HAN-SGN-HAN", source_field="desc")[0].value == "HAN-SGN-HAN"
    assert extract_itineraries("Hành trình: han-dad", source_field="desc")[0].value == "HAN-DAD"
    assert (
        extract_itineraries("han sgn", source_field="itinerary", from_mapped_column=True)[0].value
        == "HAN-SGN"
    )

    # Anti-noise: department codes, same-leg pairs, accented Vietnamese, PNR collision
    assert extract_itineraries("PKD-KTD", source_field="desc") == ()
    assert extract_itineraries("ACC/FIN", source_field="desc") == ()
    assert extract_itineraries("HRD OPS", source_field="desc") == ()
    assert extract_itineraries("MỤC CẦN THANH TOÁN", source_field="desc") == ()
    assert extract_itineraries("HAN-HAN", source_field="desc") == ()
    assert extract_itineraries("PNR: HANSGN", source_field="desc") == ()


@pytest.mark.unit
def test_extract_airline_codes_and_negative_currency() -> None:
    """Airlines are extracted from labels, flight numbers, names, and ticket prefixes only."""
    a_col = extract_airline_codes("vj", source_field="airline", from_mapped_column=True)
    assert a_col[0].value == "VJ"
    assert a_col[0].confidence == Decimal("1.00")

    a_flt = extract_airline_codes("Vé chuyến VN215 HAN-SGN", source_field="desc")
    assert a_flt[0].value == "VN"

    a_lbl = extract_airline_codes("Hãng bay: QH", source_field="desc")
    assert a_lbl[0].value == "QH"

    a_name = extract_airline_codes("Dịch vụ Vietravel Airlines", source_field="desc")
    assert a_name[0].value == "VU"

    tickets = extract_ticket_numbers("926-1234567890", source_field="desc")
    a_tkt = extract_airline_codes("", source_field="desc", tickets=tickets)
    assert a_tkt[0].value == "QH"
    assert a_tkt[0].source_field.endswith(":ticket_prefix")

    # Never confuse VND or VNPT with airline VN
    assert extract_airline_codes("Tổng tiền 2.500.000 VND qua VNPT", source_field="desc") == ()


@pytest.mark.unit
def test_extract_from_invoice_and_row_data() -> None:
    """Invoice line descriptions and row free-text fields produce immutable ExtractedBundle."""
    inv = Invoice(
        file="flight.xml",
        seller=Party(name="Đại lý Alpha", tax_code=make_synthetic_mst("1001")),
        lines=(
            LineItem(
                line_no=1,
                nature=LineNature.NORMAL,
                description="Vé máy bay VN215 HAN/SGN PNR: ABC123 Số vé 738-9900000001",
                amount=Decimal("2500000"),
                source_path="/HDon/DLHDon/NDHDon/DSHHDVu/HHDVu[1]",
            ),
        ),
        extra={"BookingNote": "Mã đặt chỗ: XYZ789"},
    )
    bundle = extract_from_invoice(inv)
    assert {k.value for k in bundle.pnrs} == {"ABC123", "XYZ789"}
    assert bundle.tickets[0].value == "7389900000001"
    assert bundle.itineraries[0].value == "HAN-SGN"
    assert bundle.airlines[0].value == "VN"
    assert bundle.tickets[0].source_field.endswith("HHDVu[1]/THHDVu")

    row_bundle = extract_from_row_data(
        {"note": "Đổi vé BL120 HAN-DAD Booking: QWE456"},
        {"ticket_no": "978-9900000099"},
    )
    assert row_bundle.pnrs[0].value == "QWE456"
    assert row_bundle.tickets[0].value == "9789900000099"
    assert row_bundle.itineraries[0].value == "HAN-DAD"
    assert {k.value for k in row_bundle.airlines} == {"BL", "VJ"}

    empty = extract_from_text("   ", source_field="note")
    assert empty.pnrs == ()
    assert empty.tickets == ()


@pytest.mark.unit
def test_extract_branch_coverage_mapped_airline_and_edge_cases() -> None:
    """Cover mapped airline full-name/IATA-2char, empty inputs, and rare ticket/itinerary paths."""
    # Mapped airline full name -> VN (0.95)
    a_fullname = extract_airline_codes(
        "Vietnam Airlines", source_field="airline", from_mapped_column=True
    )
    assert len(a_fullname) == 1
    assert a_fullname[0].value == "VN"
    assert a_fullname[0].confidence == Decimal("0.95")

    # Mapped airline unknown valid 2-char alphanumeric IATA -> 0.85
    a_twochar = extract_airline_codes("ZZ", source_field="airline", from_mapped_column=True)
    assert len(a_twochar) == 1
    assert a_twochar[0].value == "ZZ"
    assert a_twochar[0].confidence == Decimal("0.85")

    # Mapped airline non-matching long text -> ()
    assert (
        extract_airline_codes("Unknown Carrier", source_field="airline", from_mapped_column=True)
        == ()
    )

    # Empty / whitespace inputs
    assert extract_pnrs("   ", source_field="note") == ()
    assert extract_ticket_numbers("   ", source_field="note") == ()
    assert extract_itineraries("   ", source_field="note") == ()

    # Medium PNR label with blacklisted word
    assert extract_pnrs("Ref: TICKET", source_field="note") == ()

    # Ticket mapped column fallback to free-text extraction
    t_fb = extract_ticket_numbers(
        "So ve 738-9900000004", source_field="ticket_no", from_mapped_column=True
    )
    assert len(t_fb) == 1
    assert t_fb[0].value == "7389900000004"

    # Labelled 13-digit ticket (0.98) and unknown-prefix 13-digit ticket (0.80)
    t_lbl13 = extract_ticket_numbers("Số vé: 7389900000005", source_field="note")
    assert t_lbl13[0].value == "7389900000005"
    assert t_lbl13[0].confidence == Decimal("0.98")

    t_unk13 = extract_ticket_numbers("1112223334445", source_field="note")
    assert t_unk13[0].value == "1112223334445"
    assert t_unk13[0].confidence == Decimal("0.80")

    # Overlapping 3-4-6 and 3-10 patterns (already consumed span skipped cleanly)
    t_sep = extract_ticket_numbers("978-1234-567890", source_field="note")
    assert len(t_sep) == 1
    assert t_sep[0].value == "9781234567890"

    # Itinerary: labelled invalid legs, non-VN space/concat without aviation context
    assert extract_itineraries("Hành trình: xxx-yyy", source_field="desc") == ()
    assert extract_itineraries("JFK LAX", source_field="desc") == ()
    assert extract_itineraries("JFKLAX", source_field="desc") == ()

    # Lowercase flight number with explicit label
    a_flt_lbl = extract_airline_codes("Chuyến bay: vn215", source_field="desc")
    assert len(a_flt_lbl) == 1
    assert a_flt_lbl[0].value == "VN"
    assert a_flt_lbl[0].confidence == Decimal("0.95")

    # Ticket prefix not mapped to any airline
    a_unk_tkt = extract_airline_codes("", source_field="desc", tickets=t_unk13)
    assert a_unk_tkt == ()

    # Duplicate value tie-breaking in dedupe preserves higher confidence / lexicographic source
    bundle = extract_from_row_data(
        {"description": "PNR: ABC123", "note": "PNR: ABC123"},
        {"ticket_no": "9991112223334"},
    )
    assert len(bundle.pnrs) == 1
    assert bundle.pnrs[0].source_field == "description"
