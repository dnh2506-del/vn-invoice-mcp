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
    "err_invalid_k": (
        "Giá trị --k phải là số nguyên >= 2 (nhận được: {value}).",
        "--k must be an integer >= 2 (got: {value}).",
    ),
    "err_invalid_dp_epsilon": (
        "Giá trị --dp-epsilon phải là số thập phân hữu hạn > 0 (nhận được: '{value}').",
        "--dp-epsilon must be a finite decimal > 0 (got: '{value}').",
    ),
    "err_invalid_rows": (
        "Giá trị --rows phải >= {min_rows} (nhận được: {value}).",
        "--rows must be >= {min_rows} (got: {value}).",
    ),
    "err_invalid_shadow_kind": (
        "Loại shadow không hợp lệ: '{value}'. Chỉ hỗ trợ: invoices, excel, sql, recon-pair.",
        "Invalid shadow kind: '{value}'. Supported: invoices, excel, sql, recon-pair.",
    ),
    "err_invalid_ref_date": (
        "Ngày --reference-date không hợp lệ: '{value}' (định dạng YYYY-MM-DD).",
        "Invalid --reference-date: '{value}' (expected YYYY-MM-DD).",
    ),
    "err_shadow_profile_required": (
        "Lệnh `shadow generate {kind}` bắt buộc truyền --profile FILE.",
        "`shadow generate {kind}` requires --profile FILE.",
    ),
    "err_shadow_out_exists": (
        "Đường dẫn đích '{path}' không hợp lệ hoặc đã tồn tại. Dùng --overwrite để ghi đè.",
        "Destination '{path}' is invalid or already exists. Use --overwrite to replace it.",
    ),
    "err_shadow_profile_leak": (
        "Bộ quét rò rỉ chặn ghi profile.json do phát hiện dấu hiệu dữ liệu nhạy cảm.",
        "Profile leak scanner blocked writing profile.json due to potential sensitive data.",
    ),
    "err_shadow_leak_failed": (
        "Kiểm tra rò rỉ KHÔNG ĐẠT ({failures} lỗi, {warnings} cảnh báo).",
        "Leak verification FAILED ({failures} failure(s), {warnings} warning(s)).",
    ),
    "err_shadow_fidelity_failed": (
        "Kiểm tra độ trung thực thống kê KHÔNG ĐẠT ({passed}/{total} tiêu chí đạt).",
        "Fidelity verification FAILED ({passed}/{total} check(s) passed).",
    ),
    "err_doctor_failed": (
        "Môi trường thiếu thành phần bắt buộc hoặc không đạt kiểm tra.",
        "Environment is missing required components or failed health checks.",
    ),
    "err_guard_blocked": (
        "Phát hiện {count} vi phạm dữ liệu nhạy cảm trong file staged.",
        "Detected {count} sensitive data violation(s) in staged files.",
    ),
    "shadow_profile_ok": (
        "Đã tạo profile thống kê an toàn tại '{path}'.",
        "Generated privacy-safe statistical profile at '{path}'.",
    ),
    "shadow_gen_ok": (
        "Đã sinh dữ liệu shadow ({kind}, seed={seed}, leak_checked={leak_checked}).",
        "Generated shadow data ({kind}, seed={seed}, leak_checked={leak_checked}).",
    ),
    "shadow_gen_leak_failed": (
        "Đã sinh dữ liệu shadow nhưng kiểm tra rò rỉ KHÔNG ĐẠT (seed={seed}).",
        "Generated shadow data, but leak verification FAILED (seed={seed}).",
    ),
    "shadow_fidelity_ok": (
        "Kiểm tra độ trung thực thống kê ĐẠT ({passed}/{total} tiêu chí).",
        "Fidelity verification PASSED ({passed}/{total} check(s)).",
    ),
    "shadow_leak_ok": (
        "Kiểm tra rò rỉ ĐẠT (0 lỗi, {warnings} cảnh báo).",
        "Leak verification PASSED (0 failures, {warnings} warning(s)).",
    ),
    "doctor_ok": (
        "Môi trường sẵn sàng chạy vn-invoice-mcp.",
        "Environment is ready for vn-invoice-mcp.",
    ),
    "init_ok": (
        "Đã khởi tạo cấu hình mẫu và .gitignore an toàn.",
        "Initialized sample configs and safe .gitignore.",
    ),
    "init_hook_hint": (
        "Cài đặt pre-commit hook thủ công (khi sẵn sàng): "
        "cp pre-commit.sample .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit",
        "To install the pre-commit hook manually: "
        "cp pre-commit.sample .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit",
    ),
    "guard_ok": (
        "Không phát hiện vi phạm dữ liệu nhạy cảm.",
        "No sensitive data violations detected.",
    ),
    "title_shadow_profile": (
        "Tóm tắt tạo Shadow Profile",
        "Shadow Profile Summary",
    ),
    "title_shadow_generate": (
        "Tóm tắt sinh dữ liệu Shadow",
        "Shadow Generation Summary",
    ),
    "title_shadow_fidelity": (
        "Tóm tắt kiểm tra độ trung thực",
        "Shadow Fidelity Verification",
    ),
    "title_shadow_leak": (
        "Tóm tắt kiểm tra rò rỉ dữ liệu",
        "Shadow Leak Verification",
    ),
    "title_doctor": (
        "Kiểm tra môi trường (vninv doctor)",
        "Environment Check (vninv doctor)",
    ),
    "title_init": (
        "Tóm tắt khởi tạo (vninv init)",
        "Initialization Summary (vninv init)",
    ),
    "lbl_tables_count": ("Số bảng trong profile", "Tables in profile"),
    "lbl_xml_structure": ("Có cấu trúc XML", "Has XML structure"),
    "lbl_k_anonymity": ("Ngưỡng k-ẩn danh", "k-anonymity"),
    "lbl_dp_enabled": ("Differential Privacy", "Differential Privacy"),
    "lbl_alias_columns": ("Ẩn danh tên cột", "Alias columns"),
    "lbl_profile_file": ("File profile", "Profile file"),
    "lbl_shadow_kind": ("Loại dữ liệu", "Shadow kind"),
    "lbl_seed": ("Seed", "Seed"),
    "lbl_leak_checked": ("Đã kiểm rò rỉ (--against-real)", "Leak checked (--against-real)"),
    "lbl_leak_passed": ("Kết quả kiểm rò rỉ", "Leak check passed"),
    "lbl_manifest_sha": ("Manifest SHA-256", "Manifest SHA-256"),
    "lbl_checks_total": ("Tổng số tiêu chí", "Total checks"),
    "lbl_checks_passed": ("Tiêu chí đạt", "Checks passed"),
    "lbl_failures_count": ("Số lỗi", "Failures"),
    "lbl_warnings_count": ("Số cảnh báo", "Warnings"),
    "lbl_created": ("File đã tạo", "Created files"),
    "lbl_skipped": ("File giữ nguyên", "Skipped existing files"),
    "lbl_gitignore": ("Dòng thêm vào .gitignore", "Lines added to .gitignore"),
    "lbl_hook_sample": ("File hook mẫu", "Sample hook file"),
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
