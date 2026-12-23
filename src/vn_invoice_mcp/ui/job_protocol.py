"""JSON IPC job protocol, symlink/reparse guards, and safe report opener (zero float)."""

from __future__ import annotations

import json
import os
import secrets
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.exporters import SUPPORTED_FORMATS

JOB_SCHEMA_VERSION = "vninv-job-v1"
MAX_JOB_REQUEST_BYTES = 65_536
ALLOWED_OPEN_EXTENSIONS: frozenset[str] = frozenset({".xlsx", ".csv", ".json", ".md"})
BUILTIN_PROFILE_CHOICES: tuple[str, ...] = (
    "auto",
    "monthly_sheet",
    "standard_table",
    "airline_statement",
    "invoice_request",
)
BUILTIN_BANK_PROFILE_CHOICES: tuple[str, ...] = ("auto", "vcb", "tcb", "mb", "acb", "bidv")
FLOW_MODE_CHOICES: tuple[str, ...] = ("payable", "receivable", "auto")
EXPORT_TARGET_CHOICES: tuple[str, ...] = ("misa", "fast", "vat-schedule", "vat_schedule")
GRANULARITY_CHOICES: tuple[str, ...] = ("line", "invoice")
_VALID_FAIL_ON: frozenset[str] = frozenset({"error", "warn", "never"})
_ALLOWED_REQUEST_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "action",
        "xml_paths",
        "excel_path",
        "bank_path",
        "bank_profile",
        "flow_mode",
        "early_pay_days",
        "payment_lag_days",
        "fee_tol_vnd",
        "max_group_size",
        "max_installments",
        "profile_name",
        "profile_path",
        "report_xlsx",
        "state_file",
        "out_dir",
        "out_path",
        "formats",
        "review_sheet",
        "deterministic",
        "overwrite",
        "strict",
        "fail_on",
        "shadow_rows",
        "shadow_seed",
        "payroll_path",
        "period",
        "c12_path",
        "d02_path",
        "batch_payroll_path",
        "region",
        "bhxh_cap_vnd",
        "bhtn_cap_vnd",
        "amount_tol_vnd",
        "export_target",
        "granularity",
        "non_cash_threshold_vnd",
        "bank_recon_json",
    }
)


class JobAction(StrEnum):
    """Explicit allowlist of actions accepted by the headless UI controller & IPC protocol."""

    AUDIT = "audit"
    RECON = "recon"
    RECON_3WAY = "recon_3way"
    RECON_CNB = "recon_cnb"
    EXPORT_ACCOUNTING = "export_accounting"
    APPLY_REVIEW = "apply_review"
    SHADOW = "shadow"
    SHADOW_CNB = "shadow_cnb"


class JobProtocolError(Exception):
    """Structured IPC validation/safety error carrying exit code and Vietnamese message."""

    def __init__(self, exit_code: int, message_vi: str) -> None:
        super().__init__(message_vi)
        self.exit_code = exit_code
        self.message_vi = message_vi


@dataclass(frozen=True, slots=True)
class JobRequest:
    """Validated IPC job request with strict allowlist fields (no raw CLI flags)."""

    action: JobAction
    schema_version: str = JOB_SCHEMA_VERSION
    xml_paths: tuple[str, ...] = ()
    excel_path: str | None = None
    bank_path: str | None = None
    bank_profile: str = "auto"
    flow_mode: str = "payable"
    early_pay_days: int = 3
    payment_lag_days: int = 45
    fee_tol_vnd: str = "11000"
    max_group_size: int = 6
    max_installments: int = 4
    profile_name: str = "auto"
    profile_path: str | None = None
    report_xlsx: str | None = None
    state_file: str | None = None
    out_dir: str | None = None
    out_path: str | None = None
    formats: tuple[str, ...] = SUPPORTED_FORMATS
    review_sheet: bool = True
    deterministic: bool = False
    overwrite: bool = False
    strict: bool = False
    fail_on: str = "error"
    shadow_rows: int = 12
    shadow_seed: int = 42
    payroll_path: str | None = None
    period: str | None = None
    c12_path: str | None = None
    d02_path: str | None = None
    batch_payroll_path: str | None = None
    region: int = 1
    bhxh_cap_vnd: str | None = None
    bhtn_cap_vnd: str | None = None
    amount_tol_vnd: str = "1000"
    export_target: str | None = None
    granularity: str = "line"
    non_cash_threshold_vnd: str = "5000000"
    bank_recon_json: str | None = None


