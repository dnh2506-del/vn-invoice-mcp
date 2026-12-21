"""RAM-only bounded LRU store for MCP tool run results (zero disk persistence)."""

from __future__ import annotations

import re
import secrets
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")


def validate_run_id(run_id: str) -> str:
    """Validate that `run_id` matches the 22-character URL-safe token format."""
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_run_id")
    return run_id


def generate_run_id() -> str:
    """Generate a cryptographically random 22-character URL-safe run identifier."""
    return secrets.token_urlsafe(16)


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Immutable in-memory snapshot of a completed tool run.

    `summary` is ALWAYS computed over the FULL result before truncating `items` to
    `max_run_items`. When truncated, `items_complete` is `False`, causing detail lookups
    such as `explain_difference` or `audit_invoice_math(run_id=...)` to return
    `E_RUN_INCOMPLETE`.
    """

    run_id: str
    kind: str
    summary: dict[str, Any]
    items: tuple[dict[str, Any], ...]
    total_items: int
    items_complete: bool
    report_path: str | None = None
    extra: dict[str, Any] | None = None


class RunStore:
    """Thread-safe bounded LRU run store residing exclusively in RAM."""

    def __init__(self, *, max_runs: int = 16, max_run_items: int = 5_000) -> None:
        if max_runs < 1 or max_run_items < 1:
            raise McpToolError(McpErrorCode.E_BAD_ARGUMENT, reason_code="invalid_argument")
        self._max_runs = max_runs
        self._max_run_items = max_run_items
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, RunRecord] = OrderedDict()

    @property
    def max_runs(self) -> int:
        """Maximum number of run records retained simultaneously."""
        return self._max_runs

    @property
    def max_run_items(self) -> int:
        """Maximum number of detail items retained per run record."""
        return self._max_run_items

    def put(
        self,
        *,
        kind: str,
        summary: dict[str, Any],
        items: Sequence[dict[str, Any]],
        report_path: str | None = None,
        extra: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> RunRecord:
        """Store a run snapshot in RAM, evicting least-recently-used runs when full."""
        rid = generate_run_id() if run_id is None else validate_run_id(run_id)
        total = len(items)
        items_complete = total <= self._max_run_items
        stored_items = tuple(items[: self._max_run_items])
        record = RunRecord(
            run_id=rid,
            kind=kind,
            summary=dict(summary),
            items=stored_items,
            total_items=total,
            items_complete=items_complete,
            report_path=report_path,
            extra=dict(extra) if extra is not None else None,
        )
        with self._lock:
            if rid in self._entries:
                self._entries.move_to_end(rid)
            self._entries[rid] = record
            while len(self._entries) > self._max_runs:
                self._entries.popitem(last=False)
        return record

    def get(self, run_id: str) -> RunRecord:
        """Look up a run by validated ID and promote it to most-recently-used."""
        rid = validate_run_id(run_id)
        with self._lock:
            record = self._entries.get(rid)
            if record is None:
                raise McpToolError(McpErrorCode.E_RUN_NOT_FOUND)
            self._entries.move_to_end(rid)
            return record

    def require_complete(self, run_id: str) -> RunRecord:
        """Return a run record only if its detail items were NOT truncated."""
        record = self.get(run_id)
        if not record.items_complete:
            raise McpToolError(McpErrorCode.E_RUN_INCOMPLETE)
        return record

    def clear(self) -> None:
        """Drop all stored runs from RAM immediately (intended for shutdown `finally`)."""
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
