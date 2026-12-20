"""`vninv parse` command orchestrating safe XML loading and 4-format reporting."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any

import typer

from vn_invoice_mcp.cli.exit_codes import (
    EXIT_FINDINGS,
    EXIT_OK,
    EXIT_USAGE,
    CliInputError,
    CliUsageError,
)
from vn_invoice_mcp.cli.exporters import (
    PARSE_OUTPUT_FILENAMES,
    parse_formats,
    write_parse_reports,
)
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import Lang, msg, validate_lang
from vn_invoice_mcp.cli.out_dir import resolve_out_dir
from vn_invoice_mcp.cli.output import (
    emit_json,
    emit_kv_table,
    emit_verbose_unsafe_warning,
    redact_path_display,
)
from vn_invoice_mcp.einvoice.loader import LoadOptions, load_invoices
from vn_invoice_mcp.einvoice.signature import crypto_available

_GLOB_CHARS_RE = re.compile(r"[*?\[]")


def common_base_dir(paths: Sequence[str]) -> Path | None:
    """Return common parent directory for existing literal paths, or None."""
    resolved_dirs: list[str] = []
    for raw in paths:
        if _GLOB_CHARS_RE.search(raw):
            continue
        candidate = Path(raw)
        if candidate.is_dir():
            resolved_dirs.append(str(candidate.resolve()))
        elif candidate.is_file():
            resolved_dirs.append(str(candidate.resolve().parent))
    if not resolved_dirs:
        return None
    try:
        return Path(os.path.commonpath(resolved_dirs))
    except ValueError:
        return None


def check_inputs_exist(paths: Sequence[str], *, lang: Lang) -> None:
    """Raise `CliInputError` if all non-glob input paths are missing."""
    has_glob = any(_GLOB_CHARS_RE.search(raw) for raw in paths)
    if has_glob:
        return
    if not any(Path(raw).exists() for raw in paths):
        safe = redact_path_display(paths[0], verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", lang, path=safe))


@guarded
def parse_command(
    paths: Annotated[
        list[str],
        typer.Argument(help="Đường dẫn file XML, thư mục, file ZIP hoặc mẫu glob cần đọc."),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Thư mục xuất báo cáo (bỏ trống để chỉ xem tóm tắt)."),
    ] = None,
    format_opt: Annotated[
        str,
        typer.Option("--format", "-f", help="Định dạng xuất: xlsx,json,md,csv."),
    ] = "xlsx,json,md,csv",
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
        typer.Option("--strict", help="Trả mã thoát 1 nếu có lỗi đọc hoặc parse issue."),
    ] = False,
    no_recursive: Annotated[
        bool,
        typer.Option("--no-recursive", help="Không quét đệ quy thư mục con."),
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
    """Đọc và trích xuất dữ liệu hóa đơn điện tử XML/ZIP an toàn (offline)."""
    resolved_lang = validate_lang(lang)
    formats = parse_formats(format_opt, lang=resolved_lang)
    if workers < 1:
        raise CliUsageError(msg("err_invalid_workers", resolved_lang, value=workers))
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)
    if verify_signature and not crypto_available():
        raise CliInputError(msg("err_crypto_missing", resolved_lang))

    check_inputs_exist(paths, lang=resolved_lang)

    report = load_invoices(
        paths,
        options=LoadOptions(
            recursive=not no_recursive,
            workers=workers,
            verify_signature=verify_signature,
        ),
    )

    resolved_out: Path | None = None
    written: dict[str, Path] = {}
    if out is not None:
        expected = [PARSE_OUTPUT_FILENAMES[fmt] for fmt in formats]
        resolved_out = resolve_out_dir(out, expected_files=expected, overwrite=overwrite)
        written = write_parse_reports(
            report,
            resolved_out,
            formats=formats,
            base_dir=common_base_dir(paths),
        )

    parse_issues_count = sum(len(inv.parse_issues) for inv in report.invoices) + sum(
        1 for f in report.findings if f.code != "L001_SKIPPED_NON_XML"
    )
    strict_failed = strict and (bool(report.failed_files) or parse_issues_count > 0)
    exit_code = EXIT_FINDINGS if strict_failed else EXIT_OK
    message = (
        msg(
            "parse_strict_failed",
            resolved_lang,
            issues=parse_issues_count,
            failed=len(report.failed_files),
        )
        if strict_failed
        else msg(
            "parse_ok",
            resolved_lang,
            invoices=len(report.invoices),
            failed=len(report.failed_files),
        )
    )

    safe_failed = [
        redact_path_display(item, verbose_unsafe=verbose_unsafe) for item in report.failed_files
    ]
    if json_output:
        payload: dict[str, Any] = {
            "command": "parse",
            "exit_code": exit_code,
            "message": message,
            "summary": {
                "files_seen": report.files_seen,
                "xml_files": report.xml_files,
                "skipped_non_xml": report.skipped_non_xml,
                "invoices_parsed": len(report.invoices),
                "failed_files_count": len(report.failed_files),
                "parse_issues_count": parse_issues_count,
            },
            "failed_files": safe_failed,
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
            (msg("lbl_files_seen", resolved_lang), str(report.files_seen)),
            (msg("lbl_xml_files", resolved_lang), str(report.xml_files)),
            (msg("lbl_skipped_non_xml", resolved_lang), str(report.skipped_non_xml)),
            (msg("lbl_invoices_parsed", resolved_lang), str(len(report.invoices))),
            (msg("lbl_failed_files", resolved_lang), str(len(report.failed_files))),
            (msg("lbl_parse_issues", resolved_lang), str(parse_issues_count)),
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
        emit_kv_table(msg("title_parse_summary", resolved_lang), rows, lang=resolved_lang)
        typer.echo(message)

    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


def validate_fail_on(raw: str, *, lang: Lang) -> str:
    """Validate `--fail-on` threshold option."""
    cleaned = raw.strip().lower()
    if cleaned in ("error", "warn", "never"):
        return cleaned
    raise CliUsageError(msg("err_invalid_fail_on", lang, value=raw))


__all__ = [
    "EXIT_USAGE",
    "check_inputs_exist",
    "common_base_dir",
    "parse_command",
    "validate_fail_on",
]
