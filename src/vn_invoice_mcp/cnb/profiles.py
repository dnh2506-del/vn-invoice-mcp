"""CWD-independent YAML loader for built-in C&B / BHXH spreadsheet profiles."""

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from vn_invoice_mcp.cnb.models import CnBProfile
from vn_invoice_mcp.core.errors import ConfigurationError

BUILTIN_CNB_ROLES: tuple[str, ...] = (
    "payroll_sheet",
    "c12_ts_summary",
    "d02_lt_roster",
    "batch_payroll",
)
BUILTIN_CNB_PROFILE_FILENAMES: tuple[str, ...] = (
    "batch_payroll.yaml",
    "c12_ts_summary.yaml",
    "d02_lt_roster.yaml",
    "payroll_sheet.yaml",
)


def iter_builtin_cnb_profile_yaml_texts() -> tuple[tuple[str, str], ...]:
    """Load built-in C&B profile YAML texts independently of `cwd` (wheel or editable)."""
    pkg_dir = importlib.resources.files("vn_invoice_mcp").joinpath("profiles", "cnb")
    if pkg_dir.is_dir():
        packaged: list[tuple[str, str]] = []
        for entry in sorted(pkg_dir.iterdir(), key=lambda item: item.name):
            if entry.is_file() and entry.name.endswith(".yaml"):
                packaged.append((entry.name, entry.read_text(encoding="utf-8")))
        if packaged:
            return tuple(packaged)

    repo_dir = Path(__file__).resolve().parents[3] / "profiles" / "cnb"
    if repo_dir.is_dir():
        return tuple(
            (yaml_path.name, yaml_path.read_text(encoding="utf-8"))
            for yaml_path in sorted(repo_dir.glob("*.yaml"))
        )
    return ()


def load_cnb_profile_from_yaml(yaml_text: str, *, source_name: str = "<yaml>") -> CnBProfile:
    """Parse YAML text via ``yaml.safe_load`` and validate into a frozen ``CnBProfile``."""
    try:
        raw_obj: Any = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid C&B profile YAML in '{source_name}': {exc}") from exc

    if not isinstance(raw_obj, dict):
        raise ConfigurationError(
            f"C&B profile '{source_name}' must deserialize to a YAML mapping/object."
        )

    try:
        return CnBProfile.model_validate(raw_obj)
    except ValidationError as exc:
        raise ConfigurationError(
            f"C&B profile schema validation failed in '{source_name}': {exc}"
        ) from exc


def load_all_builtin_cnb_profiles() -> dict[str, CnBProfile]:
    """Load and validate all built-in C&B profiles keyed by role string."""
    profiles: dict[str, CnBProfile] = {}
    for fname, text in iter_builtin_cnb_profile_yaml_texts():
        prof = load_cnb_profile_from_yaml(text, source_name=f"profiles/cnb/{fname}")
        profiles[prof.role.value] = prof
    return profiles


def load_cnb_profile(role_or_path: str | Path) -> CnBProfile:
    """Load a ``CnBProfile`` by built-in role name or explicit YAML file path."""
    if isinstance(role_or_path, str):
        role_key = role_or_path.strip().lower()
        builtins = load_all_builtin_cnb_profiles()
        if role_key in builtins:
            return builtins[role_key]

    resolved = Path(role_or_path)
    try:
        content = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"Cannot read C&B profile '{resolved}': {exc}") from exc
    return load_cnb_profile_from_yaml(content, source_name=str(resolved))


__all__ = [
    "BUILTIN_CNB_PROFILE_FILENAMES",
    "BUILTIN_CNB_ROLES",
    "iter_builtin_cnb_profile_yaml_texts",
    "load_all_builtin_cnb_profiles",
    "load_cnb_profile",
    "load_cnb_profile_from_yaml",
]
