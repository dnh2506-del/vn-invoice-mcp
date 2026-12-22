"""Fixed MCP error catalog and leak-proof exception mapping.

Never forwards raw `str(exc)` from lxml, openpyxl, pydantic, or OS exceptions to clients.
Every client-facing error carries only a fixed catalog code, bilingual message, and an optional
allow-listed `reason_code`.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class McpErrorCode(StrEnum):
    """Allow-listed error codes exposed by the local stdio MCP server."""

    E_PATH_DENIED = "E_PATH_DENIED"
    E_READ_ONLY = "E_READ_ONLY"
    E_SHADOW_ONLY = "E_SHADOW_ONLY"
    E_REDACT_DENIED = "E_REDACT_DENIED"
    E_BUSY = "E_BUSY"
    E_TIMEOUT = "E_TIMEOUT"
    E_RUN_NOT_FOUND = "E_RUN_NOT_FOUND"
    E_RUN_INCOMPLETE = "E_RUN_INCOMPLETE"
    E_BAD_ARGUMENT = "E_BAD_ARGUMENT"
    E_INPUT_UNREADABLE = "E_INPUT_UNREADABLE"
    E_INTERNAL = "E_INTERNAL"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    """Immutable bilingual specification for an MCP error code."""

    code: McpErrorCode
    message_en: str
    message_vi: str


ERROR_CATALOG: dict[McpErrorCode, ErrorSpec] = {
    McpErrorCode.E_PATH_DENIED: ErrorSpec(
        code=McpErrorCode.E_PATH_DENIED,
        message_en="Path denied by MCP sandbox policy.",
        message_vi="Đường dẫn bị từ chối bởi chính sách sandbox MCP.",
    ),
    McpErrorCode.E_READ_ONLY: ErrorSpec(
        code=McpErrorCode.E_READ_ONLY,
        message_en="Write operation denied because server is running in read-only mode.",
        message_vi="Thao tác ghi bị từ chối do máy chủ đang ở chế độ chỉ đọc.",
    ),
    McpErrorCode.E_SHADOW_ONLY: ErrorSpec(
        code=McpErrorCode.E_SHADOW_ONLY,
        message_en="Access denied: --shadow-only requires a valid synthetic shadow manifest.",
        message_vi=(
            "Truy cập bị từ chối: chế độ --shadow-only yêu cầu manifest dữ liệu giả hợp lệ."
        ),
    ),
    McpErrorCode.E_REDACT_DENIED: ErrorSpec(
        code=McpErrorCode.E_REDACT_DENIED,
        message_en=(
            "Unredacted output (redact='off') requires verified synthetic sources "
            "or explicit --i-understand-data-leaves-machine opt-in."
        ),
        message_vi=(
            "Không được trả dữ liệu chưa che (redact='off') khi nguồn chưa xác minh là shadow "
            "và chưa bật cờ --i-understand-data-leaves-machine."
        ),
    ),
    McpErrorCode.E_BUSY: ErrorSpec(
        code=McpErrorCode.E_BUSY,
        message_en="Server is busy executing the maximum number of concurrent tools.",
        message_vi="Máy chủ đang bận vì đạt số tool chạy đồng thời tối đa.",
    ),
    McpErrorCode.E_TIMEOUT: ErrorSpec(
        code=McpErrorCode.E_TIMEOUT,
        message_en="Tool execution exceeded the configured timeout.",
        message_vi="Thực thi tool vượt quá thời gian giới hạn cấu hình.",
    ),
    McpErrorCode.E_RUN_NOT_FOUND: ErrorSpec(
        code=McpErrorCode.E_RUN_NOT_FOUND,
        message_en="Run ID not found in memory (expired or never existed).",
        message_vi="Không tìm thấy run_id trong bộ nhớ (đã bị loại hoặc không tồn tại).",
    ),
    McpErrorCode.E_RUN_INCOMPLETE: ErrorSpec(
        code=McpErrorCode.E_RUN_INCOMPLETE,
        message_en="Stored run was truncated at max_run_items; detailed lookup is unavailable.",
        message_vi="Kết quả lưu trong RAM bị cắt tại max_run_items; không thể truy xuất chi tiết.",
    ),
    McpErrorCode.E_BAD_ARGUMENT: ErrorSpec(
        code=McpErrorCode.E_BAD_ARGUMENT,
        message_en="Invalid tool argument.",
        message_vi="Tham số gọi tool không hợp lệ.",
    ),
    McpErrorCode.E_INPUT_UNREADABLE: ErrorSpec(
        code=McpErrorCode.E_INPUT_UNREADABLE,
        message_en="Input file or archive could not be read safely.",
        message_vi="Không thể đọc an toàn file hoặc file nén đầu vào.",
    ),
    McpErrorCode.E_INTERNAL: ErrorSpec(
        code=McpErrorCode.E_INTERNAL,
        message_en="Internal server error.",
        message_vi="Lỗi nội bộ máy chủ MCP.",
    ),
}

# Fixed reason codes safe to surface alongside an error code (no raw input or exception text).
REASON_CATALOG: dict[str, tuple[str, str]] = {
    "empty_path": ("Path must not be empty.", "Đường dẫn không được rỗng."),
    "control_or_format_char": (
        "Path contains forbidden control or format characters.",
        "Đường dẫn chứa ký tự điều khiển hoặc định dạng bị cấm.",
    ),
    "unc_or_device_path": (
        "UNC and device paths are forbidden.",
        "Đường dẫn UNC và device path bị cấm.",
    ),
    "ntfs_ads": (
        "NTFS Alternate Data Streams are forbidden.",
        "Luồng dữ liệu thay thế NTFS (ADS) bị cấm.",
    ),
    "reserved_device_name": (
        "Path contains a reserved Windows device name.",
        "Đường dẫn chứa tên thiết bị Windows bị dành riêng.",
    ),
    "invalid_write_path": (
        "Output path format is invalid.",
        "Định dạng đường dẫn ghi không hợp lệ.",
    ),
    "invalid_segment": (
        "Path segment is invalid or traverses parent directory.",
        "Đoạn đường dẫn không hợp lệ hoặc vượt thư mục cha.",
    ),
    "outside_roots": (
        "Resolved path is outside configured roots.",
        "Đường dẫn sau chuẩn hóa nằm ngoài phạm vi --roots.",
    ),
    "path_not_found": ("Target path does not exist.", "Đường dẫn đích không tồn tại."),
    "expected_file": ("Expected a regular file path.", "Cần đường dẫn tới file thường."),
    "expected_directory": ("Expected a directory path.", "Cần đường dẫn tới thư mục."),
    "unsupported_file_type": (
        "Unsupported filesystem entry type.",
        "Loại đối tượng hệ thống file không được hỗ trợ.",
    ),
    "disallowed_extension": (
        "File extension is not in the allowlist.",
        "Phần mở rộng file không nằm trong danh sách cho phép.",
    ),
    "file_too_large": (
        "File exceeds max_file_bytes limit.",
        "File vượt quá giới hạn max_file_bytes.",
    ),
    "symlink_escape": (
        "Symlink or reparse point escapes allowed roots.",
        "Symlink hoặc reparse point trỏ ra ngoài phạm vi cho phép.",
    ),
    "target_exists": (
        "Target path already exists (no-overwrite policy).",
        "Đường dẫn đích đã tồn tại (chính sách không ghi đè).",
    ),
    "parent_not_found": (
        "Output parent directory does not exist.",
        "Thư mục cha của đường dẫn ghi không tồn tại.",
    ),
    "read_only_mode": ("Server is in read-only mode.", "Máy chủ đang ở chế độ chỉ đọc."),
    "bad_zip": ("Archive is corrupted or unreadable.", "File nén bị hỏng hoặc không đọc được."),
    "zip_slip": (
        "Archive entry attempts path traversal or symlink escape.",
        "Mục trong file nén tìm cách vượt thư mục hoặc chứa symlink.",
    ),
    "zip_bomb": (
        "Archive exceeds safe expansion limits.",
        "File nén vượt giới hạn giải nén an toàn.",
    ),
    "manifest_missing": (
        "shadow.manifest.json was not found within allowed roots.",
        "Không tìm thấy shadow.manifest.json trong phạm vi --roots.",
    ),
    "manifest_invalid": (
        "shadow.manifest.json is invalid or is_synthetic is not True.",
        "shadow.manifest.json không hợp lệ hoặc is_synthetic không phải True.",
    ),
    "hash_mismatch": (
        "File SHA-256 does not match shadow.manifest.json.",
        "SHA-256 của file không khớp shadow.manifest.json.",
    ),
    "unlisted_file": (
        "Dataset contains files or directories not listed in shadow.manifest.json.",
        "Thư mục dữ liệu chứa file hoặc thư mục không nằm trong shadow.manifest.json.",
    ),
    "symlink_in_manifest_path": (
        "Symlink or reparse point detected on manifest path.",
        "Phát hiện symlink hoặc reparse point trên đường dẫn manifest.",
    ),
    "real_id_detected": (
        "Non-synthetic tax ID or CCCD detected in structured field.",
        "Phát hiện MST hoặc CCCD không phải giả lập trong trường có cấu trúc.",
    ),
    "toctou_hash_mismatch": (
        "File changed while being read (hash verification failed).",
        "File bị thay đổi trong lúc đọc (xác minh hash thất bại).",
    ),
    "shadow_generate_disabled": (
        "generate_shadow_data is disabled under --shadow-only.",
        "generate_shadow_data bị vô hiệu hóa ở chế độ --shadow-only.",
    ),
    "invalid_run_id": (
        "run_id does not match required format.",
        "run_id không đúng định dạng yêu cầu.",
    ),
    "unredacted_not_allowed": (
        "Unredacted output is denied by current server policy.",
        "Chính sách máy chủ hiện tại từ chối trả dữ liệu chưa che.",
    ),
    "staging_commit_failed": (
        "Atomic directory commit failed without overwriting target.",
        "Không thể hoàn tất đổi tên thư mục tạm an toàn.",
    ),
    "invalid_argument": (
        "Argument value is out of range or malformed.",
        "Giá trị tham số không hợp lệ hoặc vượt giới hạn.",
    ),
    "CNB001_UNSUPPORTED_PERIOD_CAP": (
        "Default BHXH/BHTN caps are unavailable for periods before 2026-01; pass overrides.",
        "Không có trần BHXH/BHTN mặc định cho kỳ trước 2026-01; hãy truyền override.",
    ),
    "EXP006_UNSUPPORTED_TARGET": (
        "Unsupported accounting export target; expected misa, fast, or vat-schedule.",
        "Hệ thống kế toán đích không hỗ trợ; chỉ nhận misa, fast hoặc vat-schedule.",
    ),
    "EXP007_INVALID_BANK_RECON_JSON": (
        "Bank reconciliation JSON does not match ThreeWayResult schema from recon-3way.",
        "File JSON đối soát ngân hàng không đúng định dạng ThreeWayResult từ recon-3way.",
    ),
}


class McpToolError(Exception):
    """Structured MCP boundary error guaranteed free of raw external exception messages."""

    def __init__(self, code: McpErrorCode, *, reason_code: str | None = None) -> None:
        self.code = code
        self.reason_code = reason_code if reason_code in REASON_CATALOG else None
        super().__init__(ERROR_CATALOG[code].message_en)


def map_exception_to_error(exc: BaseException) -> McpToolError:
    """Convert any exception to a sanitized `McpToolError` without forwarding `str(exc)`."""
    if isinstance(exc, McpToolError):
        return exc
    if isinstance(exc, TimeoutError):
        return McpToolError(McpErrorCode.E_TIMEOUT)
    if isinstance(exc, (OSError, zipfile.BadZipFile)):
        return McpToolError(McpErrorCode.E_INPUT_UNREADABLE)
    return McpToolError(McpErrorCode.E_INTERNAL)


def format_error_payload(err: McpToolError) -> dict[str, Any]:
    """Render a `McpToolError` into a fixed JSON-safe dictionary."""
    spec = ERROR_CATALOG[err.code]
    payload: dict[str, Any] = {
        "error": True,
        "code": spec.code.value,
        "message_en": spec.message_en,
        "message_vi": spec.message_vi,
    }
    if err.reason_code is not None:
        reason_en, reason_vi = REASON_CATALOG[err.reason_code]
        payload["reason_code"] = err.reason_code
        payload["reason_en"] = reason_en
        payload["reason_vi"] = reason_vi
    return payload
