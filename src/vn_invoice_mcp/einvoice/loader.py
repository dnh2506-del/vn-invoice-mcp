"""Safe e-invoice loader: files, directories, globs, ZIP (one nested level), bounded and ordered.

Hostile archives are blocked with `P008` (zip bomb, zip-slip, absolute/drive paths, too many
files, excessive total size or ratio, nested depth); oversize XML with `P002`; I/O faults with
`P009`. Output order is deterministic (sorted by path) regardless of `workers`.
"""

from __future__ import annotations

import glob
import io
import os
import re
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.einvoice.parser import ParseOutcome, parse_invoice_bytes
from vn_invoice_mcp.einvoice.xml_safe import DEFAULT_MAX_BYTES, XmlLimits
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import Invoice

_GLOB_CHARS = re.compile(r"[*?\[]")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_RATIO_MIN_SIZE = 64 * 1024
_BATCH_PER_WORKER = 32


@dataclass(frozen=True, slots=True)
class ZipLimits:
    """Archive safety limits (defaults follow spec §6.1)."""

    max_total_bytes: int = 1024 * 1024 * 1024
    max_files: int = 100_000
    max_ratio: int = 100
    max_member_bytes: int = DEFAULT_MAX_BYTES
    max_nested_depth: int = 1


@dataclass(frozen=True, slots=True)
class LoadOptions:
    """Loader configuration."""

    recursive: bool = True
    xml_limits: XmlLimits = field(default_factory=XmlLimits)
    zip_limits: ZipLimits = field(default_factory=ZipLimits)
    workers: int = 1
    verify_signature: bool = False


@dataclass(frozen=True, slots=True)
class LoadReport:
    """Aggregated loader result. `findings` hold file-level problems (no invoice produced)."""

    invoices: tuple[Invoice, ...]
    findings: tuple[Finding, ...]
    files_seen: int
    xml_files: int
    skipped_non_xml: int
    failed_files: tuple[str, ...]


@dataclass(slots=True)
class _ZipState:
    total_bytes: int = 0
    file_count: int = 0
    halted: bool = False


@dataclass(frozen=True, slots=True)
class _Item:
    label: str
    data: bytes | None
    finding: Finding | None = None


@dataclass(slots=True)
class _Counters:
    files_seen: int = 0
    skipped: int = 0


def _zip_blocked(label: str, reason: str, **evidence: str) -> Finding:
    return build_finding(
        "P008_ZIP_SECURITY_BLOCKED",
        evidence={"reason": reason, **evidence},
        source_ref=label,
    )


def _unsafe_member_name(name: str) -> bool:
    normalized = name.replace("\\", "/")
    if "\x00" in normalized or normalized.startswith("/") or _DRIVE_RE.match(normalized):
        return True
    return any(part == ".." for part in normalized.split("/"))


def _read_bounded(stream: IO[bytes], limit: int) -> bytes:
    return stream.read(limit + 1)


