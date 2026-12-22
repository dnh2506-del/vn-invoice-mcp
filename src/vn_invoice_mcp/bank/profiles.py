"""CWD-independent YAML loader for built-in Vietnamese bank statement profiles."""

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from vn_invoice_mcp.bank.models import BankProfile
from vn_invoice_mcp.core.errors import ConfigurationError

BUILTIN_BANK_CODES: tuple[str, ...] = ("vcb", "tcb", "mb", "acb", "bidv")
BUILTIN_BANK_PROFILE_FILENAMES: tuple[str, ...] = (
    "acb.yaml",
    "bidv.yaml",
    "mb.yaml",
    "tcb.yaml",
    "vcb.yaml",
)


def iter_builtin_bank_profile_yaml_texts() -> tuple[tuple[str, str], ...]:
    """Load built-in bank profile YAML texts independently of `cwd` (wheel or editable)."""
    pkg_dir = importlib.resources.files("vn_invoice_mcp").joinpath("profiles", "bank")
    if pkg_dir.is_dir():
        packaged: list[tuple[str, str]] = []
        for entry in sorted(pkg_dir.iterdir(), key=lambda item: item.name):
            if entry.is_file() and entry.name.endswith(".yaml"):
                packaged.append((entry.name, entry.read_text(encoding="utf-8")))
        if packaged:
            return tuple(packaged)

    repo_dir = Path(__file__).resolve().parents[3] / "profiles" / "bank"
    if repo_dir.is_dir():
        return tuple(
            (yaml_path.name, yaml_path.read_text(encoding="utf-8"))
            for yaml_path in sorted(repo_dir.glob("*.yaml"))
        )
    return ()


def load_bank_profile_from_yaml(yaml_text: str, *, source_name: str = "<yaml>") -> BankProfile:
    """Parse YAML text via `yaml.safe_load` and validate into a frozen `BankProfile`."""
    try:
        raw_obj: Any = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid bank profile YAML in '{source_name}': {exc}") from exc

    if not isinstance(raw_obj, dict):
        raise ConfigurationError(
            f"Bank profile '{source_name}' must deserialize to a YAML mapping/object."
        )

    try:
        return BankProfile.model_validate(raw_obj)
    except ValidationError as exc:
        raise ConfigurationError(
            f"Bank profile schema validation failed in '{source_name}': {exc}"
        ) from exc


def load_all_builtin_bank_profiles() -> dict[str, BankProfile]:
    """Load and validate all built-in bank profiles keyed by lowercase bank code."""
    profiles: dict[str, BankProfile] = {}
    for fname, text in iter_builtin_bank_profile_yaml_texts():
        prof = load_bank_profile_from_yaml(text, source_name=f"profiles/bank/{fname}")
        profiles[prof.bank_code.strip().lower()] = prof
    return profiles


def load_bank_profile(bank_or_path: str | Path) -> BankProfile:
    """Load a `BankProfile` by built-in bank code (e.g. `'vcb'`) or YAML file path."""
    if isinstance(bank_or_path, str):
        code_key = bank_or_path.strip().lower()
        builtins = load_all_builtin_bank_profiles()
        if code_key in builtins:
            return builtins[code_key]

    resolved = Path(bank_or_path)
    try:
        content = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"Cannot read bank profile '{resolved}': {exc}") from exc
    return load_bank_profile_from_yaml(content, source_name=str(resolved))


__all__ = [
    "BUILTIN_BANK_CODES",
    "BUILTIN_BANK_PROFILE_FILENAMES",
    "iter_builtin_bank_profile_yaml_texts",
    "load_all_builtin_bank_profiles",
    "load_bank_profile",
    "load_bank_profile_from_yaml",
]
