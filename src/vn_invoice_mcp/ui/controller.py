"""Headless UI controller orchestrating audit, recon, apply-review, and shadow jobs."""

from __future__ import annotations

import os
import queue
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

from vn_invoice_mcp.audit.engine import audit_paths
from vn_invoice_mcp.audit.report import write_audit_reports
from vn_invoice_mcp.audit.rules import AuditConfig, AuditToleranceConfig
from vn_invoice_mcp.cli.exit_codes import (
    EXIT_FINDINGS,
    EXIT_INPUT_ERROR,
    EXIT_INTERNAL_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    CliInputError,
    CliUsageError,
)
from vn_invoice_mcp.cli.exporters import AUDIT_OUTPUT_FILENAMES, RECON_OUTPUT_FILENAMES
from vn_invoice_mcp.cli.out_dir import ClockFn, resolve_out_dir
from vn_invoice_mcp.cli.output import redact_path_display
from vn_invoice_mcp.cli.parse_cmd import common_base_dir
from vn_invoice_mcp.cli.recon_state import (
    RECON_STATE_FILENAME,
    read_recon_state,
    write_recon_state,
)
from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.core.text import fold_diacritics
from vn_invoice_mcp.einvoice.loader import LoadOptions, load_invoices
from vn_invoice_mcp.models.profile import SourceProfile
from vn_invoice_mcp.models.recon import ReconConfig
from vn_invoice_mcp.recon.engine import reconcile_sources
from vn_invoice_mcp.recon.explain_diff import explain_diff
from vn_invoice_mcp.recon.profiles import (
    inspect_source,
    iter_builtin_profile_yaml_texts,
    load_profile,
    load_profile_from_yaml,
)
from vn_invoice_mcp.recon.report_xlsx import (
    apply_review,
    verify_review_xlsx_state_token,
    write_recon_reports,
)
from vn_invoice_mcp.recon.sources import load_source
from vn_invoice_mcp.shadow.gen_excel import generate_recon_pair
from vn_invoice_mcp.shadow.gen_numeric import DEFAULT_REFERENCE_DATE
from vn_invoice_mcp.shadow.manifest import repack_xlsx_deterministic
from vn_invoice_mcp.ui.job_protocol import (
    JobAction,
    JobProtocolError,
    JobRequest,
    JobResult,
    _is_reparse_or_symlink,
    read_job_request,
    write_job_result,
)

_XML_EXTS: frozenset[str] = frozenset({".xml", ".zip"})
_SPREADSHEET_EXTS: frozenset[str] = frozenset({".xlsx", ".xlsm", ".xls", ".csv"})
_CNB_SPREADSHEET_EXTS: frozenset[str] = frozenset({".xlsx", ".xls", ".csv"})
_EXCLUDED_EXPORT_JSON_NAMES: frozenset[str] = frozenset(
    {"shadow.manifest.json", "profile.json", "ground_truth.json"}
)
_CNB_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_CNB_MB_RE = re.compile(r"(?:^|_)mb(?:\d|$|_)")
_CNB_UNC_RE = re.compile(r"(?:^|_)unc(?:\d|$|_)")
_PROFILE_FILE_MAP: dict[str, str] = {
    "monthly_sheet": "example_monthly_sheet.yaml",
    "standard_table": "example_standard_table.yaml",
    "airline_statement": "example_airline_statement.yaml",
    "invoice_request": "example_invoice_request.yaml",
}
_DETERMINISTIC_CREATED_AT = "N/A (deterministic)"


_BANK_NAME_HINTS: tuple[str, ...] = (
    "sao ke",
    "saoke",
    "bank",
    "statement",
    "vcb",
    "tcb",
    "mbbank",
    "acb",
    "bidv",
)


@dataclass(frozen=True, slots=True)
class ClassifiedPaths:
    """Result of classifying dropped or CLI-supplied filesystem paths."""

    xml_paths: tuple[str, ...] = ()
    excel_paths: tuple[str, ...] = ()
    bank_paths: tuple[str, ...] = ()
    review_report_paths: tuple[str, ...] = ()
    cnb_payroll_paths: tuple[str, ...] = ()
    cnb_c12_paths: tuple[str, ...] = ()
    cnb_d02_paths: tuple[str, ...] = ()
    cnb_batch_paths: tuple[str, ...] = ()
    cnb_bank_paths: tuple[str, ...] = ()
    cnb_payroll_fallback: bool = False
    cnb_unclassified_paths: tuple[str, ...] = ()
    export_bank_json_paths: tuple[str, ...] = ()
    ignored_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UiProgressEvent:
    """Immutable progress update emitted from background worker threads."""

    action: str
    message_vi: str


@dataclass(frozen=True, slots=True)
class UiResultEvent:
    """Immutable final result emitted when a background job finishes."""

    result: JobResult


UiEvent = UiProgressEvent | UiResultEvent


def _dec_str(value: Decimal) -> str:
    if value == Decimal("0"):
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _default_clock() -> datetime:
    return datetime.now()


def _format_created_at(now_dt: datetime, *, deterministic: bool) -> str:
    if deterministic:
        return _DETERMINISTIC_CREATED_AT
    return now_dt.strftime("%Y-%m-%d %H:%M:%S")


def load_builtin_profile(name: str) -> SourceProfile | None:
    """Load one of the 4 packaged YAML profiles by logical name, or None for `'auto'`."""
    key = name.strip().lower()
    if key == "auto":
        return None
    target_filename = _PROFILE_FILE_MAP.get(key)
    if target_filename is None:
        raise JobProtocolError(EXIT_USAGE, f"Không nhận diện được profile: '{name}'.")
    for fname, yaml_text in iter_builtin_profile_yaml_texts():
        if fname == target_filename:
            return load_profile_from_yaml(yaml_text, source_name=fname)
    raise JobProtocolError(
        EXIT_INPUT_ERROR, f"Không tìm thấy profile đóng gói '{target_filename}'."
    )


