"""End-to-end M12B suite run from a Vietnamese-diacritic + space CWD outside the repo root.

Covers:
1. `vninv shadow generate cnb` (5 synthetic files + `shadow.manifest.json`).
2. `vninv recon-cnb` -> 4 formats (`xlsx`, `csv`, `json`, `md`), late interest &
   intentional anomalies.
3. `vninv export-accounting` for `misa`, `fast`, and `vat-schedule` using `vninv shadow` XML
   (verifying text code columns with `number_format == "@"` and zero `float` money cells).
4. Separate CLI-only boundary test (not `--shadow-only`) for NĐ 181/2025 5M VND non-cash rule:
   `4_999_999` (not flagged), `5_000_000` (flagged), and two `3_000_000` invoices same seller/day
   (both flagged via `6_000_000 >= 5_000_000`).
5. `vninv gui --job-file` for `RECON_CNB` and `EXPORT_ACCOUNTING`.
6. Real MCP `stdio` subprocess (`--shadow-only --redact strict`) listing 11 tools and invoking
   `reconcile_cnb_payroll` & `export_accounting_sheet` with zero employee PII leakage.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from vn_invoice_mcp.core.ids import compute_mst_check_digit
from vn_invoice_mcp.ui.job_protocol import JOB_SCHEMA_VERSION

REPO_ROOT = Path(__file__).resolve().parents[2]
TIMEOUT_SEC = 60


def _vninv_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def _run_vninv(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "vn_invoice_mcp", *args],
        cwd=str(cwd),
        env=_vninv_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_SEC,
        check=False,
    )


def _synth_mst(prefix9: str) -> str:
    check = compute_mst_check_digit(prefix9)
    assert check is not None
    return f"{prefix9}{check}"


def _write_minimal_xml(
    path: Path,
    *,
    number: str,
    issue_date: str,
    seller_mst: str,
    seller_name: str,
    total_payable: int,
) -> None:
    before = total_payable
    xml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<HDon>
  <DLHDon>
    <TTChung>
      <PBan>2.1.0</PBan>
      <THDon>Hóa đơn giá trị gia tăng</THDon>
      <KHMSHDon>1</KHMSHDon>
      <KHHDon>C26TAA</KHHDon>
      <SHDon>{number}</SHDon>
      <NLap>{issue_date}</NLap>
      <DVTTe>VND</DVTTe>
      <TGia>1</TGia>
    </TTChung>
    <NDHDon>
      <NBan>
        <Ten>{seller_name}</Ten>
        <MST>{seller_mst}</MST>
      </NBan>
      <NMua>
        <Ten>Công ty Synthetic Mua</Ten>
        <MST>{_synth_mst("990000099")}</MST>
      </NMua>
      <DSHHDVu>
        <HHDVu>
          <STT>1</STT>
          <TChat>1</TChat>
          <THHDVu>Dịch vụ kiểm thử</THHDVu>
          <DVTinh>Gói</DVTinh>
          <SLuong>1</SLuong>
          <DGia>{before}</DGia>
          <ThTien>{before}</ThTien>
          <TSuat>KCT</TSuat>
        </HHDVu>
      </DSHHDVu>
      <TToan>
        <TgTCThue>{before}</TgTCThue>
        <TgTThue>0</TgTThue>
        <TgTTTBSo>{total_payable}</TgTTTBSo>
      </TToan>
    </NDHDon>
  </DLHDon>
</HDon>
"""
    path.write_text(xml_text, encoding="utf-8")


