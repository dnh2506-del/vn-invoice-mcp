"""`vninv recon` and `vninv recon apply-review` CLI commands."""

from __future__ import annotations

import numbers
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
import yaml
from pydantic import ValidationError

from vn_invoice_mcp.cli.exit_codes import (
    EXIT_INPUT_ERROR,
    EXIT_OK,
    CliInputError,
    CliUsageError,
)
from vn_invoice_mcp.cli.exporters import RECON_OUTPUT_FILENAMES, parse_formats
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import Lang, msg, validate_lang
from vn_invoice_mcp.cli.out_dir import ClockFn, resolve_out_dir
from vn_invoice_mcp.cli.output import (
    emit_json,
    emit_kv_table,
    emit_verbose_unsafe_warning,
    redact_path_display,
)
from vn_invoice_mcp.cli.parse_cmd import check_inputs_exist
from vn_invoice_mcp.cli.recon_state import (
    RECON_STATE_FILENAME,
    read_recon_state,
    write_recon_state,
)
from vn_invoice_mcp.einvoice.loader import load_invoices
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice
from vn_invoice_mcp.models.recon import ReconConfig, ReconResult
from vn_invoice_mcp.recon.engine import reconcile_sources
from vn_invoice_mcp.recon.explain_diff import explain_diff
from vn_invoice_mcp.recon.profiles import inspect_source, load_profile
from vn_invoice_mcp.recon.report_xlsx import (
    apply_review,
    verify_review_xlsx_state_token,
    write_recon_reports,
)
from vn_invoice_mcp.recon.sources import SourceLoadResult, load_source
from vn_invoice_mcp.shadow.manifest import repack_xlsx_deterministic

_SPREADSHEET_EXTS: frozenset[str] = frozenset({".xlsx", ".xlsm", ".xls", ".csv"})
_DECIMAL_RECON_KEYS: frozenset[str] = frozenset(
    {
        "tol_green_vnd",
        "tol_yellow_vnd",
        "green_min_score",
        "yellow_min_score",
        "min_match_score",
        "multi_candidate_gap",
        "name_green_threshold",
        "legal_form_penalty",
        "amount_bucket_step_vnd",
        "pnr_hard_key_min_confidence",
    }
)
_WEIGHT_SECTIONS: frozenset[str] = frozenset({"weights_with_key", "weights_without_key"})
_DETERMINISTIC_CREATED_AT = "N/A (deterministic)"

recon_app = typer.Typer(
    name="recon",
    help="Đối soát 3 màu (Xanh/Vàng/Đỏ) giữa hóa đơn XML và bảng tính Excel/CSV.",
    no_args_is_help=False,
    add_completion=False,
)


def default_clock() -> datetime:
    """Return current local datetime (injected into CLI helpers for determinism in tests)."""
    return datetime.now()


def _dec_str(value: Decimal) -> str:
    if value == Decimal("0"):
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _coerce_decimal(raw: object, *, field: str, lang: Lang) -> Decimal:
    if isinstance(raw, bool):
        raise CliInputError(msg("err_config_invalid", lang, detail=f"{field}: boolean not allowed"))
    if isinstance(raw, Decimal):
        dec = raw
    elif isinstance(raw, int):
        dec = Decimal(raw)
    elif isinstance(raw, (str, numbers.Real)):
        try:
            dec = Decimal(str(raw).strip())
        except InvalidOperation as exc:
            raise CliInputError(
                msg("err_config_invalid", lang, detail=f"{field}: invalid decimal")
            ) from exc
    else:
        raise CliInputError(
            msg(
                "err_config_invalid", lang, detail=f"{field}: unsupported type {type(raw).__name__}"
            )
        )
    if not dec.is_finite():
        raise CliInputError(msg("err_config_invalid", lang, detail=f"{field}: must be finite"))
    return dec


