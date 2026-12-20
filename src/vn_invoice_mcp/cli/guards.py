"""Centralized `@guarded` decorator enforcing consistent exit codes across all CLI commands."""

from __future__ import annotations

import functools
import json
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


__all__ = ["guarded"]
