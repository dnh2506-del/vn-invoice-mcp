"""Unit tests for M12B Turn 2 wiring: CLI, 11-tool MCP server, GUI, and strict JSON loader."""

from __future__ import annotations

import json
import queue
import tkinter as tk
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from vn_invoice_mcp.bank.loader import load_bank_statement
from vn_invoice_mcp.bank.report_3way import write_three_way_reports
from vn_invoice_mcp.bank.three_way import ThreeWayConfig, reconcile_three_way
from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.einvoice.loader import load_invoices
from vn_invoice_mcp.exporters.misa_fast import export_accounting_xlsx
from vn_invoice_mcp.exporters.models import ExportConfig
from vn_invoice_mcp.exporters.vat_schedule import (
    export_vat_schedule_xlsx,
    load_three_way_result_json,
)
from vn_invoice_mcp.mcp_server.config import McpServerConfig, RedactMode
from vn_invoice_mcp.mcp_server.redactor import catalog_reason_for_code
from vn_invoice_mcp.mcp_server.server import create_mcp_server
from vn_invoice_mcp.models.recon import ReconConfig
from vn_invoice_mcp.recon.engine import reconcile_sources
from vn_invoice_mcp.recon.profiles import inspect_source
from vn_invoice_mcp.recon.sources import load_source
from vn_invoice_mcp.shadow.gen_bank import generate_three_way_shadow_bundle
from vn_invoice_mcp.shadow.gen_cnb import generate_shadow_cnb_bundle
from vn_invoice_mcp.shadow.gen_excel import generate_recon_pair
from vn_invoice_mcp.shadow.manifest import write_shadow_manifest
from vn_invoice_mcp.ui.controller import UiController, UiResultEvent
from vn_invoice_mcp.ui.job_protocol import (
    JOB_SCHEMA_VERSION,
    JobAction,
    JobProtocolError,
    JobRequest,
    read_job_request,
)
from vn_invoice_mcp.ui.tk_app import VnInvoiceTkApp


def _call_json(result: Any) -> dict[str, Any]:
    if isinstance(result, tuple):
        content = result[0]
    elif hasattr(result, "content"):
        content = result.content
    else:
        content = result
    first = content[0]
    text = first.text if hasattr(first, "text") else str(first)
    parsed = json.loads(text)
    assert isinstance(parsed, dict)
    if "data" in parsed and isinstance(parsed["data"], dict):
        return parsed["data"]
    return parsed


def _make_server(
    root: Path,
    *,
    read_only: bool = False,
    shadow_only: bool = False,
    redact_mode: RedactMode = "strict",
) -> Any:
    cfg = McpServerConfig(
        roots=(root.resolve(),),
        read_only=read_only,
        shadow_only=shadow_only,
        redact_mode=redact_mode,
        allow_data_leaves_machine=not shadow_only,
    )
    return create_mcp_server(cfg)


class _FakeDialogs:
    def __init__(self, *, dir_val: str = "", file_val: str = "") -> None:
        self.dir_val = dir_val
        self.file_val = file_val
        self.errors: list[tuple[str, str]] = []
        self.infos: list[tuple[str, str]] = []

    def ask_directory(self, title: str, *, initialdir: str | None = None) -> str:
        return self.dir_val

    def ask_open_file(self, title: str, filetypes: Any, *, initialdir: str | None = None) -> str:
        return self.file_val

    def show_info(self, title: str, message: str) -> None:
        self.infos.append((title, message))

    def show_error(self, title: str, message: str) -> None:
        self.errors.append((title, message))


def _make_valid_three_way_json(tmp_path: Path) -> tuple[Path, Path]:
    """Generate a synthetic 3-way bundle and write its real `three_way_report.json`."""
    tw_dir = tmp_path / "tw_src"
    bundle = generate_three_way_shadow_bundle(tw_dir, bank="vcb", rows=6, seed=42)
    invs = load_invoices([bundle.xml_dir]).invoices
    inspected = inspect_source(bundle.excel_path)
    assert inspected.suggested_profile is not None
    src_b = load_source(bundle.excel_path, inspected.suggested_profile, source_id="side_b")
    r2 = reconcile_sources(invs, src_b, config=ReconConfig())
    bstmt = load_bank_statement(bundle.bank_statement_path)
    r3 = reconcile_three_way(r2, bstmt, config=ThreeWayConfig())
    out_dir = tmp_path / "tw_out"
    written = write_three_way_reports(r3, out_dir, formats=("json",))
    return bundle.xml_dir, written["json"]


