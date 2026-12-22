"""`vninv recon-cnb` command wiring 2-tier C&B / BHXH / Bank payroll reconciliation.

Lazy-imports `vn_invoice_mcp.cnb.*` and `vn_invoice_mcp.bank.*` inside the command body.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal, cast

import typer
from pydantic import ValidationError

from vn_invoice_mcp.cli.exit_codes import EXIT_OK, CliInputError, CliUsageError
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import validate_lang
from vn_invoice_mcp.cli.out_dir import resolve_out_dir
from vn_invoice_mcp.cli.output import (
    emit_json,
    emit_kv_table,
    emit_verbose_unsafe_warning,
    redact_path_display,
)

_ALLOWED_FORMATS: frozenset[str] = frozenset({"xlsx", "csv", "json", "md"})


def _parse_formats_csv(raw: str) -> tuple[str, ...]:
    items: list[str] = []
    for part in raw.split(","):
        norm = part.strip().lower()
        if not norm:
            continue
        if norm not in _ALLOWED_FORMATS:
            raise CliUsageError(f"Định dạng báo cáo không hợp lệ: '{part}'.")
        if norm not in items:
            items.append(norm)
    if not items:
        raise CliUsageError("Cần ít nhất một định dạng báo cáo trong --formats.")
    return tuple(items)


def _parse_non_negative_decimal(raw: str, *, flag: str) -> Decimal:
    try:
        val = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise CliUsageError(f"Giá trị {flag} không phải số hợp lệ: '{raw}'.") from exc
    if not val.is_finite() or val < Decimal("0"):
        raise CliUsageError(f"Giá trị {flag} phải >= 0: '{raw}'.")
    return val


@guarded
def recon_cnb_command(
    payroll: Annotated[
        Path,
        typer.Option("--payroll", help="File bảng lương Excel/CSV."),
    ],
    period: Annotated[
        str,
        typer.Option("--period", help="Kỳ lương/BHXH theo định dạng YYYY-MM."),
    ],
    c12: Annotated[
        Path | None,
        typer.Option("--c12", help="File thông báo C12-TS (tùy chọn)."),
    ] = None,
    d02: Annotated[
        Path | None,
        typer.Option("--d02", help="File danh sách D02-LT (tùy chọn)."),
    ] = None,
    bank: Annotated[
        Path | None,
        typer.Option("--bank", help="File sao kê ngân hàng (tùy chọn)."),
    ] = None,
    batch_payroll: Annotated[
        Path | None,
        typer.Option("--batch-payroll", help="File danh sách chi lương lô (tùy chọn)."),
    ] = None,
    region: Annotated[
        int,
        typer.Option("--region", help="Vùng lương tối thiểu (1, 2, 3 hoặc 4)."),
    ] = 1,
    bhxh_cap_vnd: Annotated[
        str | None,
        typer.Option("--bhxh-cap-vnd", help="Ghi đè trần lương đóng BHXH/BHYT (VND)."),
    ] = None,
    bhtn_cap_vnd: Annotated[
        str | None,
        typer.Option("--bhtn-cap-vnd", help="Ghi đè trần lương đóng BHTN (VND)."),
    ] = None,
    amount_tol_vnd: Annotated[
        str,
        typer.Option("--amount-tol-vnd", help="Ngưỡng dung sai làm tròn VND (mặc định: 1000)."),
    ] = "1000",
    out_dir: Annotated[
        Path | None,
        typer.Option(
            "--out-dir", "-o", help="Thư mục xuất báo cáo C&B (bỏ qua nếu chỉ xem tóm tắt)."
        ),
    ] = None,
    formats: Annotated[
        str,
        typer.Option("--formats", help="Danh sách định dạng xuất: xlsx,csv,json,md."),
    ] = "xlsx,csv,json,md",
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Ghi đè file kết quả đã tồn tại trong --out-dir."),
    ] = False,
    lang: Annotated[
        str,
        typer.Option("--lang", help="Ngôn ngữ console/JSON: vi hoặc en."),
    ] = "vi",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Chỉ in JSON hợp lệ ra stdout."),
    ] = False,
    verbose_unsafe: Annotated[
        bool,
        typer.Option(
            "--verbose-unsafe",
            help="Hiển thị đường dẫn đầy đủ (có thể chứa thông tin nhạy cảm).",
        ),
    ] = False,
) -> None:
    """Đối soát C&B 2 tầng (Bảng lương <-> C12-TS / D02-LT <-> Batch / Sao kê NH)."""
    resolved_lang = validate_lang(lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)

    if region not in (1, 2, 3, 4):
        raise CliUsageError(f"Giá trị --region không hợp lệ: {region}. Chỉ nhận 1, 2, 3 hoặc 4.")

    bhxh_cap_dec = (
        _parse_non_negative_decimal(bhxh_cap_vnd, flag="--bhxh-cap-vnd")
        if bhxh_cap_vnd is not None
        else None
    )
    bhtn_cap_dec = (
        _parse_non_negative_decimal(bhtn_cap_vnd, flag="--bhtn-cap-vnd")
        if bhtn_cap_vnd is not None
        else None
    )
    tol_dec = _parse_non_negative_decimal(amount_tol_vnd, flag="--amount-tol-vnd")
    fmt_tuple = _parse_formats_csv(formats)

    from vn_invoice_mcp.cnb.models import CnBConfig

    try:
        cfg = CnBConfig(
            period=period,
            region=cast(Literal[1, 2, 3, 4], region),
            bhxh_cap_vnd=bhxh_cap_dec,
            bhtn_cap_vnd=bhtn_cap_dec,
            amount_tol_vnd=tol_dec,
        )
    except ValidationError as exc:
        raise CliUsageError(f"Cấu hình kỳ --period không hợp lệ: '{period}'.") from exc

    _, _, cap_findings = cfg.resolve_caps()
    if cap_findings:
        raise CliInputError(
            f"{cap_findings[0].code}: không thể suy luận trần BHXH/BHTN mặc định "
            f"cho kỳ '{cfg.period}'. Hãy truyền --bhxh-cap-vnd và --bhtn-cap-vnd."
        )

    for candidate, flag_name in (
        (payroll, "--payroll"),
        (c12, "--c12"),
        (d02, "--d02"),
        (bank, "--bank"),
        (batch_payroll, "--batch-payroll"),
    ):
        if candidate is not None and not candidate.exists():
            safe = redact_path_display(str(candidate), verbose_unsafe=False)
            raise CliInputError(f"Không tìm thấy đường dẫn {flag_name}: '{safe}'.")

    from vn_invoice_mcp.bank.loader import load_bank_statement
    from vn_invoice_mcp.cnb.engine import reconcile_cnb
    from vn_invoice_mcp.cnb.loader import (
        load_batch_payroll,
        load_c12_summary,
        load_d02_roster,
        load_payroll_sheet,
    )
    from vn_invoice_mcp.cnb.report_cnb import CNB_OUTPUT_FILENAMES, write_cnb_reports

    payroll_res = load_payroll_sheet(payroll)
    c12_res = load_c12_summary(c12) if c12 is not None else None
    d02_res = load_d02_roster(d02) if d02 is not None else None
    batch_res = load_batch_payroll(batch_payroll) if batch_payroll is not None else None
    bank_stmt = load_bank_statement(bank) if bank is not None else None

    source_paths: dict[str, str] = {
        "payroll": redact_path_display(str(payroll), verbose_unsafe=False),
    }
    if c12 is not None:
        source_paths["c12"] = redact_path_display(str(c12), verbose_unsafe=False)
    if d02 is not None:
        source_paths["d02"] = redact_path_display(str(d02), verbose_unsafe=False)
    if bank is not None:
        source_paths["bank"] = redact_path_display(str(bank), verbose_unsafe=False)
    if batch_payroll is not None:
        source_paths["batch_payroll"] = redact_path_display(
            str(batch_payroll), verbose_unsafe=False
        )

    result = reconcile_cnb(
        payroll_res.payroll_rows,
        config=cfg,
        c12_summary=c12_res.c12_summary if c12_res is not None else None,
        d02_rows=d02_res.d02_rows if d02_res is not None else (),
        batch_rows=batch_res.batch_rows if batch_res is not None else (),
        bank_statement=bank_stmt,
        source_paths=source_paths,
    )

    written_paths: dict[str, str] = {}
    if out_dir is not None:
        now_dt = datetime.now()
        expected = [CNB_OUTPUT_FILENAMES[f] for f in fmt_tuple]
        resolved_out = resolve_out_dir(
            out_dir,
            expected_files=expected,
            overwrite=overwrite,
            clock_fn=lambda: now_dt,
        )
        written = write_cnb_reports(result, resolved_out, formats=fmt_tuple)
        written_paths = {
            k: redact_path_display(str(v), verbose_unsafe=verbose_unsafe)
            for k, v in written.items()
        }

    s = result.summary
    msg_vi = (
        f"Hoàn tất đối soát C&B kỳ {s.period}: Xanh={s.green_count}, "
        f"Vàng={s.yellow_count}, Đỏ={s.red_count}, chế độ chi={s.disbursement_mode}."
    )
    if json_output:
        emit_json(
            {
                "command": "recon-cnb",
                "exit_code": EXIT_OK,
                "message": msg_vi,
                "period": s.period,
                "region": s.region,
                "disbursement_mode": s.disbursement_mode,
                "payroll_count": s.payroll_count,
                "active_participant_count": s.active_participant_count,
                "d02_count": s.d02_count,
                "bhxh_cap_vnd": str(s.bhxh_cap_vnd),
                "bhtn_cap_vnd": str(s.bhtn_cap_vnd),
                "total_due_vnd": str(s.total_due_vnd),
                "total_net_pay_vnd": str(s.total_net_pay_vnd),
                "green_count": s.green_count,
                "yellow_count": s.yellow_count,
                "red_count": s.red_count,
                "reason_codes": sorted(
                    {
                        *(t1.reason_code.value for t1 in result.tier1_checks),
                        *(t2.reason_code.value for t2 in result.tier2_insurance),
                        *(py.reason_code.value for py in result.payroll_payments),
                    }
                ),
                "reports": written_paths,
                "input_hash": result.input_hash,
            }
        )
        return

    rows: list[tuple[str, str]] = [
        ("Kỳ lương/BHXH", f"{s.period} (vùng {s.region})"),
        ("Chế độ chi lương", s.disbursement_mode),
        (
            "Nhân sự / Tham gia / D02",
            f"{s.payroll_count} / {s.active_participant_count} / {s.d02_count}",
        ),
        ("Trần BHXH / BHTN", f"{s.bhxh_cap_vnd} / {s.bhtn_cap_vnd} VND"),
        ("Tổng phải đóng BHXH", f"{s.total_due_vnd} VND"),
        ("Tổng thực lĩnh", f"{s.total_net_pay_vnd} VND"),
        ("Xanh / Vàng / Đỏ", f"{s.green_count} / {s.yellow_count} / {s.red_count}"),
    ]
    emit_kv_table("Kết quả đối soát C&B 2 tầng", rows, lang=resolved_lang)
    typer.echo(msg_vi)


__all__ = ["recon_cnb_command"]
