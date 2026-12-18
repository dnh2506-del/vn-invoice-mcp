# ruff: noqa: E501
"""Generate deterministic synthetic Excel/CSV fixtures for M4 across all 4 roles + edge cases.

Usage: ``.venv\\Scripts\\python.exe scripts\\gen_m4_fixtures.py``

All MSTs are synthetic ``99...`` values from ``make_synthetic_mst()``. No real PII is used.
Workbook metadata timestamps and ZIP member timestamps are pinned for byte-level determinism.
"""

from __future__ import annotations

import datetime as dt
import io
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import openpyxl
from openpyxl.styles import Font

from vn_invoice_mcp.core.ids import make_synthetic_mst

OUT_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "synthetic" / "excel"
_FIXED_DT = dt.datetime(2026, 1, 1, 0, 0, 0)
_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)
_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_VI_TONE_MARKS = frozenset({"\u0300", "\u0301", "\u0303", "\u0309", "\u0323"})


def _encode_cp1258(text: str) -> bytes:
    """Encode NFC Vietnamese text into valid Windows-1258 (base vowel NFC + combining tone)."""
    parts: list[str] = []
    for ch in text:
        nfd = unicodedata.normalize("NFD", ch)
        base = "".join(c for c in nfd if c not in _VI_TONE_MARKS)
        tone = "".join(c for c in nfd if c in _VI_TONE_MARKS)
        parts.append(unicodedata.normalize("NFC", base) + tone)
    return "".join(parts).encode("cp1258")


def _save_deterministic_xlsx(
    wb: openpyxl.Workbook,
    dest: Path,
    *,
    cached_overrides: dict[str, dict[str, tuple[str, str | None]]] | None = None,
) -> None:
    """Save workbook deterministically and optionally inject cached <v> / error types on cells.

    ``cached_overrides`` maps sheet XML member path (e.g. ``xl/worksheets/sheet2.xml``)
    to ``{cell_coord: (cached_value, cell_type)}`` where ``cell_type`` is ``None`` (numeric)
    or ``"e"`` (Excel formula error such as ``#REF!``).
    """
    wb.properties.created = _FIXED_DT
    wb.properties.modified = _FIXED_DT

    raw_buf = io.BytesIO()
    wb.save(raw_buf)
    wb.close()
    raw_buf.seek(0)

    ET.register_namespace("", _SHEET_NS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    out_buf = io.BytesIO()

    with (
        zipfile.ZipFile(raw_buf, "r") as zin,
        zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout,
    ):
        for info in sorted(zin.infolist(), key=lambda i: i.filename):
            payload = zin.read(info.filename)
            if cached_overrides and info.filename in cached_overrides:
                root = ET.fromstring(payload)
                overrides = cached_overrides[info.filename]
                for cell in root.findall(f".//{{{_SHEET_NS}}}c"):
                    ref = cell.attrib.get("r", "")
                    if ref not in overrides:
                        continue
                    c_val, c_type = overrides[ref]
                    if c_type is not None:
                        cell.attrib["t"] = c_type
                    elif "t" in cell.attrib:
                        del cell.attrib["t"]
                    v_el = cell.find(f"{{{_SHEET_NS}}}v")
                    if v_el is None:
                        v_el = ET.SubElement(cell, f"{{{_SHEET_NS}}}v")
                    v_el.text = c_val
                payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)

            new_info = zipfile.ZipInfo(filename=info.filename, date_time=_ZIP_DATE_TIME)
            new_info.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(new_info, payload)

    dest.write_bytes(out_buf.getvalue())