@pytest.mark.unit
def test_exporters_dry_run_and_three_way_json_loader(tmp_path: Path) -> None:
    """Cover dry-run exports (`out_path=None`) and strict `load_three_way_result_json`."""
    pair = generate_recon_pair(tmp_path / "pair", rows=6, seed=42)
    invoices = load_invoices([pair.xml_dir]).invoices

    res_misa = export_accounting_xlsx(invoices, None, config=ExportConfig(target="misa"))
    assert res_misa.out_path is None
    assert res_misa.invoice_count == len(invoices)

    res_vat = export_vat_schedule_xlsx(invoices, None, config=ExportConfig(target="misa"))
    assert res_vat.out_path is None
    assert res_vat.target == "vat_schedule"

    # Valid JSON emitted by recon-3way (contains created_at envelope key)
    _, valid_json = _make_valid_three_way_json(tmp_path)
    parsed, err = load_three_way_result_json(valid_json)
    assert err is None
    assert parsed is not None

    # Invalid cases -> EXP007_INVALID_BANK_RECON_JSON
    missing_p = tmp_path / "missing_3way.json"
    bad_json_p = tmp_path / "bad.json"
    bad_json_p.write_text("{not-json", encoding="utf-8")
    list_json_p = tmp_path / "list.json"
    list_json_p.write_text("[1, 2, 3]", encoding="utf-8")
    empty_dict_p = tmp_path / "empty.json"
    empty_dict_p.write_text('{"foo": "bar"}', encoding="utf-8")
    invalid_schema_p = tmp_path / "invalid_schema.json"
    invalid_schema_p.write_text('{"matches": "bad", "summary": {}}', encoding="utf-8")
    for p in (missing_p, bad_json_p, list_json_p, empty_dict_p, invalid_schema_p):
        obj, err_item = load_three_way_result_json(p)
        assert obj is None
        assert err_item is not None
        assert err_item.code == "EXP007_INVALID_BANK_RECON_JSON"

    # Redactor fixed catalog resolves CNB and EXP codes
    assert "CNB001" not in catalog_reason_for_code("CNB001_UNSUPPORTED_PERIOD_CAP", lang="vi")
    assert "EXP007" not in catalog_reason_for_code("EXP007_INVALID_BANK_RECON_JSON", lang="en")
    assert "Diagnostic code:" in catalog_reason_for_code("UNKNOWN_XYZ_999", lang="vi")