@pytest.mark.e2e
def test_m12b_cli_gui_and_boundary_exports_vietnamese_cwd(tmp_path: Path) -> None:
    """Run shadow C&B, recon-cnb, export-accounting, boundary checks, and GUI IPC."""
    work_cwd = tmp_path / "Kế toán_HCNS_2026"
    work_cwd.mkdir(parents=True)

    # 1. shadow generate cnb
    cnb_dir = work_cwd / "Dữ liệu C&B"
    r_gen = _run_vninv(
        [
            "shadow",
            "generate",
            "cnb",
            "--out",
            str(cnb_dir),
            "--seed",
            "42",
            "--period",
            "2026-08",
            "--json",
        ],
        cwd=work_cwd,
    )
    assert r_gen.returncode == 0, r_gen.stderr
    for expected in (
        "payroll.xlsx",
        "c12_ts.xlsx",
        "d02_lt.xlsx",
        "batch_payroll.xlsx",
        "payroll_bank.csv",
        "shadow.manifest.json",
    ):
        assert (cnb_dir / expected).is_file(), f"missing {expected}"

    # 2. recon-cnb -> 4 formats + late interest & intentional anomalies
    cnb_out = work_cwd / "Báo cáo C&B"
    r_cnb = _run_vninv(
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
            "--out-dir",
            str(cnb_out),
            "--formats",
            "xlsx,csv,json,md",
            "--json",
        ],
        cwd=work_cwd,
    )
    assert r_cnb.returncode == 0, r_cnb.stderr
    cnb_data = json.loads(r_cnb.stdout)
    reasons = set(cnb_data["reason_codes"])
    for expected_code in (
        "CNB_T1_LATE_INTEREST_PRESENT",
        "CNB_FORGOT_DECREASE",
        "CNB_MISSING_INCREASE",
        "CNB_INSURANCE_BASE_MISMATCH",
        "CNB_NET_PAY_MISMATCH",
        "CNB_GHOST_PAYMENT",
    ):
        assert expected_code in reasons, f"missing {expected_code} in {sorted(reasons)}"
    for fname in ("cnb_report.xlsx", "cnb_report.csv", "cnb_report.json", "cnb_report.md"):
        assert (cnb_out / fname).is_file()

    # 3. export-accounting (misa, fast, vat-schedule) using `vninv shadow` synthetic XML
    xml_shadow = work_cwd / "Shadow XML"
    r_pair = _run_vninv(
        [
            "shadow",
            "generate",
            "recon-pair",
            "--rows",
            "6",
            "--seed",
            "42",
            "--out",
            str(xml_shadow),
            "--json",
        ],
        cwd=work_cwd,
    )
    assert r_pair.returncode == 0, r_pair.stderr
    xml_dir = xml_shadow / "xml"
    assert xml_dir.is_dir()

    for target_name, out_name in (
        ("misa", "misa_out.xlsx"),
        ("fast", "fast_out.xlsx"),
        ("vat-schedule", "vat_out.xlsx"),
    ):
        out_xlsx = work_cwd / out_name
        r_exp = _run_vninv(
            [
                "export-accounting",
                "--xml-dir",
                str(xml_dir),
                "--target",
                target_name,
                "--out",
                str(out_xlsx),
                "--json",
            ],
            cwd=work_cwd,
        )
        assert r_exp.returncode == 0, r_exp.stderr
        assert out_xlsx.is_file()
        wb = openpyxl.load_workbook(out_xlsx, data_only=False)
        try:
            ws = wb.active if target_name != "vat-schedule" else wb["Bang_Ke_Dau_Vao"]
            assert ws is not None
            for row_idx in range(2, ws.max_row + 1):
                # Code columns (MST, invoice no, series, template) stored as text with '@' format
                code_cols = (1, 2, 3, 4, 5)
                for col_idx in code_cols:
                    cell = ws.cell(row=row_idx, column=col_idx)
                    assert isinstance(cell.value, str)
                    assert cell.number_format == "@"
                # Money columns MUST never contain binary float values
                money_cols = (8, 9, 10, 11) if target_name == "vat-schedule" else (13, 14, 16, 17)
                for col_idx in money_cols:
                    val = ws.cell(row=row_idx, column=col_idx).value
                    if val is not None:
                        assert type(val).__name__ != "float"
        finally:
            wb.close()

    # 4. Separate CLI-only boundary test for NĐ 181/2025 5M VND non-cash threshold
    boundary_dir = work_cwd / "XML_Boundary_CLI"
    boundary_dir.mkdir()
    seller_a = _synth_mst("990001001")
    seller_b = _synth_mst("990001002")
    seller_c = _synth_mst("990001003")
    _write_minimal_xml(
        boundary_dir / "01_below.xml",
        number="101",
        issue_date="2026-08-10",
        seller_mst=seller_a,
        seller_name="NCC Dưới Ngưỡng",
        total_payable=4_999_999,
    )
    _write_minimal_xml(
        boundary_dir / "02_exact.xml",
        number="102",
        issue_date="2026-08-10",
        seller_mst=seller_b,
        seller_name="NCC Đúng Ngưỡng",
        total_payable=5_000_000,
    )
    _write_minimal_xml(
        boundary_dir / "03_agg_1.xml",
        number="103",
        issue_date="2026-08-11",
        seller_mst=seller_c,
        seller_name="NCC Cộng Dồn",
        total_payable=3_000_000,
    )
    _write_minimal_xml(
        boundary_dir / "04_agg_2.xml",
        number="104",
        issue_date="2026-08-11",
        seller_mst=seller_c,
        seller_name="NCC Cộng Dồn",
        total_payable=3_000_000,
    )
    boundary_xlsx = work_cwd / "boundary_vat.xlsx"
    r_b = _run_vninv(
        [
            "export-accounting",
            "--xml-dir",
            str(boundary_dir),
            "--target",
            "vat-schedule",
            "--out",
            str(boundary_xlsx),
            "--json",
        ],
        cwd=work_cwd,
    )
    assert r_b.returncode == 0, r_b.stderr
    b_payload = json.loads(r_b.stdout)
    assert b_payload["invoice_count"] == 4
    assert b_payload["flagged_non_cash_count"] == 3
    wb_b = openpyxl.load_workbook(boundary_xlsx, data_only=False)
    try:
        ws_l = wb_b["Bang_Ke_Dau_Vao"]
        flags_by_no = {
            str(ws_l.cell(row=r, column=4).value): str(ws_l.cell(row=r, column=13).value)
            for r in range(2, ws_l.max_row + 1)
        }
        assert flags_by_no["101"] == "Dưới ngưỡng TTKDTM"
        assert "Cần kiểm tra" in flags_by_no["102"]
        assert "Cần kiểm tra" in flags_by_no["103"]
        assert "Cần kiểm tra" in flags_by_no["104"]
    finally:
        wb_b.close()

    # 5. Headless GUI IPC: RECON_CNB and EXPORT_ACCOUNTING
    cnb_job = work_cwd / "job_cnb.json"
    cnb_gui_out = work_cwd / "GUI_CNB_Out"
    cnb_job.write_text(
        json.dumps(
            {
                "schema_version": JOB_SCHEMA_VERSION,
                "action": "recon_cnb",
                "payroll_path": str(cnb_dir / "payroll.xlsx"),
                "c12_path": str(cnb_dir / "c12_ts.xlsx"),
                "d02_path": str(cnb_dir / "d02_lt.xlsx"),
                "period": "2026-08",
                "out_dir": str(cnb_gui_out),
                "formats": ["xlsx", "json"],
            }
        ),
        encoding="utf-8",
    )
    r_gui_cnb = _run_vninv(["gui", "--job-file", str(cnb_job)], cwd=work_cwd)
    assert r_gui_cnb.returncode == 0, r_gui_cnb.stderr
    gui_cnb_res = json.loads((work_cwd / "job_result.json").read_text(encoding="utf-8"))
    assert gui_cnb_res["ok"] is True
    assert (cnb_gui_out / "cnb_report.xlsx").is_file()

    exp_job = work_cwd / "job_exp.json"
    exp_gui_file = work_cwd / "GUI_MISA.xlsx"
    exp_job.write_text(
        json.dumps(
            {
                "schema_version": JOB_SCHEMA_VERSION,
                "action": "export_accounting",
                "xml_paths": [str(xml_dir)],
                "export_target": "misa",
                "out_path": str(exp_gui_file),
            }
        ),
        encoding="utf-8",
    )
    r_gui_exp = _run_vninv(["gui", "--job-file", str(exp_job)], cwd=work_cwd)
    assert r_gui_exp.returncode == 0, r_gui_exp.stderr
    gui_exp_res = json.loads((work_cwd / "job_result.json").read_text(encoding="utf-8"))
    assert gui_exp_res["ok"] is True
    assert exp_gui_file.is_file()