def load_recon_config_yaml(config_path: Path, *, lang: Lang) -> ReconConfig:
    """Load and strictly validate a `ReconConfig` YAML file (zero `float`)."""
    if not config_path.is_file():
        safe = redact_path_display(str(config_path), verbose_unsafe=False)
        raise CliInputError(msg("err_config_not_found", lang, path=safe))
    raw_text = config_path.read_text(encoding="utf-8")
    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise CliInputError(msg("err_config_invalid", lang, detail=type(exc).__name__)) from exc
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise CliInputError(msg("err_config_invalid", lang, detail="root must be a mapping"))

    normalized: dict[str, Any] = {}
    for key, val in parsed.items():
        if key in _DECIMAL_RECON_KEYS:
            normalized[key] = _coerce_decimal(val, field=key, lang=lang)
        elif key in _WEIGHT_SECTIONS:
            if not isinstance(val, dict):
                raise CliInputError(
                    msg("err_config_invalid", lang, detail=f"{key} must be a mapping")
                )
            normalized[key] = {
                wk: _coerce_decimal(wv, field=f"{key}.{wk}", lang=lang) for wk, wv in val.items()
            }
        else:
            normalized[key] = val

    try:
        return ReconConfig.model_validate(normalized)
    except ValidationError as exc:
        raise CliInputError(
            msg("err_config_invalid", lang, detail=f"{exc.error_count()} validation error(s)")
        ) from exc


def _finding_to_log(finding: Finding, *, side_label: str) -> dict[str, str]:
    safe_ref = redact_path_display(finding.source_ref, verbose_unsafe=False)
    return {
        "kind": f"SOURCE_{side_label}",
        "code": finding.code,
        "ref": safe_ref,
        "detail_vi": finding.message_vi,
        "detail_en": finding.message_en,
    }


def _load_recon_source(
    src: str,
    *,
    profile_path: Path | None,
    side: Literal["a", "b"],
    lang: Lang,
) -> tuple[
    SourceLoadResult | Sequence[Invoice],
    list[dict[str, str]],
    list[Finding],
    dict[str, str],
]:
    check_inputs_exist([src], lang=lang)
    path = Path(src)
    side_upper = side.upper()
    basename = redact_path_display(src, verbose_unsafe=False)
    is_spreadsheet = path.is_file() and path.suffix.lower() in _SPREADSHEET_EXTS

    if not is_spreadsheet:
        loaded = load_invoices([src])
        logs: list[dict[str, str]] = [
            {
                "kind": "SOURCE",
                "code": f"SIDE_{side_upper}_XML",
                "ref": basename,
                "detail_vi": (
                    f"Nguồn {side_upper}: {basename} ({len(loaded.invoices)} hóa đơn XML, "
                    f"{len(loaded.failed_files)} lỗi)."
                ),
                "detail_en": (
                    f"Source {side_upper}: {basename} ({len(loaded.invoices)} XML invoice(s), "
                    f"{len(loaded.failed_files)} failed)."
                ),
            }
        ]
        for finding in loaded.findings:
            logs.append(_finding_to_log(finding, side_label=side_upper))
        meta = {
            f"source_{side}_kind": "xml",
            f"source_{side}_name": basename,
            f"source_{side}_count": str(len(loaded.invoices)),
        }
        return loaded.invoices, logs, list(loaded.findings), meta

    if profile_path is not None:
        prof = load_profile(profile_path)
    else:
        inspected = inspect_source(path)
        if inspected.suggested_profile is None:
            raise CliInputError(msg("err_source_no_profile", lang, path=basename))
        prof = inspected.suggested_profile

    src_result = load_source(path, prof, source_id=f"side_{side}")
    logs = [
        {
            "kind": "SOURCE",
            "code": f"SIDE_{side_upper}_TABLE",
            "ref": basename,
            "detail_vi": (
                f"Nguồn {side_upper}: {basename}, profile={src_result.profile_name}, "
                f"sheet={src_result.sheet_name or ''}, header={src_result.header_row}, "
                f"rows={len(src_result.rows)}, skipped={src_result.rows_skipped}, "
                f"totals={len(src_result.total_rows)}."
            ),
            "detail_en": (
                f"Source {side_upper}: {basename}, profile={src_result.profile_name}, "
                f"sheet={src_result.sheet_name or ''}, header={src_result.header_row}, "
                f"rows={len(src_result.rows)}, skipped={src_result.rows_skipped}, "
                f"totals={len(src_result.total_rows)}."
            ),
        }
    ]
    for finding in src_result.findings:
        logs.append(_finding_to_log(finding, side_label=side_upper))
    meta = {
        f"source_{side}_kind": "table",
        f"source_{side}_name": basename,
        f"source_{side}_profile": src_result.profile_name,
        f"source_{side}_rows": str(len(src_result.rows)),
    }
    return src_result, logs, [], meta


def _format_created_at(now_dt: datetime, *, deterministic: bool) -> str:
    if deterministic:
        return _DETERMINISTIC_CREATED_AT
    return now_dt.strftime("%Y-%m-%d %H:%M:%S")


