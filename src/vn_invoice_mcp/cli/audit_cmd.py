"""`vninv audit` command orchestrating math/compliance auditing and 4-format reporting."""

from __future__ import annotations

import numbers
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError

from vn_invoice_mcp.audit.engine import audit_paths
from vn_invoice_mcp.audit.report import write_audit_reports
from vn_invoice_mcp.audit.rules import AuditConfig, AuditToleranceConfig
from vn_invoice_mcp.cli.exit_codes import (
    EXIT_FINDINGS,
    EXIT_OK,
    CliInputError,
    CliUsageError,
)
from vn_invoice_mcp.cli.exporters import AUDIT_OUTPUT_FILENAMES, parse_formats
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import Lang, msg, validate_lang
from vn_invoice_mcp.cli.out_dir import resolve_out_dir
from vn_invoice_mcp.cli.output import (
    emit_json,
    emit_kv_table,
    emit_verbose_unsafe_warning,
    redact_path_display,
)
from vn_invoice_mcp.cli.parse_cmd import check_inputs_exist, common_base_dir, validate_fail_on
from vn_invoice_mcp.einvoice.loader import LoadOptions
from vn_invoice_mcp.einvoice.signature import crypto_available
from vn_invoice_mcp.shadow.manifest import repack_xlsx_deterministic

_TOLERANCE_KEYS: frozenset[str] = frozenset(
    {
        "line_amount_vnd",
        "sum_rounding_per_line_vnd",
        "tax_per_rate_vnd",
        "total_payable_vnd",
        "strict_mode",
        "fx_decimals",
    }
)
_DECIMAL_TOLERANCE_KEYS: frozenset[str] = frozenset(
    {
        "line_amount_vnd",
        "sum_rounding_per_line_vnd",
        "tax_per_rate_vnd",
        "total_payable_vnd",
    }
)


def _coerce_non_negative_decimal(raw: object, *, field: str, lang: Lang) -> Decimal:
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
    if not dec.is_finite() or dec < Decimal("0"):
        raise CliInputError(msg("err_config_invalid", lang, detail=f"{field}: must be finite >= 0"))
    return dec


def _normalize_tolerance_dict(raw_tol: dict[str, Any], *, lang: Lang) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, val in raw_tol.items():
        if key in _DECIMAL_TOLERANCE_KEYS:
            normalized[key] = _coerce_non_negative_decimal(val, field=key, lang=lang)
        else:
            normalized[key] = val
    return normalized


def load_audit_config_yaml(
    config_path: Path,
    *,
    strict_override: bool,
    lang: Lang,
) -> AuditConfig:
    """Load and strictly validate a flat `tolerance.yaml` or full `AuditConfig` YAML file."""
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

    try:
        if "tolerance" in parsed:
            cfg_dict = dict(parsed)
            raw_tol = cfg_dict["tolerance"]
            if not isinstance(raw_tol, dict):
                raise CliInputError(
                    msg("err_config_invalid", lang, detail="tolerance must be a mapping")
                )
            cfg_dict["tolerance"] = _normalize_tolerance_dict(raw_tol, lang=lang)
            cfg = AuditConfig.model_validate(cfg_dict)
        elif set(parsed.keys()).issubset(_TOLERANCE_KEYS):
            tol = AuditToleranceConfig.model_validate(_normalize_tolerance_dict(parsed, lang=lang))
            cfg = AuditConfig(tolerance=tol)
        else:
            cfg = AuditConfig.model_validate(parsed)
    except ValidationError as exc:
        raise CliInputError(
            msg("err_config_invalid", lang, detail=f"{exc.error_count()} validation error(s)")
        ) from exc

    if strict_override:
        return cfg.model_copy(
            update={"tolerance": cfg.tolerance.model_copy(update={"strict_mode": True})}
        )
    return cfg


def _dec_str(value: Decimal) -> str:
    if value == Decimal("0"):
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


