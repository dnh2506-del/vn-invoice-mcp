"""Standard exit codes and CLI-layer exceptions for `vninv`."""

from __future__ import annotations

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2
EXIT_INPUT_ERROR = 3
EXIT_INTERNAL_ERROR = 4
EXIT_INTERRUPTED = 130


class CliUsageError(Exception):
    """Raised when CLI arguments or option values are invalid (maps to exit code 2)."""


class CliInputError(Exception):
    """Raised when input files, configs, or optional dependencies cannot be used (exit code 3)."""


__all__ = [
    "EXIT_FINDINGS",
    "EXIT_INPUT_ERROR",
    "EXIT_INTERNAL_ERROR",
    "EXIT_INTERRUPTED",
    "EXIT_OK",
    "EXIT_USAGE",
    "CliInputError",
    "CliUsageError",
]
