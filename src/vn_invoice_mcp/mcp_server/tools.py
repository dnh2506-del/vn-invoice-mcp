"""MCP tool definitions and service-layer orchestration (11 tools: 6 read-only, 5 writable)."""

from __future__ import annotations

import io
import os
import zipfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import ValidationError

from vn_invoice_mcp.audit.engine import audit_invoices
from vn_invoice_mcp.audit.rules import AuditConfig, AuditToleranceConfig
from vn_invoice_mcp.einvoice.loader import ZipLimits
from vn_invoice_mcp.einvoice.parser import parse_invoice_bytes
from vn_invoice_mcp.einvoice.xml_safe import XmlLimits
from vn_invoice_mcp.mcp_server.audit_log import McpAuditLogger
from vn_invoice_mcp.mcp_server.budget import (
    ToolSerializedResult,
    build_error_result,
    build_tool_result,
)
from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import (
    McpErrorCode,
    McpToolError,
    map_exception_to_error,
)
from vn_invoice_mcp.mcp_server.manifest_guard import (
    VerifiedSources,
    check_tabular_synthetic_ids,
    check_xml_bytes_synthetic_ids,
    read_verified_bytes,
    run_with_two_pass_hash,
    verify_shadow_manifest,
    verify_sources_policy,
)
from vn_invoice_mcp.mcp_server.run_store import RunStore
from vn_invoice_mcp.mcp_server.runtime import Deadline, TempDirTracker, ToolRuntime
from vn_invoice_mcp.mcp_server.sandbox import (
    ALLOWED_READ_EXTENSIONS,
    commit_staging_dir,
    commit_staging_file,
    inspect_zip_safety,
    list_read_files,
    make_staging_dir,
    resolve_read_path,
    resolve_write_dir,
    resolve_write_path,
)
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice
from vn_invoice_mcp.models.profile import SourceProfile
from vn_invoice_mcp.models.recon import MatchTier, ReconConfig, ReconResult
from vn_invoice_mcp.recon.engine import reconcile_sources
from vn_invoice_mcp.recon.explain_diff import explain_diff
from vn_invoice_mcp.recon.profiles import inspect_source, load_profile
from vn_invoice_mcp.recon.report_xlsx import write_recon_reports
from vn_invoice_mcp.recon.sources import SourceLoadResult, load_source, read_spreadsheet
from vn_invoice_mcp.shadow.gen_excel import generate_excel_from_profile, generate_recon_pair
from vn_invoice_mcp.shadow.gen_invoice import generate_invoices
from vn_invoice_mcp.shadow.gen_sql import generate_sql_shadow
from vn_invoice_mcp.shadow.profiler import DEFAULT_REFERENCE_DATE, profile_sources
from vn_invoice_mcp.shadow.verify import verify_fidelity, verify_leak

_T = TypeVar("_T")
_YAML_EXTENSIONS: frozenset[str] = frozenset({".yaml", ".yml"})
_SPREADSHEET_EXTENSIONS: frozenset[str] = frozenset({".xlsx", ".xlsm", ".xls", ".csv"})
_ALLOWED_SEVERITIES: frozenset[str] = frozenset({"ERROR", "WARN", "INFO"})
_ALLOWED_SHADOW_KINDS: frozenset[str] = frozenset(
    {"invoices", "excel", "sql", "recon_pair", "bank", "three_way"}
)
_MAX_SHADOW_ROWS = 50_000
_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_WRITABLE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


@dataclass(frozen=True, slots=True)
class McpServerState:
    """Shared runtime state injected into all MCP tools, resources, and prompts."""

    config: McpServerConfig
    run_store: RunStore
    runtime: ToolRuntime
    audit_logger: McpAuditLogger


def _require_positive_int_opt(val: int | None) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
    return val


def _require_page(page: int) -> int:
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
    return page


def _read_bounded_file(path: Path, max_file_bytes: int) -> bytes:
    try:
        size = os.lstat(path).st_size
    except OSError as exc:
        raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE, reason_code="path_not_found") from exc
    if size > max_file_bytes:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")
    try:
        with path.open("rb") as fh:
            data = fh.read(max_file_bytes + 1)
    except OSError as exc:
        raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE, reason_code="path_not_found") from exc
    if len(data) > max_file_bytes:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")
    return data


def _read_source_bytes(
    path: Path,
    verified: VerifiedSources,
    max_file_bytes: int,
) -> bytes:
    expected_sha = verified.file_hashes.get(path)
    if expected_sha is not None:
        return read_verified_bytes(path, expected_sha, max_file_bytes=max_file_bytes)
    return _read_bounded_file(path, max_file_bytes)


