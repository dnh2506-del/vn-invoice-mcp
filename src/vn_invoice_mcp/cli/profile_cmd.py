"""`vninv profile inspect` command wrapping `recon.profiles.inspect_source`."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from vn_invoice_mcp.cli.exit_codes import EXIT_OK, CliInputError
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import msg, validate_lang
from vn_invoice_mcp.cli.output import (
    emit_json,
    emit_kv_table,
    emit_verbose_unsafe_warning,
    redact_path_display,
)
from vn_invoice_mcp.recon.profiles import inspect_source

profile_app = typer.Typer(
    name="profile",
    help="Kiểm tra bố cục bảng tính Excel/CSV và sinh gợi ý profile YAML.",
    no_args_is_help=False,
    add_completion=False,
)


@profile_app.callback(invoke_without_command=True)
def profile_root(ctx: typer.Context) -> None:
    """Hiển thị hướng dẫn khi gọi `vninv profile` không kèm lệnh con."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(EXIT_OK)


@profile_app.command(
    "inspect",
    help="Quét file Excel/CSV, nhận diện dòng tiêu đề, ánh xạ cột và xuất profile YAML mẫu.",
)
@guarded
def profile_inspect_command(
    excel_path: Annotated[
        Path,
        typer.Argument(help="Đường dẫn file Excel (.xlsx/.xlsm/.xls) hoặc CSV cần kiểm tra."),
    ],
    write_profile: Annotated[
        Path | None,
        typer.Option("--write-profile", help="Ghi profile YAML gợi ý ra đường dẫn này."),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Cho phép ghi đè file YAML đã tồn tại."),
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
    """Kiểm tra cấu trúc file bảng tính và gợi ý YAML profile."""
    resolved_lang = validate_lang(lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)
    if not excel_path.is_file():
        safe = redact_path_display(str(excel_path), verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", resolved_lang, path=safe))

    result = inspect_source(excel_path)
    selected_report = next(
        (s for s in result.sheets if s.sheet_name == result.selected_sheet),
        result.sheets[0] if result.sheets else None,
    )
    header_row = selected_report.header_detection.header_row if selected_report else None
    mappings = selected_report.header_detection.mappings if selected_report else ()

    written_path: Path | None = None
    if write_profile is not None:
        if write_profile.exists() and not overwrite:
            safe_out = redact_path_display(str(write_profile), verbose_unsafe=False)
            raise CliInputError(msg("err_profile_exists", resolved_lang, path=safe_out))
        write_profile.parent.mkdir(parents=True, exist_ok=True)
        write_profile.write_text(result.suggested_yaml, encoding="utf-8", newline="\n")
        written_path = write_profile

    message = msg(
        "profile_inspect_ok",
        resolved_lang,
        role=result.inferred_role.value,
        mapped=len(mappings),
    )

    if json_output:
        payload: dict[str, Any] = {
            "command": "profile inspect",
            "exit_code": EXIT_OK,
            "message": message,
            "file": redact_path_display(str(excel_path), verbose_unsafe=verbose_unsafe),
            "file_format": result.file_format,
            "inferred_role": result.inferred_role.value,
            "selected_sheet": result.selected_sheet,
            "header_row": header_row,
            "mapped_columns": [
                {
                    "logical_field": m.logical_field,
                    "col_letter": m.col_letter,
                    "header_raw": m.header_raw,
                    "inferred_type": m.inferred_type.value,
                    "match_kind": m.match_kind,
                }
                for m in mappings
            ],
            "findings_count": len(result.findings),
            "profile_written": (
                redact_path_display(str(written_path), verbose_unsafe=verbose_unsafe)
                if written_path is not None
                else None
            ),
        }
        emit_json(payload)
        return

    rows: list[tuple[str, str]] = [
        (msg("lbl_role", resolved_lang), result.inferred_role.value),
        (msg("lbl_sheet", resolved_lang), result.selected_sheet or ""),
        (msg("lbl_header_row", resolved_lang), str(header_row) if header_row is not None else "-"),
        (msg("lbl_columns_mapped", resolved_lang), str(len(mappings))),
    ]
    if written_path is not None:
        rows.append(
            (
                msg("lbl_profile_written", resolved_lang),
                redact_path_display(str(written_path), verbose_unsafe=verbose_unsafe),
            )
        )
    emit_kv_table(msg("title_profile_summary", resolved_lang), rows, lang=resolved_lang)
    typer.echo(message)


__all__ = ["profile_app", "profile_inspect_command"]
