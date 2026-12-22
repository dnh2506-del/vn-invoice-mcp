"""Unit tests for Windows `.lnk` shortcuts, CLI `desktop`, and `pythonw.exe` console-less mode."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli import gui_cmd
from vn_invoice_mcp.cli.app import app, main
from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.output import emit_error, emit_json
from vn_invoice_mcp.ui import desktop_shortcut
from vn_invoice_mcp.ui.desktop_shortcut import (
    DESKTOP_SHORTCUT_NAME,
    SENDTO_SHORTCUT_NAME,
    SHORTCUT_TIMEOUT_SECONDS,
    PowerShellShortcutBackend,
    ShortcutSpec,
    _default_shortcut_backend,
    _resolve_target_dirs,
    build_shortcut_env,
    build_shortcut_spec,
    desktop_shortcuts_status,
    encode_powershell_command,
    install_desktop_shortcuts,
    resolve_gui_executable,
    uninstall_desktop_shortcuts,
)
from vn_invoice_mcp.ui.job_protocol import JOB_SCHEMA_VERSION, JobProtocolError


class _RecordingBackend:
    def __init__(self) -> None:
        self.specs: list[ShortcutSpec] = []

    def create_shortcut(self, spec: ShortcutSpec) -> None:
        spec.lnk_path.write_bytes(b"LNK")
        self.specs.append(spec)


@pytest.mark.unit
def test_resolve_gui_executable_and_encoding_and_env(tmp_path: Path) -> None:
    """Prefer `pythonw.exe`, fallback to `python.exe`, and encode Unicode paths in env only."""
    bin_dir = tmp_path / "Scripts"
    bin_dir.mkdir()
    py_exe = bin_dir / "python.exe"
    py_exe.write_bytes(b"")

    exe_fallback, args_fallback = resolve_gui_executable(py_exe)
    assert exe_fallback == py_exe
    assert args_fallback == "-m vn_invoice_mcp gui"

    pyw_exe = bin_dir / "pythonw.exe"
    pyw_exe.write_bytes(b"")
    exe_gui, args_gui = resolve_gui_executable(py_exe)
    assert exe_gui == pyw_exe
    assert args_gui == "-m vn_invoice_mcp gui"

    vn_dir = tmp_path / "Hóa đơn tháng 12"
    vn_dir.mkdir()
    lnk_path = vn_dir / SENDTO_SHORTCUT_NAME
    spec = build_shortcut_spec(lnk_path, python_exe=py_exe, working_dir=vn_dir)
    env = build_shortcut_env(spec, base_env={"EXISTING": "1"})
    assert env["EXISTING"] == "1"
    assert env["VNINV_LNK_PATH"] == str(lnk_path)
    assert env["VNINV_TARGET_EXE"] == str(pyw_exe)
    assert env["VNINV_ARGS"] == "-m vn_invoice_mcp gui"
    assert env["VNINV_WORKDIR"] == str(vn_dir)

    encoded = encode_powershell_command("$x = $env:VNINV_LNK_PATH")
    decoded = base64.b64decode(encoded).decode("utf-16-le")
    assert decoded == "$x = $env:VNINV_LNK_PATH"


@pytest.mark.unit
def test_powershell_backend_and_platform_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify static `-EncodedCommand` args, `timeout=30`, env, and non-Windows refusal."""
    recorded: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_runner(cmd: list[str], **kwargs: Any) -> object:
        recorded.append((cmd, kwargs))
        return object()

    spec = build_shortcut_spec(
        tmp_path / "VN Invoice MCP.lnk",
        working_dir=tmp_path,
    )
    backend = PowerShellShortcutBackend(runner=_fake_runner)
    backend.create_shortcut(spec)
    assert len(recorded) == 1
    cmd, kwargs = recorded[0]
    assert cmd[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
    script = base64.b64decode(cmd[4]).decode("utf-16-le")
    assert "$env:VNINV_LNK_PATH" in script
    assert str(tmp_path) not in script
    assert kwargs["timeout"] == SHORTCUT_TIMEOUT_SECONDS
    assert kwargs["check"] is True
    assert kwargs["env"]["VNINV_LNK_PATH"] == str(spec.lnk_path)

    def _fail_runner(_cmd: list[str], **_kwargs: Any) -> object:
        raise subprocess.CalledProcessError(1, "powershell.exe")

    with pytest.raises(JobProtocolError) as exc_fail:
        PowerShellShortcutBackend(runner=_fail_runner).create_shortcut(spec)
    assert exc_fail.value.exit_code == EXIT_INPUT_ERROR

    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(JobProtocolError) as exc_linux:
        _default_shortcut_backend()
    assert exc_linux.value.exit_code == EXIT_INPUT_ERROR

    monkeypatch.setattr(sys, "platform", "win32")
    assert isinstance(_default_shortcut_backend(), PowerShellShortcutBackend)

    monkeypatch.delenv("APPDATA", raising=False)
    with pytest.raises(JobProtocolError) as exc_no_appdata:
        _resolve_target_dirs(desktop_dir=None, sendto_dir=None)
    assert exc_no_appdata.value.exit_code == EXIT_INPUT_ERROR

    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    desk, sendto = _resolve_target_dirs(desktop_dir=None, sendto_dir=None)
    assert desk == Path.home() / "Desktop"
    assert sendto == tmp_path / "AppData" / "Microsoft" / "Windows" / "SendTo"


@pytest.mark.unit
def test_install_status_uninstall_shortcuts_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Install/status/uninstall `.lnk` (never `.cmd`/`.bat`) and test CLI subcommands."""
    desk = tmp_path / "Desktop"
    sendto = tmp_path / "SendTo"
    backend = _RecordingBackend()

    with pytest.raises(JobProtocolError) as exc_conflict:
        install_desktop_shortcuts(
            sendto_only=True,
            desktop_only=True,
            desktop_dir=desk,
            sendto_dir=sendto,
            backend=backend,
        )
    assert exc_conflict.value.exit_code == EXIT_USAGE

    res = install_desktop_shortcuts(
        desktop_dir=desk,
        sendto_dir=sendto,
        backend=backend,
    )
    assert len(res.installed_paths) == 2
    assert all(p.suffix == ".lnk" for p in res.installed_paths)
    assert list(sendto.glob("*.cmd")) == []
    assert list(sendto.glob("*.bat")) == []

    status = desktop_shortcuts_status(desktop_dir=desk, sendto_dir=sendto)
    assert status.desktop_exists is True
    assert status.sendto_exists is True

    # Symlink target rejected cleanly on install & uninstall.
    target_lnk = desk / DESKTOP_SHORTCUT_NAME
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == target_lnk)
    with pytest.raises(JobProtocolError):
        install_desktop_shortcuts(desktop_dir=desk, sendto_dir=sendto, backend=backend)
    with pytest.raises(JobProtocolError):
        uninstall_desktop_shortcuts(desktop_dir=desk, sendto_dir=sendto)
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)

    removed = uninstall_desktop_shortcuts(desktop_dir=desk, sendto_dir=sendto)
    assert len(removed.removed_paths) == 2
    assert desktop_shortcuts_status(desktop_dir=desk, sendto_dir=sendto).desktop_exists is False

    # CLI tests using monkeypatched shortcut functions.
    runner = CliRunner()
    assert runner.invoke(app, ["desktop"]).exit_code == EXIT_OK
    assert runner.invoke(app, ["desktop", "--help"]).exit_code == EXIT_OK

    monkeypatch.setattr(
        desktop_shortcut,
        "install_desktop_shortcuts",
        lambda **_kw: res,
    )
    assert runner.invoke(app, ["desktop", "install"]).exit_code == EXIT_OK

    monkeypatch.setattr(
        desktop_shortcut,
        "install_desktop_shortcuts",
        lambda **_kw: (_ for _ in ()).throw(JobProtocolError(EXIT_USAGE, "bad flag")),
    )
    assert (
        runner.invoke(app, ["desktop", "install", "--sendto-only", "--desktop-only"]).exit_code
        == EXIT_USAGE
    )

    assert (
        runner.invoke(
            app,
            ["desktop", "status", "--desktop-dir", str(desk), "--sendto-dir", str(sendto)],
        ).exit_code
        == EXIT_OK
    )
    assert (
        runner.invoke(
            app,
            ["desktop", "uninstall", "--desktop-dir", str(desk), "--sendto-dir", str(sendto)],
        ).exit_code
        == EXIT_OK
    )

    desk.mkdir(parents=True, exist_ok=True)
    (desk / DESKTOP_SHORTCUT_NAME).write_bytes(b"LNK")
    assert (
        runner.invoke(
            app,
            ["desktop", "uninstall", "--desktop-dir", str(desk), "--sendto-dir", str(sendto)],
        ).exit_code
        == EXIT_OK
    )

    monkeypatch.setattr(
        desktop_shortcut,
        "desktop_shortcuts_status",
        lambda **_kw: (_ for _ in ()).throw(JobProtocolError(EXIT_INPUT_ERROR, "no appdata")),
    )
    assert runner.invoke(app, ["desktop", "status"]).exit_code == EXIT_INPUT_ERROR

    monkeypatch.setattr(
        desktop_shortcut,
        "uninstall_desktop_shortcuts",
        lambda **_kw: (_ for _ in ()).throw(JobProtocolError(EXIT_INPUT_ERROR, "symlink")),
    )
    assert runner.invoke(app, ["desktop", "uninstall"]).exit_code == EXIT_INPUT_ERROR


@pytest.mark.unit
def test_pythonw_none_stdout_stderr_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`vninv gui` (both interactive & `--job-file`) and emitters survive `stdout/stderr=None`."""
    job_file = tmp_path / "job_request.json"
    out_dir = tmp_path / "shadow_out"
    job_file.write_text(
        json.dumps(
            {
                "schema_version": JOB_SCHEMA_VERSION,
                "action": "shadow",
                "out_dir": str(out_dir),
                "shadow_rows": 6,
                "shadow_seed": 11,
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    emit_json({"ok": True})
    emit_error("no console")

    rc_job = main(["gui", "--job-file", str(job_file)])
    assert rc_job == EXIT_OK
    assert (tmp_path / "job_result.json").is_file()

    monkeypatch.setattr(gui_cmd, "_launch_gui", lambda _paths: EXIT_OK)
    rc_gui = main(["gui"])
    assert rc_gui == EXIT_OK