def _read_with_optional_hash(
    path: Path,
    verified_hashes: Mapping[Path, str],
    reader: Callable[[Path], _T],
    *,
    max_file_bytes: int,
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> _T:
    """Wrap path-based loaders in `run_with_two_pass_hash` when a manifest SHA-256 is pinned."""
    expected_sha = verified_hashes.get(path)
    if expected_sha is not None:
        return run_with_two_pass_hash(
            path,
            expected_sha,
            reader,
            max_file_bytes=max_file_bytes,
            error_code=error_code,
        )
    return reader(path)


def _expand_zip_xml_entries(
    zip_bytes: bytes,
    zip_label: str,
    *,
    limits: ZipLimits,
    depth: int = 0,
) -> tuple[list[tuple[str, bytes]], int]:
    """Read XML payloads from an already-safety-checked ZIP archive in memory."""
    xml_entries: list[tuple[str, bytes]] = []
    skipped = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        members = sorted(
            (info for info in archive.infolist() if not info.is_dir()),
            key=lambda info: info.filename,
        )
        for info in members:
            suffix = Path(info.filename).suffix.lower()
            member_label = f"{zip_label}!/{info.filename}"
            if suffix == ".zip" and depth + 1 <= limits.max_nested_depth:
                with archive.open(info) as stream:
                    nested_data = stream.read(limits.max_member_bytes + 1)
                sub_entries, sub_skipped = _expand_zip_xml_entries(
                    nested_data, member_label, limits=limits, depth=depth + 1
                )
                xml_entries.extend(sub_entries)
                skipped += sub_skipped
            elif suffix == ".xml":
                with archive.open(info) as stream:
                    xml_entries.append((member_label, stream.read(limits.max_member_bytes + 1)))
            else:
                skipped += 1
    return xml_entries, skipped


def _parse_single_source_path(
    target: Path,
    verified: VerifiedSources,
    config: McpServerConfig,
    deadline: Deadline,
    *,
    recursive: bool = True,
    limit: int | None = None,
) -> tuple[list[Invoice], list[Finding], list[str], int, int, int]:
    """Parse XML/ZIP file or directory via single-read bytes (zero TOCTOU)."""
    if target.is_dir():
        files = list(
            list_read_files(
                target,
                config,
                recursive=recursive,
                allowed_extensions=ALLOWED_READ_EXTENSIONS,
            )
        )
    else:
        files = [target]

    invoices: list[Invoice] = []
    findings: list[Finding] = []
    failed_files: list[str] = []
    files_seen = 0
    xml_files = 0
    skipped_non_xml = 0
    xml_limits = XmlLimits(max_bytes=config.max_file_bytes)
    zip_limits = ZipLimits(max_member_bytes=config.max_file_bytes)

    for file_path in files:
        deadline.check()
        suffix = file_path.suffix.lower()
        if suffix not in {".xml", ".zip"}:
            skipped_non_xml += 1
            continue
        files_seen += 1
        raw_bytes = _read_source_bytes(file_path, verified, config.max_file_bytes)
        if suffix == ".zip":
            inspect_zip_safety(raw_bytes, limits=zip_limits, max_file_bytes=config.max_file_bytes)
            xml_items, zip_skipped = _expand_zip_xml_entries(
                raw_bytes, file_path.name, limits=zip_limits
            )
            skipped_non_xml += zip_skipped
        else:
            xml_items = [(file_path.name, raw_bytes)]

        for label, xml_bytes in xml_items:
            deadline.check()
            if limit is not None and len(invoices) >= limit:
                return invoices, findings, failed_files, files_seen, xml_files, skipped_non_xml
            if verified.manifest_verified:
                check_xml_bytes_synthetic_ids(xml_bytes)
            xml_files += 1
            outcome = parse_invoice_bytes(xml_bytes, file=label, limits=xml_limits)
            if outcome.invoices:
                invoices.extend(outcome.invoices)
                for inv in outcome.invoices:
                    findings.extend(inv.parse_issues)
            else:
                failed_files.append(label)
                findings.extend(outcome.findings)

    return invoices, findings, failed_files, files_seen, xml_files, skipped_non_xml


def _parse_summary_dict(
    invoices: Sequence[Invoice],
    *,
    files_seen: int,
    xml_files: int,
    skipped_non_xml: int,
) -> dict[str, Any]:
    by_vendor = Counter(inv.vendor_flavor or "unknown" for inv in invoices)
    by_schema = Counter(inv.schema_version or "unknown" for inv in invoices)
    return {
        "files_seen": files_seen,
        "xml_files": xml_files,
        "skipped_non_xml": skipped_non_xml,
        "total_invoices": len(invoices),
        "by_vendor": dict(sorted(by_vendor.items())),
        "by_schema_version": dict(sorted(by_schema.items())),
    }


def _coerce_decimal_dict(raw_obj: dict[str, Any], decimal_keys: frozenset[str]) -> dict[str, Any]:
    converted: dict[str, Any] = {}
    for key, val in raw_obj.items():
        if key in decimal_keys:
            if isinstance(val, bool) or not isinstance(val, (int, str, Decimal)):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            try:
                dec = Decimal(str(val).strip())
            except InvalidOperation as exc:
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument"
                ) from exc
            if not dec.is_finite():
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            converted[key] = dec
        else:
            converted[key] = val
    return converted


def _parse_audit_config(raw: dict[str, Any] | None) -> AuditConfig:
    if raw is None:
        return AuditConfig()
    tol_keys = frozenset(
        {
            "line_amount_vnd",
            "sum_rounding_per_line_vnd",
            "tax_per_rate_vnd",
            "total_payable_vnd",
        }
    )
    try:
        if "tolerance" in raw:
            if not isinstance(raw["tolerance"], dict):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            cfg_copy = dict(raw)
            cfg_copy["tolerance"] = AuditToleranceConfig.model_validate(
                _coerce_decimal_dict(raw["tolerance"], tol_keys)
            )
            return AuditConfig.model_validate(cfg_copy)
        return AuditConfig(
            tolerance=AuditToleranceConfig.model_validate(_coerce_decimal_dict(raw, tol_keys))
        )
    except ValidationError as exc:
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument") from exc


def _parse_recon_config(raw: dict[str, Any] | None) -> ReconConfig:
    if raw is None:
        return ReconConfig()
    dec_keys = frozenset(
        {
            "tol_green_vnd",
            "tol_yellow_vnd",
            "green_min_score",
            "yellow_min_score",
            "min_match_score",
            "multi_candidate_gap",
            "name_green_threshold",
            "legal_form_penalty",
            "amount_bucket_step_vnd",
            "pnr_hard_key_min_confidence",
        }
    )
    try:
        return ReconConfig.model_validate(_coerce_decimal_dict(raw, dec_keys))
    except ValidationError as exc:
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument") from exc


def _check_workbook_synthetic_ids(workbook: Any) -> None:
    for sheet in workbook.sheets:
        if not sheet.rows:
            continue
        headers = [str(cell) if cell is not None else "" for cell in sheet.rows[0]]
        check_tabular_synthetic_ids(headers, sheet.rows[1:])


def _load_optional_profile(
    raw_profile: str | None,
    config: McpServerConfig,
) -> SourceProfile | None:
    if raw_profile is None:
        return None
    resolved, _ = resolve_read_path(
        raw_profile,
        config,
        allow_dir=False,
        extra_extensions=_YAML_EXTENSIONS,
    )
    return load_profile(resolved)


def _load_recon_side(
    target: Path,
    verified: VerifiedSources,
    profile: SourceProfile | None,
    config: McpServerConfig,
    deadline: Deadline,
) -> tuple[SourceLoadResult | Sequence[Invoice], list[Finding]]:
    if target.is_dir() or target.suffix.lower() in {".xml", ".zip"}:
        invoices, findings, _failed, _seen, _xmls, _skip = _parse_single_source_path(
            target, verified, config, deadline
        )
        return invoices, findings

    if target.suffix.lower() not in _SPREADSHEET_EXTENSIONS:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="disallowed_extension")

    expected_sha = verified.file_hashes.get(target)

    def _read_and_check(p: Path) -> SourceLoadResult:
        if profile is None:
            inspected = inspect_source(p)
            if inspected.suggested_profile is None:
                raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE)
            eff_profile = inspected.suggested_profile
        else:
            eff_profile = profile
        if verified.manifest_verified:
            wb = read_spreadsheet(p, max_bytes=config.max_file_bytes)
            _check_workbook_synthetic_ids(wb)
        return load_source(p, eff_profile, max_bytes=config.max_file_bytes)

    if expected_sha is not None:
        loaded = run_with_two_pass_hash(
            target, expected_sha, _read_and_check, max_file_bytes=config.max_file_bytes
        )
    else:
        loaded = _read_and_check(target)
    return loaded, list(loaded.findings)


