"""Cross-CWD M11 E2E tests for `vninv gui --job-file`, `desktop`, and `excel-addin`."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.cli.recon_state import RECON_STATE_FILENAME

SUBPROCESS_TIMEOUT_SECONDS = 30
VBA_BYTES = b"VBA_E2E_BINARY_PAYLOAD_SAMPLE_987654"


def _vninv_exe() -> Path:
    py_exe = Path(sys.executable).resolve()
    name = "vninv.exe" if os.name == "nt" else "vninv"
    candidates: list[Path] = [py_exe.with_name(name)]
    if os.name == "nt":
        candidates.append(py_exe.parent / "Scripts" / "vninv.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which("vninv")
    if found:
        return Path(found)
    raise AssertionError(f"Console script '{name}' not found near {py_exe} or on PATH")


def _run_vninv(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.Popen(
        [str(_vninv_exe()), *args],
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    try:
        stdout_b, stderr_b = proc.communicate(timeout=SUBPROCESS_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise AssertionError(
            f"vninv {args!r} timed out after {SUBPROCESS_TIMEOUT_SECONDS}s"
        ) from exc
    return subprocess.CompletedProcess(
        args=[str(_vninv_exe()), *args],
        returncode=proc.returncode,
        stdout=stdout_b,
        stderr=stderr_b,
    )


def _write_job(path: Path, payload: dict[str, object], *, encoding: str) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    if encoding == "utf-16":
        path.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
    else:
        path.write_bytes(text.encode(encoding))


def _build_mock_xlam(path: Path) -> Path:
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        "</Types>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("[Content_Types].xml", ct_xml)
        zf.writestr("xl/vbaProject.bin", VBA_BYTES)
        zf.writestr("xl/workbook.xml", "<workbook/>")
    return path


@pytest.mark.e2e
def test_m11_gui_job_file_vietnamese_dirs_and_review_loop(tmp_path: Path) -> None:
    """Run shadow -> audit -> recon -> edit Vàng -> apply_review across UTF-8-SIG and UTF-16."""
    outside_cwd = tmp_path / "outside"
    vn_root = tmp_path / "Hóa đơn tháng 12"
    outside_cwd.mkdir(parents=True)
    vn_root.mkdir(parents=True)

    pair_dir = vn_root / "Dữ liệu giả"
    audit_dir = vn_root / "Kết quả audit"
    recon_dir = vn_root / "Kết quả đối soát"
    review_dir = vn_root / "Sau duyệt Vàng"

    # 1. Shadow (utf-8-sig BOM)
    shadow_job = vn_root / "job_shadow.json"
    shadow_res_file = vn_root / "res_shadow.json"
    _write_job(
        shadow_job,
        {
            "schema_version": "vninv-job-v1",
            "action": "shadow",
            "out_dir": str(pair_dir),
            "shadow_rows": 6,
            "shadow_seed": 42,
            "overwrite": True,
        },
        encoding="utf-8-sig",
    )
    r_shadow = _run_vninv(
        ["gui", "--job-file", str(shadow_job), "--result-file", str(shadow_res_file)],
        cwd=outside_cwd,
    )
    assert r_shadow.returncode == 0, r_shadow.stderr.decode("utf-8", errors="replace")
    assert shadow_res_file.is_file()
    shadow_res = json.loads(shadow_res_file.read_text(encoding="utf-8"))
    assert shadow_res["ok"] is True
    assert "Traceback" not in shadow_res["message_vi"]

    # 2. Audit (utf-16 BOM)
    audit_job = vn_root / "job_audit.json"
    audit_res_file = vn_root / "res_audit.json"
    _write_job(
        audit_job,
        {
            "schema_version": "vninv-job-v1",
            "action": "audit",
            "xml_paths": [str(pair_dir / "xml")],
            "out_dir": str(audit_dir),
            "formats": ["xlsx", "json"],
            "fail_on": "never",
            "overwrite": True,
        },
        encoding="utf-16",
    )
    r_audit = _run_vninv(
        ["gui", "--job-file", str(audit_job), "--result-file", str(audit_res_file)],
        cwd=outside_cwd,
    )
    assert r_audit.returncode == 0, r_audit.stderr.decode("utf-8", errors="replace")
    assert audit_res_file.is_file()
    audit_res = json.loads(audit_res_file.read_text(encoding="utf-8"))
    assert audit_res["ok"] is True
    assert (audit_dir / "audit_report.xlsx").is_file()
    assert "Traceback" not in audit_res["message_vi"]

    # 3. Recon (utf-8-sig BOM, default job_result.json)
    recon_job = vn_root / "job_recon.json"
    recon_res_file = vn_root / "job_result.json"
    _write_job(
        recon_job,
        {
            "schema_version": "vninv-job-v1",
            "action": "recon",
            "xml_paths": [str(pair_dir / "xml")],
            "excel_path": str(pair_dir / "accounting.xlsx"),
            "out_dir": str(recon_dir),
            "formats": ["xlsx", "json"],
            "review_sheet": True,
            "deterministic": True,
            "overwrite": True,
        },
        encoding="utf-8-sig",
    )
    r_recon = _run_vninv(["gui", "--job-file", str(recon_job)], cwd=outside_cwd)
    assert r_recon.returncode == 0, r_recon.stderr.decode("utf-8", errors="replace")
    assert recon_res_file.is_file()
    recon_res = json.loads(recon_res_file.read_text(encoding="utf-8"))
    assert recon_res["ok"] is True
    init_green = int(recon_res["summary"]["green_count"])
    init_yellow = int(recon_res["summary"]["yellow_count"])
    assert init_yellow >= 1

    report_xlsx = recon_dir / "recon_report.xlsx"
    assert report_xlsx.is_file()
    assert (recon_dir / RECON_STATE_FILENAME).is_file()

    # Approve first YELLOW row in sheet "Vàng".
    wb = openpyxl.load_workbook(report_xlsx)
    try:
        assert len(wb.sheetnames) == 6
        ws_yellow = wb["Vàng"]
        headers = [cell.value for cell in ws_yellow[1]]
        decision_col = headers.index("Quyết định") + 1
        ws_yellow.cell(row=2, column=decision_col, value="Chấp nhận")
        wb.save(report_xlsx)
    finally:
        wb.close()

    # 4. Apply review (utf-16 BOM)
    review_job = vn_root / "job_review.json"
    review_res_file = vn_root / "res_review.json"
    _write_job(
        review_job,
        {
            "schema_version": "vninv-job-v1",
            "action": "apply_review",
            "report_xlsx": str(report_xlsx),
            "out_dir": str(review_dir),
            "formats": ["xlsx", "json"],
            "deterministic": True,
            "overwrite": True,
        },
        encoding="utf-16",
    )
    r_review = _run_vninv(
        ["gui", "--job-file", str(review_job), "--result-file", str(review_res_file)],
        cwd=outside_cwd,
    )
    assert r_review.returncode == 0, r_review.stderr.decode("utf-8", errors="replace")
    assert review_res_file.is_file()
    review_res = json.loads(review_res_file.read_text(encoding="utf-8"))
    assert review_res["ok"] is True
    assert int(review_res["summary"]["green_count"]) == init_green + 1
    assert int(review_res["summary"]["yellow_count"]) == init_yellow - 1
    assert "Traceback" not in review_res["message_vi"]


@pytest.mark.e2e
def test_m11_excel_addin_and_help_commands_cross_cwd(tmp_path: Path) -> None:
    """Export ASCII/CRLF add-in source, patch mock `.xlam`, install with SHA-256, check helps."""
    outside_cwd = tmp_path / "outside"
    outside_cwd.mkdir(parents=True)

    for sub in ("gui", "desktop", "excel-addin"):
        r_help = _run_vninv([sub, "--help"], cwd=outside_cwd)
        assert r_help.returncode == 0, r_help.stderr.decode("utf-8", errors="replace")

    export_dir = tmp_path / "addin_src"
    r_exp = _run_vninv(
        ["excel-addin", "export-source", "--out-dir", str(export_dir)], cwd=outside_cwd
    )
    assert r_exp.returncode == 0, r_exp.stderr.decode("utf-8", errors="replace")
    bas_bytes = (export_dir / "VnInvRibbon.bas").read_bytes()
    assert all(b < 128 for b in bas_bytes)
    assert bas_bytes.count(b"\n") == bas_bytes.count(b"\r\n")

    raw_xlam = _build_mock_xlam(tmp_path / "raw.xlam")
    patched_xlam = tmp_path / "patched.xlam"
    r_patch = _run_vninv(
        ["excel-addin", "patch-ribbon", "--input", str(raw_xlam), "--output", str(patched_xlam)],
        cwd=outside_cwd,
    )
    assert r_patch.returncode == 0, r_patch.stderr.decode("utf-8", errors="replace")
    with zipfile.ZipFile(patched_xlam, "r") as zf:
        assert zf.read("xl/vbaProject.bin") == VBA_BYTES
        assert "customUI/customUI14.xml" in zf.namelist()
        assert b"customUI/customUI14.xml" in zf.read("_rels/.rels")
        assert b"customUI14.xml" in zf.read("[Content_Types].xml")

    sha = hashlib.sha256(patched_xlam.read_bytes()).hexdigest()
    dest_dir = tmp_path / "ExcelAddIns"
    r_inst = _run_vninv(
        [
            "excel-addin",
            "install",
            "--from-file",
            str(patched_xlam),
            "--sha256",
            sha,
            "--dest-dir",
            str(dest_dir),
        ],
        cwd=outside_cwd,
    )
    assert r_inst.returncode == 0, r_inst.stderr.decode("utf-8", errors="replace")
    installed = dest_dir / "vninv-addin.xlam"
    assert installed.is_file()
    assert hashlib.sha256(installed.read_bytes()).hexdigest() == sha
