"""Central one-way MCP response serializer and byte-budget enforcer (Step 4 of pipeline).

Every tool response (success payloads, diffs, findings, and errors) passes through this module.
The byte budget `max_response_bytes` is measured on the FULL serialized `CallToolResult` wire
payload (`content` + `structuredContent`, using `by_alias=True, exclude_none=True`). JSON bytes
are NEVER raw-sliced; responses always remain valid JSON with `"truncated": true` when trimmed.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from mcp.types import CallToolResult, TextContent

from vn_invoice_mcp.mcp_server.config import McpServerConfig, RedactMode
from vn_invoice_mcp.mcp_server.errors import McpToolError, format_error_payload
from vn_invoice_mcp.mcp_server.field_policy import exempt_truncation_keys
from vn_invoice_mcp.mcp_server.redactor import redact_model_dict
from vn_invoice_mcp.mcp_server.untrusted import (
    sanitize_tree,
    truncate_text,
    truncate_untrusted_tree,
    wrap_untrusted_envelope,
)

_EXEMPT_TRUNCATION_KEYS: frozenset[str] = exempt_truncation_keys()


@dataclass(frozen=True, slots=True)
class ToolSerializedResult:
    """Final wire-ready `CallToolResult` paired with audit-log size and truncation flags."""

    result: CallToolResult
    response_bytes: int
    truncated: bool


def _encode_envelope_to_result(
    envelope: dict[str, Any],
    *,
    is_error: bool = False,
) -> tuple[CallToolResult, int]:
    text = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    result = CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=envelope,
        is_error=is_error,
    )
    return result, measure_call_tool_result_bytes(result)


def measure_call_tool_result_bytes(result: CallToolResult) -> int:
    """Measure exact UTF-8 wire byte length including BOTH `content` and `structuredContent`."""
    wire = result.model_dump_json(by_alias=True, exclude_none=True)
    return len(wire.encode("utf-8"))


def _shrink_text_in_tree(obj: Any, limit: int) -> Any:
    if isinstance(obj, str):
        return truncate_text(obj, limit)
    if isinstance(obj, dict):
        return {k: _shrink_text_in_tree(v, limit) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_shrink_text_in_tree(item, limit) for item in obj]
    return obj


def _fit_non_list_envelope(
    data: dict[str, Any],
    *,
    redact_mode: RedactMode,
    max_response_bytes: int,
) -> ToolSerializedResult:
    # Try shrinking text fields progressively.
    for text_limit in (80, 32, 12):
        shrunk = _shrink_text_in_tree(data, text_limit)
        env = wrap_untrusted_envelope(shrunk, redact_mode=redact_mode, truncated=True)
        res, size = _encode_envelope_to_result(env)
        if size <= max_response_bytes:
            return ToolSerializedResult(result=res, response_bytes=size, truncated=True)

    # Drop nested dict/list detail keys, retaining scalar summary fields.
    summary_only: dict[str, Any] = {
        k: v for k, v in data.items() if not isinstance(v, (dict, list))
    }
    env = wrap_untrusted_envelope(summary_only, redact_mode=redact_mode, truncated=True)
    res, size = _encode_envelope_to_result(env)
    if size <= max_response_bytes:
        return ToolSerializedResult(result=res, response_bytes=size, truncated=True)

    # Last-resort minimal valid JSON skeleton.
    minimal = {"untrusted_data": True, "truncated": True, "redact_mode": redact_mode}
    res, size = _encode_envelope_to_result(minimal)
    return ToolSerializedResult(result=res, response_bytes=size, truncated=True)


def fit_response(
    data: dict[str, Any],
    *,
    redact_mode: RedactMode,
    max_response_bytes: int,
    max_rows_per_page: int,
    list_key: str | None = None,
    page: int = 1,
) -> ToolSerializedResult:
    """Fit sanitized/redacted `data` into `max_response_bytes` as guaranteed-valid JSON."""
    effective_page = max(1, page)
    if list_key is None or not isinstance(data.get(list_key), list):
        env = wrap_untrusted_envelope(data, redact_mode=redact_mode, truncated=False)
        res, size = _encode_envelope_to_result(env)
        if size <= max_response_bytes:
            return ToolSerializedResult(result=res, response_bytes=size, truncated=False)
        return _fit_non_list_envelope(
            data, redact_mode=redact_mode, max_response_bytes=max_response_bytes
        )

    full_list: list[Any] = data[list_key]
    total = len(full_list)
    start = (effective_page - 1) * max_rows_per_page
    page_slice = full_list[start : start + max_rows_per_page]
    truncated_by_page = (start + len(page_slice)) < total

    def _build_with_count(count: int) -> tuple[CallToolResult, int, bool]:
        items = page_slice[:count]
        is_trunc = truncated_by_page or (count < len(page_slice))
        next_page = effective_page + 1 if is_trunc and total > 0 else None
        paged_data = dict(data)
        paged_data[list_key] = items
        env = wrap_untrusted_envelope(paged_data, redact_mode=redact_mode, truncated=is_trunc)
        env["page"] = effective_page
        env["page_size"] = len(items)
        env["total"] = total
        env["next_page"] = next_page
        res, size = _encode_envelope_to_result(env)
        return res, size, is_trunc

    # Check if the full page slice already fits.
    res_full, size_full, trunc_full = _build_with_count(len(page_slice))
    if size_full <= max_response_bytes:
        return ToolSerializedResult(result=res_full, response_bytes=size_full, truncated=trunc_full)

    # Binary search largest item count in [0, len(page_slice)] that fits the byte budget.
    low, high = 0, len(page_slice)
    best: tuple[CallToolResult, int, bool] | None = None
    while low <= high:
        mid = (low + high) // 2
        cand_res, cand_size, cand_trunc = _build_with_count(mid)
        if cand_size <= max_response_bytes:
            best = (cand_res, cand_size, cand_trunc)
            low = mid + 1
        else:
            high = mid - 1

    if best is not None:
        return ToolSerializedResult(result=best[0], response_bytes=best[1], truncated=best[2])

    # Even 0 items overflowed the budget; fall back to shrinking non-list fields.
    base_without_items = dict(data)
    base_without_items[list_key] = []
    return _fit_non_list_envelope(
        base_without_items, redact_mode=redact_mode, max_response_bytes=max_response_bytes
    )


def _project_items_after_redaction(
    data: dict[str, Any],
    *,
    list_key: str | None,
    project_item_fields: Collection[str] | None,
) -> dict[str, Any]:
    if not project_item_fields or list_key is None or not isinstance(data.get(list_key), list):
        return data
    allowed = set(project_item_fields)
    projected_items: list[Any] = []
    for item in data[list_key]:
        if isinstance(item, dict):
            projected_items.append({k: v for k, v in item.items() if k in allowed})
        else:
            projected_items.append(item)
    updated = dict(data)
    updated[list_key] = projected_items
    return updated


def build_tool_result(
    payload: Mapping[str, Any],
    *,
    model_name: str,
    config: McpServerConfig,
    allow_unredacted: bool = False,
    list_key: str | None = None,
    page: int = 1,
    page_size: int | None = None,
    project_item_fields: Collection[str] | None = None,
) -> ToolSerializedResult:
    """Run the complete 1-way pipeline: sanitize -> redact -> project -> truncate+tag -> budget."""
    # Step 1: Two-pass Cc/Cf/NFKC sanitization on keys and values (no truncation).
    sanitized = sanitize_tree(payload)
    # Step 2: Schema-aware redaction + regex safety net + path shortening.
    redacted = redact_model_dict(
        sanitized,
        model_name,
        config.redact_mode,
        allow_unredacted=allow_unredacted,
    )
    # Project requested fields strictly AFTER redaction so DROP fields can never be resurrected.
    projected = _project_items_after_redaction(
        redacted,
        list_key=list_key,
        project_item_fields=project_item_fields,
    )
    # Step 3: Post-redaction truncation (never splits a masked MST/CCCD).
    truncated = truncate_untrusted_tree(
        projected,
        max_text_field_chars=config.max_text_field_chars,
        exempt_keys=_EXEMPT_TRUNCATION_KEYS,
    )
    # Step 4: Full wire byte-budget enforcement with pagination and valid JSON fallback.
    effective_page_size = (
        config.max_rows_per_page
        if page_size is None
        else max(1, min(page_size, config.max_rows_per_page))
    )
    return fit_response(
        truncated,
        redact_mode=config.redact_mode,
        max_response_bytes=config.max_response_bytes,
        max_rows_per_page=effective_page_size,
        list_key=list_key,
        page=page,
    )


def build_resource_json(
    payload: Mapping[str, Any],
    *,
    model_name: str,
    config: McpServerConfig,
    allow_unredacted: bool = False,
) -> str:
    """Serialize a resource payload through the exact same 4-step one-way pipeline."""
    serialized = build_tool_result(
        payload,
        model_name=model_name,
        config=config,
        allow_unredacted=allow_unredacted,
    )
    envelope = serialized.result.structured_content
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))


def build_error_result(
    err: McpToolError,
    *,
    config: McpServerConfig,
) -> ToolSerializedResult:
    """Serialize a sanitized `McpToolError` as `CallToolResult(is_error=True)` within budget."""
    payload = format_error_payload(err)
    res, size = _encode_envelope_to_result(payload, is_error=True)
    if size <= config.max_response_bytes:
        return ToolSerializedResult(result=res, response_bytes=size, truncated=False)
    minimal = {"error": True, "code": err.code.value, "truncated": True}
    res_min, size_min = _encode_envelope_to_result(minimal, is_error=True)
    return ToolSerializedResult(result=res_min, response_bytes=size_min, truncated=True)
