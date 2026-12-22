"""Windows Desktop and SendTo `.lnk` shortcut installer using Unicode env + EncodedCommand."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_USAGE
from vn_invoice_mcp.ui.job_protocol import JobProtocolError, _assert_not_reparse_or_symlink

DESKTOP_SHORTCUT_NAME = "VN Invoice MCP.lnk"
SENDTO_SHORTCUT_NAME = "VN Invoice MCP.lnk"
SHORTCUT_TIMEOUT_SECONDS = 30
_GUI_MODULE_ARGS = "-m vn_invoice_mcp gui"

_PS_CREATE_SHORTCUT_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "$ws = New-Object -ComObject WScript.Shell; "
    "$sc = $ws.CreateShortcut($env:VNINV_LNK_PATH); "
    "$sc.TargetPath = $env:VNINV_TARGET_EXE; "
    "$sc.Arguments = $env:VNINV_ARGS; "
    "$sc.WorkingDirectory = $env:VNINV_WORKDIR; "
    "$sc.Description = $env:VNINV_DESC; "
    "$sc.Save()"
)


@dataclass(frozen=True, slots=True)
class ShortcutSpec:
    """Validated parameters for creating a single Windows `.lnk` shortcut."""

    lnk_path: Path
    target_exe: Path
    arguments: str
    working_dir: Path
    description: str


@dataclass(frozen=True, slots=True)
class ShortcutInstallResult:
    """Outcome of installing Desktop and/or SendTo `.lnk` shortcuts."""

    installed_paths: tuple[Path, ...]
    target_exe: Path
    arguments: str


@dataclass(frozen=True, slots=True)
class ShortcutStatus:
    """Current presence status of Desktop and SendTo `.lnk` shortcuts."""

    desktop_path: Path
    desktop_exists: bool
    sendto_path: Path
    sendto_exists: bool


@dataclass(frozen=True, slots=True)
class ShortcutUninstallResult:
    """Outcome of removing Desktop and/or SendTo `.lnk` shortcuts."""

    removed_paths: tuple[Path, ...]


class ShortcutBackend(Protocol):
    """Thin platform backend interface for writing `.lnk` files."""

    def create_shortcut(self, spec: ShortcutSpec) -> None: ...


RunnerFn = Callable[..., object]


def resolve_gui_executable(python_exe: Path | None = None) -> tuple[Path, str]:
    """Prefer sibling `pythonw.exe` to avoid flashing a CMD window; fallback to `sys.executable`."""
    base_exe = python_exe if python_exe is not None else Path(sys.executable)
    pythonw = base_exe.with_name("pythonw.exe")
    if pythonw.is_file():
        return pythonw, _GUI_MODULE_ARGS
    return base_exe, _GUI_MODULE_ARGS


def encode_powershell_command(script: str) -> str:
    """Encode a PowerShell script as UTF-16LE Base64 for `-EncodedCommand`."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def build_shortcut_spec(
    lnk_path: Path,
    *,
    python_exe: Path | None = None,
    working_dir: Path | None = None,
    description: str = "Mo VN Invoice MCP (Offline)",
) -> ShortcutSpec:
    """Build a pure `ShortcutSpec` for the given `.lnk` destination."""
    target_exe, arguments = resolve_gui_executable(python_exe)
    work_dir = working_dir if working_dir is not None else target_exe.parent
    return ShortcutSpec(
        lnk_path=lnk_path,
        target_exe=target_exe,
        arguments=arguments,
        working_dir=work_dir,
        description=description,
    )


