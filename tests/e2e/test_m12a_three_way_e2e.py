"""Cross-CWD M12A E2E & integration tests (CLI, GUI IPC, MCP tool #9, shadow, permutation)."""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.server import create_mcp_server
from vn_invoice_mcp.ui.controller import UiController, classify_dropped_paths
from vn_invoice_mcp.ui.job_protocol import (
    JobAction,
    JobProtocolError,
    JobRequest,
    read_job_request,
)

SUBPROCESS_TIMEOUT_SECONDS = 30
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _vninv_exe() -> Path:
    py_exe = Path(sys.executable).resolve()
    name = "vninv.exe" if os.name == "nt" else "vninv"
    candidates: list[Path] = [py_exe.with_name(name)]
    if os.name == "nt":
        candidates.append(py_exe.parent / "Scripts" / "vninv.exe")
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("vninv")
    if found:
        return Path(found)
    raise AssertionError(f"Console script '{name}' not found near {py_exe} or on PATH")


def _run_vninv(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    proc = subprocess.Popen(
        [str(_vninv_exe()), *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    try:
        stdout_b, stderr_b = proc.communicate(timeout=SUBPROCESS_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise AssertionError(f"vninv {args!r} timed out") from exc
    return subprocess.CompletedProcess(
        args=[str(_vninv_exe()), *args],
        returncode=proc.returncode,
        stdout=stdout_b,
        stderr=stderr_b,
    )


@pytest.mark.e2e
def test_m12a_cli_shadow_recon_3way_gui_job_file_and_help(tmp_path: Path) -> None:
    """Full cross-CWD loop: shadow three-way -> recon-3way (3 bank formats) -> gui --job-file."""
    vn_cwd = tmp_path / "Đối soát tháng 12"
    vn_cwd.mkdir(parents=True)

    # 1) Help check with NO_COLOR=1 + ANSI strip
    r_root = _run_vninv(["--help"], cwd=vn_cwd)
    assert r_root.returncode == 0
    assert "recon-3way" in _strip_ansi(r_root.stdout.decode("utf-8", errors="replace"))
    assert "_guard" not in _strip_ansi(r_root.stdout.decode("utf-8", errors="replace"))

    r_help = _run_vninv(["recon-3way", "--help"], cwd=vn_cwd)
    assert r_help.returncode == 0
    help_text = _strip_ansi(r_help.stdout.decode("utf-8", errors="replace"))
    for flag in (
        "--flow-mode",
        "--early-pay-days",
        "--payment-lag-days",
        "--fee-tol",
        "--max-group-size",
        "--max-installments",
    ):
        assert flag in help_text

    # 2) Generate synchronized 3-way shadow bundles for all 3 formats & run recon-3way
    summaries: list[dict[str, Any]] = []
    for fmt, ext in (("xlsx", ".xlsx"), ("csv", ".csv"), ("html_xls", ".xls")):
        bundle = vn_cwd / f"bundle_{fmt}"
        gen = _run_vninv(
            [
                "shadow",
                "generate",
                "three-way",
                "--rows",
                "8",
                "--seed",
                "42",
                "--bank",
                "vcb",
                "--bank-format",
                fmt,
                "--out",
                str(bundle),
                "--json",
            ],
            cwd=vn_cwd,
        )
        assert gen.returncode == 0, gen.stderr.decode("utf-8", errors="replace")
        bank_file = bundle / f"bank_vcb{ext}"
        assert bank_file.is_file()
        assert (bundle / "shadow.manifest.json").is_file()

        out_dir = vn_cwd / f"out_{fmt}"
        r3 = _run_vninv(
            [
                "recon-3way",
                "--xml-dir",
                str(bundle / "xml"),
                "--ledger",
                str(bundle / "accounting.xlsx"),
                "--bank",
                str(bank_file),
                "--flow-mode",
                "payable",
                "--early-pay-days",
                "3",
                "--payment-lag-days",
                "45",
                "--fee-tol",
                "11000",
                "--out-dir",
                str(out_dir),
                "--formats",
                "xlsx,json,md,csv",
                "--json",
            ],
            cwd=vn_cwd,
        )
        assert r3.returncode == 0, r3.stderr.decode("utf-8", errors="replace")
        body = json.loads(r3.stdout.decode("utf-8"))
        assert body["command"] == "recon-3way"
        assert body["bank_fee_count"] >= 1
        assert body["opposite_flow_count"] >= 1
        assert (out_dir / "three_way_report.xlsx").is_file()
        assert (out_dir / "three_way_report.csv").is_file()
        assert (out_dir / "three_way_report.json").is_file()
        assert (out_dir / "three_way_report.md").is_file()
        summaries.append(body)

    # All 3 bank formats yield identical counts
    assert summaries[0]["green_count"] == summaries[1]["green_count"] == summaries[2]["green_count"]
    assert summaries[0]["red_count"] == summaries[1]["red_count"] == summaries[2]["red_count"]

    # 3) Also test `vninv shadow generate bank` standalone
    b_only = vn_cwd / "bank_only"
    r_bo = _run_vninv(
        ["shadow", "generate", "bank", "--rows", "6", "--seed", "9", "--out", str(b_only)],
        cwd=vn_cwd,
    )
    assert r_bo.returncode == 0
    assert (b_only / "bank_vcb.xlsx").is_file()
    assert (b_only / "shadow.manifest.json").is_file()

    # 4) GUI IPC `vninv gui --job-file` with action="recon_3way" AND auto-upgrade action="recon"
    bundle_xlsx = vn_cwd / "bundle_xlsx"
    ipc_dir = vn_cwd / "ipc"
    ipc_dir.mkdir()
    job_file = ipc_dir / "job_request.json"
    job_out = ipc_dir / "gui_out"
    job_file.write_text(
        json.dumps(
            {
                "action": "recon_3way",
                "xml_paths": [str(bundle_xlsx / "xml")],
                "excel_path": str(bundle_xlsx / "accounting.xlsx"),
                "bank_path": str(bundle_xlsx / "bank_vcb.xlsx"),
                "bank_profile": "vcb",
                "flow_mode": "payable",
                "out_dir": str(job_out),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    r_gui = _run_vninv(["gui", "--job-file", str(job_file)], cwd=vn_cwd)
    assert r_gui.returncode == 0, r_gui.stderr.decode("utf-8", errors="replace")
    result_file = ipc_dir / "job_result.json"
    assert result_file.is_file()
    job_res = json.loads(result_file.read_text(encoding="utf-8"))
    assert job_res["ok"] is True
    assert job_res["action"] == "recon_3way"
    assert job_res["summary"]["bank_fee_count"] >= 1

    # Backward-compat: action="recon" with bank_path upgrades cleanly to 3-way
    ctrl = UiController()
    up_res = ctrl.execute(
        JobRequest(
            action=JobAction.RECON,
            xml_paths=(str(bundle_xlsx / "xml"),),
            excel_path=str(bundle_xlsx / "accounting.xlsx"),
            bank_path=str(bundle_xlsx / "bank_vcb.xlsx"),
        )
    )
    assert up_res.ok is True
    assert up_res.action == "recon_3way"

    # classify_dropped_paths smartly separates XML + ledger + bank statement
    classified = classify_dropped_paths(
        [
            bundle_xlsx / "xml",
            bundle_xlsx / "accounting.xlsx",
            bundle_xlsx / "bank_vcb.xlsx",
        ]
    )
    assert len(classified.xml_paths) == 1
    assert len(classified.excel_paths) == 1
    assert len(classified.bank_paths) == 1

    # Row-shuffle permutation invariance E2E on CSV
    bundle_csv = vn_cwd / "bundle_csv"
    orig_lines = (bundle_csv / "bank_vcb.csv").read_text(encoding="utf-8-sig").splitlines()
    banner, header, footer = orig_lines[0], orig_lines[1], orig_lines[-1]
    body_rows = list(orig_lines[2:-1])
    random.Random(123).shuffle(body_rows)
    shuffled_csv = vn_cwd / "shuffled_vcb.csv"
    shuffled_csv.write_text("\n".join([banner, header, *body_rows, footer]), encoding="utf-8-sig")
    r_shuf = _run_vninv(
        [
            "recon-3way",
            "--xml-dir",
            str(bundle_csv / "xml"),
            "--ledger",
            str(bundle_csv / "accounting.xlsx"),
            "--bank",
            str(shuffled_csv),
            "--json",
        ],
        cwd=vn_cwd,
    )
    assert r_shuf.returncode == 0
    shuf_body = json.loads(r_shuf.stdout.decode("utf-8"))
    assert shuf_body["input_hash"] == summaries[1]["input_hash"]
    assert shuf_body["green_count"] == summaries[1]["green_count"]
    assert shuf_body["yellow_count"] == summaries[1]["yellow_count"]
    assert shuf_body["red_count"] == summaries[1]["red_count"]

    # Validation checks for read_job_request new fields
    bad_job = ipc_dir / "bad_flow.json"
    bad_job.write_text('{"action": "recon_3way", "flow_mode": "invalid"}', encoding="utf-8")
    with pytest.raises(JobProtocolError):
        read_job_request(bad_job)


@pytest.mark.anyio
@pytest.mark.allow_hosts(["127.0.0.1", "::1"])
@pytest.mark.security
async def test_mcp_reconcile_three_way_shadow_only_read_only_and_redaction(
    tmp_path: Path,
) -> None:
    """MCP tool #9 enforces --shadow-only on ALL 3 inputs, --read-only, and strict/partial PII."""
    root = tmp_path / "mcp_root"
    root.mkdir()
    src_xml = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic" / "xml"
    plain_xml = root / "plain_xml"
    plain_xml.mkdir()
    for p in sorted(src_xml.glob("*.xml"))[:2]:
        (plain_xml / p.name).write_bytes(p.read_bytes())

    # Generate a complete 3-way shadow bundle via MCP tool `generate_shadow_data`
    rw_cfg = McpServerConfig.from_options(
        roots=(root,), home=tmp_path / "nohome", read_only=False, shadow_only=False
    )
    rw_srv = create_mcp_server(rw_cfg)
    gen_res = await rw_srv.call_tool(
        "generate_shadow_data",
        {
            "source": str(plain_xml),
            "kind": "three_way",
            "rows": 8,
            "seed": 42,
            "out": str(root / "tw_shadow"),
            "bank": "vcb",
            "bank_format": "xlsx",
        },
    )
    assert gen_res.is_error is False  # type: ignore[union-attr]
    tw_dir = root / "tw_shadow"
    assert (tw_dir / "shadow.manifest.json").is_file()

    # Also test generate_shadow_data(kind="bank")
    gen_bank = await rw_srv.call_tool(
        "generate_shadow_data",
        {
            "source": str(plain_xml),
            "kind": "bank",
            "rows": 6,
            "seed": 5,
            "out": str(root / "b_shadow"),
            "bank": "tcb",
            "bank_format": "csv",
        },
    )
    assert gen_bank.is_error is False  # type: ignore[union-attr]

    # Create a NON-shadow plain bank statement -> MUST be rejected under --shadow-only!
    plain_bank = root / "plain_bank.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Ngày giao dịch", "Phát sinh nợ", "Phát sinh có", "Nội dung"])
    ws.append(["05/03/2026", 100000, "", "Plain secret memo"])
    wb.save(plain_bank)
    wb.close()

    # --shadow-only + --read-only + redact="strict"
    sh_cfg = McpServerConfig.from_options(
        roots=(root,),
        home=tmp_path / "nohome",
        read_only=True,
        shadow_only=True,
        redact_mode="strict",
    )
    sh_srv = create_mcp_server(sh_cfg)

    # 1) Mixed input (shadow XML + shadow ledger + PLAIN bank) -> E_SHADOW_ONLY!
    blocked_mix = await sh_srv.call_tool(
        "reconcile_three_way",
        {
            "xml_dir": str(tw_dir / "xml"),
            "ledger": str(tw_dir / "accounting.xlsx"),
            "bank": str(plain_bank),
        },
    )
    assert blocked_mix.is_error is True  # type: ignore[union-attr]
    assert "E_SHADOW_ONLY" in blocked_mix.content[0].text  # type: ignore[union-attr]

    # 2) out_dir supplied under --read-only -> E_READ_ONLY!
    blocked_ro = await sh_srv.call_tool(
        "reconcile_three_way",
        {
            "xml_dir": str(tw_dir / "xml"),
            "ledger": str(tw_dir / "accounting.xlsx"),
            "bank": str(tw_dir / "bank_vcb.xlsx"),
            "out_dir": str(root / "should_not_write"),
        },
    )
    assert blocked_ro.is_error is True  # type: ignore[union-attr]
    assert "E_READ_ONLY" in blocked_ro.content[0].text  # type: ignore[union-attr]

    # 3) All 3 valid shadow inputs, in-memory (out_dir=None) -> OK, strict redacts PII!
    ok_res = await sh_srv.call_tool(
        "reconcile_three_way",
        {
            "xml_dir": str(tw_dir / "xml"),
            "ledger": str(tw_dir / "accounting.xlsx"),
            "bank": str(tw_dir / "bank_vcb.xlsx"),
            "flow_mode": "payable",
        },
    )
    assert ok_res.is_error is False  # type: ignore[union-attr]
    payload = json.loads(ok_res.content[0].text)  # type: ignore[union-attr]
    data = payload["data"]
    assert payload["untrusted_data"] is True
    assert "account_number" not in data
    assert data["report_path"] is None
    for m in data["matches"]:
        assert "memo" not in m
        assert "raw_memo" not in m
        assert "counterparty_account" not in m
        assert "tx_refs" not in m

    # get_run_summary supports three_way kind
    gs = await sh_srv.call_tool("get_run_summary", {"run_id": data["run_id"]})
    assert gs.is_error is False  # type: ignore[union-attr]
    assert "three_way_summary" in json.loads(gs.content[0].text)["data"]  # type: ignore[union-attr]

    # 4) Writable mode with out_dir writes three_way_report.xlsx
    ok_w = await rw_srv.call_tool(
        "reconcile_three_way",
        {
            "xml_dir": str(tw_dir / "xml"),
            "ledger": str(tw_dir / "accounting.xlsx"),
            "bank": str(tw_dir / "bank_vcb.xlsx"),
            "out_dir": str(root / "mcp_tw_out"),
        },
    )
    assert ok_w.is_error is False  # type: ignore[union-attr]
    assert (root / "mcp_tw_out" / "three_way_report.xlsx").is_file()

    # 5) Partial mode also drops account_number / memo / raw_memo / counterparty_account
    pt_cfg = McpServerConfig.from_options(
        roots=(root,), home=tmp_path / "nohome", redact_mode="partial"
    )
    pt_srv = create_mcp_server(pt_cfg)
    pt_res = await pt_srv.call_tool(
        "reconcile_three_way",
        {
            "xml_dir": str(tw_dir / "xml"),
            "ledger": str(tw_dir / "accounting.xlsx"),
            "bank": str(tw_dir / "bank_vcb.xlsx"),
        },
    )
    pt_data = json.loads(pt_res.content[0].text)["data"]  # type: ignore[union-attr]
    assert "account_number" not in pt_data
    for m in pt_data["matches"]:
        assert "raw_memo" not in m
        assert "counterparty_account" not in m