def _filter_invoices(
    invoices: Sequence[Invoice],
    invoice_ids: Sequence[str] | None,
) -> list[Invoice]:
    if not invoice_ids:
        return list(invoices)
    wanted = {item.strip() for item in invoice_ids if item and item.strip()}
    if not wanted:
        return list(invoices)
    matched: list[Invoice] = []
    for inv in invoices:
        candidates = {
            inv.number or "",
            inv.content_hash,
            inv.file,
            ":".join(part or "" for part in inv.identity_key),
        }
        if candidates & wanted:
            matched.append(inv)
    return matched


async def _invoke_tool(
    state: McpServerState,
    tool_name: str,
    sync_fn: Callable[
        [Deadline, TempDirTracker],
        tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ],
    ],
) -> CallToolResult:
    """Execute one sync tool body through runtime guard, 4-step pipeline, and stderr audit log."""
    start_ns = state.audit_logger.start_ns()
    response_bytes = 0
    truncated = False
    error_code: str | None = None
    try:
        # Capture commit callback separately so it fires ONLY after timeout/deadline check.
        commit_holder: list[Callable[[], None] | None] = [None]

        def _wrapped_sync(deadline: Deadline, tracker: TempDirTracker) -> ToolSerializedResult:
            (
                payload,
                model_name,
                allow_unredacted,
                list_key,
                page,
                page_size,
                fields,
                commit_cb,
            ) = sync_fn(deadline, tracker)
            commit_holder[0] = commit_cb
            return build_tool_result(
                payload,
                model_name=model_name,
                config=state.config,
                allow_unredacted=allow_unredacted,
                list_key=list_key,
                page=page,
                page_size=page_size,
                project_item_fields=fields,
            )

        serialized = await state.runtime.execute(
            _wrapped_sync,
            on_commit=lambda _res: commit_holder[0]() if commit_holder[0] is not None else None,
        )
        response_bytes = serialized.response_bytes
        truncated = serialized.truncated
        return serialized.result
    except Exception as exc:
        err = map_exception_to_error(exc)
        error_code = err.code.value
        err_serialized = build_error_result(err, config=state.config)
        response_bytes = err_serialized.response_bytes
        truncated = err_serialized.truncated
        return err_serialized.result
    finally:
        state.audit_logger.emit(
            tool_name=tool_name,
            duration_ms=state.audit_logger.elapsed_ms(start_ns),
            response_bytes=response_bytes,
            truncated=truncated,
            error_code=error_code,
        )


