"""Verify built wheel and sdist archives and smoke-test clean-venv CLI & MCP stdio."""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path

REQUIRED_PROFILE_SUFFIXES: tuple[str, ...] = (
    "monthly_sheet.yaml",
    "standard_table.yaml",
    "airline_statement.yaml",
    "invoice_request.yaml",
)
REQUIRED_BANK_PROFILE_SUFFIXES: tuple[str, ...] = (
    "profiles/bank/vcb.yaml",
    "profiles/bank/tcb.yaml",
    "profiles/bank/mb.yaml",
    "profiles/bank/acb.yaml",
    "profiles/bank/bidv.yaml",
)
REQUIRED_CNB_PROFILE_SUFFIXES: tuple[str, ...] = (
    "profiles/cnb/payroll_sheet.yaml",
    "profiles/cnb/c12_ts_summary.yaml",
    "profiles/cnb/d02_lt_roster.yaml",
    "profiles/cnb/batch_payroll.yaml",
)
REQUIRED_ADDIN_SUFFIXES: tuple[str, ...] = (
    "VnInvRibbon.bas",
    "customUI14.xml",
)
DEFAULT_TIMEOUT_SECONDS = 30
PIP_INSTALL_TIMEOUT_SECONDS = 120


def _norm_archive_path(raw: str) -> str:
    return raw.replace("\\", "/").lstrip("/")


def _is_forbidden_basename(norm_path: str) -> bool:
    basename = norm_path.rsplit("/", 1)[-1]
    return basename.startswith(".coverage") or basename == ".env" or basename.startswith(".env.")


def _check_required_profiles(paths: list[str], label: str) -> list[str]:
    errors: list[str] = []
    for suffix in REQUIRED_PROFILE_SUFFIXES:
        if not any(item.endswith(suffix) for item in paths):
            errors.append(f"{label}: missing required profile YAML ending with '{suffix}'")
    return errors


def _check_required_bank_profiles(paths: list[str], label: str) -> list[str]:
    errors: list[str] = []
    for suffix in REQUIRED_BANK_PROFILE_SUFFIXES:
        if not any(item.endswith(suffix) for item in paths):
            errors.append(f"{label}: missing required bank profile YAML ending with '{suffix}'")
    return errors


def _check_required_cnb_profiles(paths: list[str], label: str) -> list[str]:
    errors: list[str] = []
    for suffix in REQUIRED_CNB_PROFILE_SUFFIXES:
        if not any(item.endswith(suffix) for item in paths):
            errors.append(f"{label}: missing required C&B profile YAML ending with '{suffix}'")
    return errors


def _check_required_addin_assets(paths: list[str], label: str) -> list[str]:
    errors: list[str] = []
    for suffix in REQUIRED_ADDIN_SUFFIXES:
        if not any(item.endswith(suffix) for item in paths):
            errors.append(f"{label}: missing required add-in asset ending with '{suffix}'")
    return errors


def inspect_wheel(whl_path: Path) -> list[str]:
    """Validate `.whl` archive contents without unpacking to the repository."""
    errors: list[str] = []
    if not whl_path.is_file():
        return [f"wheel not found: {whl_path}"]

    with zipfile.ZipFile(whl_path, "r") as zf:
        members = [_norm_archive_path(name) for name in zf.namelist()]

    errors.extend(_check_required_profiles(members, "wheel"))
    errors.extend(_check_required_bank_profiles(members, "wheel"))
    errors.extend(_check_required_cnb_profiles(members, "wheel"))
    errors.extend(_check_required_addin_assets(members, "wheel"))

    if not any(item == "py.typed" or item.endswith("/py.typed") for item in members):
        errors.append("wheel: missing py.typed marker")

    for member in members:
        if member == "scripts" or member.startswith("scripts/"):
            errors.append(f"wheel: forbidden root scripts entry '{member}'")
        if _is_forbidden_basename(member):
            errors.append(f"wheel: forbidden file '{member}'")

    return errors


def inspect_sdist(sdist_path: Path) -> list[str]:
    """Validate `.tar.gz` sdist contents by stripping the first path component dynamically."""
    errors: list[str] = []
    if not sdist_path.is_file():
        return [f"sdist not found: {sdist_path}"]

    rel_members: list[str] = []
    with tarfile.open(sdist_path, "r:gz") as tf:
        for member in tf.getmembers():
            norm = _norm_archive_path(member.name)
            parts = norm.split("/", 1)
            rel = parts[1] if len(parts) > 1 else ""
            if rel:
                rel_members.append(rel)

    errors.extend(_check_required_profiles(rel_members, "sdist"))
    errors.extend(_check_required_bank_profiles(rel_members, "sdist"))
    errors.extend(_check_required_cnb_profiles(rel_members, "sdist"))
    errors.extend(_check_required_addin_assets(rel_members, "sdist"))

    for rel in rel_members:
        if rel == "dist" or rel.startswith("dist/") or rel == "build" or rel.startswith("build/"):
            errors.append(f"sdist: forbidden build artifact path '{rel}'")
        if _is_forbidden_basename(rel):
            errors.append(f"sdist: forbidden file '{rel}'")

    return errors