def _mcp_rpc_send(proc: subprocess.Popen[bytes], payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _mcp_rpc_recv(proc: subprocess.Popen[bytes]) -> dict[str, Any]:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout unexpectedly"
    assert line.startswith(b"{"), f"unexpected bytes before JSON-RPC frame: {line!r}"
    decoded = json.loads(line.decode("utf-8"))
    assert isinstance(decoded, dict)
    return decoded


@pytest.mark.e2e
def test_m12b_mcp_stdio_11_tools_shadow_only_strict_redaction(tmp_path: Path) -> None:
    """Spawn real `vninv mcp --shadow-only --redact strict` from Vietnamese CWD."""
    work_cwd = tmp_path / "Kế toán_MCP_2026"
    work_cwd.mkdir(parents=True)
    cnb_dir = work_cwd / "cnb_shadow"
    xml_root = work_cwd / "xml_shadow"

    assert (
        _run_vninv(
            [
                "shadow",
                "generate",
                "cnb",
                "--out",
                str(cnb_dir),
                "--seed",
                "42",
                "--period",
                "2026-08",
            ],
            cwd=work_cwd,
        ).returncode
        == 0
    )
    assert (
        _run_vninv(
            [
                "shadow",
                "generate",
                "recon-pair",
                "--rows",
                "6",
                "--seed",
                "42",
                "--out",
                str(xml_root),
            ],
            cwd=work_cwd,
        ).returncode
        == 0
    )

    gt = json.loads((cnb_dir / "ground_truth.json").read_text(encoding="utf-8"))
    sample_name = ""
    sample_bhxh = ""
    if gt.get("employees"):
        sample_name = str(gt["employees"][0].get("full_name", ""))
        sample_bhxh = str(gt["employees"][0].get("bhxh_id", ""))

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vn_invoice_mcp",
            "mcp",
            "--roots",
            str(work_cwd),
            "--shadow-only",
            "--redact",
            "strict",
            "--read-only",
        ],
        cwd=str(work_cwd),
        env=_vninv_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    try:
        _mcp_rpc_send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "m12b-e2e", "version": "0.3.0"},
                },
            },
        )
        init_resp = _mcp_rpc_recv(proc)
        assert "result" in init_resp

        _mcp_rpc_send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _mcp_rpc_send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools_resp = _mcp_rpc_recv(proc)
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        assert len(tool_names) == 11
        assert {"reconcile_cnb_payroll", "export_accounting_sheet"} <= tool_names

        _mcp_rpc_send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "reconcile_cnb_payroll",
                    "arguments": {
                        "payroll": str(cnb_dir / "payroll.xlsx"),
                        "c12": str(cnb_dir / "c12_ts.xlsx"),
                        "d02": str(cnb_dir / "d02_lt.xlsx"),
                        "period": "2026-08",
                    },
                },
            },
        )
        cnb_resp = _mcp_rpc_recv(proc)
        cnb_text = cnb_resp["result"]["content"][0]["text"]
        cnb_outer = json.loads(cnb_text)
        assert cnb_outer["data"]["summary"]["period"] == "2026-08"
        for forbidden in ('"full_name"', '"bhxh_id"', '"cccd"', '"bank_account"', '"detail"'):
            assert forbidden not in cnb_text
        if sample_name:
            assert sample_name not in cnb_text
        if sample_bhxh:
            assert sample_bhxh not in cnb_text

        _mcp_rpc_send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "export_accounting_sheet",
                    "arguments": {
                        "xml_dir": str(xml_root / "xml"),
                        "target": "vat-schedule",
                    },
                },
            },
        )
        exp_resp = _mcp_rpc_recv(proc)
        exp_outer = json.loads(exp_resp["result"]["content"][0]["text"])
        assert exp_outer["data"]["target"] == "vat_schedule"
        assert exp_outer["data"]["out_path"] is None
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=15)