def register_tools(server: MCPServer[Any], state: McpServerState) -> None:
    """Register all 11 MCP tools (6 read-only, 5 writable) with 4-boolean `ToolAnnotations`."""

    @server.tool(
        name="parse_einvoice_dir",
        description=(
            "Parse Vietnamese e-invoice XML/ZIP files from a sandboxed path using safe, "
            "single-read parsing and redaction according to server policy."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def parse_einvoice_dir(
        path: str,
        recursive: bool = False,
        limit: int | None = None,
        fields: list[str] | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, _tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            eff_page = _require_page(page)
            eff_page_size = _require_positive_int_opt(page_size)
            eff_limit = _require_positive_int_opt(limit)
            verified = verify_sources_policy([path], state.config)
            target = verified.paths[0]
            invoices, findings, failed, files_seen, xml_files, skipped = _parse_single_source_path(
                target,
                verified,
                state.config,
                deadline,
                recursive=recursive,
                limit=eff_limit,
            )
            summary = _parse_summary_dict(
                invoices,
                files_seen=files_seen,
                xml_files=xml_files,
                skipped_non_xml=skipped,
            )
            inv_dicts = [inv.model_dump(mode="python") for inv in invoices]
            finding_dicts = [f.model_dump(mode="python") for f in findings]
            items_complete = len(inv_dicts) <= state.config.max_run_items
            record = state.run_store.put(
                kind="parse",
                summary=summary,
                items=inv_dicts,
                extra={
                    "invoices": tuple(invoices) if items_complete else (),
                    "findings": tuple(finding_dicts),
                    "allow_unredacted": verified.allow_unredacted,
                },
            )
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "items_complete": record.items_complete,
                "total_invoices": len(inv_dicts),
                "files_seen": files_seen,
                "xml_files": xml_files,
                "skipped_non_xml": skipped,
                "failed_files": failed,
                "by_vendor": summary["by_vendor"],
                "by_schema_version": summary["by_schema_version"],
                "invoices": inv_dicts,
                "findings": finding_dicts,
            }
            return (
                payload,
                "ParseDirResult",
                verified.allow_unredacted,
                "invoices",
                eff_page,
                eff_page_size,
                fields,
                None,
            )

        return await _invoke_tool(state, "parse_einvoice_dir", _sync)

    @server.tool(
        name="audit_invoice_math",
        description=(
            "Run deterministic math and compliance audit rules (A001-A020) on invoices from "
            "either a sandboxed path or a previously stored parse run_id."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def audit_invoice_math(
        path: str | None = None,
        invoice_ids: list[str] | None = None,
        config: dict[str, Any] | None = None,
        page: int = 1,
        page_size: int | None = None,
        run_id: str | None = None,
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, _tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            eff_page = _require_page(page)
            eff_page_size = _require_positive_int_opt(page_size)
            if (path is None) == (run_id is None):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")

            audit_cfg = _parse_audit_config(config)
            load_findings: list[Finding] = []
            failed_files: list[str] = []
            allow_unredacted = False

            if run_id is not None:
                src_record = state.run_store.require_complete(run_id)
                if src_record.kind != "parse" or src_record.extra is None:
                    raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
                raw_invoices = src_record.extra.get("invoices", ())
                invoices = _filter_invoices(raw_invoices, invoice_ids)
                allow_unredacted = bool(src_record.extra.get("allow_unredacted", False))
            else:
                assert path is not None
                verified = verify_sources_policy([path], state.config)
                allow_unredacted = verified.allow_unredacted
                parsed_invs, parsed_findings, failed, _seen, _xmls, _skip = (
                    _parse_single_source_path(verified.paths[0], verified, state.config, deadline)
                )
                invoices = _filter_invoices(parsed_invs, invoice_ids)
                load_findings = parsed_findings
                failed_files = failed

            deadline.check()
            audit_res = audit_invoices(
                invoices,
                config=audit_cfg,
                load_findings=load_findings,
                failed_files=failed_files,
            )
            finding_dicts = [f.model_dump(mode="python") for f in audit_res.findings]
            entry_dicts = [e.model_dump(mode="python") for e in audit_res.entries]
            summary_dict = audit_res.summary.model_dump(mode="python")
            record = state.run_store.put(
                kind="audit",
                summary=summary_dict,
                items=finding_dicts,
                extra={
                    "findings": tuple(finding_dicts),
                    "allow_unredacted": allow_unredacted,
                },
            )
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "items_complete": record.items_complete,
                "total_findings": len(finding_dicts),
                "summary": summary_dict,
                "entries": entry_dicts,
                "findings": finding_dicts,
                "load_findings": [f.model_dump(mode="python") for f in audit_res.load_findings],
                "failed_files": list(audit_res.failed_files),
            }
            return (
                payload,
                "AuditResult",
                allow_unredacted,
                "findings",
                eff_page,
                eff_page_size,
                None,
                None,
            )

        return await _invoke_tool(state, "audit_invoice_math", _sync)

    @server.tool(
        name="reconcile_excel_xml",
        description=(
            "Run 3-tier deterministic reconciliation (GREEN/YELLOW/RED) between two sandboxed "
            "sources (XML/ZIP or Excel/CSV). Optionally writes an XLSX report to a new directory."
        ),
        annotations=_WRITABLE_ANNOTATIONS,
    )
    async def reconcile_excel_xml(
        a: str,
        b: str,
        profile_a: str | None = None,
        profile_b: str | None = None,
        config: dict[str, Any] | None = None,
        out: str | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            eff_page = _require_page(page)
            eff_page_size = _require_positive_int_opt(page_size)
            recon_cfg = _parse_recon_config(config)

            out_target: Path | None = None
            if out is not None:
                out_target, _ = resolve_write_dir(out, state.config)

            verified = verify_sources_policy([a, b], state.config)
            prof_a = _load_optional_profile(profile_a, state.config)
            prof_b = _load_optional_profile(profile_b, state.config)

            src_a, findings_a = _load_recon_side(
                verified.paths[0], verified, prof_a, state.config, deadline
            )
            src_b, findings_b = _load_recon_side(
                verified.paths[1], verified, prof_b, state.config, deadline
            )
            deadline.check()

            result: ReconResult = reconcile_sources(src_a, src_b, config=recon_cfg)
            explanation = explain_diff(result)

            report_path_str: str | None = None
            if out_target is not None:
                staging = make_staging_dir(out_target)
                tracker.register(staging)
                written = write_recon_reports(result, staging, formats=("xlsx",))
                deadline.check()
                commit_staging_dir(staging, out_target)
                tracker.mark_committed(staging)
                xlsx_name = written["xlsx"].name if "xlsx" in written else "recon_report.xlsx"
                report_path_str = str(out_target / xlsx_name)

            all_matches = list(result.row_matches)
            green = [m.model_dump(mode="python") for m in all_matches if m.tier == MatchTier.GREEN]
            yellow = [
                m.model_dump(mode="python") for m in all_matches if m.tier == MatchTier.YELLOW
            ]
            red = [m.model_dump(mode="python") for m in all_matches if m.tier == MatchTier.RED]
            combined_matches = [m.model_dump(mode="python") for m in all_matches]
            all_findings = [
                *[f.model_dump(mode="python") for f in findings_a],
                *[f.model_dump(mode="python") for f in findings_b],
                *[f.model_dump(mode="python") for f in result.findings],
            ]
            summary_dict = result.summary.model_dump(mode="python")
            record = state.run_store.put(
                kind="recon",
                summary=summary_dict,
                items=combined_matches,
                report_path=report_path_str,
                extra={
                    "explanation": explanation.model_dump(mode="python"),
                    "findings": tuple(all_findings),
                    "allow_unredacted": verified.allow_unredacted,
                },
            )
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "items_complete": record.items_complete,
                "total_matches": len(combined_matches),
                "summary": summary_dict,
                "green": green,
                "yellow": yellow,
                "red": red,
                "matches": combined_matches,
                "report_path": report_path_str,
                "findings": all_findings,
            }
            return (
                payload,
                "ReconRunResult",
                verified.allow_unredacted,
                "matches",
                eff_page,
                eff_page_size,
                None,
                None,
            )

        return await _invoke_tool(state, "reconcile_excel_xml", _sync)

    @server.tool(
        name="generate_shadow_data",
        description=(
            "Generate synthetic privacy-safe shadow datasets (invoices, excel, sql, recon_pair, "
            "bank, three_way) from a sandboxed source into a new output directory. Disabled in "
            "--read-only and --shadow-only modes."
        ),
        annotations=_WRITABLE_ANNOTATIONS,
    )
    async def generate_shadow_data(
        source: str,
        kind: str,
        rows: int,
        seed: int,
        out: str,
        bank: str = "vcb",
        bank_format: str = "xlsx",
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            if state.config.read_only:
                raise McpToolError(McpErrorCode.E_READ_ONLY, reason_code="read_only_mode")
            if state.config.shadow_only:
                raise McpToolError(
                    McpErrorCode.E_SHADOW_ONLY, reason_code="shadow_generate_disabled"
                )
            if kind not in _ALLOWED_SHADOW_KINDS:
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            if (
                isinstance(rows, bool)
                or not isinstance(rows, int)
                or rows < 1
                or rows > _MAX_SHADOW_ROWS
            ):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            if isinstance(seed, bool) or not isinstance(seed, int):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")

            resolved_source, _ = resolve_read_path(source, state.config, allow_dir=True)
            out_target, _ = resolve_write_dir(out, state.config)

            staging = make_staging_dir(out_target)
            tracker.register(staging)

            profile, real_ref = profile_sources(
                [resolved_source],
                dp_seed=seed,
                reference_date=DEFAULT_REFERENCE_DATE,
            )
            deadline.check()

            manifest_sha = ""
            if kind == "invoices":
                inv_gen = generate_invoices(
                    staging,
                    count=rows,
                    seed=seed,
                    profile=profile,
                    reference_date=DEFAULT_REFERENCE_DATE,
                    real=real_ref,
                )
                manifest_sha = inv_gen.manifest_sha256
            elif kind == "excel":
                from vn_invoice_mcp.shadow.manifest import sha256_bytes, write_shadow_manifest

                generate_excel_from_profile(
                    profile,
                    staging,
                    rows=rows,
                    seed=seed,
                    reference_date=DEFAULT_REFERENCE_DATE,
                    real=real_ref,
                )
                profile_sha = sha256_bytes(profile.model_dump_json().encode("utf-8"))
                _, manifest_sha = write_shadow_manifest(
                    staging,
                    seed=seed,
                    profile_sha256=profile_sha,
                    row_counts={"rows": rows},
                )
            elif kind == "sql":
                sql_gen = generate_sql_shadow(
                    profile,
                    staging,
                    rows=rows,
                    seed=seed,
                    reference_date=DEFAULT_REFERENCE_DATE,
                    real=real_ref,
                )
                manifest_sha = sql_gen.manifest_sha256
            elif kind == "bank":
                from vn_invoice_mcp.shadow.gen_bank import (
                    BankOutputFormat,
                    generate_shadow_bank_statement,
                )

                b_fmt: BankOutputFormat = (
                    "csv"
                    if bank_format == "csv"
                    else ("html_xls" if bank_format == "html_xls" else "xlsx")
                )
                bank_gen = generate_shadow_bank_statement(
                    staging,
                    bank=bank,
                    output_format=b_fmt,
                    seed=seed,
                    reference_date=DEFAULT_REFERENCE_DATE,
                    real=real_ref,
                )
                manifest_sha = bank_gen.manifest_sha256
            elif kind == "three_way":
                from vn_invoice_mcp.shadow.gen_bank import (
                    BankOutputFormat,
                    generate_three_way_shadow_bundle,
                )

                tw_fmt: BankOutputFormat = (
                    "csv"
                    if bank_format == "csv"
                    else ("html_xls" if bank_format == "html_xls" else "xlsx")
                )
                tw_gen = generate_three_way_shadow_bundle(
                    staging,
                    bank=bank,
                    output_format=tw_fmt,
                    rows=max(6, rows),
                    seed=seed,
                    reference_date=DEFAULT_REFERENCE_DATE,
                    real=real_ref,
                )
                manifest_sha = tw_gen.manifest_sha256
            else:
                pair_gen = generate_recon_pair(
                    staging,
                    rows=rows,
                    seed=seed,
                    profile=profile,
                    reference_date=DEFAULT_REFERENCE_DATE,
                    real=real_ref,
                )
                manifest_sha = pair_gen.manifest_sha256

            deadline.check()
            leak_report = verify_leak(staging, real=real_ref)
            fidelity_report = verify_fidelity(
                profile, staging, reference_date=DEFAULT_REFERENCE_DATE
            )
            deadline.check()
            commit_staging_dir(staging, out_target)
            tracker.mark_committed(staging)

            payload: dict[str, Any] = {
                "out_dir": str(out_target),
                "kind": kind,
                "rows": rows,
                "seed": seed,
                "manifest_sha256": manifest_sha,
                "leak_checked": True,
                "leak_report": leak_report.model_dump(mode="python"),
                "fidelity_report": fidelity_report.model_dump(mode="python"),
                "findings": [f.model_dump(mode="python") for f in fidelity_report.findings],
            }
            state.run_store.put(
                kind="shadow",
                summary=payload,
                items=[],
                report_path=str(out_target),
                extra={"findings": tuple(payload["findings"]), "allow_unredacted": False},
            )
            return payload, "GenerateShadowResult", False, None, 1, None, None, None

        return await _invoke_tool(state, "generate_shadow_data", _sync)

    @server.tool(
        name="explain_difference",
        description=(
            "Explain the exact effective-VND reconciliation difference for a completed "
            "reconciliation run_id stored in memory."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def explain_difference(run_id: str) -> CallToolResult:
        def _sync(
            _deadline: Deadline, _tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            record = state.run_store.require_complete(run_id)
            if record.kind != "recon" or record.extra is None:
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            explanation = record.extra.get("explanation")
            if not isinstance(explanation, dict):
                raise McpToolError(McpErrorCode.E_INTERNAL)
            allow_unredacted = bool(record.extra.get("allow_unredacted", False))
            return explanation, "DiffExplanation", allow_unredacted, None, 1, None, None, None

        return await _invoke_tool(state, "explain_difference", _sync)

    @server.tool(
        name="profile_excel",
        description=(
            "Inspect spreadsheet/CSV sheets, header rows, and column mappings without returning "
            "sample cell values. Under strict mode, sheet names become sheet#N and non-standard "
            "headers become col#N."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def profile_excel(path: str) -> CallToolResult:
        def _sync(
            _deadline: Deadline, _tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            verified = verify_sources_policy([path], state.config)
            target = verified.paths[0]
            if target.is_dir() or target.suffix.lower() not in _SPREADSHEET_EXTENSIONS:
                raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="disallowed_extension")
            expected_sha = verified.file_hashes.get(target)

            def _inspect(p: Path) -> dict[str, Any]:
                if verified.manifest_verified:
                    wb = read_spreadsheet(p, max_bytes=state.config.max_file_bytes)
                    _check_workbook_synthetic_ids(wb)
                return inspect_source(p).model_dump(mode="python")

            if expected_sha is not None:
                payload = run_with_two_pass_hash(
                    target, expected_sha, _inspect, max_file_bytes=state.config.max_file_bytes
                )
            else:
                payload = _inspect(target)

            state.run_store.put(
                kind="profile",
                summary=payload,
                items=[],
                extra={
                    "findings": tuple(payload.get("findings", ())),
                    "allow_unredacted": verified.allow_unredacted,
                },
            )
            return (
                payload,
                "SourceInspectResult",
                verified.allow_unredacted,
                None,
                1,
                None,
                None,
                None,
            )

        return await _invoke_tool(state, "profile_excel", _sync)

    @server.tool(
        name="list_findings",
        description=(
            "List paginated diagnostic findings for a run_id stored in memory, optionally "
            "filtered by severity (ERROR/WARN/INFO) and diagnostic code."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def list_findings(
        run_id: str,
        severity: str | None = None,
        code: str | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> CallToolResult:
        def _sync(
            _deadline: Deadline, _tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            eff_page = _require_page(page)
            eff_page_size = _require_positive_int_opt(page_size)
            record = state.run_store.get(run_id)
            if severity is not None and severity.upper() not in _ALLOWED_SEVERITIES:
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            norm_sev = severity.upper() if severity is not None else None
            norm_code = code.strip() if code is not None else None

            raw_findings: Sequence[dict[str, Any]] = ()
            allow_unredacted = False
            if record.extra is not None:
                raw_findings = record.extra.get("findings", ())
                allow_unredacted = bool(record.extra.get("allow_unredacted", False))

            filtered = [
                item
                for item in raw_findings
                if (norm_sev is None or str(item.get("severity", "")).upper() == norm_sev)
                and (norm_code is None or str(item.get("code", "")) == norm_code)
            ]
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "items_complete": record.items_complete,
                "total_findings": len(filtered),
                "findings": filtered,
            }
            return (
                payload,
                "FindingsListResult",
                allow_unredacted,
                "findings",
                eff_page,
                eff_page_size,
                None,
                None,
            )

        return await _invoke_tool(state, "list_findings", _sync)

    @server.tool(
        name="get_run_summary",
        description="Return the redacted summary and items_complete flag for a stored run_id.",
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def get_run_summary(run_id: str) -> CallToolResult:
        def _sync(
            _deadline: Deadline, _tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            record = state.run_store.get(run_id)
            allow_unredacted = (
                bool(record.extra.get("allow_unredacted", False)) if record.extra else False
            )
            findings_tuple: Sequence[dict[str, Any]] = (
                record.extra.get("findings", ()) if record.extra else ()
            )
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "kind": record.kind,
                "items_complete": record.items_complete,
                "total_items": record.total_items,
                "stored_items": len(record.items),
                "findings_count": len(findings_tuple),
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
            return payload, "RunSummary", allow_unredacted, None, 1, None, None, None

        return await _invoke_tool(state, "get_run_summary", _sync)

    @server.tool(
        name="reconcile_three_way",
        description=(
            "Reconcile XML e-invoices, Excel/CSV ledger, and bank statement (3-way). "
            "Enforces --shadow-only on ALL 3 inputs and --read-only when out_dir is supplied."
        ),
        annotations=_WRITABLE_ANNOTATIONS,
    )
    async def reconcile_three_way_tool(
        xml_dir: str,
        ledger: str,
        bank: str,
        profile: str = "auto",
        bank_profile: str = "auto",
        flow_mode: str = "payable",
        early_pay_days: int = 3,
        payment_lag_days: int = 45,
        fee_tol_vnd: str = "11000",
        max_group_size: int = 6,
        max_installments: int = 4,
        out_dir: str | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            from vn_invoice_mcp.bank.loader import load_bank_statement
            from vn_invoice_mcp.bank.profiles import load_bank_profile
            from vn_invoice_mcp.bank.report_3way import write_three_way_reports
            from vn_invoice_mcp.bank.three_way import (
                BankFlowMode,
                ThreeWayConfig,
                reconcile_three_way,
            )

            eff_page = _require_page(page)
            eff_page_size = _require_positive_int_opt(page_size)
            try:
                mode_enum = BankFlowMode(flow_mode.strip().lower())
            except ValueError as exc:
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument"
                ) from exc
            try:
                fee_dec = Decimal(str(fee_tol_vnd).strip())
            except InvalidOperation as exc:
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument"
                ) from exc
            if (
                not fee_dec.is_finite()
                or fee_dec < Decimal("0")
                or early_pay_days < 0
                or payment_lag_days < 0
                or not (2 <= max_group_size <= 12)
                or not (2 <= max_installments <= 12)
            ):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")

            out_target: Path | None = None
            if out_dir is not None:
                out_target, _ = resolve_write_dir(out_dir, state.config)

            # Enforce --shadow-only / redact=off policy on ALL 3 inputs!
            verified = verify_sources_policy([xml_dir, ledger, bank], state.config)
            prof_ledger = (
                _load_optional_profile(profile, state.config)
                if profile.strip().lower() != "auto"
                else None
            )
            src_a, findings_a = _load_recon_side(
                verified.paths[0], verified, None, state.config, deadline
            )
            src_b, findings_b = _load_recon_side(
                verified.paths[1], verified, prof_ledger, state.config, deadline
            )
            deadline.check()
            recon_2way = reconcile_sources(src_a, src_b, config=ReconConfig())

            bank_path = verified.paths[2]
            bank_prof_obj = (
                None if bank_profile.strip().lower() == "auto" else load_bank_profile(bank_profile)
            )
            expected_bank_sha = verified.file_hashes.get(bank_path)
            if expected_bank_sha is not None:
                bank_stmt = run_with_two_pass_hash(
                    bank_path,
                    expected_bank_sha,
                    lambda p: load_bank_statement(p, profile=bank_prof_obj),
                    max_file_bytes=state.config.max_file_bytes,
                )
            else:
                bank_stmt = load_bank_statement(bank_path, profile=bank_prof_obj)
            deadline.check()

            cfg = ThreeWayConfig(
                flow_mode=mode_enum,
                early_pay_days=early_pay_days,
                payment_lag_days=payment_lag_days,
                fee_tol_vnd=fee_dec,
                max_group_size=max_group_size,
                max_installments=max_installments,
            )
            tw_res = reconcile_three_way(recon_2way, bank_stmt, config=cfg)

            report_path_str: str | None = None
            if out_target is not None:
                staging = make_staging_dir(out_target)
                tracker.register(staging)
                written = write_three_way_reports(tw_res, staging, formats=("xlsx",))
                deadline.check()
                commit_staging_dir(staging, out_target)
                tracker.mark_committed(staging)
                xlsx_name = written["xlsx"].name if "xlsx" in written else "three_way_report.xlsx"
                report_path_str = str(out_target / xlsx_name)

            summary_dict = tw_res.summary.model_dump(mode="python")
            match_dicts = [m.model_dump(mode="python") for m in tw_res.matches]
            fee_dicts = [f.model_dump(mode="python") for f in tw_res.bank_fees]
            opp_dicts = [o.model_dump(mode="python") for o in tw_res.opposite_flows]
            all_findings = [
                *[f.model_dump(mode="python") for f in findings_a],
                *[f.model_dump(mode="python") for f in findings_b],
                *[f.model_dump(mode="python") for f in tw_res.findings],
            ]
            record = state.run_store.put(
                kind="three_way",
                summary=summary_dict,
                items=match_dicts,
                report_path=report_path_str,
                extra={
                    "findings": tuple(all_findings),
                    "allow_unredacted": verified.allow_unredacted,
                },
            )
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "items_complete": record.items_complete,
                "bank_code": tw_res.bank_code,
                "account_number": tw_res.account_number,
                "total_matches": len(match_dicts),
                "summary": summary_dict,
                "matches": match_dicts,
                "bank_fees": fee_dicts,
                "opposite_flows": opp_dicts,
                "report_path": report_path_str,
                "findings": all_findings,
                "input_hash": tw_res.input_hash,
            }
            return (
                payload,
                "ThreeWayRunResult",
                verified.allow_unredacted,
                "matches",
                eff_page,
                eff_page_size,
                None,
                None,
            )

        return await _invoke_tool(state, "reconcile_three_way", _sync)

    @server.tool(
        name="reconcile_cnb_payroll",
        description=(
            "Reconcile 2-tier C&B / BHXH payroll (payroll <-> C12-TS / D02-LT <-> batch / bank). "
            "Enforces --shadow-only on ALL inputs, --read-only when out_dir is supplied, and "
            "drops all employee PII and free-text details in strict and partial modes."
        ),
        annotations=_WRITABLE_ANNOTATIONS,
    )
    async def reconcile_cnb_payroll(
        payroll: str,
        period: str,
        c12: str | None = None,
        d02: str | None = None,
        bank: str | None = None,
        batch_payroll: str | None = None,
        region: int = 1,
        bhxh_cap_vnd: str | None = None,
        bhtn_cap_vnd: str | None = None,
        amount_tol_vnd: str = "1000",
        out_dir: str | None = None,
        formats: str = "xlsx,csv,json,md",
        page: int = 1,
        page_size: int | None = None,
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            from typing import Literal, cast

            from vn_invoice_mcp.bank.loader import load_bank_statement
            from vn_invoice_mcp.cnb.engine import reconcile_cnb
            from vn_invoice_mcp.cnb.loader import (
                load_batch_payroll,
                load_c12_summary,
                load_d02_roster,
                load_payroll_sheet,
            )
            from vn_invoice_mcp.cnb.models import CnBConfig
            from vn_invoice_mcp.cnb.report_cnb import (
                CNB_OUTPUT_FILENAMES,
                SUPPORTED_CNB_FORMATS,
                write_cnb_reports,
            )

            eff_page = _require_page(page)
            eff_page_size = _require_positive_int_opt(page_size)
            if region not in (1, 2, 3, 4):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")

            def _opt_dec(raw: str | None) -> Decimal | None:
                if raw is None:
                    return None
                try:
                    d = Decimal(str(raw).strip())
                except InvalidOperation as exc:
                    raise McpToolError(
                        McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument"
                    ) from exc
                if not d.is_finite() or d < Decimal("0"):
                    raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
                return d

            tol_dec = _opt_dec(amount_tol_vnd)
            if tol_dec is None:
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            bhxh_dec = _opt_dec(bhxh_cap_vnd)
            bhtn_dec = _opt_dec(bhtn_cap_vnd)

            fmt_items: list[str] = []
            for part in formats.split(","):
                norm_f = part.strip().lower()
                if not norm_f:
                    continue
                if norm_f not in SUPPORTED_CNB_FORMATS:
                    raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
                if norm_f not in fmt_items:
                    fmt_items.append(norm_f)
            if not fmt_items:
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")

            try:
                cfg = CnBConfig(
                    period=period,
                    region=cast(Literal[1, 2, 3, 4], region),
                    bhxh_cap_vnd=bhxh_dec,
                    bhtn_cap_vnd=bhtn_dec,
                    amount_tol_vnd=tol_dec,
                )
            except ValidationError as exc:
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument"
                ) from exc

            _, _, cap_findings = cfg.resolve_caps()
            if cap_findings:
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="CNB001_UNSUPPORTED_PERIOD_CAP"
                )

            out_target: Path | None = None
            if out_dir is not None:
                out_target, _ = resolve_write_dir(out_dir, state.config)

            raw_inputs: list[str] = [payroll]
            idx_map: dict[str, int] = {"payroll": 0}
            for key, raw_p in (
                ("c12", c12),
                ("d02", d02),
                ("bank", bank),
                ("batch_payroll", batch_payroll),
            ):
                if raw_p is not None:
                    idx_map[key] = len(raw_inputs)
                    raw_inputs.append(raw_p)

            verified = verify_sources_policy(raw_inputs, state.config)
            hash_err = (
                McpErrorCode.E_SHADOW_ONLY
                if state.config.shadow_only
                else McpErrorCode.E_REDACT_DENIED
            )
            payroll_res = _read_with_optional_hash(
                verified.paths[idx_map["payroll"]],
                verified.file_hashes,
                load_payroll_sheet,
                max_file_bytes=state.config.max_file_bytes,
                error_code=hash_err,
            )
            c12_res = (
                _read_with_optional_hash(
                    verified.paths[idx_map["c12"]],
                    verified.file_hashes,
                    load_c12_summary,
                    max_file_bytes=state.config.max_file_bytes,
                    error_code=hash_err,
                )
                if "c12" in idx_map
                else None
            )
            d02_res = (
                _read_with_optional_hash(
                    verified.paths[idx_map["d02"]],
                    verified.file_hashes,
                    load_d02_roster,
                    max_file_bytes=state.config.max_file_bytes,
                    error_code=hash_err,
                )
                if "d02" in idx_map
                else None
            )
            batch_res = (
                _read_with_optional_hash(
                    verified.paths[idx_map["batch_payroll"]],
                    verified.file_hashes,
                    load_batch_payroll,
                    max_file_bytes=state.config.max_file_bytes,
                    error_code=hash_err,
                )
                if "batch_payroll" in idx_map
                else None
            )
            bank_stmt = (
                _read_with_optional_hash(
                    verified.paths[idx_map["bank"]],
                    verified.file_hashes,
                    load_bank_statement,
                    max_file_bytes=state.config.max_file_bytes,
                    error_code=hash_err,
                )
                if "bank" in idx_map
                else None
            )
            deadline.check()

            cnb_res = reconcile_cnb(
                payroll_res.payroll_rows,
                config=cfg,
                c12_summary=c12_res.c12_summary if c12_res is not None else None,
                d02_rows=d02_res.d02_rows if d02_res is not None else (),
                batch_rows=batch_res.batch_rows if batch_res is not None else (),
                bank_statement=bank_stmt,
            )

            report_path_str: str | None = None
            if out_target is not None:
                staging = make_staging_dir(out_target)
                tracker.register(staging)
                written = write_cnb_reports(cnb_res, staging, formats=fmt_items)
                deadline.check()
                commit_staging_dir(staging, out_target)
                tracker.mark_committed(staging)
                first_fmt = "xlsx" if "xlsx" in written else fmt_items[0]
                report_path_str = str(out_target / CNB_OUTPUT_FILENAMES[first_fmt])

            summary_dict = cnb_res.summary.model_dump(mode="python")
            t1_dicts = [x.model_dump(mode="python") for x in cnb_res.tier1_checks]
            t2_dicts = [x.model_dump(mode="python") for x in cnb_res.tier2_insurance]
            pay_dicts = [x.model_dump(mode="python") for x in cnb_res.payroll_payments]
            finding_dicts = [f.model_dump(mode="python") for f in cnb_res.findings]

            record = state.run_store.put(
                kind="cnb",
                summary=summary_dict,
                items=t2_dicts,
                report_path=report_path_str,
                extra={
                    "findings": tuple(finding_dicts),
                    "allow_unredacted": verified.allow_unredacted,
                },
            )
            payload: dict[str, Any] = {
                "run_id": record.run_id,
                "items_complete": record.items_complete,
                "total_items": len(t2_dicts),
                "summary": summary_dict,
                "tier1_checks": t1_dicts,
                "tier2_insurance": t2_dicts,
                "payroll_payments": pay_dicts,
                "report_path": report_path_str,
                "findings": finding_dicts,
                "input_hash": cnb_res.input_hash,
            }
            return (
                payload,
                "CnBRunResult",
                verified.allow_unredacted,
                "tier2_insurance",
                eff_page,
                eff_page_size,
                None,
                None,
            )

        return await _invoke_tool(state, "reconcile_cnb_payroll", _sync)

    @server.tool(
        name="export_accounting_sheet",
        description=(
            "Export XML e-invoices into MISA/Fast import workbook or advisory input VAT schedule. "
            "Enforces --shadow-only (including bank_recon_json) and --read-only when out is set."
        ),
        annotations=_WRITABLE_ANNOTATIONS,
    )
    async def export_accounting_sheet(
        xml_dir: str,
        target: str,
        granularity: str = "line",
        non_cash_threshold_vnd: str = "5000000",
        bank_recon_json: str | None = None,
        out: str | None = None,
    ) -> CallToolResult:
        def _sync(
            deadline: Deadline, tracker: TempDirTracker
        ) -> tuple[
            dict[str, Any],
            str,
            bool,
            str | None,
            int,
            int | None,
            Sequence[str] | None,
            Callable[[], None] | None,
        ]:
            from typing import Literal, cast

            from vn_invoice_mcp.exporters.misa_fast import export_accounting_xlsx
            from vn_invoice_mcp.exporters.models import ExportConfig
            from vn_invoice_mcp.exporters.vat_schedule import (
                export_vat_schedule_xlsx,
                load_three_way_result_json,
            )

            norm_target = target.strip().lower().replace("-", "_")
            if norm_target not in ("misa", "fast", "vat_schedule"):
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="EXP006_UNSUPPORTED_TARGET"
                )
            norm_gran = granularity.strip().lower()
            if norm_gran not in ("line", "invoice"):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
            try:
                thresh_dec = Decimal(str(non_cash_threshold_vnd).strip())
            except InvalidOperation as exc:
                raise McpToolError(
                    McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument"
                ) from exc
            if not thresh_dec.is_finite() or thresh_dec < Decimal("0"):
                raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")

            out_target: Path | None = None
            out_is_xlsx_file = False
            if out is not None:
                if out.strip().lower().endswith(".xlsx"):
                    out_target, _ = resolve_write_path(
                        out, state.config, allowed_extensions=frozenset({".xlsx"})
                    )
                    out_is_xlsx_file = True
                else:
                    out_target, _ = resolve_write_dir(out, state.config)

            verified = verify_sources_policy([xml_dir], state.config)
            three_way_obj = None
            if bank_recon_json is not None:
                resolved_bank_json, bank_root = resolve_read_path(
                    bank_recon_json,
                    state.config,
                    allow_dir=False,
                    extra_extensions=frozenset({".json"}),
                )
                needs_manifest = state.config.shadow_only or (
                    state.config.redact_mode == "off" and not state.config.allow_data_leaves_machine
                )
                bank_json_hashes: dict[Path, str] = {}
                bank_hash_err = (
                    McpErrorCode.E_SHADOW_ONLY
                    if state.config.shadow_only
                    else McpErrorCode.E_REDACT_DENIED
                )
                if needs_manifest:
                    bank_json_hashes = verify_shadow_manifest(
                        resolved_bank_json,
                        bank_root,
                        max_file_bytes=state.config.max_file_bytes,
                        error_code=bank_hash_err,
                    )
                three_way_obj, json_err = _read_with_optional_hash(
                    resolved_bank_json,
                    bank_json_hashes,
                    load_three_way_result_json,
                    max_file_bytes=state.config.max_file_bytes,
                    error_code=bank_hash_err,
                )
                if json_err is not None:
                    raise McpToolError(
                        McpErrorCode.E_INPUT_UNREADABLE,
                        reason_code="EXP007_INVALID_BANK_RECON_JSON",
                    )

            invoices, load_findings, _, _, _, _ = _parse_single_source_path(
                verified.paths[0], verified, state.config, deadline
            )
            deadline.check()

            cfg_target = cast(
                Literal["misa", "fast"], norm_target if norm_target != "vat_schedule" else "misa"
            )
            cfg = ExportConfig(
                target=cfg_target,
                granularity=cast(Literal["line", "invoice"], norm_gran),
                non_cash_threshold_vnd=thresh_dec,
            )
            default_fname = (
                "vat_schedule.xlsx"
                if norm_target == "vat_schedule"
                else f"{norm_target}_import.xlsx"
            )
            out_path_str: str | None = None
            if out_target is not None:
                staging = make_staging_dir(out_target)
                tracker.register(staging)
                staged_xlsx = staging / (out_target.name if out_is_xlsx_file else default_fname)
                if norm_target == "vat_schedule":
                    exp_res = export_vat_schedule_xlsx(
                        invoices,
                        staged_xlsx,
                        config=cfg,
                        three_way_result=three_way_obj,
                    )
                else:
                    exp_res = export_accounting_xlsx(invoices, staged_xlsx, config=cfg)
                deadline.check()
                if out_is_xlsx_file:
                    commit_staging_file(staged_xlsx, out_target, staging)
                    tracker.mark_committed(staging)
                    out_path_str = str(out_target)
                else:
                    commit_staging_dir(staging, out_target)
                    tracker.mark_committed(staging)
                    out_path_str = str(out_target / default_fname)
            else:
                if norm_target == "vat_schedule":
                    exp_res = export_vat_schedule_xlsx(
                        invoices,
                        None,
                        config=cfg,
                        three_way_result=three_way_obj,
                    )
                else:
                    exp_res = export_accounting_xlsx(invoices, None, config=cfg)

            all_findings = [
                *[f.model_dump(mode="python") for f in load_findings],
                *[f.model_dump(mode="python") for f in exp_res.findings],
            ]
            summary_payload: dict[str, Any] = {
                "target": exp_res.target,
                "granularity": exp_res.granularity,
                "verification_status": exp_res.verification_status,
                "non_cash_threshold_vnd": thresh_dec,
                "invoice_count": exp_res.invoice_count,
                "row_count": exp_res.row_count,
                "flagged_non_cash_count": exp_res.flagged_non_cash_count,
                "total_before_tax_vnd": exp_res.total_before_tax_vnd,
                "total_tax_vnd": exp_res.total_tax_vnd,
                "total_payable_vnd": exp_res.total_payable_vnd,
                "out_path": out_path_str,
                "findings": all_findings,
            }
            record = state.run_store.put(
                kind="export_accounting",
                summary=summary_payload,
                items=[],
                report_path=out_path_str,
                extra={
                    "findings": tuple(all_findings),
                    "allow_unredacted": verified.allow_unredacted,
                },
            )
            payload = {"run_id": record.run_id, **summary_payload}
            return (
                payload,
                "ExportAccountingResult",
                verified.allow_unredacted,
                None,
                1,
                None,
                None,
                None,
            )

        return await _invoke_tool(state, "export_accounting_sheet", _sync)
