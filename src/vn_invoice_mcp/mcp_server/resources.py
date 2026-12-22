"""MCP resource registrations (3 resources per SPEC §9.2 using `urllib.parse`)."""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from mcp.server.mcpserver import MCPServer

from vn_invoice_mcp.core.errors import MESSAGE_REGISTRY
from vn_invoice_mcp.mcp_server.budget import build_resource_json
from vn_invoice_mcp.mcp_server.errors import ERROR_CATALOG, McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.run_store import validate_run_id
from vn_invoice_mcp.mcp_server.tools import McpServerState
from vn_invoice_mcp.models.invoice import Invoice


def parse_vninv_run_id(uri: str) -> str:
    """Extract and validate a `run_id` from `vninv://runs/{id}/summary` using `urllib.parse`."""
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "vninv" or parsed.netloc != "runs":
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_run_id")
    parts = [segment for segment in parsed.path.split("/") if segment]
    if len(parts) != 2 or parts[1] != "summary":
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_run_id")
    return validate_run_id(parts[0])


def register_resources(server: MCPServer[Any], state: McpServerState) -> None:
    """Register the 3 SPEC §9.2 MCP resources (no file-path ADS checks on `vninv://` URIs)."""

    @server.resource(
        "vninv://runs/{id}/summary",
        name="run_summary",
        description="Redacted summary for a single in-memory run (never enumerates runs).",
        mime_type="application/json",
    )
    def read_run_summary(id: str) -> str:
        # Never run file-path ADS checks on vninv:// URIs; validate run_id strictly instead.
        valid_id = parse_vninv_run_id(f"vninv://runs/{id}/summary")
        record = state.run_store.get(valid_id)
        allow_unredacted = (
            bool(record.extra.get("allow_unredacted", False)) if record.extra else False
        )
        findings_count = len(record.extra.get("findings", ())) if record.extra else 0
        payload: dict[str, Any] = {
            "run_id": record.run_id,
            "kind": record.kind,
            "items_complete": record.items_complete,
            "total_items": record.total_items,
            "stored_items": len(record.items),
            "findings_count": findings_count,
            "report_path": record.report_path,
        }
        if record.kind == "parse":
            payload["parse_summary"] = record.summary
        elif record.kind == "audit":
            payload["audit_summary"] = record.summary
        elif record.kind == "recon":
            payload["summary"] = record.summary
        elif record.kind == "three_way":
            payload["three_way_summary"] = record.summary
        elif record.kind == "cnb":
            payload["cnb_summary"] = record.summary
        elif record.kind == "export_accounting":
            payload["export_summary"] = record.summary
        elif record.kind == "shadow":
            payload["shadow_summary"] = record.summary
        elif record.kind == "profile":
            payload["profile_summary"] = record.summary
        return build_resource_json(
            payload,
            model_name="RunSummary",
            config=state.config,
            allow_unredacted=allow_unredacted,
        )

    @server.resource(
        "vninv://schema/invoice",
        name="invoice_schema",
        description="JSON Schema for the canonical frozen `Invoice` model.",
        mime_type="application/json",
    )
    def read_invoice_schema() -> str:
        schema = Invoice.model_json_schema()
        return json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @server.resource(
        "vninv://errors",
        name="error_catalog",
        description="Catalog of diagnostic codes (A001-A020, S001, etc.) and MCP error codes.",
        mime_type="application/json",
    )
    def read_error_catalog() -> str:
        diagnostics = {
            code: {
                "code": spec.code,
                "severity": spec.default_severity.value,
                "vi": spec.vi,
                "en": spec.en,
            }
            for code, spec in sorted(MESSAGE_REGISTRY.items())
        }
        mcp_errors = {
            code.value: {
                "code": spec.code.value,
                "message_vi": spec.message_vi,
                "message_en": spec.message_en,
            }
            for code, spec in sorted(ERROR_CATALOG.items(), key=lambda item: item[0].value)
        }
        catalog = {"diagnostics": diagnostics, "mcp_errors": mcp_errors}
        return json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
