"""Immutable MCP server configuration and fail-closed root validation."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from vn_invoice_mcp.core.errors import ConfigurationError

RedactMode = Literal["strict", "partial", "off"]
VALID_REDACT_MODES: frozenset[str] = frozenset({"strict", "partial", "off"})

DEFAULT_MAX_RESPONSE_BYTES = 200_000
DEFAULT_TOOL_TIMEOUT_SECONDS = 60
DEFAULT_MAX_ROWS_PER_PAGE = 50
DEFAULT_MAX_TEXT_FIELD_CHARS = 200
DEFAULT_MAX_RUNS_IN_MEMORY = 16
DEFAULT_MAX_RUN_ITEMS = 5_000
DEFAULT_MAX_FILE_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_CONCURRENT_TOOLS = 2

DEFAULT_WINDOWS_SYSTEM_DIRS: tuple[Path, ...] = (
    Path(r"C:\Windows"),
    Path(r"C:\Program Files"),
    Path(r"C:\Program Files (x86)"),
    Path(r"C:\ProgramData"),
)
DEFAULT_POSIX_SYSTEM_DIRS: tuple[Path, ...] = (
    Path("/etc"),
    Path("/usr"),
    Path("/bin"),
    Path("/var"),
    Path("/proc"),
    Path("/sys"),
)
IMPLICIT_CWD_FORBIDDEN_COMPONENTS: frozenset[str] = frozenset(
    {"appdata", ".ssh", ".aws", ".gnupg", ".config", ".kube", ".docker"}
)


def default_system_dirs() -> tuple[Path, ...]:
    """Return platform-appropriate system directory denylist."""
    if os.name == "nt":
        return DEFAULT_WINDOWS_SYSTEM_DIRS
    return DEFAULT_POSIX_SYSTEM_DIRS


def _is_relative_to_safe(candidate: Path, base: Path) -> bool:
    """Return True if `candidate` is equal to or under `base`, handling cross-drive paths."""
    try:
        return candidate.is_relative_to(base)
    except ValueError:
        return False


def _is_filesystem_root(path: Path) -> bool:
    """Return True if `path` is a drive/filesystem root (`C:\\`, `D:\\`, `/`)."""
    return path.parent == path


def _require_positive_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigurationError(f"{name} must be a positive integer (got {value!r}).")


def _resolve_reference_dir(path: Path) -> Path:
    try:
        return path.resolve(strict=False)
    except OSError:
        return path


def validate_root(
    path: Path,
    *,
    home: Path,
    system_dirs: tuple[Path, ...],
    is_implicit_cwd: bool,
) -> Path:
    """Validate and resolve a single sandbox root fail-closed.

    Rejects:
    - non-existent or non-directory paths;
    - filesystem roots (`C:\\`, `D:\\`, `/`);
    - the user's home directory or any ancestor of `home` (`root == home or home under root`),
      while allowing subdirectories of `home` (such as pytest `tmp_path`);
    - any system directory or descendant of a system directory;
    - when `is_implicit_cwd=True`, any path containing sensitive profile directories
      (`AppData`, `.ssh`, `.aws`, `.gnupg`, `.config`, `.kube`, `.docker`).
    """
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ConfigurationError(
            "Sandbox root does not exist or cannot be resolved. "
            "Pass --roots pointing to a valid data directory."
        ) from exc

    if not resolved.is_dir():
        raise ConfigurationError(
            "Sandbox root must be an existing directory. "
            "Pass --roots pointing to a valid data directory."
        )

    if _is_filesystem_root(resolved):
        raise ConfigurationError(
            "Filesystem root is not allowed as an MCP sandbox root. "
            "Pass --roots pointing to a dedicated data directory."
        )

    home_resolved = _resolve_reference_dir(home)
    if resolved == home_resolved or _is_relative_to_safe(home_resolved, resolved):
        raise ConfigurationError(
            "Home directory (or its ancestor) is not allowed as an MCP sandbox root. "
            "Pass --roots pointing to a dedicated data directory."
        )

    for sys_dir in system_dirs:
        sys_resolved = _resolve_reference_dir(sys_dir)
        if resolved == sys_resolved or _is_relative_to_safe(resolved, sys_resolved):
            raise ConfigurationError(
                "System directory (or its descendant) is not allowed as an MCP sandbox root. "
                "Pass --roots pointing to a dedicated data directory."
            )

    if is_implicit_cwd and any(
        part.casefold() in IMPLICIT_CWD_FORBIDDEN_COMPONENTS for part in resolved.parts
    ):
        raise ConfigurationError(
            "Implicit current working directory contains a sensitive profile/config folder. "
            "Pass --roots pointing explicitly to a dedicated data directory."
        )

    return resolved


def _normalize_roots(
    raw_roots: Sequence[Path],
    *,
    home: Path,
    system_dirs: tuple[Path, ...],
) -> tuple[Path, ...]:
    is_implicit = len(raw_roots) == 0
    candidates: tuple[Path, ...] = (Path.cwd(),) if is_implicit else tuple(raw_roots)
    validated: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = validate_root(
            candidate,
            home=home,
            system_dirs=system_dirs,
            is_implicit_cwd=is_implicit,
        )
        if resolved not in seen:
            seen.add(resolved)
            validated.append(resolved)
    return tuple(validated)


@dataclass(frozen=True)
class McpServerConfig:
    """Immutable configuration governing sandbox, redaction, budgets, and runtime guards."""

    roots: tuple[Path, ...] = ()
    shadow_only: bool = False
    redact_mode: RedactMode = "strict"
    read_only: bool = False
    allow_data_leaves_machine: bool = False
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    tool_timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS
    max_rows_per_page: int = DEFAULT_MAX_ROWS_PER_PAGE
    max_text_field_chars: int = DEFAULT_MAX_TEXT_FIELD_CHARS
    max_runs_in_memory: int = DEFAULT_MAX_RUNS_IN_MEMORY
    max_run_items: int = DEFAULT_MAX_RUN_ITEMS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_concurrent_tools: int = DEFAULT_MAX_CONCURRENT_TOOLS

    def __post_init__(self) -> None:
        if self.redact_mode not in VALID_REDACT_MODES:
            raise ConfigurationError(
                f"Invalid redact_mode {self.redact_mode!r}; expected 'strict', 'partial', or 'off'."
            )
        _require_positive_int("max_response_bytes", self.max_response_bytes)
        _require_positive_int("tool_timeout_seconds", self.tool_timeout_seconds)
        _require_positive_int("max_rows_per_page", self.max_rows_per_page)
        _require_positive_int("max_text_field_chars", self.max_text_field_chars)
        _require_positive_int("max_runs_in_memory", self.max_runs_in_memory)
        _require_positive_int("max_run_items", self.max_run_items)
        _require_positive_int("max_file_bytes", self.max_file_bytes)
        _require_positive_int("max_concurrent_tools", self.max_concurrent_tools)

        validated = _normalize_roots(
            self.roots,
            home=Path.home(),
            system_dirs=default_system_dirs(),
        )
        object.__setattr__(self, "roots", validated)

    @classmethod
    def from_options(
        cls,
        *,
        roots: Sequence[Path] = (),
        home: Path | None = None,
        system_dirs: tuple[Path, ...] | None = None,
        shadow_only: bool = False,
        redact_mode: RedactMode = "strict",
        read_only: bool = False,
        allow_data_leaves_machine: bool = False,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        tool_timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS,
        max_rows_per_page: int = DEFAULT_MAX_ROWS_PER_PAGE,
        max_text_field_chars: int = DEFAULT_MAX_TEXT_FIELD_CHARS,
        max_runs_in_memory: int = DEFAULT_MAX_RUNS_IN_MEMORY,
        max_run_items: int = DEFAULT_MAX_RUN_ITEMS,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_concurrent_tools: int = DEFAULT_MAX_CONCURRENT_TOOLS,
    ) -> McpServerConfig:
        """Build a validated config with injectable `home` and `system_dirs` for tests."""
        effective_home = Path.home() if home is None else home
        effective_sys = default_system_dirs() if system_dirs is None else system_dirs
        validated_roots = _normalize_roots(roots, home=effective_home, system_dirs=effective_sys)
        instance = object.__new__(cls)
        object.__setattr__(instance, "roots", validated_roots)
        object.__setattr__(instance, "shadow_only", shadow_only)
        object.__setattr__(instance, "redact_mode", redact_mode)
        object.__setattr__(instance, "read_only", read_only)
        object.__setattr__(instance, "allow_data_leaves_machine", allow_data_leaves_machine)
        object.__setattr__(instance, "max_response_bytes", max_response_bytes)
        object.__setattr__(instance, "tool_timeout_seconds", tool_timeout_seconds)
        object.__setattr__(instance, "max_rows_per_page", max_rows_per_page)
        object.__setattr__(instance, "max_text_field_chars", max_text_field_chars)
        object.__setattr__(instance, "max_runs_in_memory", max_runs_in_memory)
        object.__setattr__(instance, "max_run_items", max_run_items)
        object.__setattr__(instance, "max_file_bytes", max_file_bytes)
        object.__setattr__(instance, "max_concurrent_tools", max_concurrent_tools)

        if redact_mode not in VALID_REDACT_MODES:
            raise ConfigurationError(
                f"Invalid redact_mode {redact_mode!r}; expected 'strict', 'partial', or 'off'."
            )
        _require_positive_int("max_response_bytes", max_response_bytes)
        _require_positive_int("tool_timeout_seconds", tool_timeout_seconds)
        _require_positive_int("max_rows_per_page", max_rows_per_page)
        _require_positive_int("max_text_field_chars", max_text_field_chars)
        _require_positive_int("max_runs_in_memory", max_runs_in_memory)
        _require_positive_int("max_run_items", max_run_items)
        _require_positive_int("max_file_bytes", max_file_bytes)
        _require_positive_int("max_concurrent_tools", max_concurrent_tools)
        return instance
