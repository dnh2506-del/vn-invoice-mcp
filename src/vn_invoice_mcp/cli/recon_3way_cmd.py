"""`vninv recon-3way` command wiring XML <-> Ledger <-> Bank Statement reconciliation.

Lazy-imports `vn_invoice_mcp.bank.*` inside the command body to avoid any circular import
between `cli/` and `bank/`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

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
from vn_invoice_mcp.models.recon import ReconConfig
from vn_invoice_mcp.recon.engine import reconcile_sources
from vn_invoice_mcp.recon.profiles import inspect_source, load_profile
from vn_invoice_mcp.recon.sources import load_source

_ALLOWED_FLOW_MODES: frozenset[str] = frozenset({"payable", "receivable", "auto"})
_ALLOWED_BANK_PROFILES: frozenset[str] = frozenset({"auto", "vcb", "tcb", "mb", "acb", "bidv"})
_ALLOWED_FORMATS: frozenset[str] = frozenset({"xlsx", "json", "md", "csv"})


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
def recon_3way_command(
    xml_dir: Annotated[
        Path,
        typer.Option("--xml-dir", help="Thư mục hoặc file hóa đơn điện tử XML/ZIP."),
    ],
    ledger: Annotated[
        Path,
        typer.Option("--ledger", help="File bảng kê/sổ công nợ Excel hoặc CSV."),
    ],
    bank: Annotated[
        Path,
        typer.Option("--bank", help="File sao kê ngân hàng (.xlsx, .csv, HTML-.xls)."),
    ],
    profile: Annotated[
        str,
        typer.Option(
            "--profile", help="Profile cột sổ công nợ (mặc định: auto hoặc đường dẫn YAML)."
        ),
    ] = "auto",
    bank_profile: Annotated[
        str,
        typer.Option(
            "--bank-profile",
            help="Profile sao kê ngân hàng: auto, vcb, tcb, mb, acb, bidv.",
        ),
    ] = "auto",
    flow_mode: Annotated[
        str,
        typer.Option("--flow-mode", help="Chiều dòng tiền: payable, receivable, hoặc auto."),
    ] = "payable",
    early_pay_days: Annotated[
        int,
        typer.Option("--early-pay-days", help="Số ngày thanh toán sớm tối đa (>= 0)."),
    ] = 3,
    payment_lag_days: Annotated[
        int,
        typer.Option("--payment-lag-days", help="Số ngày trễ hạch toán ngân hàng tối đa (>= 0)."),
    ] = 45,
    fee_tol: Annotated[
        str,
        typer.Option("--fee-tol", help="Ngưỡng lệch phí chuyển khoản VND (mặc định: 11000)."),
    ] = "11000",
    max_group_size: Annotated[
        int,
        typer.Option("--max-group-size", help="Số hóa đơn tối đa trong nhóm gộp N-1 (2..12)."),
    ] = 6,
    max_installments: Annotated[
        int,
        typer.Option("--max-installments", help="Số đợt trả tối đa trong nhóm 1-N (2..12)."),
    ] = 4,
    out_dir: Annotated[
        Path | None,
        typer.Option("--out-dir", "-o", help="Thư mục xuất báo cáo 3 chiều."),
    ] = None,
    formats: Annotated[
        str,
        typer.Option("--formats", help="Danh sách định dạng xuất: xlsx,json,md,csv."),
    ] = "xlsx,json,md,csv",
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
    """Đối soát 3 chiều tất định (XML <-> Sổ công nợ <-> Sao kê ngân hàng)."""
    resolved_lang = validate_lang(lang)
    if verbose_unsafe:
        emit_verbose_unsafe_warning(resolved_lang)

    flow_norm = flow_mode.strip().lower()
    if flow_norm not in _ALLOWED_FLOW_MODES:
        raise CliUsageError(
            f"Giá trị --flow-mode không hợp lệ: '{flow_mode}'. Chọn payable, receivable, hoặc auto."
        )
    bank_prof_norm = bank_profile.strip().lower()
    if bank_prof_norm not in _ALLOWED_BANK_PROFILES and not Path(bank_profile).is_file():
        raise CliUsageError(f"Giá trị --bank-profile không hợp lệ: '{bank_profile}'.")
    if early_pay_days < 0 or payment_lag_days < 0:
        raise CliUsageError("--early-pay-days và --payment-lag-days phải >= 0.")
    if not (2 <= max_group_size <= 12) or not (2 <= max_installments <= 12):
        raise CliUsageError("--max-group-size và --max-installments phải nằm trong [2, 12].")

    fee_tol_dec = _parse_non_negative_decimal(fee_tol, flag="--fee-tol")
    fmt_tuple = _parse_formats_csv(formats)

    for p, label in ((xml_dir, "--xml-dir"), (ledger, "--ledger"), (bank, "--bank")):
        if not p.exists():
            safe = redact_path_display(str(p), verbose_unsafe=False)
            raise CliInputError(f"Không tìm thấy đường dẫn {label}: '{safe}'.")

    from vn_invoice_mcp.bank.loader import load_bank_statement
    from vn_invoice_mcp.bank.profiles import load_bank_profile
    from vn_invoice_mcp.bank.report_3way import THREE_WAY_OUTPUT_FILENAMES, write_three_way_reports
    from vn_invoice_mcp.bank.three_way import BankFlowMode, ThreeWayConfig, reconcile_three_way

    loaded_xml = load_invoices([xml_dir])
    if profile.strip().lower() == "auto":
        inspected = inspect_source(ledger)
        if inspected.suggested_profile is None:
            raise CliInputError("Không tự nhận diện được cột của file --ledger.")
        ledger_prof = inspected.suggested_profile
    else:
        ledger_prof = load_profile(Path(profile))
    src_b = load_source(ledger, ledger_prof, source_id="side_b")
    recon_2way = reconcile_sources(loaded_xml.invoices, src_b, config=ReconConfig())

    bank_prof_obj = None if bank_prof_norm == "auto" else load_bank_profile(bank_profile)
    bank_stmt = load_bank_statement(bank, profile=bank_prof_obj)

    cfg = ThreeWayConfig(
        flow_mode=BankFlowMode(flow_norm),
        early_pay_days=early_pay_days,
        payment_lag_days=payment_lag_days,
        fee_tol_vnd=fee_tol_dec,
        max_group_size=max_group_size,
        max_installments=max_installments,
    )
    result = reconcile_three_way(
        recon_2way,
        bank_stmt,
        config=cfg,
        source_paths={
            "xml_dir": redact_path_display(str(xml_dir), verbose_unsafe=False),
            "ledger": redact_path_display(str(ledger), verbose_unsafe=False),
            "bank": redact_path_display(str(bank), verbose_unsafe=False),
        },
    )

    written_paths: dict[str, str] = {}
    if out_dir is not None:
        now_dt = datetime.now()
        expected = [THREE_WAY_OUTPUT_FILENAMES[f] for f in fmt_tuple]
        resolved_out = resolve_out_dir(
            out_dir,
            expected_files=expected,
            overwrite=overwrite,
            clock_fn=lambda: now_dt,
        )
        written = write_three_way_reports(result, resolved_out, formats=fmt_tuple)
        written_paths = {
            k: redact_path_display(str(v), verbose_unsafe=verbose_unsafe)
            for k, v in written.items()
        }

    s = result.summary
    msg_vi = (
        f"Hoàn tất đối soát 3 chiều: Xanh={s.green_count}, Vàng={s.yellow_count}, "
        f"Đỏ={s.red_count}, Phí NH={s.bank_fee_count}, Ngược chiều={s.opposite_flow_count}."
    )
    if json_output:
        emit_json(
            {
                "command": "recon-3way",
                "exit_code": EXIT_OK,
                "message": msg_vi,
                "bank_code": result.bank_code or "unknown",
                "flow_mode": s.flow_mode.value,
                "resolved_direction": s.resolved_direction.value,
                "green_count": s.green_count,
                "yellow_count": s.yellow_count,
                "red_count": s.red_count,
                "bank_fee_count": s.bank_fee_count,
                "opposite_flow_count": s.opposite_flow_count,
                "total_expected_vnd": str(s.total_expected_vnd),
                "total_paid_vnd": str(s.total_paid_vnd),
                "total_diff_vnd": str(s.total_diff_vnd),
                "reports": written_paths,
                "input_hash": result.input_hash,
            }
        )
        return

    rows: list[tuple[str, str]] = [
        ("Ngân hàng", result.bank_code or "unknown"),
        ("Chiều dòng tiền", f"{s.flow_mode.value} -> {s.resolved_direction.value}"),
        ("Xanh", str(s.green_count)),
        ("Vàng", str(s.yellow_count)),
        ("Đỏ (CRITICAL_MISMATCH)", str(s.red_count)),
        ("Phí ngân hàng", f"{s.bank_fee_count} ({s.total_bank_fee_vnd} VND)"),
        ("Ngược chiều / Lãi", f"{s.opposite_flow_count} ({s.total_opposite_flow_vnd} VND)"),
    ]
    emit_kv_table("Kết quả đối soát 3 chiều", rows, lang=resolved_lang)
    typer.echo(msg_vi)


__all__ = ["recon_3way_command"]