def _gen_01_monthly_sheet_clean() -> None:
    wb = openpyxl.Workbook()
    cover = wb.active
    assert cover is not None
    cover.title = "GhiChu"
    cover["A1"] = "Báo cáo tổng hợp công nợ tháng mẫu (dữ liệu tổng hợp giả lập)"
    cover["A2"] = "Không chứa dữ liệu thật"

    ws = wb.create_sheet("Thang_07_2026")
    ws["A1"] = "BẢNG THEO DÕI XUẤT VÉ THÁNG 07/2026"
    ws.merge_cells("A1:I1")
    ws["A3"] = "Đơn vị lập: ĐẠI LÝ VÉ MẪU ALPHA"

    headers = [
        "Số lượng",
        "Mã vé",
        "Ngày bay",
        "Mã đặt chỗ",
        "Tên khách",
        "Tên công ty",
        "Hành trình",
        "Giá vé",
        "Ghi chú",
    ]
    for col_idx, text in enumerate(headers, start=1):
        ws.cell(row=5, column=col_idx, value=text)

    # Block 1: 2 rows + TỔNG CỘNG (merged customer & flight_date across rows 6-7)
    ws.cell(row=6, column=1, value=1)
    ws.cell(row=6, column=2, value="738-9900000001")
    ws.cell(row=6, column=3, value=dt.date(2026, 7, 15))
    ws.cell(row=6, column=4, value="ABC123")
    ws.cell(row=6, column=5, value="NGUYỄN VĂN MẪU")
    ws.cell(row=6, column=6, value="Tổng Công Ty Hàng Không Mẫu")
    ws.cell(row=6, column=7, value="HAN-SGN")
    ws.cell(row=6, column=8, value=2500000)
    ws.cell(row=6, column=9, value="Vé khứ hồi lượt đi")

    ws.cell(row=7, column=1, value=1)
    ws.cell(row=7, column=2, value="738-9900000002")
    ws.cell(row=7, column=4, value="ABC124")
    ws.cell(row=7, column=6, value="Tổng Công Ty Hàng Không Mẫu")
    ws.cell(row=7, column=7, value="SGN-HAN")
    ws.cell(row=7, column=8, value=2700000)
    ws.cell(row=7, column=9, value="Vé khứ hồi lượt về")
    ws.merge_cells("C6:C7")
    ws.merge_cells("E6:E7")

    ws.cell(row=8, column=5, value="TỔNG CỘNG")
    ws.cell(row=8, column=8, value="=SUM(H6:H7)")

    # Block 2: 2 rows + TỔNG CỘNG
    ws.cell(row=10, column=1, value=1)
    ws.cell(row=10, column=2, value="978-9920000001")
    ws.cell(row=10, column=3, value="18/07/2026")
    ws.cell(row=10, column=4, value="XYZ789")
    ws.cell(row=10, column=5, value="TRẦN THỊ DEMO")
    ws.cell(row=10, column=6, value="Công ty TNHH Thương Mại Beta")
    ws.cell(row=10, column=7, value="HAN-DAD")
    ws.cell(row=10, column=8, value=1800000)
    ws.cell(row=10, column=9, value="")

    ws.cell(row=11, column=1, value=2)
    ws.cell(row=11, column=2, value="978-9920000002")
    ws.cell(row=11, column=3, value="20/07/2026")
    ws.cell(row=11, column=4, value="XYZ790")
    ws.cell(row=11, column=5, value="LÊ VĂN THỬ")
    ws.cell(row=11, column=6, value="Công ty TNHH Thương Mại Beta")
    ws.cell(row=11, column=7, value="DAD-HAN")
    ws.cell(row=11, column=8, value=3200000)
    ws.cell(row=11, column=9, value="Đoàn 2 khách")

    ws.cell(row=12, column=5, value="TỔNG CỘNG")
    ws.cell(row=12, column=8, value="=SUM(H10:H11)")

    # Grand total row immediately after block 2
    ws.cell(row=13, column=5, value="TỔNG CỘNG THÁNG")
    ws.cell(row=13, column=8, value="=H8+H12")

    # Ghost formatted empty cells far down/right
    ghost_cell = ws.cell(row=5000, column=1, value=None)
    ghost_cell.font = Font(bold=True)
    ws.cell(row=5, column=40, value=None).font = Font(bold=True)

    _save_deterministic_xlsx(
        wb,
        OUT_DIR / "01_monthly_sheet_clean.xlsx",
        cached_overrides={
            "xl/worksheets/sheet2.xml": {
                "H8": ("5200000", None),
                "H12": ("5000000", None),
                "H13": ("10200000", None),
            }
        },
    )


