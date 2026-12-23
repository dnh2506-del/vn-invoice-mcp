"""Targeted unit tests for M12A wiring: `recon_3way_cmd`, `job_protocol`, `tk_app`, `redactor`."""

from __future__ import annotations

import json
import re
import tkinter as tk
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.mcp_server.redactor import catalog_reason_for_code
from vn_invoice_mcp.ui.controller import UiController, classify_dropped_paths
from vn_invoice_mcp.ui.job_protocol import JobAction, JobProtocolError, JobRequest, read_job_request
from vn_invoice_mcp.ui.tk_app import VnInvoiceTkApp

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class _StubDialogs:
    def __init__(self, chosen_file: str = "") -> None:
        self._chosen_file = chosen_file
        self.errors: list[tuple[str, str]] = []

    def ask_directory(self, title: str, *, initialdir: str | None = None) -> str:
        return ""

    def ask_open_file(self, title: str, filetypes: Any, *, initialdir: str | None = None) -> str:
        return self._chosen_file

    def show_info(self, title: str, message: str) -> None:
        return None

    def show_error(self, title: str, message: str) -> None:
        self.errors.append((title, message))


class _StubHook:
    def attach(self) -> None:
        return None

    def detach(self) -> None:
        return None


@pytest.mark.unit
def test_recon_3way_cli_validation_errors(tmp_path: Path) -> None:
    """`vninv recon-3way` rejects invalid flags cleanly with exit 2 and missing paths exit 3."""
    runner = CliRunner()
    plain = {"NO_COLOR": "1", "TERM": "dumb"}
    h = runner.invoke(app, ["recon-3way", "--help"], env=plain)
    assert h.exit_code == EXIT_OK
    assert "--flow-mode" in _ANSI_RE.sub("", h.stdout)

    f = tmp_path / "dummy.xlsx"
    f.write_bytes(b"x")
    base = ["--xml-dir", str(f), "--ledger", str(f), "--bank", str(f)]
    assert runner.invoke(app, ["recon-3way", *base, "--flow-mode", "bad"]).exit_code == EXIT_USAGE
    assert (
        runner.invoke(app, ["recon-3way", *base, "--bank-profile", "bad"]).exit_code == EXIT_USAGE
    )
    assert (
        runner.invoke(app, ["recon-3way", *base, "--early-pay-days", "-1"]).exit_code == EXIT_USAGE
    )
    assert (
        runner.invoke(app, ["recon-3way", *base, "--max-group-size", "1"]).exit_code == EXIT_USAGE
    )
    assert runner.invoke(app, ["recon-3way", *base, "--fee-tol", "notnum"]).exit_code == EXIT_USAGE
    assert runner.invoke(app, ["recon-3way", *base, "--fee-tol", "-5"]).exit_code == EXIT_USAGE
    assert runner.invoke(app, ["recon-3way", *base, "--formats", "pdf"]).exit_code == EXIT_USAGE
    assert runner.invoke(app, ["recon-3way", *base, "--formats", " , "]).exit_code == EXIT_USAGE
    assert (
        runner.invoke(
            app,
            ["recon-3way", "--xml-dir", str(tmp_path / "no"), "--ledger", str(f), "--bank", str(f)],
        ).exit_code
        == EXIT_INPUT_ERROR
    )


