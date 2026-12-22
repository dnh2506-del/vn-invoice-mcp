"""`vninv export-accounting` command exporting MISA, Fast, or advisory VAT schedule `.xlsx`."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal

import typer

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
from vn_invoice_mcp.einvoice.loader import load_invoices

_DEFAULT_OUT_NAMES: dict[str, str] = {
    "misa": "misa_import.xlsx",
    "fast": "fast_import.xlsx",
    "vat_schedule": "vat_schedule.xlsx",
}


def _normalize_target(raw: str) -> Literal["misa", "fast", "vat_schedule"]:
    norm = raw.strip().lower().replace("-", "_")
    if norm == "misa":
        return "misa"
    if norm == "fast":
        return "fast"
    if norm == "vat_schedule":
        return "vat_schedule"
    raise CliUsageError(
        f"EXP006_UNSUPPORTED_TARGET: giá trị --target không hợp lệ '{raw}'. "
        "Chỉ nhận misa, fast hoặc vat-schedule."
    )


def _normalize_granularity(raw: str) -> Literal["line", "invoice"]:
    norm = raw.strip().lower()
    if norm == "line":
        return "line"
    if norm == "invoice":
        return "invoice"
    raise CliUsageError(f"Giá trị --granularity không hợp lệ '{raw}'. Chỉ nhận line hoặc invoice.")


def _parse_non_negative_decimal(raw: str, *, flag: str) -> Decimal:
    try:
        val = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise CliUsageError(f"Giá trị {flag} không phải số hợp lệ: '{raw}'.") from exc
    if not val.is_finite() or val < Decimal("0"):
        raise CliUsageError(f"Giá trị {flag} phải >= 0: '{raw}'.")
    return val


@guarded
def export_accounting_command(
    xml_dir: Annotated[
        Path,
        typer.Option("--xml-dir", help="Thư mục hoặc file hóa đơn điện tử XML/ZIP."),
    ],
    target: Annotated[
        str,
        typer.Option("--target", help="Đích kết xuất: misa, fast hoặc vat-schedule."),
    ],
    granularity: Annotated[
        str,
        typer.Option("--granularity", help="Mức chi tiết: line hoặc invoice."),
    ] = "line",
    non_cash_threshold_vnd: Annotated[
        str,
        typer.Option(
            "--non-cash-threshold-vnd",
            help="Ngưỡng kiểm tra chứng từ TTKDTM theo VND (mặc định: 5000000).",
        ),
    ] = "5000000",
    bank_recon_json: Annotated[
        Path | None,
        typer.Option(
            "--bank-recon-json",
            help="File JSON kết quả ThreeWayResult từ lệnh recon-3way (tùy chọn).",
        ),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Đường dẫn file .xlsx hoặc thư mục xuất (tùy chọn)."),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Ghi đè file kết quả đã tồn tại."),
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
    """Kết xuất hóa đơn XML sang mẫu Import MISA/Fast hoặc Bảng kê GTGT đầu vào."""
    resolved_lang = validate_lang(lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)

    norm_target = _normalize_target(target)
    norm_gran = _normalize_granularity(granularity)
    threshold_dec = _parse_non_negative_decimal(
        non_cash_threshold_vnd, flag="--non-cash-threshold-vnd"
    )

    if not xml_dir.exists():
        safe = redact_path_display(str(xml_dir), verbose_unsafe=False)
        raise CliInputError(f"Không tìm thấy đường dẫn --xml-dir: '{safe}'.")

    from vn_invoice_mcp.exporters.misa_fast import export_accounting_xlsx
    from vn_invoice_mcp.exporters.models import ExportConfig
    from vn_invoice_mcp.exporters.vat_schedule import (
        export_vat_schedule_xlsx,
        load_three_way_result_json,
    )

    three_way_obj = None
    if bank_recon_json is not None:
        if not bank_recon_json.is_file():
            safe_b = redact_path_display(str(bank_recon_json), verbose_unsafe=False)
            raise CliInputError(
                f"EXP007_INVALID_BANK_RECON_JSON: không tìm thấy --bank-recon-json '{safe_b}'."
            )
        three_way_obj, json_err = load_three_way_result_json(bank_recon_json)
        if json_err is not None:
            raise CliInputError(f"{json_err.code}: {json_err.message_vi}")

    loaded = load_invoices([xml_dir])

    out_xlsx: Path | None = None
    if out is not None:
        if out.suffix.lower() == ".xlsx":
            if out.exists() and not overwrite:
                safe_o = redact_path_display(str(out), verbose_unsafe=False)
                raise CliInputError(
                    f"File đầu ra đã tồn tại: '{safe_o}'. Dùng --overwrite để ghi đè."
                )
            out.parent.mkdir(parents=True, exist_ok=True)
            out_xlsx = out
        else:
            now_dt = datetime.now()
            fname = _DEFAULT_OUT_NAMES[norm_target]
            resolved_dir = resolve_out_dir(
                out,
                expected_files=[fname],
                overwrite=overwrite,
                clock_fn=lambda: now_dt,
            )
            out_xlsx = resolved_dir / fname

    cfg_target: Literal["misa", "fast"] = "misa" if norm_target == "vat_schedule" else norm_target
    cfg = ExportConfig(
        target=cfg_target,
        granularity=norm_gran,
        non_cash_threshold_vnd=threshold_dec,
    )
    if norm_target == "vat_schedule":
        exp_res = export_vat_schedule_xlsx(
            loaded.invoices,
            out_xlsx,
            config=cfg,
            three_way_result=three_way_obj,
        )
    else:
        exp_res = export_accounting_xlsx(loaded.invoices, out_xlsx, config=cfg)

    out_disp = (
        redact_path_display(str(exp_res.out_path), verbose_unsafe=verbose_unsafe)
        if exp_res.out_path is not None
        else ""
    )
    msg_vi = (
        f"Hoàn tất kết xuất '{norm_target}': {exp_res.invoice_count} HĐ, "
        f"{exp_res.row_count} dòng, cảnh báo TTKDTM={exp_res.flagged_non_cash_count}."
    )
    if json_output:
        emit_json(
            {
                "command": "export-accounting",
                "exit_code": EXIT_OK,
                "message": msg_vi,
                "target": exp_res.target,
                "granularity": exp_res.granularity,
                "verification_status": exp_res.verification_status,
                "invoice_count": exp_res.invoice_count,
                "row_count": exp_res.row_count,
                "flagged_non_cash_count": exp_res.flagged_non_cash_count,
                "non_cash_threshold_vnd": str(threshold_dec),
                "total_before_tax_vnd": str(exp_res.total_before_tax_vnd),
                "total_tax_vnd": str(exp_res.total_tax_vnd),
                "total_payable_vnd": str(exp_res.total_payable_vnd),
                "finding_codes": sorted({f.code for f in exp_res.findings}),
                "out_path": out_disp or None,
            }
        )
        return

    rows: list[tuple[str, str]] = [
        ("Đích kết xuất", exp_res.target),
        ("Mức chi tiết", exp_res.granularity),
        ("Số hóa đơn / dòng", f"{exp_res.invoice_count} / {exp_res.row_count}"),
        ("Tổng trước thuế", f"{exp_res.total_before_tax_vnd} VND"),
        ("Tổng thuế GTGT", f"{exp_res.total_tax_vnd} VND"),
        ("Tổng thanh toán", f"{exp_res.total_payable_vnd} VND"),
        ("Cờ rà soát TTKDTM", str(exp_res.flagged_non_cash_count)),
        ("File xuất", out_disp or "(chỉ tóm tắt - không ghi file)"),
    ]
    emit_kv_table("Kết quả kết xuất kế toán", rows, lang=resolved_lang)
    typer.echo(msg_vi)


__all__ = ["export_accounting_command"]
