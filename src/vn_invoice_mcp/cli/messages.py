"""Centralized bilingual (`vi`/`en`) message registry for `vninv` console & JSON output."""

from __future__ import annotations

from typing import Literal

from vn_invoice_mcp.cli.exit_codes import CliUsageError

Lang = Literal["vi", "en"]

CLI_MESSAGES: dict[str, tuple[str, str]] = {
    "err_invalid_lang": (
        "Ngôn ngữ không hợp lệ: '{value}'. Chỉ chấp nhận 'vi' hoặc 'en'.",
        "Invalid language: '{value}'. Allowed values are 'vi' or 'en'.",
    ),
    "err_invalid_format": (
        "Định dạng xuất không hợp lệ: '{fmt}'. Chỉ hỗ trợ: xlsx, json, md, csv.",
        "Invalid export format: '{fmt}'. Supported formats: xlsx, json, md, csv.",
    ),
    "err_empty_format": (
        "Danh sách --format không được để trống. Chỉ hỗ trợ: xlsx, json, md, csv.",
        "--format must not be empty. Supported formats: xlsx, json, md, csv.",
    ),
    "err_invalid_workers": (
        "Số luồng --workers phải >= 1 (nhận được: {value}).",
        "--workers must be >= 1 (got: {value}).",
    ),
    "err_invalid_fail_on": (
        "Giá trị --fail-on không hợp lệ: '{value}'. Chỉ chấp nhận: error, warn, never.",
        "Invalid --fail-on value: '{value}'. Allowed values: error, warn, never.",
    ),
    "err_crypto_missing": (
        "Thiếu gói tùy chọn xác minh chữ ký số ([crypto]: signxml, cryptography).",
        "Optional cryptographic verification extra is missing ([crypto]: signxml, cryptography).",
    ),
    "err_input_not_found": (
        "Không tìm thấy đường dẫn đầu vào: '{path}'.",
        "Input path not found: '{path}'.",
    ),
    "err_config_invalid": (
        "Cấu hình YAML không hợp lệ ({detail}).",
        "Invalid YAML configuration ({detail}).",
    ),
    "err_config_not_found": (
        "Không tìm thấy file cấu hình: '{path}'.",
        "Configuration file not found: '{path}'.",
    ),
    "err_permission_windows": (
        "Không có quyền truy cập file ({detail}). "
        "Nếu đang mở file trong Excel trên Windows, hãy đóng file rồi thử lại.",
        "Permission denied accessing file ({detail}). "
        "If the file is open in Excel on Windows, close it and try again.",
    ),
    "err_input": (
        "Lỗi đọc dữ liệu đầu vào ({detail}).",
        "Input error ({detail}).",
    ),
    "err_internal": (
        "Lỗi nội bộ không mong muốn ({detail}).",
        "Unexpected internal error ({detail}).",
    ),
    "verbose_unsafe_warning": (
        "CẢNH BÁO: Đang bật --verbose-unsafe. Đầu ra console có thể chứa đường dẫn "
        "hoặc thông tin nhạy cảm.",
        "WARNING: --verbose-unsafe is enabled. Console output may contain sensitive paths "
        "or details.",
    ),
    "parse_ok": (
        "Đã đọc {invoices} hóa đơn ({failed} file lỗi).",
        "Parsed {invoices} invoice(s) ({failed} failed file(s)).",
    ),
    "parse_strict_failed": (
        "Chế độ --strict phát hiện {issues} lỗi đọc/phân tích hoặc {failed} file lỗi.",
        "--strict detected {issues} parse issue(s) or {failed} failed file(s).",
    ),
    "audit_ok": (
        "Hoàn tất kiểm toán {invoices} hóa đơn: ERROR={errors}, WARN={warns}, INFO={infos}.",
        "Audited {invoices} invoice(s): ERROR={errors}, WARN={warns}, INFO={infos}.",
    ),
    "audit_failed_threshold": (
        "Kiểm toán vượt ngưỡng --fail-on={fail_on}: ERROR={errors}, WARN={warns}, INFO={infos}.",
        "Audit exceeded --fail-on={fail_on}: ERROR={errors}, WARN={warns}, INFO={infos}.",
    ),
    "col_metric": ("Chỉ tiêu", "Metric"),
    "col_value": ("Giá trị", "Value"),
    "title_parse_summary": (
        "Tóm tắt đọc hóa đơn điện tử",
        "E-Invoice Parse Summary",
    ),
    "title_audit_summary": (
        "Tóm tắt kiểm toán hóa đơn điện tử",
        "E-Invoice Audit Summary",
    ),
    "lbl_files_seen": ("Tổng số file quét", "Files seen"),
    "lbl_xml_files": ("Số file XML", "XML files"),
    "lbl_skipped_non_xml": ("File không phải XML đã bỏ qua", "Skipped non-XML files"),
    "lbl_invoices_parsed": ("Số hóa đơn đã đọc", "Invoices parsed"),
    "lbl_failed_files": ("Số file lỗi", "Failed files"),
    "lbl_parse_issues": ("Số lỗi/cảnh báo đọc", "Parse/load issues"),
    "lbl_clean_invoices": ("Hóa đơn sạch (PASS)", "Clean invoices (PASS)"),
    "lbl_error_count": ("Tổng lỗi ERROR", "ERROR findings"),
    "lbl_warn_count": ("Tổng cảnh báo WARN", "WARN findings"),
    "lbl_info_count": ("Tổng thông tin INFO", "INFO findings"),
    "lbl_replaced_count": ("Hóa đơn gốc bị thay thế", "Replaced root invoices"),
    "lbl_total_payable_vnd": ("Tổng thanh toán hiệu lực (VND)", "Active total payable (VND)"),
    "lbl_out_dir": ("Thư mục xuất", "Output directory"),
    "lbl_written_files": ("File đã ghi", "Written files"),
    "err_recon_missing_ab": (
        "Lệnh `vninv recon` bắt buộc truyền cả --a và --b.",
        "`vninv recon` requires both --a and --b.",
    ),
    "err_recon_review_needs_out": (
        "Bật --review-sheet bắt buộc phải truyền --out DIR.",
        "--review-sheet requires --out DIR.",
    ),
    "err_recon_state_invalid": (
        "File trạng thái recon_state.json không hợp lệ ({detail}).",
        "Invalid recon_state.json file ({detail}).",
    ),
    "err_recon_state_missing": (
        "Không tìm thấy file trạng thái: '{path}'.",
        "State file not found: '{path}'.",
    ),
    "err_recon_state_mismatch": (
        "Mã state_token trong báo cáo .xlsx không khớp hoặc thiếu so với recon_state.json "
        "({detail}).",
        "Report .xlsx state_token is missing or does not match recon_state.json ({detail}).",
    ),
    "err_recon_review_failed": (
        "Không thể áp dụng kết quả duyệt ({detail}).",
        "Failed to apply review decisions ({detail}).",
    ),
    "err_profile_exists": (
        "File profile '{path}' đã tồn tại. Dùng --overwrite để ghi đè.",
        "Profile file '{path}' already exists. Use --overwrite to replace it.",
    ),
    "err_source_no_profile": (
        "Không thể tự suy ra profile cột cho file '{path}'. Hãy truyền --profile-a/--profile-b.",
        "Could not infer column profile for '{path}'. Please pass --profile-a/--profile-b.",
    ),
    "recon_ok": (
        "Hoàn tất đối soát: Xanh={green}, Vàng={yellow}, Đỏ={red}.",
        "Reconciliation complete: GREEN={green}, YELLOW={yellow}, RED={red}.",
    ),
    "apply_review_ok": (
        "Đã áp dụng duyệt tay: Xanh={green}, Vàng={yellow}, Đỏ={red}.",
        "Applied review decisions: GREEN={green}, YELLOW={yellow}, RED={red}.",
    ),
    "profile_inspect_ok": (
        "Đã kiểm tra bố cục nguồn ({role}): {mapped} cột khớp.",
        "Inspected source layout ({role}): {mapped} mapped column(s).",
    ),
    "title_recon_summary": (
        "Tóm tắt đối soát 3 màu",
        "3-Color Reconciliation Summary",
    ),
    "title_apply_review_summary": (
        "Tóm tắt sau áp dụng duyệt tay",
        "Post-Review Reconciliation Summary",
    ),
    "title_profile_summary": (
        "Tóm tắt kiểm tra bố cục bảng tính",
        "Spreadsheet Layout Inspection",
    ),
    "lbl_green": ("Xanh (GREEN)", "GREEN"),
    "lbl_yellow": ("Vàng (YELLOW)", "YELLOW"),
    "lbl_red": ("Đỏ (RED)", "RED"),
    "lbl_total_a": ("Tổng A hiệu lực (VND)", "Active total A (VND)"),
    "lbl_total_b": ("Tổng B hiệu lực (VND)", "Active total B (VND)"),
    "lbl_total_diff": ("Chênh lệch (A - B) (VND)", "Total diff (A - B) (VND)"),
    "lbl_unexplained": ("Phần dư chưa giải thích (VND)", "Unexplained residual (VND)"),
    "lbl_state_file": ("File trạng thái", "State file"),
    "lbl_role": ("Vai trò suy luận", "Inferred role"),
    "lbl_sheet": ("Sheet đã chọn", "Selected sheet"),
    "lbl_header_row": ("Dòng tiêu đề", "Header row"),
    "lbl_columns_mapped": ("Số cột khớp", "Mapped columns"),
    "lbl_profile_written": ("File profile đã ghi", "Profile file written"),
}


def validate_lang(raw: str) -> Lang:
    """Validate `--lang` option value and return canonical `'vi'` or `'en'`."""
    cleaned = raw.strip().lower()
    if cleaned == "vi":
        return "vi"
    if cleaned == "en":
        return "en"
    raise CliUsageError(msg("err_invalid_lang", "vi", value=raw))


def msg(key: str, lang: Lang = "vi", **kwargs: object) -> str:
    """Return formatted bilingual CLI message for `key` and `lang`."""
    vi_tpl, en_tpl = CLI_MESSAGES[key]
    template = vi_tpl if lang == "vi" else en_tpl
    if not kwargs:
        return template
    return template.format(**kwargs)


__all__ = ["CLI_MESSAGES", "Lang", "msg", "validate_lang"]
