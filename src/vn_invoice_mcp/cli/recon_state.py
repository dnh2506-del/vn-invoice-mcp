"""Deterministic, fail-closed round-trip serialization for `recon_state.json`."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from vn_invoice_mcp.cli.exit_codes import CliInputError
from vn_invoice_mcp.cli.messages import Lang, msg
from vn_invoice_mcp.cli.output import redact_path_display
from vn_invoice_mcp.models.recon import ReconResult
from vn_invoice_mcp.recon.row_ids import compute_result_input_hash

RECON_STATE_SCHEMA_VERSION = "vninv-recon-state-v1"
RECON_STATE_FILENAME = "recon_state.json"


@dataclass(frozen=True, slots=True)
class ReconStatePayload:
    """Validated `recon_state.json` envelope bound to `state_token`."""

    state_token: str
    recon_result: ReconResult


def serialize_recon_state(result: ReconResult) -> str:
    """Serialize `ReconResult` deterministically without timestamps (zero `float`)."""
    state_token = compute_result_input_hash(result)
    payload: dict[str, Any] = {
        "schema_version": RECON_STATE_SCHEMA_VERSION,
        "state_token": state_token,
        "recon_result": result.model_dump(mode="json"),
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def deserialize_recon_state(json_text: str, *, lang: Lang = "vi") -> ReconStatePayload:
    """Fail-closed parser for `recon_state.json`; raises `CliInputError` on any mismatch."""
    try:
        raw_obj = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise CliInputError(
            msg("err_recon_state_invalid", lang, detail=type(exc).__name__)
        ) from exc

    if not isinstance(raw_obj, dict):
        raise CliInputError(msg("err_recon_state_invalid", lang, detail="root must be an object"))

    schema_ver = raw_obj.get("schema_version")
    if schema_ver != RECON_STATE_SCHEMA_VERSION:
        raise CliInputError(
            msg("err_recon_state_invalid", lang, detail=f"unsupported schema_version={schema_ver}")
        )

    state_token = raw_obj.get("state_token")
    if not isinstance(state_token, str) or not state_token.strip():
        raise CliInputError(msg("err_recon_state_invalid", lang, detail="missing state_token"))

    raw_result = raw_obj.get("recon_result")
    if not isinstance(raw_result, dict):
        raise CliInputError(msg("err_recon_state_invalid", lang, detail="missing recon_result"))

    try:
        restored = ReconResult.model_validate(raw_result)
    except ValidationError as exc:
        raise CliInputError(
            msg("err_recon_state_invalid", lang, detail=f"{exc.error_count()} validation error(s)")
        ) from exc

    computed_token = compute_result_input_hash(restored)
    if computed_token != state_token:
        raise CliInputError(
            msg("err_recon_state_invalid", lang, detail="state_token does not match recon_result")
        )

    return ReconStatePayload(state_token=state_token, recon_result=restored)


def write_recon_state(result: ReconResult, path: Path) -> Path:
    """Write deterministic UTF-8 `recon_state.json` to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(serialize_recon_state(result), encoding="utf-8", newline="\n")
    return path


def read_recon_state(path: Path, *, lang: Lang = "vi") -> ReconStatePayload:
    """Read and validate `recon_state.json` from `path` (missing/corrupt -> `CliInputError`)."""
    if not path.is_file():
        safe = redact_path_display(str(path), verbose_unsafe=False)
        raise CliInputError(msg("err_recon_state_missing", lang, path=safe))
    content = path.read_text(encoding="utf-8")
    return deserialize_recon_state(content, lang=lang)


__all__ = [
    "RECON_STATE_FILENAME",
    "RECON_STATE_SCHEMA_VERSION",
    "ReconStatePayload",
    "deserialize_recon_state",
    "read_recon_state",
    "serialize_recon_state",
    "write_recon_state",
]