@pytest.mark.unit
def test_cli_shadow_cnb_recon_cnb_and_export_accounting(tmp_path: Path) -> None:
    """Test CLI `shadow generate cnb`, `recon-cnb`, and `export-accounting` paths & errors."""
    runner = CliRunner()
    cnb_dir = tmp_path / "cnb_synth"

    # shadow generate cnb WITHOUT --rows (defaults apply)
    r_gen = runner.invoke(
        app,
        ["shadow", "generate", "cnb", "--out", str(cnb_dir), "--seed", "42", "--json"],
    )
    assert r_gen.exit_code == EXIT_OK
    assert json.loads(r_gen.stdout)["kind"] == "cnb"
    assert (cnb_dir / "shadow.manifest.json").is_file()

    # Invalid region on shadow generate cnb -> EXIT_USAGE
    r_bad_reg = runner.invoke(
        app,
        ["shadow", "generate", "cnb", "--out", str(tmp_path / "bad_r"), "--region", "9"],
    )
    assert r_bad_reg.exit_code == EXIT_USAGE

    # recon-cnb summary only (NO --out-dir => writes zero files)
    r_sum = runner.invoke(
        app,
        [
            "recon-cnb",
            "--payroll",
            str(cnb_dir / "payroll.xlsx"),
            "--c12",
            str(cnb_dir / "c12_ts.xlsx"),
            "--d02",
            str(cnb_dir / "d02_lt.xlsx"),
            "--bank",
            str(cnb_dir / "payroll_bank.csv"),
            "--batch-payroll",
            str(cnb_dir / "batch_payroll.xlsx"),
            "--period",
            "2026-08",
            "--json",
            "--verbose-unsafe",
        ],
    )
    assert r_sum.exit_code == EXIT_OK
    data = json.loads(r_sum.stdout)
    assert data["command"] == "recon-cnb"
    assert data["reports"] == {}
    assert "CNB_T1_LATE_INTEREST_PRESENT" in data["reason_codes"]

    # recon-cnb text mode + write all 4 formats
    cnb_out = tmp_path / "cnb_out"
    r_write = runner.invoke(
        app,
        [
            "recon-cnb",
            "--payroll",
            str(cnb_dir / "payroll.xlsx"),
            "--period",
            "2026-08",
            "--out-dir",
            str(cnb_out),
            "--formats",
            "xlsx,csv,json,md",
        ],
    )
    assert r_write.exit_code == EXIT_OK
    assert (cnb_out / "cnb_report.xlsx").is_file()
    assert (cnb_out / "cnb_report.csv").is_file()
    assert (cnb_out / "cnb_report.json").is_file()
    assert (cnb_out / "cnb_report.md").is_file()

    # recon-cnb validation & error branches
    for bad_args, expected_code in (
        (
            [
                "recon-cnb",
                "--payroll",
                str(cnb_dir / "payroll.xlsx"),
                "--period",
                "2026-08",
                "--region",
                "5",
            ],
            EXIT_USAGE,
        ),
        (
            ["recon-cnb", "--payroll", str(cnb_dir / "payroll.xlsx"), "--period", "2026/08"],
            EXIT_USAGE,
        ),
        (
            [
                "recon-cnb",
                "--payroll",
                str(cnb_dir / "payroll.xlsx"),
                "--period",
                "2026-08",
                "--amount-tol-vnd",
                "-1",
            ],
            EXIT_USAGE,
        ),
        (
            [
                "recon-cnb",
                "--payroll",
                str(cnb_dir / "payroll.xlsx"),
                "--period",
                "2026-08",
                "--bhxh-cap-vnd",
                "abc",
            ],
            EXIT_USAGE,
        ),
        (
            [
                "recon-cnb",
                "--payroll",
                str(cnb_dir / "payroll.xlsx"),
                "--period",
                "2026-08",
                "--formats",
                "pdf",
            ],
            EXIT_USAGE,
        ),
        (
            [
                "recon-cnb",
                "--payroll",
                str(cnb_dir / "payroll.xlsx"),
                "--period",
                "2026-08",
                "--formats",
                ",,,",
            ],
            EXIT_USAGE,
        ),
        (
            ["recon-cnb", "--payroll", str(cnb_dir / "payroll.xlsx"), "--period", "2025-12"],
            EXIT_INPUT_ERROR,
        ),
        (
            ["recon-cnb", "--payroll", str(tmp_path / "missing_pay.xlsx"), "--period", "2026-08"],
            EXIT_INPUT_ERROR,
        ),
    ):
        r_bad = runner.invoke(app, bad_args)
        assert r_bad.exit_code == expected_code

    # export-accounting tests
    xml_dir, valid_3way_json = _make_valid_three_way_json(tmp_path)

    # Dry-run summary only (no --out)
    r_exp_dry = runner.invoke(
        app,
        [
            "export-accounting",
            "--xml-dir",
            str(xml_dir),
            "--target",
            "misa",
            "--json",
            "--verbose-unsafe",
        ],
    )
    assert r_exp_dry.exit_code == EXIT_OK
    assert json.loads(r_exp_dry.stdout)["out_path"] is None

    # Explicit .xlsx file + overwrite guard
    exp_xlsx = tmp_path / "fast_out.xlsx"
    r_exp_file = runner.invoke(
        app,
        [
            "export-accounting",
            "--xml-dir",
            str(xml_dir),
            "--target",
            "fast",
            "--granularity",
            "invoice",
            "--out",
            str(exp_xlsx),
        ],
    )
    assert r_exp_file.exit_code == EXIT_OK
    assert exp_xlsx.is_file()

    r_exp_exists = runner.invoke(
        app,
        [
            "export-accounting",
            "--xml-dir",
            str(xml_dir),
            "--target",
            "fast",
            "--out",
            str(exp_xlsx),
        ],
    )
    assert r_exp_exists.exit_code == EXIT_INPUT_ERROR

    r_exp_over = runner.invoke(
        app,
        [
            "export-accounting",
            "--xml-dir",
            str(xml_dir),
            "--target",
            "vat-schedule",
            "--bank-recon-json",
            str(valid_3way_json),
            "--out",
            str(exp_xlsx),
            "--overwrite",
            "--json",
        ],
    )
    assert r_exp_over.exit_code == EXIT_OK
    assert json.loads(r_exp_over.stdout)["target"] == "vat_schedule"

    # Directory output
    exp_dir = tmp_path / "exp_dir"
    r_exp_dir = runner.invoke(
        app,
        ["export-accounting", "--xml-dir", str(xml_dir), "--target", "misa", "--out", str(exp_dir)],
    )
    assert r_exp_dir.exit_code == EXIT_OK
    assert (exp_dir / "misa_import.xlsx").is_file()

    # Error branches
    bad_json = tmp_path / "bad_recon.json"
    bad_json.write_text('{"nope": 1}', encoding="utf-8")
    for bad_args, expected_code in (
        (["export-accounting", "--xml-dir", str(xml_dir), "--target", "sap"], EXIT_USAGE),
        (
            [
                "export-accounting",
                "--xml-dir",
                str(xml_dir),
                "--target",
                "misa",
                "--granularity",
                "day",
            ],
            EXIT_USAGE,
        ),
        (
            [
                "export-accounting",
                "--xml-dir",
                str(xml_dir),
                "--target",
                "misa",
                "--non-cash-threshold-vnd",
                "-5",
            ],
            EXIT_USAGE,
        ),
        (
            ["export-accounting", "--xml-dir", str(tmp_path / "no_xml"), "--target", "misa"],
            EXIT_INPUT_ERROR,
        ),
        (
            [
                "export-accounting",
                "--xml-dir",
                str(xml_dir),
                "--target",
                "vat-schedule",
                "--bank-recon-json",
                str(tmp_path / "missing.json"),
            ],
            EXIT_INPUT_ERROR,
        ),
        (
            [
                "export-accounting",
                "--xml-dir",
                str(xml_dir),
                "--target",
                "vat-schedule",
                "--bank-recon-json",
                str(bad_json),
            ],
            EXIT_INPUT_ERROR,
        ),
    ):
        r_bad = runner.invoke(app, bad_args)
        assert r_bad.exit_code == expected_code


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.unit
@pytest.mark.anyio
@pytest.mark.allow_hosts(["127.0.0.1", "::1"])
async def test_mcp_cnb_and_export_tools_security_and_redaction(tmp_path: Path) -> None:
    """Verify --read-only, --shadow-only (incl. fail-closed bank_recon_json), and PII DROP."""
    root = tmp_path / "sandbox"
    cnb_dir = root / "cnb_data"
    generate_shadow_cnb_bundle(cnb_dir, period="2026-08", region=1, seed=42)
    pair = generate_recon_pair(root / "xml_pair", rows=6, seed=42)

    # Read a synthetic employee name and BHXH ID from ground truth to verify 0 leakage
    gt = json.loads((cnb_dir / "ground_truth.json").read_text(encoding="utf-8"))
    sample_name = ""
    sample_bhxh = ""
    if gt.get("employees"):
        sample_name = str(gt["employees"][0].get("full_name", ""))
        sample_bhxh = str(gt["employees"][0].get("bhxh_id", ""))

    # 1. Read-only + shadow-only + strict redaction
    srv_ro = _make_server(root, read_only=True, shadow_only=True, redact_mode="strict")

    # Allowed in-memory when out_dir=None
    res_cnb_mem = await srv_ro.call_tool(
        "reconcile_cnb_payroll",
        {
            "payroll": str(cnb_dir / "payroll.xlsx"),
            "c12": str(cnb_dir / "c12_ts.xlsx"),
            "d02": str(cnb_dir / "d02_lt.xlsx"),
            "bank": str(cnb_dir / "payroll_bank.csv"),
            "batch_payroll": str(cnb_dir / "batch_payroll.xlsx"),
            "period": "2026-08",
        },
    )
    payload_cnb = _call_json(res_cnb_mem)
    assert "summary" in payload_cnb
    assert payload_cnb["summary"]["period"] == "2026-08"
    dumped_cnb = json.dumps(payload_cnb, ensure_ascii=False)
    for forbidden_key in (
        "full_name",
        "bhxh_id",
        "cccd",
        "emp_code",
        "bank_account",
        "expected_net_vnd",
        "paid_amount_vnd",
        "detail",
    ):
        assert f'"{forbidden_key}"' not in dumped_cnb
    if sample_name:
        assert sample_name not in dumped_cnb
    if sample_bhxh:
        assert sample_bhxh not in dumped_cnb

    # get_run_summary & resource read for cnb
    cnb_run_id = payload_cnb["run_id"]
    sum_cnb = _call_json(await srv_ro.call_tool("get_run_summary", {"run_id": cnb_run_id}))
    assert sum_cnb["cnb_summary"]["period"] == "2026-08"
    res_cnb_uri = await srv_ro.read_resource(f"vninv://runs/{cnb_run_id}/summary")
    assert "cnb_summary" in str(res_cnb_uri)

    # Blocked write when out_dir is provided under --read-only
    res_cnb_blk = _call_json(
        await srv_ro.call_tool(
            "reconcile_cnb_payroll",
            {
                "payroll": str(cnb_dir / "payroll.xlsx"),
                "period": "2026-08",
                "out_dir": str(root / "cnb_blocked"),
            },
        )
    )
    assert res_cnb_blk["code"] == "E_READ_ONLY"
    assert not (root / "cnb_blocked").exists()

    # export_accounting_sheet allowed in-memory under --read-only
    res_exp_mem = _call_json(
        await srv_ro.call_tool(
            "export_accounting_sheet",
            {"xml_dir": str(pair.xml_dir), "target": "vat-schedule"},
        )
    )
    assert res_exp_mem["target"] == "vat_schedule"
    assert res_exp_mem["out_path"] is None
    exp_run_id = res_exp_mem["run_id"]
    sum_exp = _call_json(await srv_ro.call_tool("get_run_summary", {"run_id": exp_run_id}))
    assert sum_exp["export_summary"]["target"] == "vat_schedule"
    res_exp_uri = await srv_ro.read_resource(f"vninv://runs/{exp_run_id}/summary")
    assert "export_summary" in str(res_exp_uri)

    # Blocked write when out is provided under --read-only
    res_exp_blk = _call_json(
        await srv_ro.call_tool(
            "export_accounting_sheet",
            {
                "xml_dir": str(pair.xml_dir),
                "target": "misa",
                "out": str(root / "exp_blocked.xlsx"),
            },
        )
    )
    assert res_exp_blk["code"] == "E_READ_ONLY"

    # FAIL-CLOSED under --shadow-only: unmanifested optional C&B input (c12) MUST be rejected
    unman_c12 = root / "unmanifested_c12.xlsx"
    unman_c12.write_bytes((cnb_dir / "c12_ts.xlsx").read_bytes())
    res_unm_c12 = _call_json(
        await srv_ro.call_tool(
            "reconcile_cnb_payroll",
            {
                "payroll": str(cnb_dir / "payroll.xlsx"),
                "c12": str(unman_c12),
                "period": "2026-08",
            },
        )
    )
    assert res_unm_c12["code"] == "E_SHADOW_ONLY"

    # FAIL-CLOSED under --shadow-only: bank_recon_json WITHOUT manifest MUST be rejected
    unmanifested_json = root / "unmanifested_3way.json"
    unmanifested_json.write_text('{"matches": [], "summary": {}}', encoding="utf-8")
    res_unm = _call_json(
        await srv_ro.call_tool(
            "export_accounting_sheet",
            {
                "xml_dir": str(pair.xml_dir),
                "target": "vat-schedule",
                "bank_recon_json": str(unmanifested_json),
            },
        )
    )
    assert res_unm["code"] == "E_SHADOW_ONLY"

    # Valid bank_recon_json WITH manifest works cleanly under --shadow-only
    _, real_3way_json = _make_valid_three_way_json(tmp_path)
    man_dir = root / "man_3way"
    man_dir.mkdir()
    listed_json = man_dir / "three_way_report.json"
    listed_json.write_bytes(real_3way_json.read_bytes())
    write_shadow_manifest(man_dir, seed=42, profile_sha256="0" * 64, row_counts={})
    res_man_ok = _call_json(
        await srv_ro.call_tool(
            "export_accounting_sheet",
            {
                "xml_dir": str(pair.xml_dir),
                "target": "vat-schedule",
                "bank_recon_json": str(listed_json),
            },
        )
    )
    assert res_man_ok["target"] == "vat_schedule"

    # Partial redaction mode still DROPs all C&B PII & free-text details!
    srv_partial = _make_server(root, read_only=False, shadow_only=True, redact_mode="partial")
    res_cnb_p = _call_json(
        await srv_partial.call_tool(
            "reconcile_cnb_payroll",
            {
                "payroll": str(cnb_dir / "payroll.xlsx"),
                "period": "2026-08",
                "out_dir": str(root / "cnb_rw_out"),
                "formats": "xlsx,json",
            },
        )
    )
    dumped_p = json.dumps(res_cnb_p, ensure_ascii=False)
    for forbidden_key in ("full_name", "bhxh_id", "cccd", "bank_account", "detail"):
        assert f'"{forbidden_key}"' not in dumped_p
    assert (root / "cnb_rw_out" / "cnb_report.xlsx").is_file()

    # Writable export_accounting_sheet (both .xlsx path and dir path) + bad args
    srv_rw = _make_server(root, read_only=False, shadow_only=False, redact_mode="strict")
    out_file = root / "misa_direct.xlsx"
    res_ef = _call_json(
        await srv_rw.call_tool(
            "export_accounting_sheet",
            {"xml_dir": str(pair.xml_dir), "target": "misa", "out": str(out_file)},
        )
    )
    assert res_ef["invoice_count"] > 0
    assert out_file.is_file()

    # Overwrite refusal when out_target .xlsx already exists
    res_ef_exists = _call_json(
        await srv_rw.call_tool(
            "export_accounting_sheet",
            {"xml_dir": str(pair.xml_dir), "target": "misa", "out": str(out_file)},
        )
    )
    assert res_ef_exists["code"] == "E_PATH_DENIED"
    assert res_ef_exists["reason_code"] == "target_exists"

    # Non-shadow reconcile_cnb_payroll exercises optional-hash fallback cleanly
    res_cnb_nos = _call_json(
        await srv_rw.call_tool(
            "reconcile_cnb_payroll",
            {"payroll": str(cnb_dir / "payroll.xlsx"), "period": "2026-08"},
        )
    )
    assert res_cnb_nos["summary"]["period"] == "2026-08"

    out_dir = root / "exp_dir_mcp"
    res_ed = _call_json(
        await srv_rw.call_tool(
            "export_accounting_sheet",
            {"xml_dir": str(pair.xml_dir), "target": "fast", "out": str(out_dir)},
        )
    )
    assert res_ed["target"] == "fast"
    assert (out_dir / "fast_import.xlsx").is_file()

    # Invalid bank_recon_json without shadow-only -> EXP007_INVALID_BANK_RECON_JSON
    res_bad_j = _call_json(
        await srv_rw.call_tool(
            "export_accounting_sheet",
            {
                "xml_dir": str(pair.xml_dir),
                "target": "vat-schedule",
                "bank_recon_json": str(unmanifested_json),
            },
        )
    )
    assert res_bad_j["code"] == "E_INPUT_UNREADABLE"
    assert res_bad_j["reason_code"] == "EXP007_INVALID_BANK_RECON_JSON"

    # Bad arguments
    for tool_name, bad_params in (
        (
            "reconcile_cnb_payroll",
            {"payroll": str(cnb_dir / "payroll.xlsx"), "period": "2026-08", "region": 9},
        ),
        (
            "reconcile_cnb_payroll",
            {
                "payroll": str(cnb_dir / "payroll.xlsx"),
                "period": "2026-08",
                "amount_tol_vnd": "abc",
            },
        ),
        (
            "reconcile_cnb_payroll",
            {"payroll": str(cnb_dir / "payroll.xlsx"), "period": "2026-08", "amount_tol_vnd": "-1"},
        ),
        (
            "reconcile_cnb_payroll",
            {"payroll": str(cnb_dir / "payroll.xlsx"), "period": "2026-08", "formats": "pdf"},
        ),
        ("reconcile_cnb_payroll", {"payroll": str(cnb_dir / "payroll.xlsx"), "period": "bad"}),
        ("reconcile_cnb_payroll", {"payroll": str(cnb_dir / "payroll.xlsx"), "period": "2025-12"}),
        ("export_accounting_sheet", {"xml_dir": str(pair.xml_dir), "target": "oracle"}),
        (
            "export_accounting_sheet",
            {"xml_dir": str(pair.xml_dir), "target": "misa", "granularity": "week"},
        ),
        (
            "export_accounting_sheet",
            {"xml_dir": str(pair.xml_dir), "target": "misa", "non_cash_threshold_vnd": "nan"},
        ),
    ):
        try:
            err_res = await srv_rw.call_tool(tool_name, bad_params)
            assert _call_json(err_res)["code"] == "E_BAD_ARGUMENT"
        except ToolError:
            pass