def _emit_recon_output(
    *,
    command_name: str,
    message: str,
    result: ReconResult,
    resolved_out: Path | None,
    written: dict[str, Path],
    state_path: Path | None,
    lang: Lang,
    json_output: bool,
    verbose_unsafe: bool,
    title_key: str,
) -> None:
    diff = explain_diff(result)
    s = result.summary
    if json_output:
        payload: dict[str, Any] = {
            "command": command_name,
            "exit_code": EXIT_OK,
            "message": message,
            "summary": {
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
            "out_dir": (
                redact_path_display(str(resolved_out), verbose_unsafe=verbose_unsafe)
                if resolved_out is not None
                else None
            ),
            "written_files": {
                fmt: redact_path_display(str(p), verbose_unsafe=verbose_unsafe)
                for fmt, p in sorted(written.items())
            },
            "state_file": (
                redact_path_display(str(state_path), verbose_unsafe=verbose_unsafe)
                if state_path is not None
                else None
            ),
        }
        emit_json(payload)
        return

    rows: list[tuple[str, str]] = [
        (msg("lbl_green", lang), str(s.green_count)),
        (msg("lbl_yellow", lang), str(s.yellow_count)),
        (msg("lbl_red", lang), str(s.red_count)),
        (msg("lbl_total_a", lang), _dec_str(diff.total_a)),
        (msg("lbl_total_b", lang), _dec_str(diff.total_b)),
        (msg("lbl_total_diff", lang), _dec_str(diff.total_diff)),
        (msg("lbl_unexplained", lang), _dec_str(diff.unexplained_residual)),
    ]
    if resolved_out is not None:
        rows.append(
            (
                msg("lbl_out_dir", lang),
                redact_path_display(str(resolved_out), verbose_unsafe=verbose_unsafe),
            )
        )
        rows.append(
            (
                msg("lbl_written_files", lang),
                ", ".join(sorted(p.name for p in written.values())),
            )
        )
    if state_path is not None:
        rows.append(
            (
                msg("lbl_state_file", lang),
                redact_path_display(str(state_path), verbose_unsafe=verbose_unsafe),
            )
        )
    emit_kv_table(msg(title_key, lang), rows, lang=lang)
    typer.echo(message)


def run_recon(
    *,
    source_a: str,
    source_b: str,
    profile_a: Path | None,
    profile_b: Path | None,
    out: Path | None,
    formats: Sequence[str],
    config_path: Path | None,
    review_sheet: bool,
    deterministic: bool,
    overwrite: bool,
    lang: Lang,
    json_output: bool,
    verbose_unsafe: bool,
    clock_fn: ClockFn | None = None,
) -> tuple[ReconResult, Path | None, dict[str, Path], Path | None]:
    """Execute end-to-end reconciliation with a single shared injectable `clock_fn`."""
    cfg = load_recon_config_yaml(config_path, lang=lang) if config_path else ReconConfig()
    data_a, logs_a, audit_a, meta_a = _load_recon_source(
        source_a, profile_path=profile_a, side="a", lang=lang
    )
    data_b, logs_b, audit_b, meta_b = _load_recon_source(
        source_b, profile_path=profile_b, side="b", lang=lang
    )
    raw_result = reconcile_sources(data_a, data_b, config=cfg)
    source_logs = [*logs_a, *logs_b]
    audit_findings = [*audit_a, *audit_b]
    merged_meta = {**meta_a, **meta_b}
    result = raw_result.model_copy(update={"source_metadata": merged_meta})

    now_dt = (clock_fn if clock_fn is not None else default_clock)()
    created_at = _format_created_at(now_dt, deterministic=deterministic)

    resolved_out: Path | None = None
    written: dict[str, Path] = {}
    state_path: Path | None = None
    if out is not None:
        expected = [RECON_OUTPUT_FILENAMES[fmt] for fmt in formats]
        if review_sheet:
            expected.append(RECON_STATE_FILENAME)
        resolved_out = resolve_out_dir(
            out,
            expected_files=expected,
            overwrite=overwrite,
            clock_fn=lambda: now_dt,
        )
        written = write_recon_reports(
            result,
            resolved_out,
            formats=formats,
            review_sheet=review_sheet,
            audit_findings=audit_findings,
            created_at=created_at,
            source_logs=source_logs,
        )
        if deterministic and "xlsx" in written:
            repack_xlsx_deterministic(written["xlsx"])
        if review_sheet:
            state_path = write_recon_state(result, resolved_out / RECON_STATE_FILENAME)

    message = msg(
        "recon_ok",
        lang,
        green=result.summary.green_count,
        yellow=result.summary.yellow_count,
        red=result.summary.red_count,
    )
    _emit_recon_output(
        command_name="recon",
        message=message,
        result=result,
        resolved_out=resolved_out,
        written=written,
        state_path=state_path,
        lang=lang,
        json_output=json_output,
        verbose_unsafe=verbose_unsafe,
        title_key="title_recon_summary",
    )
    return result, resolved_out, written, state_path


def run_apply_review(
    *,
    report_xlsx: Path,
    out: Path,
    state_file: Path | None,
    formats: Sequence[str],
    deterministic: bool,
    overwrite: bool,
    lang: Lang,
    json_output: bool,
    verbose_unsafe: bool,
    clock_fn: ClockFn | None = None,
) -> tuple[ReconResult, Path, dict[str, Path]]:
    """Verify `state_token`, apply human review decisions, and write updated reports."""
    resolved_state = (
        state_file if state_file is not None else report_xlsx.parent / RECON_STATE_FILENAME
    )
    state = read_recon_state(resolved_state, lang=lang)
    tokens_ok, reason = verify_review_xlsx_state_token(report_xlsx, state.state_token)
    if not tokens_ok:
        raise CliInputError(msg("err_recon_state_mismatch", lang, detail=reason))

    prior_count = len(state.recon_result.findings)
    reviewed = apply_review(state.recon_result, report_xlsx)
    new_findings = reviewed.findings[prior_count:]
    fatal_review = [
        f
        for f in new_findings
        if f.code in {"RV01_REVIEW_HASH_MISMATCH", "RV05_REVIEW_FILE_INVALID"}
    ]
    if fatal_review:
        raise CliInputError(msg("err_recon_review_failed", lang, detail=fatal_review[0].code))

    now_dt = (clock_fn if clock_fn is not None else default_clock)()
    created_at = _format_created_at(now_dt, deterministic=deterministic)
    expected = [RECON_OUTPUT_FILENAMES[fmt] for fmt in formats]
    resolved_out = resolve_out_dir(
        out,
        expected_files=expected,
        overwrite=overwrite,
        clock_fn=lambda: now_dt,
    )
    safe_report_name = redact_path_display(str(report_xlsx), verbose_unsafe=False)
    review_logs = [
        {
            "kind": "REVIEW",
            "code": "APPLY_REVIEW",
            "ref": safe_report_name,
            "detail_vi": f"Đã áp dụng duyệt tay từ file {safe_report_name}.",
            "detail_en": f"Applied review decisions from {safe_report_name}.",
        }
    ]
    written = write_recon_reports(
        reviewed,
        resolved_out,
        formats=formats,
        review_sheet=False,
        created_at=created_at,
        source_logs=review_logs,
    )
    if deterministic and "xlsx" in written:
        repack_xlsx_deterministic(written["xlsx"])

    message = msg(
        "apply_review_ok",
        lang,
        green=reviewed.summary.green_count,
        yellow=reviewed.summary.yellow_count,
        red=reviewed.summary.red_count,
    )
    _emit_recon_output(
        command_name="recon apply-review",
        message=message,
        result=reviewed,
        resolved_out=resolved_out,
        written=written,
        state_path=None,
        lang=lang,
        json_output=json_output,
        verbose_unsafe=verbose_unsafe,
        title_key="title_apply_review_summary",
    )
    return reviewed, resolved_out, written


@recon_app.callback(invoke_without_command=True)
@guarded
def recon_command(
    ctx: typer.Context,
    a: Annotated[
        str | None,
        typer.Option("--a", help="Nguồn A (thư mục XML, file ZIP/XML hoặc Excel/CSV)."),
    ] = None,
    b: Annotated[
        str | None,
        typer.Option("--b", help="Nguồn B (thư mục XML, file ZIP/XML hoặc Excel/CSV)."),
    ] = None,
    profile_a: Annotated[
        Path | None,
        typer.Option("--profile-a", help="File YAML profile cột cho nguồn A."),
    ] = None,
    profile_b: Annotated[
        Path | None,
        typer.Option("--profile-b", help="File YAML profile cột cho nguồn B."),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Thư mục xuất báo cáo đối soát."),
    ] = None,
    format_opt: Annotated[
        str,
        typer.Option("--format", "-f", help="Định dạng xuất: xlsx,json,md,csv."),
    ] = "xlsx,json,md,csv",
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="File YAML cấu hình ngưỡng đối soát (ReconConfig)."),
    ] = None,
    review_sheet: Annotated[
        bool,
        typer.Option(
            "--review-sheet",
            help="Thêm cột duyệt tay trên sheet Vàng và ghi kèm recon_state.json.",
        ),
    ] = False,
    deterministic: Annotated[
        bool,
        typer.Option("--deterministic", help="Ghi thời điểm tạo 'N/A (deterministic)'."),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Ghi đè đúng các file kết quả trong --out nếu đã có."),
    ] = False,
    lang: Annotated[
        str,
        typer.Option("--lang", help="Ngôn ngữ thông điệp console/JSON: vi hoặc en."),
    ] = "vi",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Chỉ in kết quả JSON hợp lệ ra stdout."),
    ] = False,
    verbose_unsafe: Annotated[
        bool,
        typer.Option(
            "--verbose-unsafe",
            help="Hiển thị đường dẫn đầy đủ (có thể chứa thông tin nhạy cảm).",
        ),
    ] = False,
) -> None:
    """Chạy đối soát 3 màu giữa hai nguồn A và B."""
    if ctx.invoked_subcommand is not None:
        return
    resolved_lang = validate_lang(lang)
    formats = parse_formats(format_opt, lang=resolved_lang)
    if not a or not b:
        raise CliUsageError(msg("err_recon_missing_ab", resolved_lang))
    if review_sheet and out is None:
        raise CliUsageError(msg("err_recon_review_needs_out", resolved_lang))
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)

    run_recon(
        source_a=a,
        source_b=b,
        profile_a=profile_a,
        profile_b=profile_b,
        out=out,
        formats=formats,
        config_path=config,
        review_sheet=review_sheet,
        deterministic=deterministic,
        overwrite=overwrite,
        lang=resolved_lang,
        json_output=json_output,
        verbose_unsafe=verbose_unsafe,
    )