def _gen_02_standard_table_clean() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BangChuan"

    mst1 = make_synthetic_mst("1001")
    mst2 = make_synthetic_mst("2002")
    mst3 = make_synthetic_mst("3003")

    headers = [
        "Mẫu số",
        "Ký hiệu",
        "Số hóa đơn",
        "Ngày hóa đơn",
        "MST",
        "Tên công ty",
        "Số lượng",
        "Tổng thanh toán",
        "Ghi chú",
    ]
    for c_idx, h in enumerate(headers, start=1):
        ws.cell(row=1, column=c_idx, value=h)

    rows_data = [
        (
            "1",
            "C26TAA",
            "0000101",
            dt.date(2026, 7, 15),
            mst1,
            "Công ty TNHH Đầu Tư Mẫu",
            2,
            5200000,
            "",
        ),
        # Numeric SHDon & numeric MST stored as int (triggers S006) + missing quantity (triggers S004)
        (
            1,
            "C22TAB",
            123,
            "20/07/2022",
            int(mst2),
            "Công ty CP Công Nghệ Giả Lập",
            None,
            5000000,
            "Dữ liệu năm cũ 2022 thiếu SL",
        ),
        ("1", "K26TBB", "0000103", "25/07/2026", mst3, "Doanh nghiệp Tư nhân Demo", 1, 1850000, ""),
    ]
    for r_idx, row_vals in enumerate(rows_data, start=2):
        for c_idx, val in enumerate(row_vals, start=1):
            ws.cell(row=r_idx, column=c_idx, value=val)

    _save_deterministic_xlsx(wb, OUT_DIR / "02_standard_table_clean.xlsx")


def _gen_03_airline_statement_utf8sig() -> None:
    lines = [
        "Hãng;Mã đặt chỗ;Mã vé;Ngày bay;Tên khách;Hành trình;Thành tiền;Ghi chú",
        "VN;ABC123;738-9900000001;03/04/2026;NGUYỄN VĂN MẪU;HAN-SGN;2.500.000;Khớp chuẩn",
        "VN;ABC124;738-9900000002;15/07/2026;NGUYỄN VĂN MẪU;SGN-HAN;2.700.000;",
        "VJ;XYZ789;978-9920000001;18/07/2026;TRẦN THỊ DEMO;HAN-DAD;1.800.000;",
    ]
    dest = OUT_DIR / "03_airline_statement_utf8sig.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(("\n".join(lines) + "\n").encode("utf-8-sig"))


def _gen_04_airline_statement_cp1258() -> None:
    lines = [
        "Hãng bay;Mã đặt chỗ;Số vé;Ngày bay;Hành khách;Hành trình;Giá vé;Ghi chú",
        "QH;QHP111;888-9930000001;22/07/2026;PHẠM MINH THỬ;HAN-PQC;3.150.000;Bảng kê CP1258",
        "VU;VUP222;999-9940000002;23/07/2026;HOÀNG LAN DEMO;SGN-DAD;1.450.000;",
    ]
    dest = OUT_DIR / "04_airline_statement_cp1258.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(_encode_cp1258("\n".join(lines) + "\n"))


def _gen_05_invoice_request() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "PhieuYeuCau"

    mst1 = make_synthetic_mst("5005")
    mst2 = make_synthetic_mst("6006")

    headers = [
        "Mã phiếu",
        "Ngày yêu cầu",
        "Tên công ty",
        "MST",
        "Hãng",
        "Mã đặt chỗ",
        "Mã vé",
        "Giá bán",
        "Ghi chú",
    ]
    for c_idx, h in enumerate(headers, start=1):
        ws.cell(row=1, column=c_idx, value=h)

    # Request 1 spans rows 2-3 with merged request_no/date/company/tax_code
    ws.cell(row=2, column=1, value="PYC-2026-001")
    ws.cell(row=2, column=2, value=dt.date(2026, 7, 15))
    ws.cell(row=2, column=3, value="Công ty TNHH Du Lịch Sao Mai")
    ws.cell(row=2, column=4, value=mst1)
    ws.cell(row=2, column=5, value="VN")
    ws.cell(row=2, column=6, value="ABC123")
    ws.cell(row=2, column=7, value="738-9900000001")
    ws.cell(row=2, column=8, value=2500000)

    ws.cell(row=3, column=5, value="VN")
    ws.cell(row=3, column=6, value="ABC124")
    ws.cell(row=3, column=7, value="738-9900000002")
    ws.cell(row=3, column=8, value=2700000)
    ws.merge_cells("A2:A3")
    ws.merge_cells("B2:B3")
    ws.merge_cells("C2:C3")
    ws.merge_cells("D2:D3")

    # Request 2 row 4
    ws.cell(row=4, column=1, value="PYC-2026-002")
    ws.cell(row=4, column=2, value=dt.date(2026, 7, 18))
    ws.cell(row=4, column=3, value="Công ty CP Lữ Hành Ánh Dương")
    ws.cell(row=4, column=4, value=mst2)
    ws.cell(row=4, column=5, value="VJ")
    ws.cell(row=4, column=6, value="XYZ789")
    ws.cell(row=4, column=7, value="978-9920000001")
    ws.cell(row=4, column=8, value=1800000)

    _save_deterministic_xlsx(wb, OUT_DIR / "05_invoice_request.xlsx")


