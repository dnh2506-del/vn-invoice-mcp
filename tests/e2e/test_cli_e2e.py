"""End-to-end closed-loop CLI tests covering M8 workflows."""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_OK
from vn_invoice_mcp.shadow.manifest import sha256_file

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNTH_XML_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "xml"
SYNTH_EXCEL = (
    REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel" / "02_standard_table_clean.xlsx"
)


@pytest.mark.e2e
def test_cli_full_closed_loop_e2e(tmp_path: Path) -> None:
    """Closed-loop E2E: init -> profile -> recon-pair -> leak -> parse -> audit -> review."""
    runner = CliRunner()
    ws = tmp_path / "workspace"

    # 1. init
    assert runner.invoke(app, ["init", str(ws)]).exit_code == EXIT_OK
    assert (ws / ".gitignore").is_file()
    assert (ws / "pre-commit.sample").is_file()

    # 2. shadow profile (from synthetic sources)
    prof_path = tmp_path / "profile.json"
    r_prof = runner.invoke(
        app,
        ["shadow", "profile", str(SYNTH_XML_DIR), str(SYNTH_EXCEL), "--out", str(prof_path)],
    )
    assert r_prof.exit_code == EXIT_OK
    assert prof_path.is_file()

    # 3. shadow generate recon-pair
    pair_dir = tmp_path / "shadow_pair"
    r_gen = runner.invoke(
        app,
        [
            "shadow",
            "generate",
            "recon-pair",
            "--profile",
            str(prof_path),
            "--rows",
            "12",
            "--seed",
            "101",
            "--out",
            str(pair_dir),
            "--json",
        ],
    )
    assert r_gen.exit_code == EXIT_OK
    assert json.loads(r_gen.stdout)["leak_checked"] is False

    # 4. shadow verify leak (against clean synthetic source)
    r_leak = runner.invoke(
        app,
        [
            "shadow",
            "verify",
            "leak",
            str(pair_dir),
            "--real",
            str(SYNTH_EXCEL),
            "--profile",
            str(pair_dir / "profile.json"),
        ],
    )
    assert r_leak.exit_code == EXIT_OK

    # 5. parse generated XMLs
    parse_out = tmp_path / "parse_out"
    r_parse = runner.invoke(
        app, ["parse", str(pair_dir / "xml"), "--out", str(parse_out), "--format", "json,csv"]
    )
    assert r_parse.exit_code == EXIT_OK
    assert (parse_out / "parsed_invoices.json").is_file()

    # 6. audit generated XMLs
    audit_out = tmp_path / "audit_out"
    r_audit = runner.invoke(
        app,
        [
            "audit",
            str(pair_dir / "xml"),
            "--out",
            str(audit_out),
            "--config",
            str(ws / "tolerance.yaml"),
            "--fail-on",
            "never",
        ],
    )
    assert r_audit.exit_code == EXIT_OK
    assert (audit_out / "audit.json").is_file()

    # 7. recon --review-sheet --deterministic (NO json in --format; state still written!)
    recon_out = tmp_path / "recon_out"
    r_recon = runner.invoke(
        app,
        [
            "recon",
            "--a",
            str(pair_dir / "xml"),
            "--b",
            str(pair_dir / "accounting.xlsx"),
            "--out",
            str(recon_out),
            "--config",
            str(ws / "recon_config.yaml"),
            "--format",
            "xlsx",
            "--review-sheet",
            "--deterministic",
            "--json",
        ],
    )
    assert r_recon.exit_code == EXIT_OK
    pre = json.loads(r_recon.stdout)["summary"]
    assert pre["yellow_count"] >= 2

    # 8. Edit sheet Vàng dropdown decisions with openpyxl & save -> SHA-256 MUST change!
    report_xlsx = recon_out / "recon_report.xlsx"
    sha_before = sha256_file(report_xlsx)
    wb = openpyxl.load_workbook(report_xlsx)
    try:
        ws_y = wb["Vàng"]
        ws_y.cell(row=2, column=27, value="Chấp nhận")
        ws_y.cell(row=2, column=29, value="Approved in E2E")
        ws_y.cell(row=3, column=27, value="Từ chối")
        ws_y.cell(row=3, column=29, value="Rejected in E2E")
        wb.save(report_xlsx)
    finally:
        wb.close()
    sha_after = sha256_file(report_xlsx)
    assert sha_before != sha_after

    # 9. recon apply-review --deterministic --json -> post counts match exact decisions & differ!
    final_out = tmp_path / "final_out"
    r_apply = runner.invoke(
        app,
        [
            "recon",
            "apply-review",
            str(report_xlsx),
            "--out",
            str(final_out),
            "--deterministic",
            "--json",
        ],
    )
    assert r_apply.exit_code == EXIT_OK
    post = json.loads(r_apply.stdout)["summary"]
    assert post["green_count"] == pre["green_count"] + 1
    assert post["yellow_count"] == pre["yellow_count"] - 2
    assert post["red_count"] == pre["red_count"] + 2  # rejected pair splits into missing A & B
    assert post != pre


@pytest.mark.e2e
def test_cli_shadow_verify_fidelity_with_populated_profile(tmp_path: Path) -> None:
    """`verify fidelity` uses a populated profile from `shadow profile`, NOT an empty skeleton."""
    runner = CliRunner()
    prof_path = tmp_path / "populated_profile.json"
    r_prof = runner.invoke(
        app,
        ["shadow", "profile", str(SYNTH_EXCEL), "--out", str(prof_path), "--json"],
    )
    assert r_prof.exit_code == EXIT_OK
    assert json.loads(r_prof.stdout)["tables_count"] >= 1

    gen_dir = tmp_path / "gen_excel"
    r_gen = runner.invoke(
        app,
        [
            "shadow",
            "generate",
            "excel",
            "--profile",
            str(prof_path),
            "--rows",
            "50",
            "--seed",
            "42",
            "--out",
            str(gen_dir),
            "--json",
        ],
    )
    assert r_gen.exit_code == EXIT_OK

    r_fid = runner.invoke(
        app,
        ["shadow", "verify", "fidelity", str(prof_path), str(gen_dir), "--json"],
    )
    payload = json.loads(r_fid.stdout)
    assert payload["checks_total"] > 0
    assert payload["findings_count"] == 0