def _expand_zip(
    data: bytes,
    label: str,
    limits: ZipLimits,
    state: _ZipState,
    counters: _Counters,
    depth: int,
) -> Iterator[_Item]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        yield _Item(
            label,
            None,
            build_finding(
                "P009_FILE_READ_ERROR",
                evidence={"reason": "bad_zip", "detail": type(exc).__name__},
                source_ref=label,
            ),
        )
        return

    with archive:
        members = sorted(
            (info for info in archive.infolist() if not info.is_dir()),
            key=lambda info: info.filename,
        )
        for info in members:
            if state.halted:
                return
            member_label = f"{label}!/{info.filename}"
            state.file_count += 1
            if state.file_count > limits.max_files:
                state.halted = True
                yield _Item(
                    member_label,
                    None,
                    _zip_blocked(member_label, "too_many_files", limit=str(limits.max_files)),
                )
                return
            if _unsafe_member_name(info.filename):
                yield _Item(
                    member_label, None, _zip_blocked(member_label, "path_traversal_or_absolute")
                )
                continue
            ratio_exceeded = (
                info.file_size > _RATIO_MIN_SIZE
                and info.file_size > max(info.compress_size, 1) * limits.max_ratio
            )
            if ratio_exceeded:
                yield _Item(
                    member_label,
                    None,
                    _zip_blocked(member_label, "compression_ratio", limit=str(limits.max_ratio)),
                )
                continue
            suffix = Path(info.filename).suffix.lower()
            if suffix not in {".xml", ".zip"}:
                counters.files_seen += 1
                counters.skipped += 1
                continue
            if suffix == ".zip" and depth + 1 > limits.max_nested_depth:
                yield _Item(member_label, None, _zip_blocked(member_label, "nested_depth"))
                continue
            remaining_total = max(limits.max_total_bytes - state.total_bytes, 0)
            read_cap = min(limits.max_member_bytes, remaining_total)
            try:
                with archive.open(info) as stream:
                    payload = _read_bounded(stream, read_cap)
            except (
                zipfile.BadZipFile,
                RuntimeError,
                NotImplementedError,
                zlib.error,
                EOFError,
                OSError,
            ) as exc:
                yield _Item(
                    member_label,
                    None,
                    build_finding(
                        "P009_FILE_READ_ERROR",
                        evidence={"reason": "zip_member_unreadable", "detail": type(exc).__name__},
                        source_ref=member_label,
                    ),
                )
                continue
            if len(payload) > limits.max_member_bytes:
                yield _Item(
                    member_label,
                    None,
                    build_finding(
                        "P002_XML_SECURITY_BLOCKED",
                        evidence={"reason": "size_limit", "limit": str(limits.max_member_bytes)},
                        source_ref=member_label,
                    ),
                )
                continue
            if (
                len(payload) > _RATIO_MIN_SIZE
                and len(payload) > max(info.compress_size, 1) * limits.max_ratio
            ):
                yield _Item(
                    member_label,
                    None,
                    _zip_blocked(member_label, "compression_ratio", limit=str(limits.max_ratio)),
                )
                continue
            state.total_bytes += len(payload)
            if state.total_bytes > limits.max_total_bytes:
                state.halted = True
                yield _Item(
                    member_label,
                    None,
                    _zip_blocked(member_label, "total_size", limit=str(limits.max_total_bytes)),
                )
                return
            counters.files_seen += 1
            if suffix == ".zip":
                yield from _expand_zip(payload, member_label, limits, state, counters, depth + 1)
            else:
                yield _Item(member_label, payload)


def _read_file(path: Path, label: str, limits: XmlLimits) -> _Item:
    try:
        size = path.stat().st_size
        if size > limits.max_bytes:
            return _Item(
                label,
                None,
                build_finding(
                    "P002_XML_SECURITY_BLOCKED",
                    evidence={
                        "reason": "size_limit",
                        "size": str(size),
                        "limit": str(limits.max_bytes),
                    },
                    source_ref=label,
                ),
            )
        return _Item(label, path.read_bytes())
    except OSError as exc:
        return _Item(
            label,
            None,
            build_finding(
                "P009_FILE_READ_ERROR",
                evidence={"reason": "io_error", "detail": type(exc).__name__},
                source_ref=label,
            ),
        )


