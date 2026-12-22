"""`vninv shadow` commands: `profile`, `generate`, `verify fidelity`, and `verify leak`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from vn_invoice_mcp.cli.exit_codes import (
    EXIT_FINDINGS,
    EXIT_OK,
    CliInputError,
    CliUsageError,
)
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import Lang, msg, validate_lang
from vn_invoice_mcp.cli.out_dir import ClockFn, resolve_out_dir
from vn_invoice_mcp.cli.output import (
    emit_error,
    emit_json,
    emit_kv_table,
    emit_verbose_unsafe_warning,
    redact_path_display,
)
from vn_invoice_mcp.shadow.gen_excel import generate_excel_from_profile, generate_recon_pair
from vn_invoice_mcp.shadow.gen_invoice import generate_invoices
from vn_invoice_mcp.shadow.gen_numeric import DEFAULT_REFERENCE_DATE
from vn_invoice_mcp.shadow.gen_sql import generate_sql_shadow
from vn_invoice_mcp.shadow.manifest import sha256_file, write_shadow_manifest
from vn_invoice_mcp.shadow.models import ShadowProfile
from vn_invoice_mcp.shadow.privacy import (
    ProfileLeakError,
    RealReference,
    scan_profile_for_leaks,
    write_profile_json,
)
from vn_invoice_mcp.shadow.profiler import profile_sources
from vn_invoice_mcp.shadow.verify import verify_fidelity, verify_leak

_SHADOW_KINDS: tuple[str, ...] = (
    "invoices",
    "excel",
    "sql",
    "recon-pair",
    "bank",
    "three-way",
    "cnb",
)

shadow_app = typer.Typer(
    name="shadow",
    help="Sinh và kiểm định dữ liệu shadow bảo toàn quyền riêng tư (2 pha tách biệt).",
    no_args_is_help=False,
    add_completion=False,
)
verify_app = typer.Typer(
    name="verify",
    help="Kiểm định độ trung thực thống kê (fidelity) và chống rò rỉ (leak).",
    no_args_is_help=False,
    add_completion=False,
)


def _default_clock() -> datetime:
    return datetime.now()


@shadow_app.callback(invoke_without_command=True)
def shadow_root(ctx: typer.Context) -> None:
    """Hiển thị hướng dẫn khi gọi `vninv shadow` không kèm lệnh con."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(EXIT_OK)