def build_shortcut_env(
    spec: ShortcutSpec,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build process env passing all dynamic Unicode paths via `VNINV_*` variables."""
    env = dict(base_env if base_env is not None else os.environ)
    env["VNINV_LNK_PATH"] = str(spec.lnk_path)
    env["VNINV_TARGET_EXE"] = str(spec.target_exe)
    env["VNINV_ARGS"] = spec.arguments
    env["VNINV_WORKDIR"] = str(spec.working_dir)
    env["VNINV_DESC"] = spec.description
    return env


class PowerShellShortcutBackend:
    """Create `.lnk` files via static PowerShell `-EncodedCommand` reading Unicode env vars."""

    def __init__(self, *, runner: RunnerFn | None = None) -> None:
        self._runner: RunnerFn = runner if runner is not None else subprocess.run

    def create_shortcut(self, spec: ShortcutSpec) -> None:
        """Execute static PowerShell script with `-EncodedCommand` and `VNINV_*` env."""
        encoded = encode_powershell_command(_PS_CREATE_SHORTCUT_SCRIPT)
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            encoded,
        ]
        try:
            self._runner(
                cmd,
                env=build_shortcut_env(spec),
                timeout=SHORTCUT_TIMEOUT_SECONDS,
                check=True,
                capture_output=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                f"Không thể tạo shortcut Windows ({type(exc).__name__}).",
            ) from exc


def _default_shortcut_backend() -> ShortcutBackend:
    if sys.platform != "win32":
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Tạo shortcut .lnk chỉ hỗ trợ trên Windows.",
        )
    return PowerShellShortcutBackend()


def _resolve_target_dirs(
    *,
    desktop_dir: Path | None,
    sendto_dir: Path | None,
) -> tuple[Path, Path]:
    resolved_desktop = desktop_dir if desktop_dir is not None else Path.home() / "Desktop"

    if sendto_dir is not None:
        resolved_sendto = sendto_dir
    else:
        appdata = os.environ.get("APPDATA", "").strip()
        if not appdata:
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                "Không tìm thấy biến môi trường APPDATA để xác định thư mục SendTo.",
            )
        resolved_sendto = Path(appdata) / "Microsoft" / "Windows" / "SendTo"
    return resolved_desktop, resolved_sendto


def install_desktop_shortcuts(
    *,
    sendto_only: bool = False,
    desktop_only: bool = False,
    desktop_dir: Path | None = None,
    sendto_dir: Path | None = None,
    python_exe: Path | None = None,
    working_dir: Path | None = None,
    backend: ShortcutBackend | None = None,
) -> ShortcutInstallResult:
    """Install Desktop and/or SendTo `.lnk` shortcuts (never `.cmd`/`.bat`)."""
    if sendto_only and desktop_only:
        raise JobProtocolError(
            EXIT_USAGE,
            "Không thể bật đồng thời --sendto-only và --desktop-only.",
        )

    resolved_desktop, resolved_sendto = _resolve_target_dirs(
        desktop_dir=desktop_dir,
        sendto_dir=sendto_dir,
    )
    targets: list[Path] = []
    if not sendto_only:
        targets.append(resolved_desktop / DESKTOP_SHORTCUT_NAME)
    if not desktop_only:
        targets.append(resolved_sendto / SENDTO_SHORTCUT_NAME)

    active_backend = backend if backend is not None else _default_shortcut_backend()
    installed: list[Path] = []
    chosen_exe, chosen_args = resolve_gui_executable(python_exe)
    for lnk_path in targets:
        _assert_not_reparse_or_symlink(lnk_path, check_parent=True)
        lnk_path.parent.mkdir(parents=True, exist_ok=True)
        spec = build_shortcut_spec(
            lnk_path,
            python_exe=python_exe,
            working_dir=working_dir,
        )
        active_backend.create_shortcut(spec)
        installed.append(lnk_path)

    return ShortcutInstallResult(
        installed_paths=tuple(installed),
        target_exe=chosen_exe,
        arguments=chosen_args,
    )


def desktop_shortcuts_status(
    *,
    desktop_dir: Path | None = None,
    sendto_dir: Path | None = None,
) -> ShortcutStatus:
    """Check whether Desktop and SendTo `.lnk` shortcuts are currently present."""
    resolved_desktop, resolved_sendto = _resolve_target_dirs(
        desktop_dir=desktop_dir,
        sendto_dir=sendto_dir,
    )
    desktop_lnk = resolved_desktop / DESKTOP_SHORTCUT_NAME
    sendto_lnk = resolved_sendto / SENDTO_SHORTCUT_NAME
    return ShortcutStatus(
        desktop_path=desktop_lnk,
        desktop_exists=desktop_lnk.is_file(),
        sendto_path=sendto_lnk,
        sendto_exists=sendto_lnk.is_file(),
    )


def uninstall_desktop_shortcuts(
    *,
    desktop_dir: Path | None = None,
    sendto_dir: Path | None = None,
) -> ShortcutUninstallResult:
    """Remove Desktop and SendTo `.lnk` shortcuts safely (rejecting symlinks/reparse points)."""
    resolved_desktop, resolved_sendto = _resolve_target_dirs(
        desktop_dir=desktop_dir,
        sendto_dir=sendto_dir,
    )
    removed: list[Path] = []
    for lnk_path in (
        resolved_desktop / DESKTOP_SHORTCUT_NAME,
        resolved_sendto / SENDTO_SHORTCUT_NAME,
    ):
        _assert_not_reparse_or_symlink(lnk_path, check_parent=True)
        if lnk_path.is_file():
            lnk_path.unlink()
            removed.append(lnk_path)
    return ShortcutUninstallResult(removed_paths=tuple(removed))


__all__ = [
    "DESKTOP_SHORTCUT_NAME",
    "SENDTO_SHORTCUT_NAME",
    "SHORTCUT_TIMEOUT_SECONDS",
    "PowerShellShortcutBackend",
    "ShortcutBackend",
    "ShortcutInstallResult",
    "ShortcutSpec",
    "ShortcutStatus",
    "ShortcutUninstallResult",
    "build_shortcut_env",
    "build_shortcut_spec",
    "desktop_shortcuts_status",
    "encode_powershell_command",
    "install_desktop_shortcuts",
    "resolve_gui_executable",
    "uninstall_desktop_shortcuts",
]