@pytest.mark.unit
def test_ui_job_protocol_controller_and_tk_app_m12b(tmp_path: Path) -> None:
    """Verify `RECON_CNB` & `EXPORT_ACCOUNTING` across job_protocol, UiController, and Tk GUI."""
    cnb_dir = tmp_path / "cnb"
    generate_shadow_cnb_bundle(cnb_dir, period="2026-08", region=1, seed=42)
    xml_dir, valid_3way_json = _make_valid_three_way_json(tmp_path)

    # job_protocol parsing + validation
    req_path = tmp_path / "job_cnb.json"
    req_path.write_text(
        json.dumps(
            {
                "schema_version": JOB_SCHEMA_VERSION,
                "action": "recon_cnb",
                "payroll_path": str(cnb_dir / "payroll.xlsx"),
                "period": "2026-08",
                "c12_path": str(cnb_dir / "c12_ts.xlsx"),
                "d02_path": str(cnb_dir / "d02_lt.xlsx"),
                "batch_payroll_path": str(cnb_dir / "batch_payroll.xlsx"),
                "bank_path": str(cnb_dir / "payroll_bank.csv"),
                "region": 2,
                "out_dir": str(tmp_path / "gui_cnb_out"),
                "formats": ["xlsx", "json"],
                "deterministic": True,
            }
        ),
        encoding="utf-8",
    )
    parsed = read_job_request(req_path)
    assert parsed.action == JobAction.RECON_CNB
    assert parsed.region == 2

    # Invalid protocol fields
    for bad_obj in (
        {"schema_version": JOB_SCHEMA_VERSION, "action": "recon_cnb", "region": 9},
        {"schema_version": JOB_SCHEMA_VERSION, "action": "recon_cnb", "bhxh_cap_vnd": True},
        {
            "schema_version": JOB_SCHEMA_VERSION,
            "action": "export_accounting",
            "export_target": "sap",
        },
        {"schema_version": JOB_SCHEMA_VERSION, "action": "export_accounting", "granularity": "day"},
    ):
        bad_p = tmp_path / "bad_job.json"
        bad_p.write_text(json.dumps(bad_obj), encoding="utf-8")
        with pytest.raises(JobProtocolError):
            read_job_request(bad_p)

    # UiController execution (success + error paths)
    ctrl = UiController()
    r_cnb = ctrl.execute(parsed)
    assert r_cnb.ok is True
    assert r_cnb.summary["period"] == "2026-08"
    assert len(r_cnb.output_paths) == 2

    # Missing/invalid C&B inputs
    assert not ctrl.execute(JobRequest(action=JobAction.RECON_CNB)).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.RECON_CNB, payroll_path=str(tmp_path / "no.xlsx"), period="2026-08"
        )
    ).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.RECON_CNB, payroll_path=str(cnb_dir / "payroll.xlsx"), period="bad"
        )
    ).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.RECON_CNB, payroll_path=str(cnb_dir / "payroll.xlsx"), period="2025-12"
        )
    ).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.RECON_CNB,
            payroll_path=str(cnb_dir / "payroll.xlsx"),
            period="2026-08",
            amount_tol_vnd="xyz",
        )
    ).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.RECON_CNB,
            payroll_path=str(cnb_dir / "payroll.xlsx"),
            period="2026-08",
            bhxh_cap_vnd="-5",
        )
    ).ok

    # Export accounting via controller (vat_schedule + misa file + overwrite block + errors)
    exp_dir = tmp_path / "gui_exp_dir"
    r_exp = ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING,
            xml_paths=(str(xml_dir),),
            export_target="vat-schedule",
            bank_recon_json=str(valid_3way_json),
            out_dir=str(exp_dir),
        )
    )
    assert r_exp.ok is True
    assert (exp_dir / "vat_schedule.xlsx").is_file()

    exp_file = tmp_path / "gui_misa.xlsx"
    r_exp_f = ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING,
            xml_paths=(str(xml_dir),),
            export_target="misa",
            out_path=str(exp_file),
        )
    )
    assert r_exp_f.ok is True
    assert exp_file.is_file()
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING,
            xml_paths=(str(xml_dir),),
            export_target="misa",
            out_path=str(exp_file),
        )
    ).ok
    assert not ctrl.execute(JobRequest(action=JobAction.EXPORT_ACCOUNTING)).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING, xml_paths=(str(xml_dir),), export_target="sap"
        )
    ).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING,
            xml_paths=(str(xml_dir),),
            non_cash_threshold_vnd="nope",
        )
    ).ok
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING,
            xml_paths=(str(xml_dir),),
            non_cash_threshold_vnd="-10",
        )
    ).ok
    bad_j = tmp_path / "bad_gui_3way.json"
    bad_j.write_text("{}", encoding="utf-8")
    assert not ctrl.execute(
        JobRequest(
            action=JobAction.EXPORT_ACCOUNTING,
            xml_paths=(str(xml_dir),),
            bank_recon_json=str(bad_j),
        )
    ).ok

    # Tk GUI test (tabs, browse helpers, run_recon_cnb, run_export_accounting)
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display unavailable in this environment")
    try:
        root.withdraw()
        dialogs = _FakeDialogs(dir_val=str(tmp_path), file_val=str(cnb_dir / "payroll.xlsx"))
        ev_q: queue.Queue[Any] = queue.Queue()
        gui_ctrl = UiController(event_queue=ev_q)
        app_gui = VnInvoiceTkApp(
            root,
            controller=gui_ctrl,
            dialogs=dialogs,
            dnd_hook_factory=lambda _r, _cb: None,
        )
        # Missing fields show error dialogs
        app_gui.run_recon_cnb()
        app_gui.run_export_accounting()
        assert len(dialogs.errors) == 2

        # Browse helpers populate vars
        app_gui.browse_cnb_payroll()
        app_gui.browse_cnb_c12()
        app_gui.browse_cnb_d02()
        app_gui.browse_cnb_batch()
        app_gui.browse_cnb_bank()
        app_gui.browse_export_bank_json()
        app_gui.browse_export_out()
        assert app_gui.cnb_payroll_var.get() == str(cnb_dir / "payroll.xlsx")
        assert app_gui.export_out_var.get() == str(tmp_path)

        # Valid submissions enqueue worker jobs
        app_gui.cnb_period_var.set("2026-08")
        app_gui.cnb_c12_var.set("")
        app_gui.cnb_d02_var.set("")
        app_gui.cnb_batch_var.set("")
        app_gui.cnb_bank_var.set("")
        app_gui.out_var.set("")
        app_gui.run_recon_cnb()
        if gui_ctrl._worker is not None:
            gui_ctrl._worker.join(timeout=15)
        events = gui_ctrl.poll_events()
        assert any(isinstance(e, UiResultEvent) and e.result.ok for e in events)

        app_gui.xml_var.set(str(xml_dir))
        app_gui.export_bank_json_var.set("")
        app_gui.export_out_var.set("")
        app_gui.run_export_accounting()
        if gui_ctrl._worker is not None:
            gui_ctrl._worker.join(timeout=15)
        events2 = gui_ctrl.poll_events()
        assert any(isinstance(e, UiResultEvent) and e.result.ok for e in events2)
    finally:
        root.destroy()


