"""Centralized `@guarded` decorator enforcing consistent exit codes across all CLI commands."""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from collections.abc import Callable
from typing import ParamSpec, TypeVar

import click
import typer
import yaml

from vn_invoice_mcp.cli.exit_codes import (
    EXIT_INPUT_ERROR,
    EXIT_INTERNAL_ERROR,
    EXIT_INTERRUPTED,
    EXIT_USAGE,
    CliInputError,
    CliUsageError,
)
from vn_invoice_mcp.cli.messages import Lang, msg
from vn_invoice_mcp.cli.output import emit_error
from vn_invoice_mcp.core.errors import ConfigurationError

_P = ParamSpec("_P")
_R = TypeVar("_R")

# Context-gated bank account number (STK) PII rule (8-19 digits beside bank keyword).
# Supports spaces, dots, and hyphens between digit groups; exempts synthetic 99... and 0000...
BANK_ACCOUNT_CONTEXT_RE = re.compile(
    r"(?i)\b(?:stknhang|stk|so[\s_]+tai[\s_]+khoan|số[\s_]+tài[\s_]+khoản|"
    r"account[\s_]+no|account[\s_]+number|bank[\s_]+account|iban)\b"
    r"[ \t\"'`:=\\\-><\/#|,;]{1,8}"
    r"(?:[A-Za-z]{2}\d{2}[ \t.\-]?)?"
    r"(\d(?:[ \t.\-]?\d){7,18})(?!\d)"
)
_STK_SEP_RE = re.compile(r"[ \t.\-]+")

# Context-gated 10-digit BHXH ID PII rule — kept in exact parity with check_sensitive_data.py.
BHXH_CONTEXT_RE = re.compile(
    r"(?i)\b(?:ma[\s_]*so[\s_]*bhxh|ma[\s_]*bhxh|so[\s_]*so[\s_]*bhxh|"
    r"so[\s_]*bhxh|bhxh[\s_]*(?:id|no|number|code)|"
    r"social[\s_]+insurance[\s_]+(?:no|id|number))\b"
    r"[ \t\"'`:=\\\-><\/#|,;]{1,8}"
    r"(\d(?:[ \t.\-]{0,2}\d){9})(?!\d)"
)


def _fold_vi_ascii(text: str) -> str:
    """Fold Vietnamese diacritics to ASCII (stdlib-only) for context-gated PII scanning."""
    nfc = unicodedata.normalize("NFC", text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", nfc)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def is_exempt_synthetic_bhxh_id(digits: str) -> bool:
    """Return True if normalized BHXH ID digits carry synthetic `99...` or `0000...` prefix."""
    return digits.startswith("99") or digits.startswith("0000")


def has_real_bhxh_id_pii(text: str) -> bool:
    """Return True if `text` contains a context-gated non-synthetic 10-digit BHXH ID."""
    folded = _fold_vi_ascii(text)
    for match in BHXH_CONTEXT_RE.finditer(folded):
        digits = _STK_SEP_RE.sub("", match.group(1))
        if len(digits) == 10 and digits.isdigit() and not is_exempt_synthetic_bhxh_id(digits):
            return True
    return False


def is_exempt_synthetic_bank_account(digits: str) -> bool:
    """Return True if normalized bank account digits carry synthetic `99...` or `0000...` prefix."""
    return digits.startswith("99") or digits.startswith("0000")


def has_real_bank_account_pii(text: str) -> bool:
    """Return True if `text` contains a context-gated non-synthetic 8-19 digit bank account."""
    nfc = unicodedata.normalize("NFC", text)
    for match in BANK_ACCOUNT_CONTEXT_RE.finditer(nfc):
        digits = _STK_SEP_RE.sub("", match.group(1))
        if (
            8 <= len(digits) <= 19
            and digits.isdigit()
            and not is_exempt_synthetic_bank_account(digits)
        ):
            return True
    return False


def _extract_lang(kwargs: dict[str, object]) -> Lang:
    raw = kwargs.get("lang")
    if isinstance(raw, str) and raw.strip().lower() == "en":
        return "en"
    return "vi"


def guarded(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Wrap a Typer command with ordered exception-to-exit-code translation."""

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        lang = _extract_lang(kwargs)
        try:
            return fn(*args, **kwargs)
        except KeyboardInterrupt as exc:
            raise typer.Exit(EXIT_INTERRUPTED) from exc
        except (
            typer.Exit,
            click.exceptions.Exit,
            click.ClickException,
            typer.Abort,
            click.exceptions.Abort,
        ):
            raise
        except CliUsageError as exc:
            emit_error(str(exc))
            raise typer.Exit(EXIT_USAGE) from exc
        except PermissionError as exc:
            emit_error(msg("err_permission_windows", lang, detail=type(exc).__name__))
            raise typer.Exit(EXIT_INPUT_ERROR) from exc
        except (CliInputError, ConfigurationError) as exc:
            emit_error(str(exc))
            raise typer.Exit(EXIT_INPUT_ERROR) from exc
        except (OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
            emit_error(msg("err_input", lang, detail=type(exc).__name__))
            raise typer.Exit(EXIT_INPUT_ERROR) from exc
        except Exception as exc:
            emit_error(msg("err_internal", lang, detail=type(exc).__name__))
            raise typer.Exit(EXIT_INTERNAL_ERROR) from exc

    return wrapper


__all__ = [
    "BANK_ACCOUNT_CONTEXT_RE",
    "BHXH_CONTEXT_RE",
    "guarded",
    "has_real_bank_account_pii",
    "has_real_bhxh_id_pii",
    "is_exempt_synthetic_bank_account",
    "is_exempt_synthetic_bhxh_id",
]