def _clean_drop_path(raw: str | Path) -> str:
    cleaned = str(raw).strip().strip('"').strip("'")
    return os.path.normpath(cleaned) if cleaned else ""


def _classify_cnb_filename(stem: str) -> str | None:
    folded = fold_diacritics(stem).lower()
    norm = _CNB_NON_ALNUM_RE.sub("_", folded).strip("_")
    if any(k in norm for k in ("c12", "thong_bao", "thongbao")):
        return "c12"
    if any(k in norm for k in ("d02", "roster")):
        return "d02"
    if (
        any(
            k in norm for k in ("batch", "chi_luong", "chiluong", "uy_nhiem", "uynhiem", "disburse")
        )
        or _CNB_UNC_RE.search(norm) is not None
    ):
        return "batch"
    if (
        any(
            k in norm
            for k in (
                "bank",
                "sao_ke",
                "saoke",
                "statement",
                "vcb",
                "tcb",
                "mbbank",
                "acb",
                "bidv",
            )
        )
        or _CNB_MB_RE.search(norm) is not None
    ):
        return "bank"
    if any(k in norm for k in ("payroll", "bang_luong", "bangluong", "luong", "salary")):
        return "payroll"
    return None


def suggest_output_dir(
    input_path: str | Path,
    *,
    kind: Literal["cnb", "export"],
) -> str:
    """Suggest a Windows-normalized sibling output directory (`out_cnb` or `out_export`)."""
    folder_name = "out_cnb" if kind == "cnb" else "out_export"
    target = Path(os.path.normpath(str(input_path)))
    if target.is_dir():
        base = target.parent if target.parent != target else target
    else:
        parent = target.parent
        parent_low = parent.name.lower()
        is_cnb_sub = kind == "cnb" and (
            "cnb" in parent_low or (parent / "shadow.manifest.json").is_file()
        )
        is_export_sub = kind == "export" and parent_low == "xml"
        if is_cnb_sub or is_export_sub:
            base = parent.parent if parent.parent != parent else parent
        else:
            base = parent
    return os.path.normpath(str(base / folder_name))


def _classify_tab_cnb(cleaned_paths: Sequence[str], *, cnb_payroll_filled: bool) -> ClassifiedPaths:
    cnb_payroll_out: list[str] = []
    cnb_c12_out: list[str] = []
    cnb_d02_out: list[str] = []
    cnb_batch_out: list[str] = []
    cnb_bank_out: list[str] = []
    unclassified_out: list[str] = []
    ignored_out: list[str] = []
    candidates: list[str] = []
    seen_files: set[str] = set()

    for cleaned in cleaned_paths:
        candidate = Path(cleaned)
        if not candidate.exists():
            ignored_out.append(cleaned)
            continue
        if candidate.is_dir():
            children = sorted(
                (
                    child
                    for child in candidate.iterdir()
                    if child.is_file() and child.suffix.lower() in _CNB_SPREADSHEET_EXTS
                ),
                key=lambda p: p.name.lower(),
            )
            if not children:
                ignored_out.append(cleaned)
                continue
            for child in children:
                norm_child = os.path.normpath(str(child))
                if norm_child not in seen_files:
                    seen_files.add(norm_child)
                    candidates.append(norm_child)
            continue
        if candidate.suffix.lower() in _CNB_SPREADSHEET_EXTS:
            if cleaned not in seen_files:
                seen_files.add(cleaned)
                candidates.append(cleaned)
        else:
            ignored_out.append(cleaned)

    role_buckets: dict[str, list[str]] = {
        "c12": cnb_c12_out,
        "d02": cnb_d02_out,
        "batch": cnb_batch_out,
        "bank": cnb_bank_out,
        "payroll": cnb_payroll_out,
    }
    for file_str in candidates:
        role = _classify_cnb_filename(Path(file_str).stem)
        if role is not None:
            role_buckets[role].append(file_str)
        else:
            unclassified_out.append(file_str)

    fallback_used = False
    if len(unclassified_out) == 1 and not cnb_payroll_out and not cnb_payroll_filled:
        cnb_payroll_out.append(unclassified_out.pop())
        fallback_used = True

    return ClassifiedPaths(
        cnb_payroll_paths=tuple(cnb_payroll_out),
        cnb_c12_paths=tuple(cnb_c12_out),
        cnb_d02_paths=tuple(cnb_d02_out),
        cnb_batch_paths=tuple(cnb_batch_out),
        cnb_bank_paths=tuple(cnb_bank_out),
        cnb_payroll_fallback=fallback_used,
        cnb_unclassified_paths=tuple(unclassified_out),
        ignored_paths=tuple(ignored_out),
    )


def _classify_tab_export(cleaned_paths: Sequence[str]) -> ClassifiedPaths:
    xml_dirs: list[str] = []
    loose_xmls: list[str] = []
    xml_zips: list[str] = []
    export_json_out: list[str] = []
    ignored_out: list[str] = []

    for cleaned in cleaned_paths:
        candidate = Path(cleaned)
        if not candidate.exists():
            ignored_out.append(cleaned)
            continue
        if candidate.is_dir():
            xml_dirs.append(cleaned)
            continue
        suffix = candidate.suffix.lower()
        name_low = candidate.name.lower()
        if suffix == ".xml":
            loose_xmls.append(cleaned)
        elif suffix == ".zip":
            xml_zips.append(cleaned)
        elif suffix == ".json":
            if name_low in _EXCLUDED_EXPORT_JSON_NAMES:
                ignored_out.append(cleaned)
            else:
                export_json_out.append(cleaned)
        else:
            ignored_out.append(cleaned)

    if len(loose_xmls) >= 2 and len({Path(p).parent for p in loose_xmls}) == 1:
        collapsed_xmls = [os.path.normpath(str(Path(loose_xmls[0]).parent))]
    else:
        collapsed_xmls = loose_xmls

    xml_out = list(dict.fromkeys([*xml_dirs, *collapsed_xmls, *xml_zips]))
    return ClassifiedPaths(
        xml_paths=tuple(xml_out),
        export_bank_json_paths=tuple(export_json_out),
        ignored_paths=tuple(ignored_out),
    )