@pytest.mark.unit
def test_commit_staging_file_no_overwrite_and_error_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `commit_staging_file` refuses existing targets and handles race/OS errors."""
    import os
    import shutil

    from vn_invoice_mcp.mcp_server import sandbox as sandbox_mod
    from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
    from vn_invoice_mcp.mcp_server.sandbox import commit_staging_file, make_staging_dir

    # 1. Existing target is never overwritten (lexists guard)
    existing = tmp_path / "already.xlsx"
    existing.write_bytes(b"original-bytes")
    staging1 = make_staging_dir(existing)
    staged1 = staging1 / "already.xlsx"
    staged1.write_bytes(b"new-bytes")
    with pytest.raises(McpToolError) as exc_info:
        commit_staging_file(staged1, existing, staging1)
    assert exc_info.value.code == McpErrorCode.E_PATH_DENIED
    assert exc_info.value.reason_code == "target_exists"
    assert existing.read_bytes() == b"original-bytes"
    staged1.unlink()
    staging1.rmdir()

    # 2. Clean atomic commit succeeds on native OS and removes staging dir
    clean_target = tmp_path / "fresh.xlsx"
    staging2 = make_staging_dir(clean_target)
    staged2 = staging2 / "fresh.xlsx"
    staged2.write_bytes(b"fresh-bytes")
    committed = commit_staging_file(staged2, clean_target, staging2)
    assert committed == clean_target
    assert clean_target.read_bytes() == b"fresh-bytes"
    assert not staging2.exists()

    # 3. POSIX hardlink-unlink branch succeeds cleanly without overwriting
    posix_target = tmp_path / "posix_fresh.xlsx"
    staging_p = make_staging_dir(posix_target)
    staged_p = staging_p / "posix_fresh.xlsx"
    staged_p.write_bytes(b"posix-bytes")

    def _fake_link(src: Path, dst: Path) -> None:
        if os.path.lexists(dst):
            raise FileExistsError(str(dst))
        shutil.copyfile(src, dst)

    monkeypatch.setattr(sandbox_mod, "_USE_POSIX_HARDLINK", True)
    monkeypatch.setattr(os, "link", _fake_link)
    assert commit_staging_file(staged_p, posix_target, staging_p) == posix_target
    assert posix_target.read_bytes() == b"posix-bytes"
    assert not staging_p.exists()

    # 3b. Windows rename branch also succeeds cleanly (covers both branches on Linux & Windows)
    win_target = tmp_path / "win_fresh.xlsx"
    staging_w = make_staging_dir(win_target)
    staged_w = staging_w / "win_fresh.xlsx"
    staged_w.write_bytes(b"win-bytes")
    monkeypatch.setattr(sandbox_mod, "_USE_POSIX_HARDLINK", False)
    assert commit_staging_file(staged_w, win_target, staging_w) == win_target
    assert win_target.read_bytes() == b"win-bytes"
    assert not staging_w.exists()
    monkeypatch.setattr(sandbox_mod, "_USE_POSIX_HARDLINK", True)

    # 4. Race FileExistsError during commit -> E_PATH_DENIED (target_exists)
    race_target = tmp_path / "race.xlsx"
    staging3 = make_staging_dir(race_target)
    staged3 = staging3 / "race.xlsx"
    staged3.write_bytes(b"race-bytes")

    def _raise_exists(_src: object, _dst: object) -> None:
        raise FileExistsError("race")

    monkeypatch.setattr(os, "link", _raise_exists)
    with pytest.raises(McpToolError) as exc_race:
        commit_staging_file(staged3, race_target, staging3)
    assert exc_race.value.code == McpErrorCode.E_PATH_DENIED
    assert exc_race.value.reason_code == "target_exists"
    staged3.unlink()
    staging3.rmdir()

    # 5. Generic OSError during commit -> E_INTERNAL (staging_commit_failed)
    err_target = tmp_path / "err.xlsx"
    staging4 = make_staging_dir(err_target)
    staged4 = staging4 / "err.xlsx"
    staged4.write_bytes(b"err-bytes")

    def _raise_oserr(_src: object, _dst: object) -> None:
        raise OSError("disk error")

    monkeypatch.setattr(os, "link", _raise_oserr)
    with pytest.raises(McpToolError) as exc_os:
        commit_staging_file(staged4, err_target, staging4)
    assert exc_os.value.code == McpErrorCode.E_INTERNAL
    assert exc_os.value.reason_code == "staging_commit_failed"
    staged4.unlink()
    staging4.rmdir()