def _gen_06_edge_cases_defects() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "EdgeCases"

    # Merged multi-row header
    ws.cell(row=2, column=1, value="Mã đặt chỗ")
    ws.cell(row=2, column=2, value="Ngày bay")
    ws.cell(row=2, column=3, value="Tên khách")
    ws.cell(row=2, column=4, value="Giá vé")
    ws.cell(row=2, column=5, value="Số lượng")
    ws.merge_cells("A2:A3")
    ws.merge_cells("B2:B3")

    # Row 4: uncalculated formula in Giá vé (S001) + ambiguous date 03/04/2026 (P010)
    ws.cell(row=4, column=1, value="EDG001")
    ws.cell(row=4, column=2, value="03/04/2026")
    ws.cell(row=4, column=3, value="KHÁCH LỖI CÔNG THỨC")
    ws.cell(row=4, column=4, value="=1000000*2")
    ws.cell(row=4, column=5, value=1)

    # Row 5: Excel formula error #REF! in Giá vé (S005) + Excel serial date 46218 -> 2026-07-15
    ws.cell(row=5, column=1, value="EDG002")
    ws.cell(row=5, column=2, value=46218)
    ws.cell(row=5, column=3, value="KHÁCH LỖI REF")
    ws.cell(row=5, column=4, value="=SheetX!A1")
    ws.cell(row=5, column=5, value=1)

    # Row 6 & 7: merged money cell D6:D7 (must NOT duplicate 1500000 to row 7; row 7 emits S004)
    ws.cell(row=6, column=1, value="EDG003")
    ws.cell(row=6, column=2, value="16/07/2026")
    ws.cell(row=6, column=3, value="KHÁCH GỘP TIỀN")
    ws.cell(row=6, column=4, value=1500000)
    ws.cell(row=6, column=5, value=1)

    ws.cell(row=7, column=1, value="EDG004")
    ws.cell(row=7, column=2, value="16/07/2026")
    ws.cell(row=7, column=3, value="KHÁCH DÒNG DƯỚI")
    ws.cell(row=7, column=5, value=1)
    ws.merge_cells("D6:D7")

    # Row 8: TỔNG CỘNG mismatch (detail sum = 1,500,000, declared = 9,999,999 -> S008)
    ws.cell(row=8, column=3, value="TỔNG CỘNG")
    ws.cell(row=8, column=4, value=9999999)

    # Row 9: #DIV/0! in Giá vé (S005)
    ws.cell(row=9, column=1, value="EDG005")
    ws.cell(row=9, column=2, value="17/07/2026")
    ws.cell(row=9, column=3, value="KHÁCH CHIA KHÔNG")
    ws.cell(row=9, column=4, value="=100/0")
    ws.cell(row=9, column=5, value=1)

    # Ghost formatting at row 20000, col 30
    ws.cell(row=20000, column=1, value=None).font = Font(italic=True)
    ws.cell(row=2, column=30, value=None).font = Font(italic=True)

    _save_deterministic_xlsx(
        wb,
        OUT_DIR / "06_edge_cases_defects.xlsx",
        cached_overrides={
            "xl/worksheets/sheet1.xml": {
                # D4 intentionally omitted so cached value remains None -> S001
                "D5": ("#REF!", "e"),
                "D9": ("#DIV/0!", "e"),
            }
        },
    )


def main() -> None:
    _gen_01_monthly_sheet_clean()
    _gen_02_standard_table_clean()
    _gen_03_airline_statement_utf8sig()
    _gen_04_airline_statement_cp1258()
    _gen_05_invoice_request()
    _gen_06_edge_cases_defects()


if __name__ == "__main__":
    main()
