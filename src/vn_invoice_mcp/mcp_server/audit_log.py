"""Zero-leak single-line JSON audit logger writing exclusively to `stderr`."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

ALLOWED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "parse_einvoice_dir",
        "audit_invoice_math",
        "reconcile_excel_xml",
        "generate_shadow_data",
        "explain_difference",
        "profile_excel",
        "list_findings",
        "get_run_summary",
    }
)
_NS_PER_MS = 1_000_000


@dataclass(frozen=True, slots=True)
class AuditLogEntry:
    """Strict 5-key MCP audit record containing zero business data, paths, or error text."""

    tool_name: str
    duration_ms: int
    response_bytes: int
    truncated: bool
    error_code: str | None

    def to_json_line(self) -> str:
        """Serialize to a compact single-line JSON string."""
        payload = {
            "tool_name": self.tool_name,
            "duration_ms": self.duration_ms,
            "response_bytes": self.response_bytes,
            "truncated": self.truncated,
            "error_code": self.error_code,
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class McpAuditLogger:
    """Thread-safe JSON-line logger emitting strictly to `stderr` (never `stdout`)."""

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
    ) -> None:
        self._stream = stream
        self._clock_ns = clock_ns
        self._lock = threading.Lock()

    def start_ns(self) -> int:
        """Capture an integer nanosecond timestamp via `perf_counter_ns`."""
        return self._clock_ns()

    def elapsed_ms(self, start_ns: int) -> int:
        """Return integer elapsed milliseconds since `start_ns`."""
        return max(0, (self._clock_ns() - start_ns) // _NS_PER_MS)

    def emit(
        self,
        *,
        tool_name: str,
        duration_ms: int,
        response_bytes: int,
        truncated: bool,
        error_code: str | None = None,
    ) -> AuditLogEntry:
        """Write one sanitized JSON audit line to `stderr`."""
        safe_name = tool_name if tool_name in ALLOWED_TOOL_NAMES else "unknown"
        entry = AuditLogEntry(
            tool_name=safe_name,
            duration_ms=max(0, int(duration_ms)),
            response_bytes=max(0, int(response_bytes)),
            truncated=bool(truncated),
            error_code=error_code,
        )
        line = entry.to_json_line() + "\n"
        target = sys.stderr if self._stream is None else self._stream
        with self._lock:
            target.write(line)
            target.flush()
        return entry