@dataclass(frozen=True, slots=True)
class JobResult:
    """Immutable IPC job result serialized atomically to `job_result.json`."""

    schema_version: str = JOB_SCHEMA_VERSION
    ok: bool = True
    exit_code: int = EXIT_OK
    action: str = ""
    summary: dict[str, str | int | bool] = field(default_factory=dict)
    output_paths: tuple[str, ...] = ()
    message_vi: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dict representation."""
        return {
            "schema_version": self.schema_version,
            "ok": self.ok,
            "exit_code": self.exit_code,
            "action": self.action,
            "summary": dict(self.summary),
            "output_paths": list(self.output_paths),
            "message_vi": self.message_vi,
        }


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if `path` is a symlink or Windows reparse point (Python 3.11-3.15 safe)."""
    if path.is_symlink():
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    reparse_flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    file_attrs = int(getattr(st, "st_file_attributes", 0))
    return reparse_flag != 0 and (file_attrs & reparse_flag) != 0


def _assert_not_reparse_or_symlink(path: Path, *, check_parent: bool = True) -> None:
    if _is_reparse_or_symlink(path):
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Từ chối truy cập vì đường dẫn là symlink hoặc reparse point.",
        )
    if check_parent and _is_reparse_or_symlink(path.parent):
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Từ chối truy cập vì thư mục cha là symlink hoặc reparse point.",
        )


def _decode_job_bytes(raw: bytes) -> str:
    """Deterministically decode UTF-16 (with BOM) or UTF-8 (with or without BOM)."""
    try:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16")
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Không thể giải mã nội dung job_request.json (chỉ hỗ trợ UTF-8 hoặc UTF-16).",
        ) from exc


def _require_optional_str(payload: dict[str, object], key: str) -> str | None:
    raw = payload.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise JobProtocolError(EXIT_USAGE, f"Trường '{key}' phải là chuỗi hoặc null.")
    stripped = raw.strip()
    return stripped if stripped else None


def _require_bool(payload: dict[str, object], key: str, default: bool) -> bool:
    if key not in payload:
        return default
    raw = payload[key]
    if not isinstance(raw, bool):
        raise JobProtocolError(EXIT_USAGE, f"Trường '{key}' phải là boolean.")
    return raw


def _require_int(payload: dict[str, object], key: str, default: int) -> int:
    if key not in payload:
        return default
    raw = payload[key]
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise JobProtocolError(EXIT_USAGE, f"Trường '{key}' phải là số nguyên.")
    return raw


def _parse_str_tuple(payload: dict[str, object], key: str) -> tuple[str, ...]:
    if key not in payload or payload[key] is None:
        return ()
    raw = payload[key]
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise JobProtocolError(EXIT_USAGE, f"Trường '{key}' phải là danh sách chuỗi.")
    return tuple(cleaned for item in raw if (cleaned := item.strip()))


def _parse_formats(payload: dict[str, object]) -> tuple[str, ...]:
    if "formats" not in payload or payload["formats"] is None:
        return SUPPORTED_FORMATS
    raw = payload["formats"]
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise JobProtocolError(EXIT_USAGE, "Trường 'formats' phải là danh sách chuỗi.")
    result: list[str] = []
    for item in raw:
        norm = item.strip().lower()
        if norm not in SUPPORTED_FORMATS:
            raise JobProtocolError(
                EXIT_USAGE,
                f"Định dạng báo cáo không hợp lệ: '{item}'. Chỉ hỗ trợ xlsx, json, md, csv.",
            )
        if norm not in result:
            result.append(norm)
    if not result:
        raise JobProtocolError(EXIT_USAGE, "Trường 'formats' không được để trống.")
    return tuple(result)