def classify_dropped_paths(
    paths: Sequence[str | Path],
    *,
    active_tab: int = 0,
    cnb_payroll_filled: bool = False,
) -> ClassifiedPaths:
    """Classify dropped or CLI-supplied paths according to the active desktop GUI tab."""
    cleaned_paths: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        cleaned = _clean_drop_path(raw)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        cleaned_paths.append(cleaned)

    if active_tab == 1:
        return _classify_tab_cnb(cleaned_paths, cnb_payroll_filled=cnb_payroll_filled)
    if active_tab == 2:
        return _classify_tab_export(cleaned_paths)

    xml_out: list[str] = []
    excel_out: list[str] = []
    bank_out: list[str] = []
    review_out: list[str] = []
    ignored_out: list[str] = []

    for cleaned in cleaned_paths:
        candidate = Path(cleaned)
        if not candidate.exists():
            ignored_out.append(cleaned)
            continue
        if candidate.is_dir():
            xml_out.append(cleaned)
            continue
        suffix = candidate.suffix.lower()
        name_low = candidate.name.lower()
        if suffix in _XML_EXTS:
            xml_out.append(cleaned)
        elif suffix == ".xlsx" and (
            name_low == "recon_report.xlsx" or (candidate.parent / RECON_STATE_FILENAME).is_file()
        ):
            review_out.append(cleaned)
        elif suffix in _SPREADSHEET_EXTS:
            if any(hint in name_low for hint in _BANK_NAME_HINTS):
                bank_out.append(cleaned)
            else:
                excel_out.append(cleaned)
        else:
            ignored_out.append(cleaned)

    return ClassifiedPaths(
        xml_paths=tuple(xml_out),
        excel_paths=tuple(excel_out),
        bank_paths=tuple(bank_out),
        review_report_paths=tuple(review_out),
        ignored_paths=tuple(ignored_out),
    )


def _ordered_output_paths(
    written: dict[str, Path], *, extra: Sequence[Path] = ()
) -> tuple[str, ...]:
    ordered: list[str] = []
    for fmt in ("xlsx", "json", "md", "csv"):
        if fmt in written:
            ordered.append(str(written[fmt]))
    for item in extra:
        ordered.append(str(item))
    return tuple(ordered)