def _run_checked(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
    label: str,
) -> None:
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    try:
        stdout_bytes, stderr_bytes = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise RuntimeError(f"{label} timed out after {timeout}s") from exc

    if proc.returncode != 0:
        out = stdout_bytes.decode("utf-8", errors="replace").strip()
        err = stderr_bytes.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"{label} failed (exit {proc.returncode}): stdout={out!r} stderr={err!r}"
        )


def _probe_mcp_initialize(
    vninv_exe: Path,
    *,
    cwd: Path,
    roots_dir: Path,
    env: dict[str, str],
    timeout: int,
) -> None:
    """Send JSON-RPC `initialize` over binary pipes and verify 0 garbage bytes before frame 1."""
    roots_dir.mkdir(parents=True, exist_ok=True)
    protocol_version = "2025-03-26"
    try:
        from mcp.types import LATEST_PROTOCOL_VERSION

        protocol_version = str(LATEST_PROTOCOL_VERSION)
    except ImportError:
        pass

    proc = subprocess.Popen(
        [str(vninv_exe), "mcp", "--roots", str(roots_dir)],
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
            for line in iter(proc.stdout.readline, b""):
                stdout_q.put(line)
        finally:
            stdout_q.put(None)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        while chunk := proc.stderr.read(4096):
            stderr_chunks.append(chunk)

    stdout_thread = threading.Thread(target=_read_stdout, daemon=True)
    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stdout_thread.start()
    stderr_thread.start()

    try:
        assert proc.stdin is not None
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "verify-wheel", "version": "1.0.0"},
            },
        }
        proc.stdin.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
        proc.stdin.flush()

        try:
            first_line = stdout_q.get(timeout=timeout)
        except queue.Empty as exc:
            proc.kill()
            raise RuntimeError(f"mcp initialize timed out after {timeout}s") from exc

        if first_line is None or not first_line:
            stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
            raise RuntimeError(f"mcp closed stdout before initialize reply; stderr={stderr_text!r}")

        if not first_line.startswith(b"{"):
            raise RuntimeError(
                f"mcp emitted unexpected bytes before first JSON-RPC frame: {first_line!r}"
            )

        decoded = first_line.decode("utf-8", "strict")
        payload = json.loads(decoded)
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise RuntimeError(f"mcp returned invalid JSON-RPC payload: {payload!r}")
        if payload.get("id") != 1 or "result" not in payload:
            raise RuntimeError(f"mcp initialize did not return valid result: {payload!r}")

        proc.stdin.close()
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait(timeout=5)
            raise RuntimeError(f"mcp did not exit cleanly after EOF within {timeout}s") from exc

        if returncode != 0:
            stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
            raise RuntimeError(f"mcp exited with code {returncode}; stderr={stderr_text!r}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)


def verify_installed_wheel(
    whl_path: Path,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """Install wheel into a clean external venv and run cross-CWD CLI + MCP stdio probes."""
    if not (1 <= timeout <= DEFAULT_TIMEOUT_SECONDS):
        raise ValueError(f"timeout must be between 1 and {DEFAULT_TIMEOUT_SECONDS} seconds")

    clean_env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    with tempfile.TemporaryDirectory(prefix="vninv_wheel_verify_") as tmp_str:
        tmp_root = Path(tmp_str)
        venv_dir = tmp_root / "venv"
        outside_cwd = tmp_root / "outside_cwd"
        mcp_roots = tmp_root / "mcp_data"
        outside_cwd.mkdir(parents=True, exist_ok=True)
        mcp_roots.mkdir(parents=True, exist_ok=True)

        _run_checked(
            [sys.executable, "-m", "venv", str(venv_dir)],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="venv creation",
        )

        scripts_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
        venv_python = scripts_dir / ("python.exe" if os.name == "nt" else "python")
        vninv_exe = scripts_dir / ("vninv.exe" if os.name == "nt" else "vninv")

        _run_checked(
            [str(venv_python), "-m", "pip", "install", str(whl_path.resolve())],
            cwd=outside_cwd,
            env=clean_env,
            timeout=PIP_INSTALL_TIMEOUT_SECONDS,
            label="wheel install",
        )

        _run_checked(
            [str(vninv_exe), "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv --help",
        )
        _run_checked(
            [str(vninv_exe), "doctor"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv doctor",
        )
        _run_checked(
            [str(vninv_exe), "mcp", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv mcp --help",
        )
        _run_checked(
            [str(vninv_exe), "gui", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv gui --help",
        )
        _run_checked(
            [str(vninv_exe), "desktop", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv desktop --help",
        )
        _run_checked(
            [str(vninv_exe), "excel-addin", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv excel-addin --help",
        )
        _run_checked(
            [str(vninv_exe), "recon-3way", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv recon-3way --help",
        )
        _run_checked(
            [str(vninv_exe), "recon-cnb", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv recon-cnb --help",
        )
        _run_checked(
            [str(vninv_exe), "export-accounting", "--help"],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="vninv export-accounting --help",
        )
        _run_checked(
            [
                str(venv_python),
                "-c",
                (
                    "from vn_invoice_mcp.ui.excel_addin import get_addin_resource_bytes; "
                    "raw = get_addin_resource_bytes('VnInvRibbon.bas'); "
                    "assert all(b < 128 for b in raw); "
                    "assert len(get_addin_resource_bytes('customUI14.xml')) > 0"
                ),
            ],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="packaged addin assets check",
        )
        _run_checked(
            [
                str(venv_python),
                "-c",
                (
                    "from vn_invoice_mcp.mcp_server.field_policy import STANDARD_COLUMN_LABELS; "
                    "assert 'ngay yeu cau' in STANDARD_COLUMN_LABELS and "
                    "'date' in STANDARD_COLUMN_LABELS"
                ),
            ],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="packaged profiles check",
        )
        _run_checked(
            [
                str(venv_python),
                "-c",
                (
                    "from vn_invoice_mcp.bank.profiles import load_all_builtin_bank_profiles; "
                    "profs = load_all_builtin_bank_profiles(); "
                    "assert set(profs.keys()) >= {'vcb', 'tcb', 'mb', 'acb', 'bidv'}"
                ),
            ],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="packaged bank profiles check",
        )
        _run_checked(
            [
                str(venv_python),
                "-c",
                (
                    "from vn_invoice_mcp.cnb.profiles import load_all_builtin_cnb_profiles; "
                    "profs = load_all_builtin_cnb_profiles(); "
                    "assert set(profs.keys()) >= {"
                    "'payroll_sheet', 'c12_ts_summary', 'd02_lt_roster', 'batch_payroll'}"
                ),
            ],
            cwd=outside_cwd,
            env=clean_env,
            timeout=timeout,
            label="packaged C&B profiles check",
        )
        _probe_mcp_initialize(
            vninv_exe,
            cwd=outside_cwd,
            roots_dir=mcp_roots,
            env=clean_env,
            timeout=timeout,
        )


def verify_dist_dir(dist_dir: Path, *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> int:
    """Inspect wheel & sdist inside `dist_dir` and run clean-venv smoke verification."""
    if not dist_dir.is_dir():
        sys.stderr.write(f"[verify-wheel] dist directory not found: {dist_dir}\n")
        return 1

    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        sys.stderr.write(
            f"[verify-wheel] expected exactly 1 .whl and 1 .tar.gz in {dist_dir}, "
            f"found {len(wheels)} wheel(s) and {len(sdists)} sdist(s)\n"
        )
        return 1

    whl_path = wheels[0]
    sdist_path = sdists[0]
    errors = [*inspect_wheel(whl_path), *inspect_sdist(sdist_path)]
    if errors:
        for err in errors:
            sys.stderr.write(f"[verify-wheel] {err}\n")
        return 1

    try:
        verify_installed_wheel(whl_path, timeout=timeout)
    except Exception as exc:
        sys.stderr.write(f"[verify-wheel] {exc}\n")
        return 1

    print(f"[verify-wheel] PASS: {whl_path.name} and {sdist_path.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for verifying built wheel and sdist artifacts."""
    parser = argparse.ArgumentParser(
        description="Verify wheel/sdist contents and clean-venv CLI + MCP stdio execution."
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Directory containing built .whl and .tar.gz files (default: dist)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Per-command timeout in seconds (1..30, default: 30)",
    )
    args = parser.parse_args(argv)
    if not (1 <= args.timeout <= DEFAULT_TIMEOUT_SECONDS):
        sys.stderr.write(
            f"[verify-wheel] --timeout must be between 1 and {DEFAULT_TIMEOUT_SECONDS}\n"
        )
        return 2
    return verify_dist_dir(args.dist_dir, timeout=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
