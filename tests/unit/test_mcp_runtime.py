"""Tests for MCP non-blocking runtime, deadlines, worker temp cleanup, RunStore & audit log."""

from __future__ import annotations

import io
import json
import socket
import threading
import time
from pathlib import Path

import anyio
import pytest
import pytest_socket

from vn_invoice_mcp.mcp_server.audit_log import McpAuditLogger
from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.run_store import RunStore, generate_run_id, validate_run_id
from vn_invoice_mcp.mcp_server.runtime import Deadline, TempDirTracker, ToolRuntime


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _cfg(tmp_path: Path, **kwargs: object) -> McpServerConfig:
    root = tmp_path / "data"
    root.mkdir(exist_ok=True)
    return McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", **kwargs)  # type: ignore[arg-type]


@pytest.mark.anyio
@pytest.mark.allow_hosts(["127.0.0.1", "::1"])
@pytest.mark.security
async def test_async_loopback_keeps_external_network_blocked(tmp_path: Path) -> None:
    # Sanity proof: only loopback is allowed for ProactorEventLoop self-pipe on Windows.
    with pytest.raises(pytest_socket.SocketConnectBlockedError):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect(("1.1.1.1", 80))

    runtime = ToolRuntime(_cfg(tmp_path))
    result = await runtime.execute(lambda _d, _t: "ok")
    assert result == "ok"


@pytest.mark.anyio
@pytest.mark.allow_hosts(["127.0.0.1", "::1"])
@pytest.mark.security
async def test_runtime_semaphore_returns_e_busy_immediately(tmp_path: Path) -> None:
    runtime = ToolRuntime(_cfg(tmp_path, max_concurrent_tools=1, tool_timeout_seconds=5))
    entered = threading.Event()
    release_worker = threading.Event()

    def _blocking_job(_deadline: Deadline, _tracker: TempDirTracker) -> str:
        entered.set()
        release_worker.wait(timeout=3)
        return "done"

    async def _run_first(holder: list[str]) -> None:
        holder.append(await runtime.execute(_blocking_job))

    holder: list[str] = []
    async with anyio.create_task_group() as tg:
        tg.start_soon(_run_first, holder)
        while not entered.is_set():
            await anyio.sleep(0.01)

        start = time.perf_counter_ns()
        with pytest.raises(McpToolError) as exc_info:
            await runtime.execute(lambda _d, _t: "second")
        elapsed_ms = (time.perf_counter_ns() - start) // 1_000_000
        assert exc_info.value.code == McpErrorCode.E_BUSY
        assert elapsed_ms < 500  # Must fail immediately without waiting for slot.

        release_worker.set()

    assert holder == ["done"]


@pytest.mark.anyio
@pytest.mark.allow_hosts(["127.0.0.1", "::1"])
@pytest.mark.security
async def test_runtime_timeout_cleans_staging_in_worker_and_skips_commit(tmp_path: Path) -> None:
    runtime = ToolRuntime(_cfg(tmp_path, tool_timeout_seconds=1))
    staging_ref: list[Path] = []
    committed: list[str] = []
    worker_done = threading.Event()

    def _slow_job(_deadline: Deadline, tracker: TempDirTracker) -> str:
        staging = tmp_path / ".vninv_tmp_timeout_test"
        staging.mkdir()
        (staging / "partial.txt").write_text("temp", encoding="utf-8")
        tracker.register(staging)
        staging_ref.append(staging)
        time.sleep(1.3)
        return "late"

    def _wrapped(deadline: Deadline, tracker: TempDirTracker) -> str:
        try:
            return _slow_job(deadline, tracker)
        finally:
            worker_done.set()

    with pytest.raises(McpToolError) as exc_info:
        await runtime.execute(_wrapped, on_commit=lambda v: committed.append(v))
    assert exc_info.value.code == McpErrorCode.E_TIMEOUT
    assert committed == []  # Timed-out execution must never commit to RunStore.

    worker_done.wait(timeout=3)
    # Wait briefly for worker finally cleanup to complete.
    for _ in range(30):
        if staging_ref and not staging_ref[0].exists():
            break
        await anyio.sleep(0.05)
    assert staging_ref and not staging_ref[0].exists()


