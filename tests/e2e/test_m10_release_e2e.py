"""Cross-CWD release E2E tests invoking the installed `vninv` console script outside repo."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from mcp.types import LATEST_PROTOCOL_VERSION

SUBPROCESS_TIMEOUT_SECONDS = 30


def _vninv_console_script() -> Path:
    py_exe = Path(sys.executable).resolve()
    exe_name = "vninv.exe" if os.name == "nt" else "vninv"
    candidates: list[Path] = [py_exe.with_name(exe_name)]
    if os.name == "nt":
        candidates.append(py_exe.parent / "Scripts" / "vninv.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which("vninv")
    if found:
        return Path(found)
    raise AssertionError(f"Console script '{exe_name}' not found near {py_exe} or on PATH")


def _run_vninv(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    exe = _vninv_console_script()
    proc = subprocess.Popen(
        [str(exe), *args],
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
        raise AssertionError(
            f"vninv {args!r} timed out after {SUBPROCESS_TIMEOUT_SECONDS}s"
        ) from exc
    return subprocess.CompletedProcess(
        args=[str(exe), *args],
        returncode=proc.returncode,
        stdout=stdout_b,
        stderr=stderr_b,
    )


def _probe_mcp_initialize(
    roots_dir: Path,
    *,
    cwd: Path,
    env: dict[str, str],
) -> None:
    exe = _vninv_console_script()
    proc = subprocess.Popen(
        [str(exe), "mcp", "--roots", str(roots_dir)],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    stdout_q: queue.Queue[bytes | None] = queue.Queue()
    stderr_chunks: list[bytes] = []

    def _read_stdout() -> None:
        assert proc.stdout is not None
        try:
            for raw_line in iter(proc.stdout.readline, b""):
                stdout_q.put(raw_line)
        finally:
            stdout_q.put(None)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        while chunk := proc.stderr.read(4096):
            stderr_chunks.append(chunk)

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_out.start()
    t_err.start()
    try:
        assert proc.stdin is not None
        req: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "pytest-m10-release", "version": "1.0.0"},
            },
        }
        proc.stdin.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        proc.stdin.flush()

        try:
            first_line = stdout_q.get(timeout=SUBPROCESS_TIMEOUT_SECONDS)
        except queue.Empty as exc:
            proc.kill()
            raise AssertionError("Timed out waiting for MCP initialize response") from exc

        assert first_line is not None and first_line, (
            f"MCP closed stdout early; stderr={b''.join(stderr_chunks)!r}"
        )
        assert first_line.startswith(b"{"), (
            f"Garbage bytes emitted before first JSON-RPC frame: {first_line!r}"
        )
        decoded = first_line.decode("utf-8", "strict")
        payload = json.loads(decoded)
        assert isinstance(payload, dict)
        assert payload.get("jsonrpc") == "2.0"
        assert payload.get("id") == 1
        assert "result" in payload
        assert payload["result"]["serverInfo"]["name"] == "vn-invoice-mcp"

        proc.stdin.close()
        try:
            rc = proc.wait(timeout=SUBPROCESS_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait(timeout=5)
            raise AssertionError("MCP server did not exit cleanly on stdin EOF") from exc
        assert rc == 0, f"MCP exited {rc}; stderr={b''.join(stderr_chunks)!r}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        t_out.join(timeout=5)
        t_err.join(timeout=5)


@pytest.mark.e2e
def test_cross_cwd_release_workflow_e2e(tmp_path: Path) -> None:
    """Run doctor -> init -> shadow generate -> audit -> recon -> mcp strictly from tmp_path."""
    outside_cwd = tmp_path / "outside"
    work_dir = tmp_path / "ws"
    pair_dir = tmp_path / "shadow_pair"
    audit_out = tmp_path / "audit_out"
    recon_out = tmp_path / "recon_out"
    outside_cwd.mkdir(parents=True)

    r_doc = _run_vninv(["doctor"], cwd=outside_cwd)
    assert r_doc.returncode == 0, r_doc.stderr.decode("utf-8", errors="replace")

    r_init = _run_vninv(["init", str(work_dir)], cwd=outside_cwd)
    assert r_init.returncode == 0, r_init.stderr.decode("utf-8", errors="replace")
    assert (work_dir / "tolerance.yaml").is_file()
    assert (work_dir / "recon_config.yaml").is_file()

    r_gen = _run_vninv(
        [
            "shadow",
            "generate",
            "recon-pair",
            "--rows",
            "8",
            "--seed",
            "42",
            "--out",
            str(pair_dir),
        ],
        cwd=outside_cwd,
    )
    assert r_gen.returncode == 0, r_gen.stderr.decode("utf-8", errors="replace")
    assert (pair_dir / "xml").is_dir()
    assert (pair_dir / "accounting.xlsx").is_file()
    assert (pair_dir / "shadow.manifest.json").is_file()

    r_audit = _run_vninv(
        [
            "audit",
            str(pair_dir / "xml"),
            "--config",
            str(work_dir / "tolerance.yaml"),
            "--out",
            str(audit_out),
            "--fail-on",
            "never",
        ],
        cwd=outside_cwd,
    )
    assert r_audit.returncode == 0, r_audit.stderr.decode("utf-8", errors="replace")
    assert (audit_out / "audit.json").is_file()

    r_recon = _run_vninv(
        [
            "recon",
            "--a",
            str(pair_dir / "xml"),
            "--b",
            str(pair_dir / "accounting.xlsx"),
            "--config",
            str(work_dir / "recon_config.yaml"),
            "--out",
            str(recon_out),
            "--deterministic",
        ],
        cwd=outside_cwd,
    )
    assert r_recon.returncode == 0, r_recon.stderr.decode("utf-8", errors="replace")
    assert (recon_out / "recon_report.xlsx").is_file()

    # Standard env MCP initialize probe.
    _probe_mcp_initialize(pair_dir, cwd=outside_cwd, env=dict(os.environ))

    # Windows legacy cp1252 env MCP initialize probe.
    cp1252_env = dict(os.environ)
    cp1252_env["PYTHONUTF8"] = "0"
    cp1252_env["PYTHONIOENCODING"] = "cp1252"
    _probe_mcp_initialize(pair_dir, cwd=outside_cwd, env=cp1252_env)


@pytest.mark.e2e
@pytest.mark.skipif(os.name != "nt", reason="AppData implicit cwd rule applies to Windows tmp_path")
def test_cross_cwd_mcp_without_roots_in_appdata_fails_closed(tmp_path: Path) -> None:
    """Implicit cwd under Windows AppData without --roots must fail closed with 0 stdout bytes."""
    res = _run_vninv(["mcp"], cwd=tmp_path)
    assert res.returncode != 0
    assert res.stdout == b""
