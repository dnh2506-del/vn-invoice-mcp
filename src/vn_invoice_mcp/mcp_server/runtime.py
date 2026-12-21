"""Non-blocking concurrency gate, cooperative deadline, and worker-thread temp cleanup.

Python thread cancellation limit:
- `anyio.fail_after` cancels the awaiting coroutine on timeout, NOT an OS worker thread already
  running synchronous Python/C code. Therefore every staging directory (`.vninv_tmp_<token>`) is
  registered with `TempDirTracker` and cleaned up in a `try ... finally` block INSIDE the sync
  worker thread (after all file handles are closed), avoiding Windows `WinError 32` locking errors.
- `on_commit` runs ONLY on the event loop after the worker completes within the deadline; timed-out
  or cancelled calls never commit into `RunStore`.
"""

from __future__ import annotations

import functools
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import anyio
import anyio.to_thread

from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError, map_exception_to_error

_T = TypeVar("_T")
_NS_PER_MS = 1_000_000
_NS_PER_SEC = 1_000_000_000


class Deadline:
    """Cooperative monotonic deadline using integer nanoseconds (`time.perf_counter_ns`)."""

    def __init__(
        self,
        timeout_seconds: int,
        *,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
    ) -> None:
        self._clock_ns = clock_ns
        self._start_ns = clock_ns()
        self._deadline_ns = self._start_ns + timeout_seconds * _NS_PER_SEC

    def check(self) -> None:
        """Raise `McpToolError(E_TIMEOUT)` if the cooperative deadline has elapsed."""
        if self._clock_ns() >= self._deadline_ns:
            raise McpToolError(McpErrorCode.E_TIMEOUT)

    def elapsed_ms(self) -> int:
        """Return integer elapsed milliseconds since creation."""
        delta = self._clock_ns() - self._start_ns
        return max(0, delta // _NS_PER_MS)

    def remaining_ms(self) -> int:
        """Return integer remaining milliseconds before deadline (clamped >= 0)."""
        delta = self._deadline_ns - self._clock_ns()
        return max(0, delta // _NS_PER_MS)


class TempDirTracker:
    """Tracks uncommitted `.vninv_tmp_<token>` staging dirs for safe worker-thread cleanup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dirs: set[Path] = set()

    def register(self, staging_dir: Path) -> Path:
        """Register a staging directory created inside the worker thread."""
        with self._lock:
            self._dirs.add(staging_dir)
        return staging_dir

    def mark_committed(self, staging_dir: Path) -> None:
        """Mark a staging directory as successfully renamed to its final target."""
        with self._lock:
            self._dirs.discard(staging_dir)

    def cleanup_uncommitted(self) -> None:
        """Remove all uncommitted staging directories (call from worker `finally`)."""
        with self._lock:
            pending = sorted(self._dirs, key=lambda p: p.as_posix())
            self._dirs.clear()
        for path in pending:
            shutil.rmtree(path, ignore_errors=True)


class ToolRuntime:
    """Enforces non-blocking concurrency (`E_BUSY`), timeouts (`E_TIMEOUT`), and safe commit."""

    def __init__(self, config: McpServerConfig) -> None:
        self._timeout_seconds = config.tool_timeout_seconds
        self._semaphore = anyio.Semaphore(config.max_concurrent_tools)

    @property
    def timeout_seconds(self) -> int:
        """Configured per-tool timeout in whole seconds."""
        return self._timeout_seconds

    async def execute(
        self,
        sync_fn: Callable[[Deadline, TempDirTracker], _T],
        *,
        on_commit: Callable[[_T], None] | None = None,
        timeout_seconds: int | None = None,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
    ) -> _T:
        """Acquire slot without waiting, run `sync_fn` in worker thread under timeout."""
        try:
            self._semaphore.acquire_nowait()
        except anyio.WouldBlock as exc:
            raise McpToolError(McpErrorCode.E_BUSY) from exc

        effective_timeout = self._timeout_seconds if timeout_seconds is None else timeout_seconds
        deadline = Deadline(effective_timeout, clock_ns=clock_ns)
        tracker = TempDirTracker()

        def _worker() -> _T:
            try:
                result = sync_fn(deadline, tracker)
                deadline.check()
                return result
            finally:
                # Always clean uncommitted staging dirs INSIDE the worker thread
                # after file handles close to prevent Windows WinError 32.
                tracker.cleanup_uncommitted()

        try:
            with anyio.fail_after(effective_timeout):
                outcome = await anyio.to_thread.run_sync(functools.partial(_worker))
            deadline.check()
            if on_commit is not None:
                on_commit(outcome)
            return outcome
        except TimeoutError as exc:
            raise McpToolError(McpErrorCode.E_TIMEOUT) from exc
        except McpToolError:
            raise
        except Exception as exc:
            raise map_exception_to_error(exc) from exc
        finally:
            self._semaphore.release()