@pytest.mark.unit
def test_recon_3way_cli_inprocess_full_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In-process `recon-3way` covers auto/explicit profiles, report export, JSON & table output."""
    from vn_invoice_mcp.shadow.gen_bank import generate_three_way_shadow_bundle

    bundle = generate_three_way_shadow_bundle(
        tmp_path / "bundle",
        rows=8,
        seed=42,
        bank="vcb",
        output_format="xlsx",
    )
    runner = CliRunner()

    # 1. Human table output with auto profile + auto bank profile + verbose-unsafe
    out_table = tmp_path / "out_table"
    r_tbl = runner.invoke(
        app,
        [
            "recon-3way",
            "--xml-dir",
            str(bundle.xml_dir),
            "--ledger",
            str(bundle.excel_path),
            "--bank",
            str(bundle.bank_statement_path),
            "--out-dir",
            str(out_table),
            "--verbose-unsafe",
        ],
    )
    assert r_tbl.exit_code == EXIT_OK
    assert "Hoàn tất đối soát 3 chiều" in _ANSI_RE.sub("", r_tbl.stdout)
    assert (out_table / "three_way_report.xlsx").is_file()

    # 2. JSON output with explicit --bank-profile vcb & --formats json,csv
    out_json = tmp_path / "out_json"
    r_json = runner.invoke(
        app,
        [
            "recon-3way",
            "--xml-dir",
            str(bundle.xml_dir),
            "--ledger",
            str(bundle.excel_path),
            "--bank",
            str(bundle.bank_statement_path),
            "--bank-profile",
            "vcb",
            "--formats",
            "json,csv,json",
            "--out-dir",
            str(out_json),
            "--json",
        ],
    )
    assert r_json.exit_code == EXIT_OK
    data = json.loads(r_json.stdout)
    assert data["command"] == "recon-3way"
    assert data["bank_code"] == "VCB"
    assert "json" in data["reports"]
    assert "csv" in data["reports"]

    # 3. In-memory run without --out-dir and unknown auto ledger fails cleanly
    r_mem = runner.invoke(
        app,
        [
            "recon-3way",
            "--xml-dir",
            str(bundle.xml_dir),
            "--ledger",
            str(bundle.excel_path),
            "--bank",
            str(bundle.bank_statement_path),
            "--json",
        ],
    )
    assert r_mem.exit_code == EXIT_OK
    assert json.loads(r_mem.stdout)["reports"] == {}

    bad_ledger = tmp_path / "bad_ledger.csv"
    bad_ledger.write_text("col_a,col_b\nfoo,bar\n", encoding="utf-8")
    r_bad_soft = runner.invoke(
        app,
        [
            "recon-3way",
            "--xml-dir",
            str(bundle.xml_dir),
            "--ledger",
            str(bad_ledger),
            "--bank",
            str(bundle.bank_statement_path),
        ],
    )
    assert r_bad_soft.exit_code == EXIT_OK

    # Force suggested_profile=None to verify explicit EXIT_INPUT_ERROR guard
    from types import SimpleNamespace

    monkeypatch.setattr(
        "vn_invoice_mcp.cli.recon_3way_cmd.inspect_source",
        lambda _p: SimpleNamespace(suggested_profile=None),
    )
    r_bad = runner.invoke(
        app,
        [
            "recon-3way",
            "--xml-dir",
            str(bundle.xml_dir),
            "--ledger",
            str(bad_ledger),
            "--bank",
            str(bundle.bank_statement_path),
        ],
    )
    assert r_bad.exit_code == EXIT_INPUT_ERROR


@pytest.mark.unit
def test_job_protocol_and_controller_3way_validation_branches(tmp_path: Path) -> None:
    """Covers `read_job_request` 3-way validation, drop classification, and redactor bank codes."""
    bad_cases = [
        {"action": "recon_3way", "bank_profile": 123},
        {"action": "recon_3way", "bank_profile": "xyz"},
        {"action": "recon_3way", "flow_mode": 123},
        {"action": "recon_3way", "flow_mode": "sideways"},
        {"action": "recon_3way", "early_pay_days": -1},
        {"action": "recon_3way", "max_group_size": 99},
        {"action": "recon_3way", "fee_tol_vnd": True},
    ]
    for idx, payload in enumerate(bad_cases):
        jp = tmp_path / f"bad_{idx}.json"
        jp.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(JobProtocolError) as exc_info:
            read_job_request(jp)
        assert exc_info.value.exit_code == EXIT_USAGE

    ctrl = UiController()
    assert ctrl.execute(JobRequest(action=JobAction.RECON_3WAY)).exit_code == EXIT_USAGE
    assert (
        ctrl.execute(JobRequest(action=JobAction.RECON_3WAY, xml_paths=("a",))).exit_code
        == EXIT_USAGE
    )
    assert (
        ctrl.execute(
            JobRequest(action=JobAction.RECON_3WAY, xml_paths=("a",), excel_path="b")
        ).exit_code
        == EXIT_USAGE
    )
    assert (
        ctrl.execute(
            JobRequest(
                action=JobAction.RECON_3WAY,
                xml_paths=("a",),
                excel_path=str(tmp_path / "no1.xlsx"),
                bank_path=str(tmp_path / "no2.xlsx"),
            )
        ).exit_code
        == EXIT_INPUT_ERROR
    )

    # classify_dropped_paths identifies bank statement by name hint
    bank_f = tmp_path / "sao_ke_vcb.csv"
    bank_f.write_text("a,b\n1,2\n", encoding="utf-8")
    ledger_f = tmp_path / "cong_no.xlsx"
    ledger_f.write_bytes(b"x")
    classified = classify_dropped_paths([bank_f, ledger_f])
    assert classified.bank_paths == (str(bank_f),)
    assert classified.excel_paths == (str(ledger_f),)

    # Redactor catalog lookup supports B001 bank code & unknown fallback
    assert "OLE2" in catalog_reason_for_code("B001_LEGACY_XLS_UNSUPPORTED", lang="vi")
    assert "Diagnostic code" in catalog_reason_for_code("UNKNOWN_XYZ", lang="en")


@pytest.mark.unit
def test_tk_app_3way_browse_drop_and_submit(tmp_path: Path) -> None:
    """`VnInvoiceTkApp` handles bank browse, 3-way drop population, and missing-field guard."""
    bank_f = tmp_path / "bank_vcb.xlsx"
    bank_f.write_bytes(b"x")
    dialogs = _StubDialogs(chosen_file=str(bank_f))
    ctrl = UiController()
    submitted: list[JobRequest] = []

    def _capture_submit(req: JobRequest) -> bool:
        submitted.append(req)
        return True

    ctrl.submit = _capture_submit  # type: ignore[method-assign]

    root = tk.Tk()
    root.withdraw()
    try:
        ui = VnInvoiceTkApp(
            root,
            controller=ctrl,
            dialogs=dialogs,
            dnd_hook_factory=lambda _r, _cb: _StubHook(),
        )
        ui.run_recon_3way()
        assert dialogs.errors[-1][0] == "Thiếu dữ liệu"

        ui.browse_bank()
        assert ui.bank_var.get() == str(bank_f)

        ui.bank_var.set("")
        ui.apply_dropped_paths([bank_f])
        assert ui.bank_var.get() == str(bank_f)

        ui.xml_var.set("xml_dir")
        ui.excel_var.set("ledger.xlsx")
        ui.run_recon_3way()
        assert len(submitted) == 1
        assert submitted[0].action == JobAction.RECON_3WAY
        assert submitted[0].bank_path == str(bank_f)
    finally:
        root.destroy()
