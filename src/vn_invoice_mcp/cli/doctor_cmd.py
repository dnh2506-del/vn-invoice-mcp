"""`vninv doctor` offline environment and dependency health check."""

from __future__ import annotations

import importlib.metadata
import locale
import platform
import sys
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Annotated, Any

import typer

from vn_invoice_mcp import __version__
from vn_invoice_mcp.cli.exit_codes import EXIT_FINDINGS, EXIT_OK
from vn_invoice_mcp.cli.guards import guarded
from vn_invoice_mcp.cli.messages import msg, validate_lang
from vn_invoice_mcp.cli.output import emit_json, emit_kv_table

REQUIRED_PACKAGES: tuple[str, ...] = (
    "lxml",
    "pydantic",
    "typer",
    "rich",
    "openpyxl",
    "python-calamine",
    "rapidfuzz",
    "pyyaml",
)
OPTIONAL_BACKENDS: tuple[str, ...] = ("duckdb", "pyarrow", "signxml")

VersionLookup = Callable[[str], str]
TempDirFactory = Callable[..., AbstractContextManager[str]]


def collect_doctor_report(
    *,
    version_lookup: VersionLookup | None = None,
    temp_dir_factory: TempDirFactory | None = None,
) -> dict[str, Any]:
    """Collect offline environment health checks without touching network or secret env vars."""
    lookup = version_lookup if version_lookup is not None else importlib.metadata.version
    mktemp = temp_dir_factory if temp_dir_factory is not None else tempfile.TemporaryDirectory

    py_ok = sys.version_info >= (3, 11)
    all_ok = py_ok
    checks: list[dict[str, str]] = [
        {
            "name": "vn-invoice-mcp",
            "level": "REQUIRED",
            "status": "OK",
            "detail": __version__,
        },
        {
            "name": "python",
            "level": "REQUIRED",
            "status": "OK" if py_ok else "FAIL",
            "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        },
        {
            "name": "os",
            "level": "INFO",
            "status": "OK",
            "detail": f"{platform.system()} {platform.release()}",
        },
    ]

    for pkg in REQUIRED_PACKAGES:
        try:
            ver = lookup(pkg)
            checks.append({"name": pkg, "level": "REQUIRED", "status": "OK", "detail": ver})
        except importlib.metadata.PackageNotFoundError:
            all_ok = False
            checks.append({"name": pkg, "level": "REQUIRED", "status": "MISSING", "detail": ""})

    for opt in OPTIONAL_BACKENDS:
        try:
            ver = lookup(opt)
            checks.append({"name": opt, "level": "INFO", "status": "INSTALLED", "detail": ver})
        except importlib.metadata.PackageNotFoundError:
            checks.append({"name": opt, "level": "INFO", "status": "NOT_INSTALLED", "detail": ""})

    stdout_enc = getattr(sys.stdout, "encoding", None) or "unknown"
    locale_enc = locale.getpreferredencoding(False)
    checks.append(
        {
            "name": "encoding",
            "level": "INFO",
            "status": "OK",
            "detail": f"stdout={stdout_enc}, locale={locale_enc}",
        }
    )

    try:
        with mktemp(prefix="vninv_doctor_") as tmp_dir:
            probe = Path(tmp_dir) / "probe.txt"
            probe.write_text("ok", encoding="utf-8", newline="\n")
            probe.unlink()
        checks.append({"name": "temp_write", "level": "REQUIRED", "status": "OK", "detail": "ok"})
    except OSError as exc:
        all_ok = False
        checks.append(
            {
                "name": "temp_write",
                "level": "REQUIRED",
                "status": "FAIL",
                "detail": type(exc).__name__,
            }
        )

    return {
        "command": "doctor",
        "ok": all_ok,
        "exit_code": EXIT_OK if all_ok else EXIT_FINDINGS,
        "checks": checks,
    }


@guarded
def doctor_command(
    lang: Annotated[
        str,
        typer.Option("--lang", help="Ngôn ngữ thông điệp console/JSON: vi hoặc en."),
    ] = "vi",
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Chỉ in kết quả JSON hợp lệ ra stdout."),
    ] = False,
) -> None:
    """Kiểm tra môi trường Python, thư viện, encoding console và quyền ghi thư mục tạm."""
    resolved_lang = validate_lang(lang)
    report = collect_doctor_report()
    message = (
        msg("doctor_ok", resolved_lang) if report["ok"] else msg("err_doctor_failed", resolved_lang)
    )
    report["message"] = message

    if json_output:
        emit_json(report)
    else:
        rows = [
            (
                f"{item['name']} ({item['level']})",
                f"{item['status']}: {item['detail']}" if item["detail"] else item["status"],
            )
            for item in report["checks"]
        ]
        emit_kv_table(msg("title_doctor", resolved_lang), rows, lang=resolved_lang)
        typer.echo(message)

    if not report["ok"]:
        raise typer.Exit(EXIT_FINDINGS)


__all__ = [
    "OPTIONAL_BACKENDS",
    "REQUIRED_PACKAGES",
    "collect_doctor_report",
    "doctor_command",
]
