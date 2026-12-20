"""Centralized bilingual message registry, Finding factory, and technical exceptions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from vn_invoice_mcp.models.finding import Finding, Severity


class VnInvoiceError(Exception):
    """Base exception for programming or environment faults (never for invoice data errors)."""


class ConfigurationError(VnInvoiceError):
    """Raised when configuration, YAML profile, or message code lookup is invalid."""


class SecurityBoundaryError(VnInvoiceError):
    """Raised when a security boundary (XML entity, zip-slip, sandbox, leak) is violated."""


@dataclass(frozen=True, slots=True)
class MessageSpec:
    """Bilingual specification for a diagnostic or reconciliation reason code."""

    code: str
    default_severity: Severity
    vi: str
    en: str
    fix_hint_vi: str = ""
    fix_hint_en: str = ""


class _SafeFormatMap(dict[str, object]):
    """Fallback dict returning `{key}` unchanged when a placeholder is omitted."""

    def __missing__(self, key: str) -> str:
        return f"{{{key}}}"


MESSAGE_REGISTRY: dict[str, MessageSpec] = {
    # ------------------------------------------------------------------
    # Parser & Loader codes (P001 - P010)
    # ------------------------------------------------------------------
    "P001_XML_SYNTAX_ERROR": MessageSpec(
        code="P001_XML_SYNTAX_ERROR",
        default_severity=Severity.ERROR,
        vi="File XML không đúng cú pháp hoặc bị cắt cụt.",
        en="XML file is malformed or truncated.",
        fix_hint_vi="Kiểm tra lại file XML nguồn hoặc xuất lại từ phần mềm hóa đơn.",
        fix_hint_en="Inspect the source XML file or re-export it from the e-invoice portal.",
    ),
    "P002_XML_SECURITY_BLOCKED": MessageSpec(
        code="P002_XML_SECURITY_BLOCKED",
        default_severity=Severity.ERROR,
        vi="File XML bị chặn do chứa DOCTYPE, ENTITY hoặc vượt giới hạn kích thước/độ sâu.",
        en=(
            "XML file was blocked because it contains DOCTYPE/ENTITY "
            "or exceeds safe size/depth limits."
        ),
        fix_hint_vi="Loại bỏ khai báo DTD/ENTITY hoặc xác minh nguồn gốc file XML.",
        fix_hint_en="Remove DTD/ENTITY declarations or verify the origin of the XML file.",
    ),
    "P003_ROOT_NOT_FOUND": MessageSpec(
        code="P003_ROOT_NOT_FOUND",
        default_severity=Severity.ERROR,
        vi="Không tìm thấy nút gốc dữ liệu hóa đơn (DLHDon / HDon / TDiep).",
        en="Could not locate the invoice root element (DLHDon / HDon / TDiep).",
        fix_hint_vi="Kiểm tra file có phải là hóa đơn điện tử chuẩn Việt Nam hay không.",
        fix_hint_en="Verify that the XML is a Vietnamese e-invoice rather than another message.",
    ),
    "P004_REQUIRED_FIELD_MISSING": MessageSpec(
        code="P004_REQUIRED_FIELD_MISSING",
        default_severity=Severity.ERROR,
        vi="Thiếu trường dữ liệu bắt buộc trong hóa đơn.",
        en="A required invoice field is missing.",
        fix_hint_vi="Đối chiếu thẻ XML bị thiếu trong tài liệu FIELD_MAP.",
        fix_hint_en="Check the missing XML tag against FIELD_MAP documentation.",
    ),
    "P005_AMBIGUOUS_NUMBER": MessageSpec(
        code="P005_AMBIGUOUS_NUMBER",
        default_severity=Severity.WARN,
        vi="Chuỗi số có dấu phân cách mơ hồ và đã được diễn giải theo locale cấu hình.",
        en=(
            "Numeric string has an ambiguous separator and was interpreted "
            "using the configured locale."
        ),
        fix_hint_vi="Kiểm tra định dạng dấu chấm/phẩy của nguồn dữ liệu hoặc chỉ định locale.",
        fix_hint_en="Verify decimal/thousands separator convention or specify the locale.",
    ),
    "P006_INVALID_DATE": MessageSpec(
        code="P006_INVALID_DATE",
        default_severity=Severity.ERROR,
        vi="Giá trị ngày tháng không hợp lệ hoặc không khớp các định dạng cho phép.",
        en="Date value is invalid or does not match any configured date format.",
        fix_hint_vi="Bổ sung định dạng ngày vào cấu hình hoặc kiểm tra lại ô ngày nguồn.",
        fix_hint_en="Add the expected date format to configuration or fix the source date cell.",
    ),
    "P007_ENCODING_GUESSED": MessageSpec(
        code="P007_ENCODING_GUESSED",
        default_severity=Severity.WARN,
        vi="Không có khai báo mã hóa chuẩn; hệ thống đã suy đoán bảng mã khi đọc file.",
        en="Encoding was not explicitly declared; fallback encoding detection was used.",
        fix_hint_vi="Lưu lại file ở chuẩn UTF-8 để đảm bảo tính nhất quán.",
        fix_hint_en="Re-save the source file using UTF-8 encoding for consistency.",
    ),
    "P008_ZIP_SECURITY_BLOCKED": MessageSpec(
        code="P008_ZIP_SECURITY_BLOCKED",
        default_severity=Severity.ERROR,
        vi="File nén ZIP bị chặn do nghi ngờ zip bomb, path traversal hoặc quá giới hạn.",
        en="ZIP archive entry was blocked due to zip-bomb, path-traversal, or size limits.",
        fix_hint_vi="Kiểm tra file nén nguồn và giải nén thủ công trong môi trường an toàn.",
        fix_hint_en="Inspect the archive contents and extract safely if the source is trusted.",
    ),
    "P009_FILE_READ_ERROR": MessageSpec(
        code="P009_FILE_READ_ERROR",
        default_severity=Severity.ERROR,
        vi="Không thể đọc file nguồn (lỗi quyền truy cập, file đang mở hoặc hỏng).",
        en="Unable to read source file due to I/O, permission, or corruption error.",
        fix_hint_vi="Đóng file nếu đang mở trong Excel và kiểm tra quyền đọc file.",
        fix_hint_en="Close the file if open in Excel and verify file read permissions.",
    ),
    "P010_AMBIGUOUS_DATE": MessageSpec(
        code="P010_AMBIGUOUS_DATE",
        default_severity=Severity.WARN,
        vi="Ngày dạng số mơ hồ giữa ngày/tháng (dd/mm và mm/dd), đã dùng cấu hình day_first.",
        en="Numeric date is ambiguous between day/month order and was resolved using day_first.",
        fix_hint_vi="Kiểm tra cấu hình day_first hoặc chuẩn hóa ngày nguồn sang YYYY-MM-DD.",
        fix_hint_en="Verify the day_first setting or normalize source dates to YYYY-MM-DD.",
    ),
    # ------------------------------------------------------------------
    # Loader / signature crypto layer codes (L001, C001 - C003)
    # ------------------------------------------------------------------
    "L001_SKIPPED_NON_XML": MessageSpec(
        code="L001_SKIPPED_NON_XML",
        default_severity=Severity.INFO,
        vi="Đã bỏ qua các file không phải XML (html/pdf đi kèm hoặc định dạng khác).",
        en="Skipped files that are not XML (companion html/pdf or other formats).",
    ),
    "C001_CRYPTO_EXTRA_MISSING": MessageSpec(
        code="C001_CRYPTO_EXTRA_MISSING",
        default_severity=Severity.WARN,
        vi="Chưa cài extra [crypto] (signxml/cryptography); bỏ qua xác minh mật mã chữ ký số.",
        en="The [crypto] extra (signxml/cryptography) is not installed; "
        "cryptographic signature verification was skipped.",
        fix_hint_vi='Cài đặt bằng: pip install "vn-invoice-mcp[crypto]".',
        fix_hint_en='Install with: pip install "vn-invoice-mcp[crypto]".',
    ),
    "C002_SIGNATURE_CRYPTO_FAILED": MessageSpec(
        code="C002_SIGNATURE_CRYPTO_FAILED",
        default_severity=Severity.ERROR,
        vi="Xác minh mật mã chữ ký số thất bại (dữ liệu bị sửa hoặc chữ ký/chứng thư sai).",
        en="Cryptographic signature verification failed "
        "(payload tampered or signature/certificate invalid).",
        fix_hint_vi="Lấy lại file XML gốc chưa chỉnh sửa từ nhà cung cấp hóa đơn.",
        fix_hint_en="Obtain the original unmodified XML from the e-invoice provider.",
    ),
    "C003_SIGNATURE_CRYPTO_OK": MessageSpec(
        code="C003_SIGNATURE_CRYPTO_OK",
        default_severity=Severity.INFO,
        vi=(
            "Chữ ký khớp mật mã với chứng thư nhúng. Không kiểm tra chuỗi tin cậy, "
            "thu hồi (CRL/OCSP) hay thời điểm hiệu lực chứng thư; không phải kết luận pháp lý."
        ),
        en=(
            "Signature cryptographically matches the embedded certificate. Trust chain, "
            "revocation (CRL/OCSP) and certificate validity period were NOT checked; "
            "this is not a legal validity conclusion."
        ),
    ),
    # ------------------------------------------------------------------
    # Spreadsheet / Source codes (S001 - S004)
    # ------------------------------------------------------------------
    "S001_UNCALCULATED_FORMULA": MessageSpec(
        code="S001_UNCALCULATED_FORMULA",
        default_severity=Severity.ERROR,
        vi="Ô Excel chứa công thức nhưng chưa có giá trị cache (file chưa tính lại).",
        en="Excel cell contains a formula without a cached value (not recalculated).",
        fix_hint_vi="Mở file bằng Excel, bấm Ctrl+Alt+F9 rồi lưu lại trước khi chạy đối soát.",
        fix_hint_en="Open the workbook in Excel, recalculate formulas, and save before retrying.",
    ),
    "S002_HEADER_NOT_FOUND": MessageSpec(
        code="S002_HEADER_NOT_FOUND",
        default_severity=Severity.ERROR,
        vi="Không dò được dòng tiêu đề cột đạt ngưỡng min_match trong sheet.",
        en="Could not detect a header row meeting min_match in the worksheet.",
        fix_hint_vi="Chạy `vninv profile inspect` để kiểm tra tên cột và cập nhật YAML.",
        fix_hint_en="Run `vninv profile inspect` to inspect headers and update the YAML profile.",
    ),
    "S003_MISSING_REQUIRED_COLUMN": MessageSpec(
        code="S003_MISSING_REQUIRED_COLUMN",
        default_severity=Severity.ERROR,
        vi="Thiếu cột bắt buộc theo profile ánh xạ cột.",
        en="A required column defined by the mapping profile is missing.",
        fix_hint_vi="Kiểm tra lại danh sách từ đồng nghĩa (synonyms) trong profile YAML.",
        fix_hint_en="Review column synonyms in the YAML mapping profile.",
    ),
    "S004_MISSING_DATA_EXPLICIT": MessageSpec(
        code="S004_MISSING_DATA_EXPLICIT",
        default_severity=Severity.WARN,
        vi=(
            "Nguồn dữ liệu thiếu dòng hoặc thiếu số lượng/trường thông tin; "
            "báo thiếu tường minh và không tự suy diễn."
        ),
        en=(
            "Source data is missing rows, quantities, or fields; "
            "reported explicitly without inference."
        ),
        fix_hint_vi="Bổ sung dữ liệu gốc từ bảng kê/phiếu yêu cầu hoặc ghi nhận thiếu.",
        fix_hint_en="Supply missing source data from upstream records or document the gap.",
    ),
    "S005_EXCEL_FORMULA_ERROR": MessageSpec(
        code="S005_EXCEL_FORMULA_ERROR",
        default_severity=Severity.ERROR,
        vi="Ô Excel chứa mã lỗi công thức ({error_code}, ví dụ #REF!, #DIV/0!, #VALUE!).",
        en="Excel cell contains a formula error code ({error_code}, e.g. #REF!, #DIV/0!, #VALUE!).",
        fix_hint_vi="Kiểm tra và sửa công thức bị lỗi trong file Excel nguồn rồi lưu lại.",
        fix_hint_en="Fix the broken formula in the source Excel workbook and re-save.",
    ),
    "S006_NUMERIC_ID_COERCED": MessageSpec(
        code="S006_NUMERIC_ID_COERCED",
        default_severity=Severity.WARN,
        vi=(
            "Cột định danh ({field}) bị Excel lưu dạng số (mất số 0 đầu hoặc có đuôi .0); "
            "đã chuẩn hóa về chuỗi chữ số trong khóa so khớp và giữ nguyên giá trị gốc."
        ),
        en=(
            "Identifier column ({field}) was stored as a number in Excel (dropped leading zero "
            "or .0 suffix); normalized to digit string in matching keys while preserving raw."
        ),
        fix_hint_vi=(
            "Định dạng cột mã số/MST/số hóa đơn thành Text trong Excel trước khi nhập liệu."
        ),
        fix_hint_en="Format ID/MST/invoice number columns as Text in Excel before data entry.",
    ),
    "S007_UNSUPPORTED_FORMAT": MessageSpec(
        code="S007_UNSUPPORTED_FORMAT",
        default_severity=Severity.ERROR,
        vi="Định dạng bảng tính không được hỗ trợ hoặc thiếu thư viện đọc tương ứng.",
        en="Spreadsheet format is unsupported or its reader dependency is unavailable.",
        fix_hint_vi="Chuyển file sang .xlsx/.csv hoặc cài đặt python-calamine cho file .xls.",
        fix_hint_en="Convert the file to .xlsx/.csv or install python-calamine for .xls support.",
    ),
    "S008_BLOCK_TOTAL_MISMATCH": MessageSpec(
        code="S008_BLOCK_TOTAL_MISMATCH",
        default_severity=Severity.WARN,
        vi="Tổng dòng chi tiết trong block hóa đơn không khớp giá trị dòng TỔNG CỘNG.",
        en="Sum of detail rows in an invoice block does not match the TỔNG CỘNG row amount.",
        fix_hint_vi="Kiểm tra lại công thức TỔNG CỘNG hoặc các dòng chi tiết trong block.",
        fix_hint_en="Inspect the TỔNG CỘNG formula or detail rows inside the invoice block.",
    ),
    # ------------------------------------------------------------------
    # Audit rules (A001 - A020)
    # ------------------------------------------------------------------
    "A001": MessageSpec(
        code="A001",
        default_severity=Severity.ERROR,
        vi="Thành tiền dòng hàng không khớp SLuong × DGia (sau chiết khấu dòng) vượt dung sai.",
        en=(
            "Line item amount does not match quantity * unit_price "
            "(net of line discount) beyond tolerance."
        ),
        fix_hint_vi="Kiểm tra lại SLuong, DGia, STCKhau và ThTien trên dòng hàng.",
        fix_hint_en="Verify SLuong, DGia, STCKhau, and ThTien on the line item.",
    ),
    "A002": MessageSpec(
        code="A002",
        default_severity=Severity.ERROR,
        vi="Tổng tiền trước thuế các dòng hàng không khớp TgTCThue.",
        en="Sum of line amounts (respecting line nature) does not match TgTCThue.",
        fix_hint_vi="Kiểm tra TChat (khuyến mại/chiết khấu/ghi chú) và tổng ThTien các dòng.",
        fix_hint_en="Verify line TChat (promo/discount/note) and the sum of line ThTien.",
    ),
    "A003": MessageSpec(
        code="A003",
        default_severity=Severity.ERROR,
        vi="Tổng hợp theo mức thuế (LTSuat) không khớp dòng hàng hoặc ThTien × TSuat.",
        en=(
            "Tax breakdown (LTSuat) taxable amount or tax amount does not match "
            "line items or rate * taxable."
        ),
        fix_hint_vi="Đối chiếu từng mức thuế trong THTTLTSuat/LTSuat với các dòng hàng.",
        fix_hint_en="Reconcile each tax rate bucket in THTTLTSuat/LTSuat against line items.",
    ),
    "A004": MessageSpec(
        code="A004",
        default_severity=Severity.ERROR,
        vi="Tổng tiền thuế các mức (LTSuat/TThue) không khớp TgTThue.",
        en="Sum of tax breakdown amounts does not match TgTThue.",
        fix_hint_vi="Kiểm tra lại các dòng trong THTTLTSuat và giá trị TgTThue.",
        fix_hint_en="Check THTTLTSuat entries against TgTThue.",
    ),
    "A005": MessageSpec(
        code="A005",
        default_severity=Severity.ERROR,
        vi="Tổng thanh toán TgTTTBSo không khớp TgTCThue + TgTThue − chiết khấu tổng.",
        en=("Total payable TgTTTBSo does not match TgTCThue + TgTThue - total trade discount."),
        fix_hint_vi="Kiểm tra lại TgTCThue, TgTThue, TTCKTMai và TgTTTBSo.",
        fix_hint_en="Verify TgTCThue, TgTThue, TTCKTMai, and TgTTTBSo.",
    ),
    "A006": MessageSpec(
        code="A006",
        default_severity=Severity.ERROR,
        vi="Số tiền bằng chữ (TgTTTBChu) không khớp số tiền bằng số (TgTTTBSo).",
        en="Total payable in words (TgTTTBChu) does not match numeric total (TgTTTBSo).",
        fix_hint_vi="Đối chiếu lại cách đọc số tiếng Việt trong TgTTTBChu và TgTTTBSo.",
        fix_hint_en="Verify Vietnamese amount in words (TgTTTBChu) against TgTTTBSo.",
    ),
    "A007": MessageSpec(
        code="A007",
        default_severity=Severity.ERROR,
        vi="Trùng khóa định danh hóa đơn (người bán, mẫu số, ký hiệu, số hóa đơn).",
        en="Duplicate invoice identity key (seller tax code, template, series, number).",
        fix_hint_vi="Kiểm tra và loại bỏ file hóa đơn bị nạp trùng.",
        fix_hint_en="Identify and remove duplicate invoice XML files from the batch.",
    ),
    "A008": MessageSpec(
        code="A008",
        default_severity=Severity.ERROR,
        vi="Thiếu chữ ký số bắt buộc (người bán hoặc cơ quan thuế với hóa đơn có mã).",
        en="Required digital signature is missing (seller or tax authority signature).",
        fix_hint_vi="Kiểm tra lại nhánh DSCKS trên file XML gốc đã ký hoàn chỉnh chưa.",
        fix_hint_en="Verify that DSCKS contains expected seller and tax authority signatures.",
    ),
    "A009": MessageSpec(
        code="A009",
        default_severity=Severity.ERROR,
        vi="Cấu trúc chữ ký số không hợp lệ hoặc Reference@URI không trỏ đúng Id DLHDon.",
        en="Digital signature structure is invalid or Reference@URI misses DLHDon Id.",
        fix_hint_vi="Kiểm tra thẻ SignedInfo/Reference@URI, SignatureValue và X509Certificate.",
        fix_hint_en="Inspect SignedInfo/Reference@URI, SignatureValue, and X509Certificate.",
    ),
    "A010": MessageSpec(
        code="A010",
        default_severity=Severity.WARN,
        vi="MST hoặc số định danh cá nhân (10 số, 13 số 10-3, hoặc 12 số CCCD) sai định dạng.",
        en="Tax code or personal ID (10-digit MST, 13-digit 10-3, or 12-digit CCCD) invalid.",
        fix_hint_vi="Kiểm tra MST 10/13 số hoặc CCCD 12 số áp dụng từ 01/07/2025.",
        fix_hint_en="Verify seller/buyer 10/13-digit MST or 12-digit personal CCCD.",
    ),
    "A011": MessageSpec(
        code="A011",
        default_severity=Severity.WARN,
        vi="Ngày lập hóa đơn bất thường (tương lai, quá cũ hoặc lệch năm KHHDon).",
        en="Invoice issue date is anomalous (future, too old, or mismatched with KHHDon year).",
        fix_hint_vi="Kiểm tra lại NLap và 2 chữ số năm trong KHHDon.",
        fix_hint_en="Check NLap against the two-digit year code in KHHDon.",
    ),
    "A012": MessageSpec(
        code="A012",
        default_severity=Severity.WARN,
        vi="Tổng tiền âm hoặc bằng 0 nhưng hóa đơn không phải điều chỉnh/hủy.",
        en="Invoice total is zero or negative while not marked as adjustment or cancellation.",
        fix_hint_vi="Kiểm tra lại tính chất hóa đơn (TTHDLQuan) hoặc giá trị thanh toán.",
        fix_hint_en="Verify related invoice metadata (TTHDLQuan) or payable totals.",
    ),
    "A013": MessageSpec(
        code="A013",
        default_severity=Severity.ERROR,
        vi="Thông tin tỷ giá (TGia) không hợp lệ so với đơn vị tiền tệ (DVTTe).",
        en="Exchange rate (TGia) is inconsistent with invoice currency (DVTTe).",
        fix_hint_vi="Ngoại tệ khác VND cần TGia > 0; VND cần TGia = 1 hoặc bỏ trống.",
        fix_hint_en="Foreign currency requires TGia > 0; VND requires TGia = 1 or omitted.",
    ),
    "A014": MessageSpec(
        code="A014",
        default_severity=Severity.ERROR,
        vi="Thuế suất ngoài danh mục hợp lệ hoặc dòng KCT/KKKNT/KTPVDC có thuế khác 0.",
        en="VAT rate is outside permitted values or KCT/KKKNT/KTPVDC line has non-zero tax.",
        fix_hint_vi="Dùng thuế suất hợp lệ (0%, 5%, 8%, 10%, KCT, KKKNT, KTPVDC, KHAC:x%).",
        fix_hint_en="Use permitted VAT rates (0%, 5%, 8%, 10%, KCT, KKKNT, KTPVDC, KHAC:x%).",
    ),
    "A015": MessageSpec(
        code="A015",
        default_severity=Severity.INFO,
        vi="Phát hiện khoảng trống dãy số hóa đơn cùng người bán, mẫu số và ký hiệu.",
        en="Gap detected in invoice number sequence for the same seller, template, and series.",
        fix_hint_vi="Kiểm tra xem có hóa đơn bị thiếu khi xuất/thu thập file XML hay không.",
        fix_hint_en="Check whether intermediate invoice XML files are missing from the batch.",
    ),
    "A016": MessageSpec(
        code="A016",
        default_severity=Severity.WARN,
        vi="Dòng ghi chú (NOTE) có tiền khác 0 hoặc dòng khuyến mại (PROMO) có ThTien khác 0.",
        en="NOTE line has non-zero amount or PROMO line has non-zero ThTien.",
        fix_hint_vi="Kiểm tra lại TChat và giá trị tiền trên dòng hàng khuyến mại/ghi chú.",
        fix_hint_en="Verify TChat and monetary fields on promo/note lines.",
    ),
    "A017": MessageSpec(
        code="A017",
        default_severity=Severity.WARN,
        vi="Định dạng số hóa đơn (SHDon) hoặc ký hiệu hóa đơn (KHHDon) không khớp quy ước.",
        en="Invoice number (SHDon) or series (KHHDon) does not match expected format pattern.",
        fix_hint_vi="Kiểm tra SHDon (chuỗi số) và KHHDon (6 ký tự theo TT78/TT32/TT91).",
        fix_hint_en="Verify SHDon (digits) and KHHDon (6-character series pattern).",
    ),
    "A018": MessageSpec(
        code="A018",
        default_severity=Severity.WARN,
        vi="Phát hiện hóa đơn khác số hóa đơn nhưng trùng hoàn toàn content_hash.",
        en="Different invoice numbers share the exact same normalized business content_hash.",
        fix_hint_vi="Kiểm tra nguy cơ xuất trùng nội dung hóa đơn.",
        fix_hint_en="Investigate potential duplicate invoice issuance with identical content.",
    ),
    "A019": MessageSpec(
        code="A019",
        default_severity=Severity.WARN,
        vi=(
            "Chuỗi thay thế/điều chỉnh thiếu hóa đơn gốc, tính trùng gốc đã thay thế, "
            "hoặc trộn lẫn hình thức xử lý sai sót (TT 91/2026/TT-BTC)."
        ),
        en=(
            "Replacement/adjustment chain references missing root, double-counts replaced "
            "root, or mixes adjustment and replacement (TT 91/2026/TT-BTC)."
        ),
        fix_hint_vi=(
            "Loại bỏ hóa đơn gốc đã bị thay thế khỏi tổng tiền và giữ chuỗi nhất quán "
            "theo Điều 10 TT 91/2026."
        ),
        fix_hint_en=(
            "Exclude replaced root invoices from totals and maintain consistent "
            "correction chains per TT 91/2026."
        ),
    ),
    "A020": MessageSpec(
        code="A020",
        default_severity=Severity.INFO,
        vi="Chênh lệch làm tròn nhỏ nằm trong dung sai cấu hình (INFO_ROUNDING).",
        en="Minor rounding difference within configured tolerance (INFO_ROUNDING).",
        fix_hint_vi="Không cần sửa nếu sai số làm tròn thuộc ngưỡng kế toán cho phép.",
        fix_hint_en="Informational only; rounding variance is within configured tolerance.",
    ),
    # ------------------------------------------------------------------
    # Reconciliation reason codes (§7.7 R-*)
    # ------------------------------------------------------------------
    "R-GREEN-KEY": MessageSpec(
        code="R-GREEN-KEY",
        default_severity=Severity.INFO,
        vi="Khớp tuyệt đối theo khóa định danh cứng, tiền và ngày trong dung sai XANH.",
        en="Exact hard-key match with amount and date within GREEN tolerance.",
    ),
    "R-GREEN-NAME-TAX": MessageSpec(
        code="R-GREEN-NAME-TAX",
        default_severity=Severity.INFO,
        vi="Khớp XANH theo tên tương đồng cao (>= 0.97), trùng MST và tiền/ngày XANH.",
        en="GREEN match via high name similarity (>= 0.97), matching MST, and GREEN tolerances.",
    ),
    "R-YELLOW-NAME-FUZZY": MessageSpec(
        code="R-YELLOW-NAME-FUZZY",
        default_severity=Severity.WARN,
        vi="Cần duyệt tay (VÀNG): khớp mờ theo tên đối tượng.",
        en="Manual review (YELLOW): matched via fuzzy name similarity.",
    ),
    "R-YELLOW-AMOUNT-SMALL": MessageSpec(
        code="R-YELLOW-AMOUNT-SMALL",
        default_severity=Severity.WARN,
        vi="Cần duyệt tay (VÀNG): chênh lệch số tiền nhỏ nằm trong dung sai VÀNG.",
        en="Manual review (YELLOW): minor amount difference within YELLOW tolerance.",
    ),
    "R-YELLOW-DATE-SHIFT": MessageSpec(
        code="R-YELLOW-DATE-SHIFT",
        default_severity=Severity.WARN,
        vi="Cần duyệt tay (VÀNG): lệch ngày trong dung sai cho phép.",
        en="Manual review (YELLOW): date shifted within allowed day tolerance.",
    ),
    "R-YELLOW-MULTI-CANDIDATE": MessageSpec(
        code="R-YELLOW-MULTI-CANDIDATE",
        default_severity=Severity.WARN,
        vi="Cần duyệt tay (VÀNG): có nhiều ứng viên cạnh tranh sát điểm nhau.",
        en="Manual review (YELLOW): multiple competing candidates within ambiguity margin.",
    ),
    "R-YELLOW-LEGAL-FORM": MessageSpec(
        code="R-YELLOW-LEGAL-FORM",
        default_severity=Severity.WARN,
        vi="Cần duyệt tay (VÀNG): trùng tên lõi nhưng khác loại hình pháp lý (TNHH/CP).",
        en="Manual review (YELLOW): matching core name but differing company legal form.",
    ),
    "R-RED-MISSING-IN-A": MessageSpec(
        code="R-RED-MISSING-IN-A",
        default_severity=Severity.ERROR,
        vi="Không khớp (ĐỎ): dòng có ở nguồn B nhưng thiếu ở nguồn A.",
        en="Unmatched (RED): record present in source B is missing from source A.",
    ),
    "R-RED-MISSING-IN-B": MessageSpec(
        code="R-RED-MISSING-IN-B",
        default_severity=Severity.ERROR,
        vi="Không khớp (ĐỎ): dòng có ở nguồn A nhưng thiếu ở nguồn B.",
        en="Unmatched (RED): record present in source A is missing from source B.",
    ),
    "R-RED-AMOUNT-MISMATCH": MessageSpec(
        code="R-RED-AMOUNT-MISMATCH",
        default_severity=Severity.ERROR,
        vi="Không khớp (ĐỎ): chênh lệch số tiền vượt ngưỡng dung sai VÀNG.",
        en="Mismatch (RED): amount discrepancy exceeds YELLOW tolerance.",
    ),
    "R-RED-DUPLICATE": MessageSpec(
        code="R-RED-DUPLICATE",
        default_severity=Severity.ERROR,
        vi="Không khớp (ĐỎ): phát hiện bản ghi trùng lặp tranh chấp cùng mục tiêu.",
        en="Mismatch (RED): duplicate record competing for reconciliation.",
    ),
    "R-RED-REPLACED-OR-CANCELLED": MessageSpec(
        code="R-RED-REPLACED-OR-CANCELLED",
        default_severity=Severity.ERROR,
        vi="Không khớp (ĐỎ): hóa đơn gốc đã bị thay thế hoặc hủy.",
        en="Mismatch (RED): underlying invoice has been replaced or cancelled.",
    ),
    "R-RED-LOW-SCORE": MessageSpec(
        code="R-RED-LOW-SCORE",
        default_severity=Severity.ERROR,
        vi="Không khớp (ĐỎ): điểm tương đồng dưới ngưỡng tối thiểu.",
        en="Unmatched (RED): composite similarity score below minimum threshold.",
    ),
    # ------------------------------------------------------------------
    # Reconciliation review sheet codes (RV01 - RV05)
    # ------------------------------------------------------------------
    "RV01_REVIEW_HASH_MISMATCH": MessageSpec(
        code="RV01_REVIEW_HASH_MISMATCH",
        default_severity=Severity.ERROR,
        vi=(
            "Từ chối áp dụng file duyệt: thiếu hoặc lệch mã băm SHA-256 đầu vào "
            "so với kết quả đối soát."
        ),
        en=(
            "Refused to apply review workbook: missing or mismatched SHA-256 input hash "
            "against reconciliation result."
        ),
        fix_hint_vi=(
            "Xuất lại báo cáo --review-sheet mới nhất từ đúng lần chạy đối soát rồi duyệt lại."
        ),
        fix_hint_en=(
            "Re-export a fresh --review-sheet workbook from the matching reconciliation run."
        ),
    ),
    "RV02_REVIEW_INVALID_DECISION": MessageSpec(
        code="RV02_REVIEW_INVALID_DECISION",
        default_severity=Severity.WARN,
        vi="Quyết định duyệt '{decision}' không hợp lệ; giữ nguyên trạng thái VÀNG.",
        en="Invalid review decision '{decision}'; row kept as YELLOW.",
        fix_hint_vi="Chọn một trong 3 giá trị: Chấp nhận, Từ chối, hoặc Sửa tay.",
        fix_hint_en="Choose one of: Chấp nhận (Accept), Từ chối (Reject), or Sửa tay (Manual fix).",
    ),
    "RV03_REVIEW_INVALID_MATCH_ID": MessageSpec(
        code="RV03_REVIEW_INVALID_MATCH_ID",
        default_severity=Severity.WARN,
        vi="Match ID '{match_id}' thiếu, không tồn tại hoặc bị trùng lặp; bỏ qua dòng duyệt.",
        en="Match ID '{match_id}' is missing, unknown, not YELLOW, or duplicated; row ignored.",
        fix_hint_vi="Không sửa hoặc nhân bản cột Match ID trên sheet Vàng.",
        fix_hint_en="Do not edit or duplicate the Match ID column on the YELLOW review sheet.",
    ),
    "RV04_REVIEW_MANUAL_FIX_REJECTED": MessageSpec(
        code="RV04_REVIEW_MANUAL_FIX_REJECTED",
        default_severity=Severity.WARN,
        vi="Từ chối lệnh Sửa tay cho '{match_id}': {reason}; giữ nguyên trạng thái VÀNG.",
        en="Manual fix rejected for '{match_id}': {reason}; kept as YELLOW.",
        fix_hint_vi="Nhập đúng Row ID dạng A-000001 hoặc B-000001 trỏ tới dòng khả dụng duy nhất.",
        fix_hint_en=(
            "Enter a valid Row ID (A-000001 or B-000001) pointing to an available unique row."
        ),
    ),
    "RV05_REVIEW_FILE_INVALID": MessageSpec(
        code="RV05_REVIEW_FILE_INVALID",
        default_severity=Severity.ERROR,
        vi="File duyệt .xlsx không hợp lệ, vượt giới hạn an toàn hoặc không thể đọc: {reason}.",
        en="Review .xlsx file is invalid, exceeds safety limits, or cannot be read: {reason}.",
        fix_hint_vi="Kiểm tra file .xlsx duyệt và đóng file nếu đang mở trong Excel.",
        fix_hint_en="Inspect the review .xlsx file and close it if locked by Excel.",
    ),
}


def get_message_spec(code: str) -> MessageSpec:
    """Look up a registered diagnostic MessageSpec by exact code."""
    try:
        return MESSAGE_REGISTRY[code]
    except KeyError as exc:
        raise ConfigurationError(f"Unknown diagnostic code: {code}") from exc


def format_message(
    code: str,
    lang: Literal["vi", "en"] = "vi",
    **params: object,
) -> str:
    """Format a localized diagnostic message for `code` using safe placeholder substitution."""
    spec = get_message_spec(code)
    template = spec.vi if lang == "vi" else spec.en
    if not params:
        return template
    return template.format_map(_SafeFormatMap(params))


def build_finding(
    code: str,
    *,
    severity: Severity | None = None,
    evidence: dict[str, str] | None = None,
    source_ref: str = "",
    message_vi: str | None = None,
    message_en: str | None = None,
    **params: object,
) -> Finding:
    """Construct an immutable `Finding` from `MESSAGE_REGISTRY` with optional overrides."""
    spec = get_message_spec(code)
    resolved_vi = message_vi if message_vi is not None else format_message(code, "vi", **params)
    resolved_en = message_en if message_en is not None else format_message(code, "en", **params)
    return Finding(
        code=spec.code,
        severity=severity if severity is not None else spec.default_severity,
        message_vi=resolved_vi,
        message_en=resolved_en,
        evidence=dict(evidence) if evidence is not None else {},
        fix_hint_vi=spec.fix_hint_vi,
        fix_hint_en=spec.fix_hint_en,
        source_ref=source_ref,
    )