@guarded
def audit_command(
    paths: Annotated[
        list[str],
        typer.Argument(help="Đường dẫn file XML, thư mục, file ZIP hoặc mẫu glob cần kiểm toán."),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Thư mục xuất báo cáo (bỏ trống để chỉ xem tóm tắt)."),
    ] = None,
    format_opt: Annotated[
        str,
        typer.Option("--format", "-f", help="Định dạng xuất: xlsx,json,md,csv."),
    ] = "xlsx,json,md,csv",
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="File YAML cấu hình dung sai (tolerance.yaml)."),
    ] = None,
    workers: Annotated[
        int,
        typer.Option("--workers", "-w", help="Số tiến trình đọc song song (>= 1)."),
    ] = 1,
    verify_signature: Annotated[
        bool,
        typer.Option(
            "--verify-signature",
            help="Xác minh mật mã chữ ký số (cần gói tùy chọn [crypto]).",
        ),
    ] = False,
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Bật strict_mode=True (dung sai làm tròn = 0)."),
    ] = False,
    fail_on: Annotated[
        str,
        typer.Option("--fail-on", help="Ngưỡng trả mã thoát 1: error, warn hoặc never."),
    ] = "error",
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
    """Kiểm toán toán học và tuân thủ A001-A020 cho lô hóa đơn điện tử."""
    resolved_lang = validate_lang(lang)
    formats = parse_formats(format_opt, lang=resolved_lang)
    if workers < 1:
        raise CliUsageError(msg("err_invalid_workers", resolved_lang, value=workers))
    resolved_fail_on = validate_fail_on(fail_on, lang=resolved_lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)
    if verify_signature and not crypto_available():
        raise CliInputError(msg("err_crypto_missing", resolved_lang))

    audit_cfg = (
        load_audit_config_yaml(config, strict_override=strict, lang=resolved_lang)
        if config is not None
        else AuditConfig(tolerance=AuditToleranceConfig(strict_mode=strict))
    )

    check_inputs_exist(paths, lang=resolved_lang)

    result = audit_paths(
        paths,
        config=audit_cfg,
        load_options=LoadOptions(workers=workers, verify_signature=verify_signature),
    )

    resolved_out: Path | None = None
    written: dict[str, Path] = {}
    if out is not None:
        expected = [AUDIT_OUTPUT_FILENAMES[fmt] for fmt in formats]
        resolved_out = resolve_out_dir(out, expected_files=expected, overwrite=overwrite)
        written = write_audit_reports(
            result,
            resolved_out,
            formats=formats,
            lang="vi",
            base_dir=common_base_dir(paths),
        )
        if "xlsx" in written:
            repack_xlsx_deterministic(written["xlsx"])

    s = result.summary
    exceeded = (resolved_fail_on == "error" and s.error_count > 0) or (
        resolved_fail_on == "warn" and (s.error_count > 0 or s.warn_count > 0)
    )
    exit_code = EXIT_FINDINGS if exceeded else EXIT_OK
    message = (
        msg(
            "audit_failed_threshold",
            resolved_lang,
            fail_on=resolved_fail_on,
            invoices=s.total_invoices,
            errors=s.error_count,
            warns=s.warn_count,
            infos=s.info_count,
        )
        if exceeded
        else msg(
            "audit_ok",
            resolved_lang,
            invoices=s.total_invoices,
            errors=s.error_count,
            warns=s.warn_count,
            infos=s.info_count,
        )
    )

    if json_output:
        payload: dict[str, Any] = {
            "command": "audit",
            "exit_code": exit_code,
            "fail_on": resolved_fail_on,
            "strict_mode": audit_cfg.tolerance.strict_mode,
            "message": message,
            "summary": {
                "total_invoices": s.total_invoices,
                "clean_invoices": s.clean_invoices,
                "invoices_with_errors": s.invoices_with_errors,
                "invoices_with_warnings": s.invoices_with_warnings,
                "replaced_invoices_count": s.replaced_invoices_count,
                "failed_files_count": s.failed_files_count,
                "error_count": s.error_count,
                "warn_count": s.warn_count,
                "info_count": s.info_count,
                "by_code": s.by_code,
                "total_before_tax_vnd": _dec_str(s.total_before_tax_vnd),
                "total_tax_vnd": _dec_str(s.total_tax_vnd),
                "total_payable_vnd": _dec_str(s.total_payable_vnd),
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
        }
        emit_json(payload)
    else:
        rows: list[tuple[str, str]] = [
            (msg("lbl_invoices_parsed", resolved_lang), str(s.total_invoices)),
            (msg("lbl_clean_invoices", resolved_lang), str(s.clean_invoices)),
            (msg("lbl_error_count", resolved_lang), str(s.error_count)),
            (msg("lbl_warn_count", resolved_lang), str(s.warn_count)),
            (msg("lbl_info_count", resolved_lang), str(s.info_count)),
            (msg("lbl_replaced_count", resolved_lang), str(s.replaced_invoices_count)),
            (msg("lbl_failed_files", resolved_lang), str(s.failed_files_count)),
            (msg("lbl_total_payable_vnd", resolved_lang), _dec_str(s.total_payable_vnd)),
        ]
        if resolved_out is not None:
            rows.append(
                (
                    msg("lbl_out_dir", resolved_lang),
                    redact_path_display(str(resolved_out), verbose_unsafe=verbose_unsafe),
                )
            )
            rows.append(
                (
                    msg("lbl_written_files", resolved_lang),
                    ", ".join(sorted(p.name for p in written.values())),
                )
            )
        emit_kv_table(msg("title_audit_summary", resolved_lang), rows, lang=resolved_lang)
        typer.echo(message)

    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


__all__ = ["audit_command", "load_audit_config_yaml"]