def read_job_request(job_path: Path) -> JobRequest:
    """Safely read, decode, and strictly validate a `job_request.json` IPC payload."""
    _assert_not_reparse_or_symlink(job_path, check_parent=True)
    if not job_path.is_file():
        raise JobProtocolError(EXIT_INPUT_ERROR, "Không tìm thấy file job_request.json.")

    try:
        file_size = os.lstat(job_path).st_size
    except OSError as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Không thể kiểm tra kích thước file job_request.json.",
        ) from exc
    if file_size > MAX_JOB_REQUEST_BYTES:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "File job_request.json vượt quá giới hạn 64 KB.",
        )

    try:
        raw = job_path.read_bytes()
    except OSError as exc:
        raise JobProtocolError(EXIT_INPUT_ERROR, "Không thể đọc file job_request.json.") from exc
    if len(raw) > MAX_JOB_REQUEST_BYTES:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "File job_request.json vượt quá giới hạn 64 KB.",
        )

    text = _decode_job_bytes(raw)
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Nội dung job_request.json không phải JSON hợp lệ.",
        ) from exc

    if not isinstance(parsed, dict):
        raise JobProtocolError(EXIT_USAGE, "Gốc của job_request.json phải là đối tượng JSON.")

    unknown_keys = sorted(str(key) for key in parsed if key not in _ALLOWED_REQUEST_KEYS)
    if unknown_keys:
        joined = ", ".join(unknown_keys)
        raise JobProtocolError(
            EXIT_USAGE,
            f"Trường không được phép trong job_request.json: {joined}.",
        )

    schema_version = parsed.get("schema_version", JOB_SCHEMA_VERSION)
    if not isinstance(schema_version, str) or schema_version != JOB_SCHEMA_VERSION:
        raise JobProtocolError(
            EXIT_USAGE,
            f"schema_version không được hỗ trợ (yêu cầu '{JOB_SCHEMA_VERSION}').",
        )

    raw_action = parsed.get("action")
    if not isinstance(raw_action, str):
        raise JobProtocolError(EXIT_USAGE, "Thiếu trường 'action' hợp lệ trong job_request.json.")
    try:
        action = JobAction(raw_action.strip().lower())
    except ValueError as exc:
        raise JobProtocolError(
            EXIT_USAGE,
            "Hành động không hợp lệ. Chỉ chấp nhận: "
            "audit, recon, recon_3way, recon_cnb, export_accounting, "
            "apply_review, shadow, shadow_cnb.",
        ) from exc

    profile_raw = parsed.get("profile_name", "auto")
    if not isinstance(profile_raw, str):
        raise JobProtocolError(EXIT_USAGE, "Trường 'profile_name' phải là chuỗi.")
    profile_name = profile_raw.strip().lower()
    if profile_name not in BUILTIN_PROFILE_CHOICES:
        raise JobProtocolError(
            EXIT_USAGE,
            f"Profile không hợp lệ: '{profile_raw}'.",
        )

    bank_prof_raw = parsed.get("bank_profile", "auto")
    if not isinstance(bank_prof_raw, str):
        raise JobProtocolError(EXIT_USAGE, "Trường 'bank_profile' phải là chuỗi.")
    bank_profile = bank_prof_raw.strip().lower()
    if bank_profile not in BUILTIN_BANK_PROFILE_CHOICES:
        raise JobProtocolError(
            EXIT_USAGE,
            f"Profile ngân hàng không hợp lệ: '{bank_prof_raw}'.",
        )

    flow_raw = parsed.get("flow_mode", "payable")
    if not isinstance(flow_raw, str):
        raise JobProtocolError(EXIT_USAGE, "Trường 'flow_mode' phải là chuỗi.")
    flow_mode = flow_raw.strip().lower()
    if flow_mode not in FLOW_MODE_CHOICES:
        raise JobProtocolError(
            EXIT_USAGE,
            "Trường 'flow_mode' chỉ chấp nhận: payable, receivable, auto.",
        )

    early_pay_days = _require_int(parsed, "early_pay_days", 3)
    payment_lag_days = _require_int(parsed, "payment_lag_days", 45)
    max_group_size = _require_int(parsed, "max_group_size", 6)
    max_installments = _require_int(parsed, "max_installments", 4)
    if early_pay_days < 0 or payment_lag_days < 0:
        raise JobProtocolError(EXIT_USAGE, "early_pay_days và payment_lag_days phải >= 0.")
    if not (2 <= max_group_size <= 12) or not (2 <= max_installments <= 12):
        raise JobProtocolError(EXIT_USAGE, "max_group_size và max_installments phải trong [2, 12].")

    fee_raw = parsed.get("fee_tol_vnd", "11000")
    if not isinstance(fee_raw, (str, int)) or isinstance(fee_raw, bool):
        raise JobProtocolError(EXIT_USAGE, "Trường 'fee_tol_vnd' phải là chuỗi hoặc số nguyên.")
    fee_tol_vnd = str(fee_raw).strip()

    fail_on_raw = parsed.get("fail_on", "error")
    if not isinstance(fail_on_raw, str):
        raise JobProtocolError(EXIT_USAGE, "Trường 'fail_on' phải là chuỗi.")
    fail_on = fail_on_raw.strip().lower()
    if fail_on not in _VALID_FAIL_ON:
        raise JobProtocolError(
            EXIT_USAGE,
            "Trường 'fail_on' chỉ chấp nhận: error, warn, never.",
        )

    shadow_rows = _require_int(parsed, "shadow_rows", 12)
    if shadow_rows < 6:
        raise JobProtocolError(EXIT_USAGE, "Trường 'shadow_rows' phải >= 6.")

    region = _require_int(parsed, "region", 1)
    if region not in (1, 2, 3, 4):
        raise JobProtocolError(EXIT_USAGE, "Trường 'region' chỉ nhận 1, 2, 3 hoặc 4.")

    def _opt_money_str(key: str, default: str | None = None) -> str | None:
        if key not in parsed or parsed[key] is None:
            return default
        raw_m = parsed[key]
        if not isinstance(raw_m, (str, int)) or isinstance(raw_m, bool):
            raise JobProtocolError(EXIT_USAGE, f"Trường '{key}' phải là chuỗi hoặc số nguyên.")
        return str(raw_m).strip()

    export_target_raw = _require_optional_str(parsed, "export_target")
    export_target: str | None = None
    if export_target_raw is not None:
        norm_t = export_target_raw.lower()
        if norm_t not in EXPORT_TARGET_CHOICES:
            raise JobProtocolError(
                EXIT_USAGE,
                "Trường 'export_target' chỉ chấp nhận: misa, fast, vat-schedule.",
            )
        export_target = norm_t

    gran_raw = parsed.get("granularity", "line")
    if not isinstance(gran_raw, str) or gran_raw.strip().lower() not in GRANULARITY_CHOICES:
        raise JobProtocolError(EXIT_USAGE, "Trường 'granularity' chỉ chấp nhận: line, invoice.")
    granularity = gran_raw.strip().lower()

    amount_tol_vnd = _opt_money_str("amount_tol_vnd", "1000") or "1000"
    non_cash_threshold_vnd = _opt_money_str("non_cash_threshold_vnd", "5000000") or "5000000"

    return JobRequest(
        action=action,
        schema_version=schema_version,
        xml_paths=_parse_str_tuple(parsed, "xml_paths"),
        excel_path=_require_optional_str(parsed, "excel_path"),
        bank_path=_require_optional_str(parsed, "bank_path"),
        bank_profile=bank_profile,
        flow_mode=flow_mode,
        early_pay_days=early_pay_days,
        payment_lag_days=payment_lag_days,
        fee_tol_vnd=fee_tol_vnd,
        max_group_size=max_group_size,
        max_installments=max_installments,
        profile_name=profile_name,
        profile_path=_require_optional_str(parsed, "profile_path"),
        report_xlsx=_require_optional_str(parsed, "report_xlsx"),
        state_file=_require_optional_str(parsed, "state_file"),
        out_dir=_require_optional_str(parsed, "out_dir"),
        out_path=_require_optional_str(parsed, "out_path"),
        formats=_parse_formats(parsed),
        review_sheet=_require_bool(parsed, "review_sheet", True),
        deterministic=_require_bool(parsed, "deterministic", False),
        overwrite=_require_bool(parsed, "overwrite", False),
        strict=_require_bool(parsed, "strict", False),
        fail_on=fail_on,
        shadow_rows=shadow_rows,
        shadow_seed=_require_int(parsed, "shadow_seed", 42),
        payroll_path=_require_optional_str(parsed, "payroll_path"),
        period=_require_optional_str(parsed, "period"),
        c12_path=_require_optional_str(parsed, "c12_path"),
        d02_path=_require_optional_str(parsed, "d02_path"),
        batch_payroll_path=_require_optional_str(parsed, "batch_payroll_path"),
        region=region,
        bhxh_cap_vnd=_opt_money_str("bhxh_cap_vnd"),
        bhtn_cap_vnd=_opt_money_str("bhtn_cap_vnd"),
        amount_tol_vnd=amount_tol_vnd,
        export_target=export_target,
        granularity=granularity,
        non_cash_threshold_vnd=non_cash_threshold_vnd,
        bank_recon_json=_require_optional_str(parsed, "bank_recon_json"),
    )