@pytest.mark.anyio
@pytest.mark.allow_hosts(["127.0.0.1", "::1"])
@pytest.mark.unit
async def test_runtime_commit_and_error_mapping(tmp_path: Path) -> None:
    runtime = ToolRuntime(_cfg(tmp_path, tool_timeout_seconds=5))
    committed: list[str] = []
    val = await runtime.execute(lambda _d, _t: "ok", on_commit=committed.append)
    assert val == "ok"
    assert committed == ["ok"]
    assert runtime.timeout_seconds == 5

    # Staging dir marked committed is NOT deleted.
    keep_dir = tmp_path / "committed_dir"
    keep_dir.mkdir()

    def _keep(_d: Deadline, tracker: TempDirTracker) -> str:
        tracker.register(keep_dir)
        tracker.mark_committed(keep_dir)
        return "kept"

    assert await runtime.execute(_keep) == "kept"
    assert keep_dir.exists()

    # Unexpected exception mapped cleanly without leaking str(exc).
    def _boom(_d: Deadline, _t: TempDirTracker) -> str:
        raise RuntimeError("TOP_SECRET_BOOM")

    with pytest.raises(McpToolError) as exc_info:
        await runtime.execute(_boom)
    assert exc_info.value.code == McpErrorCode.E_INTERNAL
    assert "TOP_SECRET_BOOM" not in str(exc_info.value)

    # Deadline helper math uses integers only.
    ticks = iter([1_000_000_000, 1_500_000_000, 3_500_000_000, 3_500_000_000])
    dl = Deadline(2, clock_ns=lambda: next(ticks))
    assert dl.elapsed_ms() == 500
    assert dl.remaining_ms() == 0
    with pytest.raises(McpToolError) as dl_exc:
        dl.check()
    assert dl_exc.value.code == McpErrorCode.E_TIMEOUT


@pytest.mark.security
def test_run_store_lru_validation_items_complete_and_clear() -> None:
    with pytest.raises(McpToolError):
        RunStore(max_runs=0, max_run_items=10)

    store = RunStore(max_runs=2, max_run_items=3)
    assert store.max_runs == 2
    assert store.max_run_items == 3

    for bad_id in (
        "",
        "short",
        "a" * 21,
        "a" * 23,
        "bad/char!!!!!!!!!!!!!!",
        "../etc/passwd123456789",
    ):
        with pytest.raises(McpToolError) as exc_info:
            validate_run_id(bad_id)
        assert exc_info.value.code == McpErrorCode.E_BAD_ARGUMENT

    r1 = store.put(kind="recon", summary={"total": 5}, items=[{"i": i} for i in range(5)])
    assert len(r1.run_id) == 22
    assert r1.total_items == 5
    assert len(r1.items) == 3
    assert r1.items_complete is False
    assert r1.summary["total"] == 5

    with pytest.raises(McpToolError) as exc_info:
        store.require_complete(r1.run_id)
    assert exc_info.value.code == McpErrorCode.E_RUN_INCOMPLETE

    r2 = store.put(kind="audit", summary={"total": 2}, items=[{"i": 1}, {"i": 2}])
    assert store.require_complete(r2.run_id).items_complete is True

    # Access r1 so r2 becomes LRU and gets evicted by r3.
    _ = store.get(r1.run_id)
    r3 = store.put(kind="parse", summary={"total": 1}, items=[{"i": 1}])
    assert len(store) == 2
    with pytest.raises(McpToolError) as exc_info:
        store.get(r2.run_id)
    assert exc_info.value.code == McpErrorCode.E_RUN_NOT_FOUND
    assert store.get(r3.run_id).kind == "parse"

    # Explicit valid run_id overwrite moves to end cleanly.
    fixed_id = generate_run_id()
    store.put(kind="parse", summary={"v": 1}, items=[], run_id=fixed_id)
    store.put(kind="parse", summary={"v": 2}, items=[], run_id=fixed_id)
    assert store.get(fixed_id).summary["v"] == 2

    store.clear()
    assert len(store) == 0


@pytest.mark.security
def test_audit_log_emits_only_five_keys_and_whitelists_tool_name() -> None:
    buf = io.StringIO()
    ticks = iter([10_000_000, 35_000_000])
    logger = McpAuditLogger(stream=buf, clock_ns=lambda: next(ticks))

    t0 = logger.start_ns()
    dur = logger.elapsed_ms(t0)
    entry = logger.emit(
        tool_name="parse_einvoice_dir",
        duration_ms=dur,
        response_bytes=1234,
        truncated=False,
        error_code=None,
    )
    assert entry.duration_ms == 25
    payload = json.loads(buf.getvalue().strip())
    assert set(payload.keys()) == {
        "tool_name",
        "duration_ms",
        "response_bytes",
        "truncated",
        "error_code",
    }
    assert payload["tool_name"] == "parse_einvoice_dir"

    buf2 = io.StringIO()
    logger2 = McpAuditLogger(stream=buf2)
    logger2.emit(
        tool_name="secret_customer_name_injected",
        duration_ms=1,
        response_bytes=50,
        truncated=True,
        error_code="E_PATH_DENIED",
    )
    payload2 = json.loads(buf2.getvalue().strip())
    assert payload2["tool_name"] == "unknown"
    assert payload2["error_code"] == "E_PATH_DENIED"