@verify_app.callback(invoke_without_command=True)
def verify_root(ctx: typer.Context) -> None:
    """Hiển thị hướng dẫn khi gọi `vninv shadow verify` không kèm lệnh con."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(EXIT_OK)


def _parse_positive_decimal(raw: str, *, lang: Lang) -> Decimal:
    cleaned = raw.strip()
    try:
        val = Decimal(cleaned)
    except InvalidOperation as exc:
        raise CliUsageError(msg("err_invalid_dp_epsilon", lang, value=raw)) from exc
    if not val.is_finite() or val <= Decimal("0"):
        raise CliUsageError(msg("err_invalid_dp_epsilon", lang, value=raw))
    return val


def _parse_ref_date(raw: str | None, *, lang: Lang) -> date:
    if raw is None:
        return DEFAULT_REFERENCE_DATE
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise CliUsageError(msg("err_invalid_ref_date", lang, value=raw)) from exc


def _check_real_sources_exist(paths: Sequence[str], *, lang: Lang) -> None:
    for raw in paths:
        if not Path(raw).exists():
            safe = redact_path_display(raw, verbose_unsafe=False)
            raise CliInputError(msg("err_input_not_found", lang, path=safe))


def _load_shadow_profile(path: Path, *, lang: Lang) -> ShadowProfile:
    if not path.is_file():
        safe = redact_path_display(str(path), verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", lang, path=safe))
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return ShadowProfile.model_validate(payload)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise CliInputError(msg("err_input", lang, detail=type(exc).__name__)) from exc


@shadow_app.command(
    "profile",
    help="Phân tích nguồn thật cục bộ thành profile.json chỉ chứa thống kê tổng hợp.",
)
@guarded
def shadow_profile_command(
    real_sources: Annotated[
        list[str],
        typer.Argument(help="Đường dẫn nguồn dữ liệu thật cục bộ (XML/Excel/CSV/SQLite/SQL)."),
    ],
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="Đường dẫn FILE đầu ra (ví dụ profile.json)."),
    ],
    k: Annotated[
        int,
        typer.Option("--k", help="Ngưỡng k-ẩn danh (>= 2)."),
    ] = 5,
    dp_epsilon: Annotated[
        str | None,
        typer.Option("--dp-epsilon", help="Tham số Differential Privacy (> 0, số thập phân)."),
    ] = None,
    alias_columns: Annotated[
        bool,
        typer.Option("--alias-columns", help="Ẩn danh tên bảng và cột trong profile.json."),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Cho phép ghi đè file profile.json đã tồn tại."),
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
    """Tạo `profile.json` an toàn từ nguồn dữ liệu thật và hủy `RealReference` khỏi RAM."""
    resolved_lang = validate_lang(lang)
    if k < 2:
        raise CliUsageError(msg("err_invalid_k", resolved_lang, value=k))
    eps = _parse_positive_decimal(dp_epsilon, lang=resolved_lang) if dp_epsilon else None
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)

    if out.is_dir() or (out.exists() and not overwrite):
        safe_out = redact_path_display(str(out), verbose_unsafe=False)
        raise CliInputError(msg("err_shadow_out_exists", resolved_lang, path=safe_out))

    _check_real_sources_exist(real_sources, lang=resolved_lang)
    existed_before = out.is_file()
    real_ref: RealReference | None = None
    try:
        profile, loaded_real = profile_sources(
            real_sources,
            k=k,
            dp_epsilon=eps,
            alias_columns=alias_columns,
        )
        real_ref = loaded_real
        write_profile_json(profile, out, real=real_ref)
    except ProfileLeakError as exc:
        if not existed_before and out.is_file():
            out.unlink()
        emit_error(msg("err_shadow_profile_leak", resolved_lang))
        raise typer.Exit(EXIT_FINDINGS) from exc
    finally:
        real_ref = None

    safe_out_disp = redact_path_display(str(out), verbose_unsafe=verbose_unsafe)
    message = msg("shadow_profile_ok", resolved_lang, path=out.name)
    if json_output:
        emit_json(
            {
                "command": "shadow profile",
                "exit_code": EXIT_OK,
                "message": message,
                "profile_file": safe_out_disp,
                "tables_count": len(profile.tables),
                "has_xml_structure": profile.xml_structure is not None,
                "k_anonymity": profile.k_anonymity,
                "dp_enabled": profile.dp_epsilon is not None,
                "alias_columns": profile.alias_columns,
            }
        )
        return

    rows: list[tuple[str, str]] = [
        (msg("lbl_profile_file", resolved_lang), safe_out_disp),
        (msg("lbl_tables_count", resolved_lang), str(len(profile.tables))),
        (msg("lbl_xml_structure", resolved_lang), str(profile.xml_structure is not None).lower()),
        (msg("lbl_k_anonymity", resolved_lang), str(profile.k_anonymity)),
        (msg("lbl_dp_enabled", resolved_lang), str(profile.dp_epsilon is not None).lower()),
        (msg("lbl_alias_columns", resolved_lang), str(profile.alias_columns).lower()),
    ]
    emit_kv_table(msg("title_shadow_profile", resolved_lang), rows, lang=resolved_lang)
    typer.echo(message)


def run_shadow_generate(
    *,
    kind: str,
    profile_path: Path | None,
    rows: int,
    seed: int,
    out: Path,
    reference_date: date,
    against_real: Sequence[str],
    overwrite: bool,
    lang: Lang,
    json_output: bool,
    verbose_unsafe: bool,
    clock_fn: ClockFn | None = None,
    bank: str = "vcb",
    bank_format: str = "xlsx",
    period: str = "2026-08",
    region: int = 1,
) -> tuple[Path, bool, bool | None, str]:
    """Core orchestration for `vninv shadow generate` with injectable `clock_fn`."""
    kind_norm = kind.strip().lower()
    if kind_norm not in _SHADOW_KINDS:
        raise CliUsageError(msg("err_invalid_shadow_kind", lang, value=kind))
    min_rows = 6 if kind_norm in ("recon-pair", "three-way") else 1
    if rows < min_rows:
        raise CliUsageError(msg("err_invalid_rows", lang, min_rows=min_rows, value=rows))
    if kind_norm not in ("recon-pair", "bank", "three-way", "cnb") and profile_path is None:
        raise CliUsageError(msg("err_shadow_profile_required", lang, kind=kind_norm))
    if kind_norm == "cnb" and region not in (1, 2, 3, 4):
        raise CliUsageError(f"Giá trị --region không hợp lệ: {region}.")

    loaded_profile: ShadowProfile | None = None
    if profile_path is not None:
        loaded_profile = _load_shadow_profile(profile_path, lang=lang)
        try:
            scan_profile_for_leaks(loaded_profile)
        except ProfileLeakError as exc:
            emit_error(msg("err_shadow_profile_leak", lang))
            raise typer.Exit(EXIT_FINDINGS) from exc

    real_ref: RealReference | None = None
    if against_real:
        _check_real_sources_exist(against_real, lang=lang)
        try:
            _, real_ref = profile_sources(against_real)
        except ProfileLeakError as exc:
            emit_error(msg("err_shadow_profile_leak", lang))
            raise typer.Exit(EXIT_FINDINGS) from exc

    resolved_out = resolve_out_dir(
        out,
        expected_files=["shadow.manifest.json", "profile.json", "accounting.xlsx", "shadow.db"],
        overwrite=overwrite,
        clock_fn=clock_fn if clock_fn is not None else _default_clock,
    )

    leak_checked = False
    leak_passed: bool | None = None
    manifest_sha = ""
    try:
        if kind_norm == "invoices":
            assert loaded_profile is not None
            write_profile_json(loaded_profile, resolved_out / "profile.json", real=real_ref)
            inv_res = generate_invoices(
                resolved_out,
                count=rows,
                seed=seed,
                profile=loaded_profile,
                reference_date=reference_date,
                real=real_ref,
            )
            manifest_sha = inv_res.manifest_sha256
        elif kind_norm == "excel":
            assert loaded_profile is not None
            created = generate_excel_from_profile(
                loaded_profile,
                resolved_out,
                rows=rows,
                seed=seed,
                reference_date=reference_date,
                real=real_ref,
            )
            write_profile_json(loaded_profile, resolved_out / "profile.json", real=real_ref)
            prof_sha = sha256_file(resolved_out / "profile.json")
            _, manifest_sha = write_shadow_manifest(
                resolved_out,
                seed=seed,
                profile_sha256=prof_sha,
                row_counts={p.name: rows for p in created},
            )
        elif kind_norm == "sql":
            assert loaded_profile is not None
            sql_res = generate_sql_shadow(
                loaded_profile,
                resolved_out,
                rows=rows,
                seed=seed,
                reference_date=reference_date,
                real=real_ref,
            )
            manifest_sha = sql_res.manifest_sha256
        elif kind_norm == "bank":
            from vn_invoice_mcp.shadow.gen_bank import (
                BankOutputFormat,
                generate_shadow_bank_statement,
            )

            fmt_cast: BankOutputFormat = (
                "csv"
                if bank_format == "csv"
                else ("html_xls" if bank_format == "html_xls" else "xlsx")
            )
            bank_res = generate_shadow_bank_statement(
                resolved_out,
                bank=bank,
                output_format=fmt_cast,
                seed=seed,
                reference_date=reference_date,
                real=real_ref,
            )
            manifest_sha = bank_res.manifest_sha256
        elif kind_norm == "three-way":
            from vn_invoice_mcp.shadow.gen_bank import (
                BankOutputFormat,
                generate_three_way_shadow_bundle,
            )

            fmt_cast_tw: BankOutputFormat = (
                "csv"
                if bank_format == "csv"
                else ("html_xls" if bank_format == "html_xls" else "xlsx")
            )
            tw_res = generate_three_way_shadow_bundle(
                resolved_out,
                bank=bank,
                output_format=fmt_cast_tw,
                rows=rows,
                seed=seed,
                reference_date=reference_date,
                real=real_ref,
            )
            manifest_sha = tw_res.manifest_sha256
        elif kind_norm == "cnb":
            from typing import Literal, cast

            from vn_invoice_mcp.shadow.gen_cnb import generate_shadow_cnb_bundle

            cnb_res = generate_shadow_cnb_bundle(
                resolved_out,
                period=period,
                region=cast(Literal[1, 2, 3, 4], region),
                seed=seed,
                real=real_ref,
            )
            manifest_sha = cnb_res.manifest_sha256
        else:
            pair_res = generate_recon_pair(
                resolved_out,
                rows=rows,
                seed=seed,
                profile=loaded_profile,
                reference_date=reference_date,
                real=real_ref,
            )
            manifest_sha = pair_res.manifest_sha256

        if real_ref is not None:
            leak_report = verify_leak(resolved_out, real_ref)
            leak_checked = True
            leak_passed = leak_report.passed
    except ProfileLeakError as exc:
        emit_error(msg("err_shadow_profile_leak", lang))
        raise typer.Exit(EXIT_FINDINGS) from exc
    finally:
        real_ref = None

    failed = leak_checked and leak_passed is False
    exit_code = EXIT_FINDINGS if failed else EXIT_OK
    message = (
        msg("shadow_gen_leak_failed", lang, seed=seed)
        if failed
        else msg(
            "shadow_gen_ok",
            lang,
            kind=kind_norm,
            seed=seed,
            leak_checked=str(leak_checked).lower(),
        )
    )
    safe_out_disp = redact_path_display(str(resolved_out), verbose_unsafe=verbose_unsafe)
    if json_output:
        emit_json(
            {
                "command": "shadow generate",
                "exit_code": exit_code,
                "message": message,
                "kind": kind_norm,
                "rows": rows,
                "seed": seed,
                "reference_date": reference_date.isoformat(),
                "leak_checked": leak_checked,
                "leak_passed": leak_passed,
                "manifest_sha256": manifest_sha,
                "out_dir": safe_out_disp,
            }
        )
    else:
        table_rows: list[tuple[str, str]] = [
            (msg("lbl_shadow_kind", lang), kind_norm),
            (msg("lbl_seed", lang), str(seed)),
            (msg("lbl_leak_checked", lang), str(leak_checked).lower()),
            (
                msg("lbl_leak_passed", lang),
                "n/a" if leak_passed is None else str(leak_passed).lower(),
            ),
            (msg("lbl_manifest_sha", lang), manifest_sha[:16]),
            (msg("lbl_out_dir", lang), safe_out_disp),
        ]
        emit_kv_table(msg("title_shadow_generate", lang), table_rows, lang=lang)
        typer.echo(message)

    if failed:
        raise typer.Exit(EXIT_FINDINGS)
    return resolved_out, leak_checked, leak_passed, manifest_sha


@shadow_app.command(
    "generate",
    help="Sinh dữ liệu shadow: invoices, excel, sql hoặc recon-pair.",
)
@guarded
def shadow_generate_command(
    kind: Annotated[
        str,
        typer.Argument(
            help="Loại dữ liệu cần sinh: invoices, excel, sql, recon-pair, bank, three-way, cnb."
        ),
    ],
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="Thư mục đầu ra cho dữ liệu shadow."),
    ],
    rows: Annotated[
        int,
        typer.Option(
            "--rows", help="Số dòng/hóa đơn cần sinh (mặc định 12; recon-pair/three-way >= 6)."
        ),
    ] = 12,
    seed: Annotated[
        int,
        typer.Option("--seed", help="Seed ngẫu nhiên xác định."),
    ] = 42,
    profile: Annotated[
        Path | None,
        typer.Option(
            "--profile",
            help="Đường dẫn profile.json (bắt buộc với invoices/excel/sql).",
        ),
    ] = None,
    reference_date: Annotated[
        str | None,
        typer.Option(
            "--reference-date",
            help="Ngày tham chiếu cố định YYYY-MM-DD (mặc định DEFAULT_REFERENCE_DATE).",
        ),
    ] = None,
    bank: Annotated[
        str,
        typer.Option("--bank", help="Mã ngân hàng cho kind=bank|three-way (vcb/tcb/mb/acb/bidv)."),
    ] = "vcb",
    bank_format: Annotated[
        str,
        typer.Option("--bank-format", help="Định dạng sao kê: xlsx, csv, html_xls."),
    ] = "xlsx",
    period: Annotated[
        str,
        typer.Option("--period", help="Kỳ lương/BHXH YYYY-MM cho kind=cnb (mặc định: 2026-08)."),
    ] = "2026-08",
    region: Annotated[
        int,
        typer.Option("--region", help="Vùng lương tối thiểu (1..4) cho kind=cnb."),
    ] = 1,
    against_real: Annotated[
        list[str] | None,
        typer.Option(
            "--against-real",
            help="Nguồn thật chỉ dùng trong RAM để chạy verify_leak sau khi sinh.",
        ),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Ghi đè file kết quả đã biết trong --out nếu đã có."),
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
    """Sinh dữ liệu giả xác định từ `profile.json`."""
    resolved_lang = validate_lang(lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)
    ref_d = _parse_ref_date(reference_date, lang=resolved_lang)
    run_shadow_generate(
        kind=kind,
        profile_path=profile,
        rows=rows,
        seed=seed,
        out=out,
        reference_date=ref_d,
        against_real=list(against_real or ()),
        overwrite=overwrite,
        lang=resolved_lang,
        json_output=json_output,
        verbose_unsafe=verbose_unsafe,
        bank=bank,
        bank_format=bank_format,
        period=period,
        region=region,
    )


@verify_app.command(
    "fidelity",
    help="So sánh độ trung thực thống kê giữa profile.json và thư mục shadow.",
)
@guarded
def shadow_verify_fidelity_command(
    profile_path: Annotated[
        Path,
        typer.Argument(help="Đường dẫn file profile.json gốc."),
    ],
    shadow_dir: Annotated[
        Path,
        typer.Argument(help="Thư mục dữ liệu shadow cần kiểm định."),
    ],
    reference_date: Annotated[
        str | None,
        typer.Option("--reference-date", help="Ngày tham chiếu cố định YYYY-MM-DD."),
    ] = None,
    lang: Annotated[
        str,
        typer.Option("--lang", help="Ngôn ngữ thông điệp console/JSON: vi hoặc en."),
    ] = "vi",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Chỉ in kết quả JSON hợp lệ ra stdout."),
    ] = False,
) -> None:
    """Kiểm định độ trung thực thống kê của dữ liệu shadow so với `profile.json`."""
    resolved_lang = validate_lang(lang)
    ref_d = _parse_ref_date(reference_date, lang=resolved_lang)
    prof = _load_shadow_profile(profile_path, lang=resolved_lang)
    if not shadow_dir.is_dir():
        safe_dir = redact_path_display(str(shadow_dir), verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", resolved_lang, path=safe_dir))

    report = verify_fidelity(prof, shadow_dir, reference_date=ref_d)
    total_checks = len(report.checks)
    passed_checks = sum(1 for c in report.checks if c.passed)
    exit_code = EXIT_OK if report.passed else EXIT_FINDINGS
    message = (
        msg("shadow_fidelity_ok", resolved_lang, passed=passed_checks, total=total_checks)
        if report.passed
        else msg(
            "err_shadow_fidelity_failed", resolved_lang, passed=passed_checks, total=total_checks
        )
    )
    if json_output:
        emit_json(
            {
                "command": "shadow verify fidelity",
                "exit_code": exit_code,
                "message": message,
                "passed": report.passed,
                "dp_relaxed": report.dp_relaxed,
                "checks_total": total_checks,
                "checks_passed": passed_checks,
                "findings_count": len(report.findings),
            }
        )
    else:
        rows: list[tuple[str, str]] = [
            (msg("lbl_checks_total", resolved_lang), str(total_checks)),
            (msg("lbl_checks_passed", resolved_lang), str(passed_checks)),
            (msg("lbl_failures_count", resolved_lang), str(len(report.findings))),
            (msg("lbl_dp_enabled", resolved_lang), str(report.dp_relaxed).lower()),
        ]
        emit_kv_table(msg("title_shadow_fidelity", resolved_lang), rows, lang=resolved_lang)
        typer.echo(message)

    if not report.passed:
        raise typer.Exit(EXIT_FINDINGS)


@verify_app.command(
    "leak",
    help="Kiểm tra rò rỉ dữ liệu thật trong thư mục shadow (chỉ đọc nguồn thật trong RAM).",
)
@guarded
def shadow_verify_leak_command(
    shadow_dir: Annotated[
        Path,
        typer.Argument(help="Thư mục dữ liệu shadow cần kiểm tra rò rỉ."),
    ],
    real: Annotated[
        list[str],
        typer.Option("--real", help="Nguồn dữ liệu thật cục bộ (chỉ đọc trong RAM)."),
    ],
    profile: Annotated[
        Path | None,
        typer.Option("--profile", help="Kiểm tra thêm file profile.json chống rò rỉ."),
    ] = None,
    k: Annotated[
        int,
        typer.Option("--k", help="Ngưỡng k-ẩn danh (>= 2)."),
    ] = 5,
    lang: Annotated[
        str,
        typer.Option("--lang", help="Ngôn ngữ thông điệp console/JSON: vi hoặc en."),
    ] = "vi",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Chỉ in kết quả JSON hợp lệ ra stdout."),
    ] = False,
) -> None:
    """Chạy `verify_leak` trực tiếp giữa `<shadow_dir>` và `--real` trong RAM."""
    resolved_lang = validate_lang(lang)
    if k < 2:
        raise CliUsageError(msg("err_invalid_k", resolved_lang, value=k))
    if not shadow_dir.is_dir():
        safe_dir = redact_path_display(str(shadow_dir), verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", resolved_lang, path=safe_dir))
    _check_real_sources_exist(real, lang=resolved_lang)
    if profile is not None and not profile.is_file():
        safe_prof = redact_path_display(str(profile), verbose_unsafe=False)
        raise CliInputError(msg("err_input_not_found", resolved_lang, path=safe_prof))

    _, loaded_real = profile_sources(real, k=k)
    real_ref: RealReference | None = loaded_real
    profile_passed = True
    try:
        assert real_ref is not None
        report = verify_leak(shadow_dir, real_ref, k=k)
        if profile is not None:
            try:
                payload = json.loads(profile.read_text(encoding="utf-8"))
                scan_profile_for_leaks(payload, real=real_ref)
            except (json.JSONDecodeError, ProfileLeakError):
                profile_passed = False
    finally:
        real_ref = None
        del loaded_real

    overall_passed = report.passed and profile_passed
    total_failures = len(report.failures) + (0 if profile_passed else 1)
    exit_code = EXIT_OK if overall_passed else EXIT_FINDINGS
    message = (
        msg("shadow_leak_ok", resolved_lang, warnings=len(report.warnings))
        if overall_passed
        else msg(
            "err_shadow_leak_failed",
            resolved_lang,
            failures=total_failures,
            warnings=len(report.warnings),
        )
    )
    if json_output:
        emit_json(
            {
                "command": "shadow verify leak",
                "exit_code": exit_code,
                "message": message,
                "passed": overall_passed,
                "profile_passed": profile_passed,
                "failures_count": total_failures,
                "warnings_count": len(report.warnings),
                "failure_codes": sorted(f.code for f in report.failures),
                "manifest_sha256": report.manifest_sha256,
            }
        )
    else:
        rows: list[tuple[str, str]] = [
            (msg("lbl_leak_passed", resolved_lang), str(overall_passed).lower()),
            (msg("lbl_failures_count", resolved_lang), str(total_failures)),
            (msg("lbl_warnings_count", resolved_lang), str(len(report.warnings))),
            (msg("lbl_manifest_sha", resolved_lang), report.manifest_sha256[:16]),
        ]
        emit_kv_table(msg("title_shadow_leak", resolved_lang), rows, lang=resolved_lang)
        typer.echo(message)

    if not overall_passed:
        raise typer.Exit(EXIT_FINDINGS)


shadow_app.add_typer(verify_app, name="verify")

__all__ = [
    "run_shadow_generate",
    "shadow_app",
    "shadow_generate_command",
    "shadow_profile_command",
    "shadow_verify_fidelity_command",
    "shadow_verify_leak_command",
    "verify_app",
]