@recon_app.command(
    "apply-review",
    help="Áp dụng quyết định duyệt tay từ sheet Vàng vào phiên đối soát đã lưu.",
)
@guarded
def apply_review_command(
    report_xlsx: Annotated[
        Path,
        typer.Argument(help="Đường dẫn file recon_report.xlsx đã điền quyết định duyệt."),
    ],
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="Thư mục xuất báo cáo sau khi duyệt."),
    ],
    state: Annotated[
        Path | None,
        typer.Option(
            "--state",
            help="Đường dẫn file recon_state.json (mặc định tìm cạnh report.xlsx).",
        ),
    ] = None,
    format_opt: Annotated[
        str,
        typer.Option("--format", "-f", help="Định dạng xuất: xlsx,json,md,csv."),
    ] = "xlsx,json,md,csv",
    deterministic: Annotated[
        bool,
        typer.Option("--deterministic", help="Ghi thời điểm tạo 'N/A (deterministic)'."),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Ghi đè đúng các file kết quả trong --out nếu đã có."),
    ] = False,
    lang: Annotated[
        str,
        typer.Option("--lang", help="Ngôn ngữ thông điệp console/JSON: vi hoặc en."),
    ] = "vi",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Chỉ in kết quả JSON hợp lệ ra stdout."),
    ] = False,
    verbose_unsafe: Annotated[
        bool,
        typer.Option(
            "--verbose-unsafe",
            help="Hiển thị đường dẫn đầy đủ (có thể chứa thông tin nhạy cảm).",
        ),
    ] = False,
) -> None:
    """Xác minh `state_token` và áp dụng quyết định trên sheet `Vàng`."""
    resolved_lang = validate_lang(lang)
    formats = parse_formats(format_opt, lang=resolved_lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)

    if not report_xlsx.is_file():
        safe = redact_path_display(str(report_xlsx), verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", resolved_lang, path=safe))

    run_apply_review(
        report_xlsx=report_xlsx,
        out=out,
        state_file=state,
        formats=formats,
        deterministic=deterministic,
        overwrite=overwrite,
        lang=resolved_lang,
        json_output=json_output,
        verbose_unsafe=verbose_unsafe,
    )


__all__ = [
    "EXIT_INPUT_ERROR",
    "apply_review_command",
    "default_clock",
    "load_recon_config_yaml",
    "recon_app",
    "recon_command",
    "run_apply_review",
    "run_recon",
]