def write_job_result(result: JobResult, result_path: Path) -> Path:
    """Atomically write `job_result.json` via sibling `.tmp` + `os.replace()` and keep it."""
    _assert_not_reparse_or_symlink(result_path, check_parent=True)
    result_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = result_path.with_name(f".{result_path.name}.{secrets.token_hex(6)}.tmp")
    _assert_not_reparse_or_symlink(tmp_path, check_parent=False)
    serialized = json.dumps(result.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    replaced = False
    try:
        tmp_path.write_text(serialized, encoding="utf-8", newline="\n")
        os.replace(tmp_path, result_path)
        replaced = True
    finally:
        if not replaced and tmp_path.exists():
            tmp_path.unlink()
    return result_path


def _default_open_file(path_str: str) -> None:
    if sys.platform != "win32":
        raise OSError("Tự động mở file chỉ hỗ trợ trên Windows.")
    startfile = getattr(os, "startfile", None)
    if not callable(startfile):
        raise OSError("Hệ thống không hỗ trợ os.startfile.")
    startfile(path_str)


class SafeFileOpener:
    """Allowlist-checked local report opener blocking executables and symlinks/reparse points."""

    def __init__(self, opener: Callable[[str], None] | None = None) -> None:
        self._opener = opener if opener is not None else _default_open_file

    def validate_path(self, path: str | Path) -> Path:
        """Validate target file exists, is not a symlink/reparse point, and has safe extension."""
        candidate = Path(path)
        _assert_not_reparse_or_symlink(candidate, check_parent=True)
        if not candidate.is_file():
            raise JobProtocolError(EXIT_INPUT_ERROR, "Không tìm thấy file báo cáo cần mở.")
        if candidate.suffix.lower() not in ALLOWED_OPEN_EXTENSIONS:
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                "Chỉ cho phép mở file báo cáo có đuôi: .xlsx, .csv, .json, .md.",
            )
        return candidate

    def open_file(self, path: str | Path) -> Path:
        """Validate and open a report file via the configured opener callable."""
        validated = self.validate_path(path)
        self._opener(str(validated))
        return validated


__all__ = [
    "ALLOWED_OPEN_EXTENSIONS",
    "BUILTIN_BANK_PROFILE_CHOICES",
    "BUILTIN_PROFILE_CHOICES",
    "EXPORT_TARGET_CHOICES",
    "FLOW_MODE_CHOICES",
    "GRANULARITY_CHOICES",
    "JOB_SCHEMA_VERSION",
    "MAX_JOB_REQUEST_BYTES",
    "JobAction",
    "JobProtocolError",
    "JobRequest",
    "JobResult",
    "SafeFileOpener",
    "_is_reparse_or_symlink",
    "read_job_request",
    "write_job_result",
]