def _collect_paths(inputs: Sequence[str | Path], recursive: bool) -> tuple[list[Path], list[_Item]]:
    paths: dict[str, Path] = {}
    missing: list[_Item] = []
    for entry in inputs:
        raw = str(entry)
        path = Path(raw)
        if path.is_dir():
            if recursive:
                for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
                    dirnames.sort()
                    for name in sorted(filenames):
                        found = Path(dirpath) / name
                        paths[found.as_posix()] = found
            else:
                for child in sorted(path.iterdir()):
                    if child.is_file():
                        paths[child.as_posix()] = child
        elif path.is_file():
            paths[path.as_posix()] = path
        elif _GLOB_CHARS.search(raw):
            for match in sorted(glob.glob(raw, recursive=True)):
                matched = Path(match)
                if matched.is_file():
                    paths[matched.as_posix()] = matched
        else:
            missing.append(
                _Item(
                    path.as_posix(),
                    None,
                    build_finding(
                        "P009_FILE_READ_ERROR",
                        evidence={"reason": "not_found"},
                        source_ref=path.as_posix(),
                    ),
                )
            )
    return [paths[key] for key in sorted(paths)], missing


def _iter_items(
    inputs: Sequence[str | Path], options: LoadOptions, counters: _Counters
) -> Iterator[_Item]:
    paths, missing = _collect_paths(inputs, options.recursive)
    yield from missing
    for path in paths:
        label = path.as_posix()
        suffix = path.suffix.lower()
        counters.files_seen += 1
        if suffix == ".xml":
            yield _read_file(path, label, options.xml_limits)
        elif suffix == ".zip":
            item = _read_file(path, label, XmlLimits(max_bytes=options.zip_limits.max_total_bytes))
            if item.data is None:
                yield item
            else:
                yield from _expand_zip(
                    item.data, label, options.zip_limits, _ZipState(), counters, depth=0
                )
        else:
            counters.skipped += 1


def _parse_task(args: tuple[str, bytes, XmlLimits, bool]) -> ParseOutcome:
    label, data, limits, verify = args
    return parse_invoice_bytes(data, file=label, limits=limits, verify_signature=verify)


def load_invoices(inputs: Sequence[str | Path], options: LoadOptions | None = None) -> LoadReport:
    """Load, safely parse and aggregate invoices. Never raises on bad input data."""
    opts = options if options is not None else LoadOptions()
    counters = _Counters()
    invoices: list[Invoice] = []
    findings: list[Finding] = []
    failed: list[str] = []
    xml_files = 0

    def consume(label: str, outcome: ParseOutcome) -> None:
        if outcome.invoices:
            invoices.extend(outcome.invoices)
        else:
            findings.extend(outcome.findings)
            failed.append(label)

    pending: list[_Item] = []
    executor: ProcessPoolExecutor | None = None
    batch_size = max(opts.workers, 1) * _BATCH_PER_WORKER

    def flush() -> None:
        nonlocal executor
        if not pending:
            return
        tasks = [
            (item.label, item.data, opts.xml_limits, opts.verify_signature)
            for item in pending
            if item.data is not None
        ]
        if opts.workers > 1:
            if executor is None:
                executor = ProcessPoolExecutor(max_workers=opts.workers)
            results = list(executor.map(_parse_task, tasks, chunksize=8))
        else:
            results = [_parse_task(task) for task in tasks]
        for task, outcome in zip(tasks, results, strict=True):
            consume(task[0], outcome)
        pending.clear()

    try:
        for item in _iter_items(inputs, opts, counters):
            if item.finding is not None or item.data is None:
                flush()
                if item.finding is not None:
                    findings.append(item.finding)
                failed.append(item.label)
                continue
            xml_files += 1
            pending.append(item)
            if len(pending) >= batch_size:
                flush()
        flush()
    finally:
        if executor is not None:
            executor.shutdown()

    if counters.skipped:
        findings.append(
            build_finding(
                "L001_SKIPPED_NON_XML",
                evidence={"count": str(counters.skipped)},
                message_vi=f"Đã bỏ qua {counters.skipped} file không phải XML.",
                message_en=f"Skipped {counters.skipped} non-XML file(s).",
            )
        )
    return LoadReport(
        invoices=tuple(invoices),
        findings=tuple(findings),
        files_seen=counters.files_seen,
        xml_files=xml_files,
        skipped_non_xml=counters.skipped,
        failed_files=tuple(failed),
    )