class UiController:
    """100% headless coordinator running audit, recon, apply_review, and shadow workflows."""

    def __init__(
        self,
        *,
        event_queue: queue.Queue[UiEvent] | None = None,
        clock_fn: ClockFn | None = None,
    ) -> None:
        self._queue: queue.Queue[UiEvent] = (
            event_queue if event_queue is not None else queue.Queue()
        )
        self._clock_fn: ClockFn = clock_fn if clock_fn is not None else _default_clock
        self._lock = threading.Lock()
        self._busy = False
        self._worker: threading.Thread | None = None

    @property
    def is_busy(self) -> bool:
        """Return True while a background worker thread is executing a job."""
        with self._lock:
            return self._busy

    def poll_events(self) -> list[UiEvent]:
        """Drain all queued events without blocking (zero timeout floats)."""
        events: list[UiEvent] = []
        while True:
            try:
                events.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return events

    def submit(self, request: JobRequest) -> bool:
        """Submit `request` on a background daemon thread; returns False if already busy."""
        with self._lock:
            if self._busy:
                return False
            self._busy = True

        def _worker() -> None:
            result: JobResult
            try:
                self._queue.put(
                    UiProgressEvent(
                        action=request.action.value,
                        message_vi=f"Đang thực thi tác vụ '{request.action.value}'...",
                    )
                )
                result = self.execute(request)
            finally:
                with self._lock:
                    self._busy = False
            self._queue.put(UiResultEvent(result=result))

        thread = threading.Thread(target=_worker, daemon=True, name="vninv-ui-worker")
        self._worker = thread
        thread.start()
        return True

    def execute(self, request: JobRequest) -> JobResult:
        """Run a validated `JobRequest` synchronously and return a clean `JobResult`."""
        try:
            if request.action == JobAction.AUDIT:
                return self._run_audit(request)
            if request.action == JobAction.RECON_3WAY or (
                request.action == JobAction.RECON and request.bank_path
            ):
                return self._run_recon_3way(request)
            if request.action == JobAction.RECON_CNB:
                return self._run_recon_cnb(request)
            if request.action == JobAction.EXPORT_ACCOUNTING:
                return self._run_export_accounting(request)
            if request.action == JobAction.RECON:
                return self._run_recon(request)
            if request.action == JobAction.APPLY_REVIEW:
                return self._run_apply_review(request)
            if request.action == JobAction.SHADOW_CNB:
                return self._run_shadow_cnb(request)
            return self._run_shadow(request)
        except JobProtocolError as exc:
            return JobResult(
                ok=False,
                exit_code=exc.exit_code,
                action=request.action.value,
                message_vi=exc.message_vi,
            )
        except CliUsageError as exc:
            return JobResult(
                ok=False,
                exit_code=EXIT_USAGE,
                action=request.action.value,
                message_vi=str(exc),
            )
        except PermissionError:
            return JobResult(
                ok=False,
                exit_code=EXIT_INPUT_ERROR,
                action=request.action.value,
                message_vi=(
                    "Không có quyền truy cập file. "
                    "Nếu đang mở báo cáo trong Excel trên Windows, hãy đóng file rồi thử lại."
                ),
            )
        except (CliInputError, ConfigurationError, OSError) as exc:
            return JobResult(
                ok=False,
                exit_code=EXIT_INPUT_ERROR,
                action=request.action.value,
                message_vi=f"Không thể xử lý dữ liệu đầu vào ({type(exc).__name__}).",
            )
        except Exception as exc:
            return JobResult(
                ok=False,
                exit_code=EXIT_INTERNAL_ERROR,
                action=request.action.value,
                message_vi=f"Lỗi nội bộ khi xử lý tác vụ ({type(exc).__name__}).",
            )

    def run_job_file(self, job_path: Path, *, result_path: Path | None = None) -> int:
        """Execute a headless `--job-file` IPC job and write `job_result.json` (never deleted)."""
        resolved_result = (
            result_path if result_path is not None else job_path.with_name("job_result.json")
        )
        try:
            request = read_job_request(job_path)
        except JobProtocolError as exc:
            err_result = JobResult(
                ok=False,
                exit_code=exc.exit_code,
                action="",
                message_vi=exc.message_vi,
            )
            self._try_write_error_result(err_result, resolved_result)
            return exc.exit_code

        result = self.execute(request)
        try:
            write_job_result(result, resolved_result)
        except JobProtocolError:
            return EXIT_INPUT_ERROR
        return result.exit_code

    def _try_write_error_result(self, result: JobResult, result_path: Path) -> None:
        if _is_reparse_or_symlink(result_path) or _is_reparse_or_symlink(result_path.parent):
            return
        if not result_path.parent.is_dir():
            return
        write_job_result(result, result_path)

    def _run_audit(self, request: JobRequest) -> JobResult:
        if not request.xml_paths:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn thư mục hoặc file XML cần kiểm tra.")
        for raw in request.xml_paths:
            if not Path(raw).exists():
                safe_raw = redact_path_display(raw, verbose_unsafe=False)
                raise JobProtocolError(
                    EXIT_INPUT_ERROR,
                    f"Không tìm thấy đường dẫn XML: '{safe_raw}'.",
                )

        audit_cfg = AuditConfig(tolerance=AuditToleranceConfig(strict_mode=request.strict))
        result = audit_paths(
            list(request.xml_paths),
            config=audit_cfg,
            load_options=LoadOptions(workers=1, verify_signature=False),
        )
        written: dict[str, Path] = {}
        if request.out_dir:
            expected = [AUDIT_OUTPUT_FILENAMES[fmt] for fmt in request.formats]
            resolved_out = resolve_out_dir(
                Path(request.out_dir),
                expected_files=expected,
                overwrite=request.overwrite,
                clock_fn=self._clock_fn,
            )
            written = write_audit_reports(
                result,
                resolved_out,
                formats=request.formats,
                lang="vi",
                base_dir=common_base_dir(request.xml_paths),
            )
            if "xlsx" in written:
                repack_xlsx_deterministic(written["xlsx"])

        s = result.summary
        exceeded = (request.fail_on == "error" and s.error_count > 0) or (
            request.fail_on == "warn" and (s.error_count > 0 or s.warn_count > 0)
        )
        exit_code = EXIT_FINDINGS if exceeded else EXIT_OK
        msg_vi = (
            f"Đã kiểm tra {s.total_invoices} hóa đơn: "
            f"ERROR={s.error_count}, WARN={s.warn_count}, INFO={s.info_count}."
        )
        return JobResult(
            ok=not exceeded,
            exit_code=exit_code,
            action=JobAction.AUDIT.value,
            summary={
                "total_invoices": s.total_invoices,
                "clean_invoices": s.clean_invoices,
                "error_count": s.error_count,
                "warn_count": s.warn_count,
                "info_count": s.info_count,
                "failed_files_count": s.failed_files_count,
                "total_payable_vnd": _dec_str(s.total_payable_vnd),
            },
            output_paths=_ordered_output_paths(written),
            message_vi=msg_vi,
        )

    def _run_recon(self, request: JobRequest) -> JobResult:
        if not request.xml_paths:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn nguồn XML để đối soát.")
        if not request.excel_path:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn file Excel/CSV để đối soát.")
        for raw in request.xml_paths:
            if not Path(raw).exists():
                safe_raw = redact_path_display(raw, verbose_unsafe=False)
                raise JobProtocolError(
                    EXIT_INPUT_ERROR,
                    f"Không tìm thấy nguồn XML: '{safe_raw}'.",
                )
        excel_path = Path(request.excel_path)
        if not excel_path.is_file():
            safe_excel = redact_path_display(str(excel_path), verbose_unsafe=False)
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                f"Không tìm thấy file Excel/CSV: '{safe_excel}'.",
            )

        loaded_a = load_invoices(list(request.xml_paths))
        if request.profile_path:
            profile = load_profile(Path(request.profile_path))
        else:
            builtin = load_builtin_profile(request.profile_name)
            if builtin is not None:
                profile = builtin
            else:
                inspected = inspect_source(excel_path)
                if inspected.suggested_profile is None:
                    raise JobProtocolError(
                        EXIT_INPUT_ERROR,
                        "Không tự nhận diện được cột của file Excel/CSV. Vui lòng chọn profile.",
                    )
                profile = inspected.suggested_profile

        src_b = load_source(excel_path, profile, source_id="side_b")
        raw_result = reconcile_sources(loaded_a.invoices, src_b, config=ReconConfig())
        result = raw_result.model_copy(
            update={
                "source_metadata": {
                    "source_a_kind": "xml",
                    "source_a_count": str(len(loaded_a.invoices)),
                    "source_b_kind": "table",
                    "source_b_name": redact_path_display(str(excel_path), verbose_unsafe=False),
                    "source_b_profile": src_b.profile_name,
                    "source_b_rows": str(len(src_b.rows)),
                }
            }
        )
        diff = explain_diff(result)

        written: dict[str, Path] = {}
        extra_paths: list[Path] = []
        if request.out_dir:
            now_dt = self._clock_fn()
            expected = [RECON_OUTPUT_FILENAMES[fmt] for fmt in request.formats]
            if request.review_sheet:
                expected.append(RECON_STATE_FILENAME)
            resolved_out = resolve_out_dir(
                Path(request.out_dir),
                expected_files=expected,
                overwrite=request.overwrite,
                clock_fn=lambda: now_dt,
            )
            excel_display = redact_path_display(str(excel_path), verbose_unsafe=False)
            source_logs = [
                {
                    "kind": "SOURCE",
                    "code": "SIDE_A_XML",
                    "ref": "xml",
                    "detail_vi": f"Nguồn A: {len(loaded_a.invoices)} hóa đơn XML.",
                    "detail_en": f"Source A: {len(loaded_a.invoices)} XML invoice(s).",
                },
                {
                    "kind": "SOURCE",
                    "code": "SIDE_B_TABLE",
                    "ref": excel_display,
                    "detail_vi": (
                        f"Nguồn B: {excel_display}, "
                        f"profile={src_b.profile_name}, rows={len(src_b.rows)}."
                    ),
                    "detail_en": (
                        f"Source B: {excel_display}, "
                        f"profile={src_b.profile_name}, rows={len(src_b.rows)}."
                    ),
                },
            ]
            written = write_recon_reports(
                result,
                resolved_out,
                formats=request.formats,
                review_sheet=request.review_sheet,
                audit_findings=list(loaded_a.findings),
                created_at=_format_created_at(now_dt, deterministic=request.deterministic),
                source_logs=source_logs,
            )
            if request.deterministic and "xlsx" in written:
                repack_xlsx_deterministic(written["xlsx"])
            if request.review_sheet:
                extra_paths.append(write_recon_state(result, resolved_out / RECON_STATE_FILENAME))

        s = result.summary
        msg_vi = (
            f"Hoàn tất đối soát: Xanh={s.green_count}, Vàng={s.yellow_count}, Đỏ={s.red_count}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.RECON.value,
            summary={
                "rows_a_count": s.rows_a_count,
                "rows_b_count": s.rows_b_count,
                "green_count": s.green_count,
                "yellow_count": s.yellow_count,
                "red_count": s.red_count,
                "total_amount_a": _dec_str(diff.total_a),
                "total_amount_b": _dec_str(diff.total_b),
                "total_diff": _dec_str(diff.total_diff),
                "unexplained_residual": _dec_str(diff.unexplained_residual),
            },
            output_paths=_ordered_output_paths(written, extra=extra_paths),
            message_vi=msg_vi,
        )

    def _run_recon_3way(self, request: JobRequest) -> JobResult:
        if not request.xml_paths:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn nguồn XML để đối soát 3 chiều.")
        if not request.excel_path:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn file sổ công nợ Excel/CSV.")
        if not request.bank_path:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn file sao kê ngân hàng.")

        excel_path = Path(request.excel_path)
        bank_path = Path(request.bank_path)
        if not excel_path.is_file() or not bank_path.is_file():
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                "Không tìm thấy file sổ công nợ hoặc file sao kê ngân hàng.",
            )

        from vn_invoice_mcp.bank.loader import load_bank_statement
        from vn_invoice_mcp.bank.profiles import load_bank_profile
        from vn_invoice_mcp.bank.report_3way import (
            THREE_WAY_OUTPUT_FILENAMES,
            write_three_way_reports,
        )
        from vn_invoice_mcp.bank.three_way import (
            BankFlowMode,
            ThreeWayConfig,
            reconcile_three_way,
        )

        loaded_a = load_invoices(list(request.xml_paths))
        if request.profile_path:
            profile = load_profile(Path(request.profile_path))
        else:
            builtin = load_builtin_profile(request.profile_name)
            if builtin is not None:
                profile = builtin
            else:
                inspected = inspect_source(excel_path)
                if inspected.suggested_profile is None:
                    raise JobProtocolError(
                        EXIT_INPUT_ERROR,
                        "Không tự nhận diện được cột của file Excel/CSV.",
                    )
                profile = inspected.suggested_profile

        src_b = load_source(excel_path, profile, source_id="side_b")
        recon_2way = reconcile_sources(loaded_a.invoices, src_b, config=ReconConfig())

        bank_prof_obj = (
            None
            if request.bank_profile.strip().lower() == "auto"
            else load_bank_profile(request.bank_profile)
        )
        bank_stmt = load_bank_statement(bank_path, profile=bank_prof_obj)
        cfg = ThreeWayConfig(
            flow_mode=BankFlowMode(request.flow_mode),
            early_pay_days=request.early_pay_days,
            payment_lag_days=request.payment_lag_days,
            fee_tol_vnd=Decimal(request.fee_tol_vnd),
            max_group_size=request.max_group_size,
            max_installments=request.max_installments,
        )
        tw_result = reconcile_three_way(recon_2way, bank_stmt, config=cfg)

        written: dict[str, Path] = {}
        if request.out_dir:
            now_dt = self._clock_fn()
            expected = [THREE_WAY_OUTPUT_FILENAMES[fmt] for fmt in request.formats]
            resolved_out = resolve_out_dir(
                Path(request.out_dir),
                expected_files=expected,
                overwrite=request.overwrite,
                clock_fn=lambda: now_dt,
            )
            written = write_three_way_reports(
                tw_result,
                resolved_out,
                formats=request.formats,
                created_at=_format_created_at(now_dt, deterministic=request.deterministic),
            )

        s = tw_result.summary
        msg_vi = (
            f"Hoàn tất đối soát 3 chiều: Xanh={s.green_count}, Vàng={s.yellow_count}, "
            f"Đỏ={s.red_count}, Phí NH={s.bank_fee_count}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.RECON_3WAY.value,
            summary={
                "bank_code": tw_result.bank_code or "unknown",
                "flow_mode": s.flow_mode.value,
                "green_count": s.green_count,
                "yellow_count": s.yellow_count,
                "red_count": s.red_count,
                "bank_fee_count": s.bank_fee_count,
                "opposite_flow_count": s.opposite_flow_count,
                "total_expected_vnd": _dec_str(s.total_expected_vnd),
                "total_paid_vnd": _dec_str(s.total_paid_vnd),
                "total_diff_vnd": _dec_str(s.total_diff_vnd),
            },
            output_paths=_ordered_output_paths(written),
            message_vi=msg_vi,
        )

    def _run_apply_review(self, request: JobRequest) -> JobResult:
        raw_report = request.report_xlsx or request.excel_path
        if not raw_report:
            raise JobProtocolError(
                EXIT_USAGE,
                "Vui lòng chọn file recon_report.xlsx đã điền quyết định duyệt Vàng.",
            )
        if not request.out_dir:
            raise JobProtocolError(
                EXIT_USAGE,
                "Vui lòng chọn thư mục xuất báo cáo sau khi áp dụng duyệt Vàng.",
            )
        report_path = Path(raw_report)
        if not report_path.is_file():
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                f"Không tìm thấy file báo cáo duyệt: "
                f"'{redact_path_display(str(report_path), verbose_unsafe=False)}'.",
            )
        state_path = (
            Path(request.state_file)
            if request.state_file
            else report_path.parent / RECON_STATE_FILENAME
        )
        state = read_recon_state(state_path, lang="vi")
        tokens_ok, reason = verify_review_xlsx_state_token(report_path, state.state_token)
        if not tokens_ok:
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                f"File báo cáo không khớp phiên đối soát ({reason}).",
            )

        prior_count = len(state.recon_result.findings)
        reviewed = apply_review(state.recon_result, report_path)
        fatal_review = [
            f
            for f in reviewed.findings[prior_count:]
            if f.code in {"RV01_REVIEW_HASH_MISMATCH", "RV05_REVIEW_FILE_INVALID"}
        ]
        if fatal_review:
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                f"Áp dụng duyệt tay thất bại ({fatal_review[0].code}).",
            )

        now_dt = self._clock_fn()
        expected = [RECON_OUTPUT_FILENAMES[fmt] for fmt in request.formats]
        resolved_out = resolve_out_dir(
            Path(request.out_dir),
            expected_files=expected,
            overwrite=request.overwrite,
            clock_fn=lambda: now_dt,
        )
        safe_name = redact_path_display(str(report_path), verbose_unsafe=False)
        written = write_recon_reports(
            reviewed,
            resolved_out,
            formats=request.formats,
            review_sheet=False,
            created_at=_format_created_at(now_dt, deterministic=request.deterministic),
            source_logs=[
                {
                    "kind": "REVIEW",
                    "code": "APPLY_REVIEW",
                    "ref": safe_name,
                    "detail_vi": f"Đã áp dụng duyệt tay từ file {safe_name}.",
                    "detail_en": f"Applied review decisions from {safe_name}.",
                }
            ],
        )
        if request.deterministic and "xlsx" in written:
            repack_xlsx_deterministic(written["xlsx"])

        s = reviewed.summary
        msg_vi = (
            f"Đã áp dụng duyệt Vàng: Xanh={s.green_count}, Vàng={s.yellow_count}, Đỏ={s.red_count}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.APPLY_REVIEW.value,
            summary={
                "rows_a_count": s.rows_a_count,
                "rows_b_count": s.rows_b_count,
                "green_count": s.green_count,
                "yellow_count": s.yellow_count,
                "red_count": s.red_count,
            },
            output_paths=_ordered_output_paths(written),
            message_vi=msg_vi,
        )

    def _run_shadow(self, request: JobRequest) -> JobResult:
        if not request.out_dir:
            raise JobProtocolError(
                EXIT_USAGE,
                "Vui lòng chọn thư mục xuất dữ liệu giả (Shadow).",
            )
        resolved_out = resolve_out_dir(
            Path(request.out_dir),
            expected_files=["shadow.manifest.json", "accounting.xlsx", "ground_truth.json"],
            overwrite=request.overwrite,
            clock_fn=self._clock_fn,
        )
        pair = generate_recon_pair(
            resolved_out,
            rows=request.shadow_rows,
            seed=request.shadow_seed,
            reference_date=DEFAULT_REFERENCE_DATE,
        )
        msg_vi = (
            f"Đã sinh dữ liệu giả: Xanh={pair.expected_green}, "
            f"Vàng={pair.expected_yellow}, Đỏ={pair.expected_red}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.SHADOW.value,
            summary={
                "rows": request.shadow_rows,
                "seed": request.shadow_seed,
                "green_count": pair.expected_green,
                "yellow_count": pair.expected_yellow,
                "red_count": pair.expected_red,
                "manifest_sha256": pair.manifest_sha256,
            },
            output_paths=(
                str(pair.excel_path),
                str(pair.xml_dir),
                str(pair.ground_truth_path),
            ),
            message_vi=msg_vi,
        )

    def _run_shadow_cnb(self, request: JobRequest) -> JobResult:
        from vn_invoice_mcp.cnb.models import CnBConfig
        from vn_invoice_mcp.shadow.gen_cnb import generate_shadow_cnb_bundle

        if not request.out_dir:
            raise JobProtocolError(
                EXIT_USAGE,
                "Vui lòng chọn thư mục xuất dữ liệu mẫu C&B.",
            )
        region_val = cast(
            Literal[1, 2, 3, 4], request.region if request.region in (1, 2, 3, 4) else 1
        )
        effective_period = "2026-08"
        if request.period:
            cand_period = request.period.strip()
            try:
                cfg_probe = CnBConfig(period=cand_period, region=region_val)
                _, _, cap_findings = cfg_probe.resolve_caps()
                if not cap_findings:
                    effective_period = cand_period
            except Exception:
                effective_period = "2026-08"

        resolved_out = resolve_out_dir(
            Path(request.out_dir),
            expected_files=[
                "payroll.xlsx",
                "c12_ts.xlsx",
                "d02_lt.xlsx",
                "batch_payroll.xlsx",
                "payroll_bank.csv",
                "shadow.manifest.json",
                "ground_truth.json",
            ],
            overwrite=request.overwrite,
            clock_fn=self._clock_fn,
        )
        bundle = generate_shadow_cnb_bundle(
            resolved_out,
            period=effective_period,
            region=region_val,
            seed=request.shadow_seed,
            include_anomalies=True,
        )
        payroll_s = os.path.normpath(str(bundle.payroll_path))
        c12_s = os.path.normpath(str(bundle.c12_path))
        d02_s = os.path.normpath(str(bundle.d02_path))
        batch_s = os.path.normpath(str(bundle.batch_payroll_path))
        bank_s = os.path.normpath(str(bundle.bank_statement_path))
        out_dir_s = os.path.normpath(str(bundle.out_dir))
        suggested_out = suggest_output_dir(bundle.out_dir, kind="cnb")
        msg_vi = (
            f"Đã sinh bộ mẫu C&B kỳ {bundle.period} ({bundle.employee_count} nhân sự) "
            f"tại {out_dir_s}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.SHADOW_CNB.value,
            summary={
                "period": bundle.period,
                "region": bundle.region,
                "employee_count": bundle.employee_count,
                "seed": request.shadow_seed,
                "manifest_sha256": bundle.manifest_sha256,
                "payroll_path": payroll_s,
                "c12_path": c12_s,
                "d02_path": d02_s,
                "batch_payroll_path": batch_s,
                "bank_statement_path": bank_s,
                "suggested_out_dir": suggested_out,
            },
            output_paths=(payroll_s, c12_s, d02_s, batch_s, bank_s),
            message_vi=msg_vi,
        )

    def _run_recon_cnb(self, request: JobRequest) -> JobResult:
        from decimal import InvalidOperation
        from typing import Literal, cast

        from vn_invoice_mcp.bank.loader import load_bank_statement
        from vn_invoice_mcp.cnb.engine import reconcile_cnb
        from vn_invoice_mcp.cnb.loader import (
            load_batch_payroll,
            load_c12_summary,
            load_d02_roster,
            load_payroll_sheet,
        )
        from vn_invoice_mcp.cnb.models import CnBConfig
        from vn_invoice_mcp.cnb.report_cnb import CNB_OUTPUT_FILENAMES, write_cnb_reports

        if not request.payroll_path or not request.period:
            raise JobProtocolError(
                EXIT_USAGE,
                "Vui lòng chọn file bảng lương và nhập kỳ YYYY-MM.",
            )
        payroll_p = Path(request.payroll_path)
        if not payroll_p.is_file():
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                "Không tìm thấy file bảng lương đầu vào.",
            )

        def _parse_opt_dec(raw: str | None, field: str) -> Decimal | None:
            if raw is None:
                return None
            try:
                val = Decimal(raw.strip())
            except InvalidOperation as exc:
                raise JobProtocolError(EXIT_USAGE, f"Giá trị '{field}' không hợp lệ.") from exc
            if not val.is_finite() or val < Decimal("0"):
                raise JobProtocolError(EXIT_USAGE, f"Giá trị '{field}' phải >= 0.")
            return val

        tol_dec = _parse_opt_dec(request.amount_tol_vnd, "amount_tol_vnd") or Decimal("0")
        bhxh_dec = _parse_opt_dec(request.bhxh_cap_vnd, "bhxh_cap_vnd")
        bhtn_dec = _parse_opt_dec(request.bhtn_cap_vnd, "bhtn_cap_vnd")
        try:
            cfg = CnBConfig(
                period=request.period,
                region=cast(Literal[1, 2, 3, 4], request.region),
                bhxh_cap_vnd=bhxh_dec,
                bhtn_cap_vnd=bhtn_dec,
                amount_tol_vnd=tol_dec,
            )
        except Exception as exc:
            raise JobProtocolError(
                EXIT_USAGE, f"Kỳ '{request.period}' không đúng định dạng YYYY-MM."
            ) from exc
        _, _, cap_findings = cfg.resolve_caps()
        if cap_findings:
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                f"{cap_findings[0].code}: kỳ '{cfg.period}' cần nhập override trần BHXH/BHTN.",
            )

        payroll_res = load_payroll_sheet(payroll_p)
        c12_res = load_c12_summary(request.c12_path) if request.c12_path else None
        d02_res = load_d02_roster(request.d02_path) if request.d02_path else None
        batch_res = (
            load_batch_payroll(request.batch_payroll_path) if request.batch_payroll_path else None
        )
        bank_stmt = load_bank_statement(request.bank_path) if request.bank_path else None

        result = reconcile_cnb(
            payroll_res.payroll_rows,
            config=cfg,
            c12_summary=c12_res.c12_summary if c12_res is not None else None,
            d02_rows=d02_res.d02_rows if d02_res is not None else (),
            batch_rows=batch_res.batch_rows if batch_res is not None else (),
            bank_statement=bank_stmt,
        )

        written: dict[str, Path] = {}
        if request.out_dir:
            now_dt = self._clock_fn()
            expected = [CNB_OUTPUT_FILENAMES[fmt] for fmt in request.formats]
            resolved_out = resolve_out_dir(
                Path(request.out_dir),
                expected_files=expected,
                overwrite=request.overwrite,
                clock_fn=lambda: now_dt,
            )
            written = write_cnb_reports(
                result,
                resolved_out,
                formats=request.formats,
                created_at=_format_created_at(now_dt, deterministic=request.deterministic),
            )

        s = result.summary
        msg_vi = (
            f"Hoàn tất đối soát C&B kỳ {s.period}: Xanh={s.green_count}, "
            f"Vàng={s.yellow_count}, Đỏ={s.red_count}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.RECON_CNB.value,
            summary={
                "period": s.period,
                "region": s.region,
                "disbursement_mode": s.disbursement_mode,
                "payroll_count": s.payroll_count,
                "green_count": s.green_count,
                "yellow_count": s.yellow_count,
                "red_count": s.red_count,
                "total_due_vnd": _dec_str(s.total_due_vnd),
                "total_net_pay_vnd": _dec_str(s.total_net_pay_vnd),
            },
            output_paths=_ordered_output_paths(written),
            message_vi=msg_vi,
        )

    def _run_export_accounting(self, request: JobRequest) -> JobResult:
        from decimal import InvalidOperation
        from typing import Literal, cast

        from vn_invoice_mcp.exporters.misa_fast import export_accounting_xlsx
        from vn_invoice_mcp.exporters.models import ExportConfig
        from vn_invoice_mcp.exporters.vat_schedule import (
            export_vat_schedule_xlsx,
            load_three_way_result_json,
        )

        if not request.xml_paths:
            raise JobProtocolError(EXIT_USAGE, "Vui lòng chọn thư mục hoặc file XML đầu vào.")
        raw_target = (request.export_target or "misa").strip().lower().replace("-", "_")
        if raw_target not in ("misa", "fast", "vat_schedule"):
            raise JobProtocolError(
                EXIT_USAGE, f"EXP006_UNSUPPORTED_TARGET: '{request.export_target}'."
            )
        try:
            thresh_dec = Decimal(request.non_cash_threshold_vnd.strip())
        except InvalidOperation as exc:
            raise JobProtocolError(
                EXIT_USAGE, "Ngưỡng non_cash_threshold_vnd không hợp lệ."
            ) from exc
        if not thresh_dec.is_finite() or thresh_dec < Decimal("0"):
            raise JobProtocolError(EXIT_USAGE, "Ngưỡng non_cash_threshold_vnd phải >= 0.")

        three_way_obj = None
        if request.bank_recon_json:
            three_way_obj, json_err = load_three_way_result_json(request.bank_recon_json)
            if json_err is not None:
                raise JobProtocolError(EXIT_INPUT_ERROR, f"{json_err.code}: {json_err.message_vi}")

        loaded = load_invoices(list(request.xml_paths))
        out_target_str = request.out_path or request.out_dir
        out_xlsx: Path | None = None
        if out_target_str:
            candidate = Path(out_target_str)
            default_name = (
                "vat_schedule.xlsx" if raw_target == "vat_schedule" else f"{raw_target}_import.xlsx"
            )
            if candidate.suffix.lower() == ".xlsx":
                if candidate.exists() and not request.overwrite:
                    raise JobProtocolError(
                        EXIT_INPUT_ERROR, "File xuất đã tồn tại. Bật overwrite để ghi đè."
                    )
                candidate.parent.mkdir(parents=True, exist_ok=True)
                out_xlsx = candidate
            else:
                now_dt = self._clock_fn()
                resolved_dir = resolve_out_dir(
                    candidate,
                    expected_files=[default_name],
                    overwrite=request.overwrite,
                    clock_fn=lambda: now_dt,
                )
                out_xlsx = resolved_dir / default_name

        cfg_target = cast(
            Literal["misa", "fast"], raw_target if raw_target != "vat_schedule" else "misa"
        )
        cfg = ExportConfig(
            target=cfg_target,
            granularity=cast(Literal["line", "invoice"], request.granularity),
            non_cash_threshold_vnd=thresh_dec,
        )
        if raw_target == "vat_schedule":
            exp_res = export_vat_schedule_xlsx(
                loaded.invoices,
                out_xlsx,
                config=cfg,
                three_way_result=three_way_obj,
            )
        else:
            exp_res = export_accounting_xlsx(loaded.invoices, out_xlsx, config=cfg)

        out_paths = (str(exp_res.out_path),) if exp_res.out_path is not None else ()
        msg_vi = (
            f"Hoàn tất kết xuất '{raw_target}': {exp_res.invoice_count} HĐ, "
            f"{exp_res.row_count} dòng, cảnh báo TTKDTM={exp_res.flagged_non_cash_count}."
        )
        return JobResult(
            ok=True,
            exit_code=EXIT_OK,
            action=JobAction.EXPORT_ACCOUNTING.value,
            summary={
                "target": exp_res.target,
                "granularity": exp_res.granularity,
                "invoice_count": exp_res.invoice_count,
                "row_count": exp_res.row_count,
                "flagged_non_cash_count": exp_res.flagged_non_cash_count,
                "total_payable_vnd": _dec_str(exp_res.total_payable_vnd),
            },
            output_paths=out_paths,
            message_vi=msg_vi,
        )


__all__ = [
    "ClassifiedPaths",
    "UiController",
    "UiEvent",
    "UiProgressEvent",
    "UiResultEvent",
    "classify_dropped_paths",
    "load_builtin_profile",
    "suggest_output_dir",
]
