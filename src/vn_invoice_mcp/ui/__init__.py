"""Headless UI core and IPC job protocol exports (zero tkinter/ctypes imports)."""

from __future__ import annotations

from vn_invoice_mcp.ui.controller import (
    ClassifiedPaths,
    UiController,
    UiEvent,
    UiProgressEvent,
    UiResultEvent,
    classify_dropped_paths,
    load_builtin_profile,
)
from vn_invoice_mcp.ui.job_protocol import (
    ALLOWED_OPEN_EXTENSIONS,
    BUILTIN_PROFILE_CHOICES,
    JOB_SCHEMA_VERSION,
    MAX_JOB_REQUEST_BYTES,
    JobAction,
    JobProtocolError,
    JobRequest,
    JobResult,
    SafeFileOpener,
    read_job_request,
    write_job_result,
)

__all__ = [
    "ALLOWED_OPEN_EXTENSIONS",
    "BUILTIN_PROFILE_CHOICES",
    "JOB_SCHEMA_VERSION",
    "MAX_JOB_REQUEST_BYTES",
    "ClassifiedPaths",
    "JobAction",
    "JobProtocolError",
    "JobRequest",
    "JobResult",
    "SafeFileOpener",
    "UiController",
    "UiEvent",
    "UiProgressEvent",
    "UiResultEvent",
    "classify_dropped_paths",
    "load_builtin_profile",
    "read_job_request",
    "write_job_result",
]
