"""Cross-platform path sandbox, no-overwrite write guards, and pre-loader ZIP checks.

Security notes & known limits:
- Pure raw-path validators run identically on Windows and Linux without touching the filesystem.
- Python 3.11-3.15 compatible: uses `os.lstat` + `FILE_ATTRIBUTE_REPARSE_POINT` (never
  `Path.is_junction()` or `os.path.isjunction()`), and a self-written Windows reserved-device
  table (never deprecated/removed `PurePath.is_reserved()`).
- TOCTOU limit: path checks reduce race windows significantly, and callers reading single files
  should prefer single-read bounded bytes (`manifest_guard.read_verified_bytes`) or two-pass hash
  verification (`manifest_guard.run_with_two_pass_hash`). Full kernel-level race elimination
  requires OS directory-handle confinement (`openat` / `O_NOFOLLOW`), which Python does not expose
  uniformly on Windows.
"""

from __future__ import annotations

import io
import os
import re
import secrets
import stat
import unicodedata
import zipfile
import zlib
from pathlib import Path

from vn_invoice_mcp.einvoice.loader import _RATIO_MIN_SIZE, ZipLimits
from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.shadow.manifest import MANIFEST_FILENAME

TMP_DIR_PREFIX = ".vninv_tmp_"
ALLOWED_READ_EXTENSIONS: frozenset[str] = frozenset(
    {".xml", ".xlsx", ".xlsm", ".xls", ".csv", ".zip"}
)
WINDOWS_DEVICE_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]$")
_ZIP_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_READ_CHUNK_BYTES = 64 * 1024
_FILE_ATTRIBUTE_REPARSE_POINT = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _has_forbidden_control_or_format(raw: str) -> bool:
    return any(ch == "\x00" or unicodedata.category(ch) in {"Cc", "Cf"} for ch in raw)


def _is_windows_device_segment(segment: str) -> bool:
    stripped = segment.rstrip(" .")
    if not stripped:
        return False
    base = stripped.split(".", 1)[0].rstrip(" ").upper()
    return base in WINDOWS_DEVICE_NAMES


def _split_raw_segments(raw: str) -> list[str]:
    return [part for part in re.split(r"[\\/]+", raw) if part]


def validate_raw_path(raw: str) -> None:
    """Validate raw input path string identically on Windows and Linux (no I/O)."""
    if not raw or not raw.strip():
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="empty_path")

    if _has_forbidden_control_or_format(raw):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="control_or_format_char")

    if raw.startswith(("\\\\", "//")):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="unc_or_device_path")

    colon_count = raw.count(":")
    if colon_count > 1:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="ntfs_ads")
    if colon_count == 1:
        is_drive = (
            len(raw) >= 3
            and raw[1] == ":"
            and bool(_DRIVE_LETTER_RE.fullmatch(raw[0]))
            and raw[2] in {"/", "\\"}
        )
        if not is_drive:
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="ntfs_ads")

    path_body = raw[3:] if colon_count == 1 else raw
    for segment in _split_raw_segments(path_body):
        if segment == "..":
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_segment")
        if segment == ".":
            continue
        if segment.endswith((".", " ")):
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="reserved_device_name")
        if _is_windows_device_segment(segment):
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="reserved_device_name")


def validate_write_raw_path(raw: str) -> None:
    """Validate a raw output path string BEFORE calling `Path(raw)`."""
    validate_raw_path(raw)
    if raw.endswith(("/", "\\")):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_write_path")

    normalized = raw.replace("\\", "/")
    last_segment = normalized.rsplit("/", 1)[-1]
    if not last_segment or last_segment in {".", ".."}:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_write_path")
    if last_segment.startswith(TMP_DIR_PREFIX):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_segment")


def validate_single_segment(name: str) -> str:
    """Validate a single child filename/dir segment inside an already-resolved directory."""
    if not name or _has_forbidden_control_or_format(name):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_segment")
    if any(ch in name for ch in ("/", "\\", ":")):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_segment")
    if name in {".", ".."} or name.startswith(TMP_DIR_PREFIX):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="invalid_segment")
    if name.endswith((".", " ")) or _is_windows_device_segment(name):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="reserved_device_name")
    return name


def is_reparse_or_symlink(path: Path) -> bool:
    """Return True if `path` is a symlink or Windows reparse point (Python 3.11+ safe)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = int(getattr(st, "st_file_attributes", 0))
    return bool(_FILE_ATTRIBUTE_REPARSE_POINT and (file_attrs & _FILE_ATTRIBUTE_REPARSE_POINT))


def _match_root(candidate: Path, roots: tuple[Path, ...]) -> Path | None:
    for root in roots:
        try:
            if candidate.is_relative_to(root):
                return root
        except ValueError:
            continue
    return None


def _check_read_extension(
    path: Path,
    *,
    allow_manifest_json: bool,
    extra_extensions: frozenset[str] = frozenset(),
) -> None:
    suffix = path.suffix.lower()
    if suffix in ALLOWED_READ_EXTENSIONS or suffix in extra_extensions:
        return
    if allow_manifest_json and path.name.casefold() == MANIFEST_FILENAME.casefold():
        return
    raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="disallowed_extension")


def _check_file_size(path: Path, max_file_bytes: int) -> None:
    try:
        size = os.lstat(path).st_size
    except OSError as exc:
        raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE, reason_code="path_not_found") from exc
    if size > max_file_bytes:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")


def resolve_read_path(
    raw: str | Path,
    config: McpServerConfig,
    *,
    allow_dir: bool = True,
    allow_manifest_json: bool = False,
    extra_extensions: frozenset[str] = frozenset(),
) -> tuple[Path, Path]:
    """Validate and resolve a read path inside `config.roots`, returning `(resolved, root)`."""
    raw_str = str(raw)
    validate_raw_path(raw_str)

    try:
        resolved = Path(raw_str).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="path_not_found") from exc

    matched_root = _match_root(resolved, config.roots)
    if matched_root is None:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="outside_roots")

    if resolved.is_dir():
        if not allow_dir:
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="expected_file")
        return resolved, matched_root

    if not resolved.is_file():
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="unsupported_file_type")

    _check_read_extension(
        resolved,
        allow_manifest_json=allow_manifest_json,
        extra_extensions=extra_extensions,
    )
    _check_file_size(resolved, config.max_file_bytes)
    return resolved, matched_root


def _check_entry_resolves_in_root(entry: Path, config: McpServerConfig) -> Path:
    try:
        resolved = entry.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="symlink_escape") from exc
    if _match_root(resolved, config.roots) is None:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="symlink_escape")
    return resolved


def list_read_files(
    directory: str | Path,
    config: McpServerConfig,
    *,
    recursive: bool = True,
    allowed_extensions: frozenset[str] = ALLOWED_READ_EXTENSIONS,
) -> tuple[Path, ...]:
    """List readable files under `directory`, skipping `.vninv_tmp_*` entries.

    Every non-skipped file or directory symlink is resolved and checked against `config.roots`;
    any symlink escaping the sandbox aborts the entire call with `E_PATH_DENIED`.
    """
    resolved_dir, _ = resolve_read_path(directory, config, allow_dir=True)
    if not resolved_dir.is_dir():
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="expected_directory")

    collected: list[Path] = []
    seen: set[Path] = set()
    stack: list[Path] = [resolved_dir]

    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE) from exc

        for entry in entries:
            if entry.name.startswith(TMP_DIR_PREFIX):
                continue
            entry_path = Path(entry.path)
            resolved_entry = _check_entry_resolves_in_root(entry_path, config)
            if resolved_entry.is_dir():
                if recursive and resolved_entry not in seen:
                    seen.add(resolved_entry)
                    stack.append(resolved_entry)
                continue
            if not resolved_entry.is_file():
                continue
            if resolved_entry.suffix.lower() not in allowed_extensions:
                continue
            _check_file_size(resolved_entry, config.max_file_bytes)
            if resolved_entry not in seen:
                seen.add(resolved_entry)
                collected.append(resolved_entry)

    collected.sort(key=lambda p: p.as_posix())
    return tuple(collected)


def list_raw_dataset_entries(
    directory: Path,
    matched_root: Path,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """List ALL entries under `directory` WITHOUT skipping `.vninv_tmp_*` (for manifest_guard).

    Refuses any symlink or reparse point anywhere inside `directory` or outside `matched_root`.
    Returns `(sorted_files, sorted_dirs)`.
    """
    files: list[Path] = []
    dirs: list[Path] = []
    stack: list[Path] = [directory]

    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE) from exc

        for entry in entries:
            entry_path = Path(entry.path)
            if is_reparse_or_symlink(entry_path):
                raise McpToolError(
                    McpErrorCode.E_PATH_DENIED,
                    reason_code="symlink_in_manifest_path",
                )
            try:
                resolved_entry = entry_path.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise McpToolError(
                    McpErrorCode.E_PATH_DENIED,
                    reason_code="symlink_in_manifest_path",
                ) from exc
            try:
                in_root = resolved_entry.is_relative_to(matched_root)
            except ValueError:
                in_root = False
            if not in_root:
                raise McpToolError(
                    McpErrorCode.E_PATH_DENIED,
                    reason_code="symlink_escape",
                )
            if entry_path.is_dir():
                dirs.append(entry_path)
                stack.append(entry_path)
            elif entry_path.is_file():
                files.append(entry_path)

    files.sort(key=lambda p: p.as_posix())
    dirs.sort(key=lambda p: p.as_posix())
    return tuple(files), tuple(dirs)


def _resolve_write_target(raw: str | Path, config: McpServerConfig) -> tuple[Path, Path]:
    if config.read_only:
        raise McpToolError(McpErrorCode.E_READ_ONLY, reason_code="read_only_mode")

    raw_str = str(raw)
    validate_write_raw_path(raw_str)

    candidate = Path(raw_str)
    name = validate_single_segment(candidate.name)
    try:
        parent = candidate.parent.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="parent_not_found") from exc

    if not parent.is_dir():
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="parent_not_found")

    matched_root = _match_root(parent, config.roots)
    if matched_root is None:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="outside_roots")

    target = parent / name
    try:
        target_in_root = target.is_relative_to(matched_root)
    except ValueError:
        target_in_root = False
    if not target_in_root or target == matched_root:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="outside_roots")

    if os.path.lexists(target) or is_reparse_or_symlink(target):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="target_exists")

    return target, matched_root


def resolve_write_path(
    raw: str | Path,
    config: McpServerConfig,
    *,
    allowed_extensions: frozenset[str] | None = None,
) -> tuple[Path, Path]:
    """Validate a new non-existent output file path inside `config.roots` (no-overwrite)."""
    target, matched_root = _resolve_write_target(raw, config)
    if allowed_extensions is not None and target.suffix.lower() not in allowed_extensions:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="disallowed_extension")
    return target, matched_root


def resolve_write_dir(raw: str | Path, config: McpServerConfig) -> tuple[Path, Path]:
    """Validate a new non-existent output directory inside `config.roots` (no-overwrite)."""
    return _resolve_write_target(raw, config)


def atomic_write_bytes(
    raw: str | Path,
    data: bytes,
    config: McpServerConfig,
    *,
    allowed_extensions: frozenset[str] | None = None,
) -> Path:
    """Write a complete byte buffer exclusively to a new file (`open(..., 'xb')`)."""
    target, _ = resolve_write_path(raw, config, allowed_extensions=allowed_extensions)
    try:
        with target.open("xb") as fh:
            fh.write(data)
    except FileExistsError as exc:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="target_exists") from exc
    except OSError as exc:
        raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE) from exc
    return target


def make_staging_dir(target_dir: Path) -> Path:
    """Create a unique `.vninv_tmp_<token>` directory inside `target_dir.parent`."""
    for _ in range(8):
        candidate = target_dir.parent / f"{TMP_DIR_PREFIX}{secrets.token_hex(8)}"
        try:
            candidate.mkdir(mode=0o700, exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise McpToolError(McpErrorCode.E_INTERNAL, reason_code="staging_commit_failed")


def commit_staging_dir(staging_dir: Path, target_dir: Path) -> Path:
    """Finalize a staged output directory using `os.rename` (never `os.replace`)."""
    if os.path.lexists(target_dir):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="target_exists")
    try:
        os.rename(staging_dir, target_dir)
    except FileExistsError as exc:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="target_exists") from exc
    except OSError as exc:
        raise McpToolError(McpErrorCode.E_INTERNAL, reason_code="staging_commit_failed") from exc
    return target_dir


_USE_POSIX_HARDLINK: bool = os.name != "nt"


def commit_staging_file(staged_file: Path, target_file: Path, staging_dir: Path) -> Path:
    """Finalize a single staged output file atomically without overwriting `target_file`.

    On POSIX, `os.link` + `unlink` fails atomically with `FileExistsError` if `target_file`
    already exists. On Windows (`os.name == "nt"`), `os.rename` never overwrites an existing
    target and fails atomically with `FileExistsError`. Removes `staging_dir` once committed.
    """
    if os.path.lexists(target_file) or is_reparse_or_symlink(target_file):
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="target_exists")
    try:
        if _USE_POSIX_HARDLINK:
            os.link(staged_file, target_file)
            staged_file.unlink()
        else:
            os.rename(staged_file, target_file)
    except FileExistsError as exc:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="target_exists") from exc
    except OSError as exc:
        raise McpToolError(McpErrorCode.E_INTERNAL, reason_code="staging_commit_failed") from exc
    staging_dir.rmdir()
    return target_file


def _is_zip_entry_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _is_unsafe_zip_member(name: str) -> bool:
    normalized = name.replace("\\", "/")
    if not normalized or _has_forbidden_control_or_format(normalized):
        return True
    if normalized.startswith("/") or _ZIP_DRIVE_RE.match(normalized):
        return True
    for part in normalized.split("/"):
        if part == "..":
            return True
        if part and _is_windows_device_segment(part):
            return True
    return False


def _inspect_zip_stream(
    archive: zipfile.ZipFile,
    limits: ZipLimits,
    state: list[int],
    depth: int,
) -> None:
    # state = [total_decompressed_bytes, file_count]
    members = sorted(
        (info for info in archive.infolist() if not info.is_dir()),
        key=lambda info: info.filename,
    )
    for info in members:
        state[1] += 1
        if state[1] > limits.max_files:
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="zip_bomb")
        if _is_zip_entry_symlink(info) or _is_unsafe_zip_member(info.filename):
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="zip_slip")

        member_bytes = 0
        nested_buffer: io.BytesIO | None = (
            io.BytesIO() if info.filename.lower().endswith(".zip") else None
        )
        if nested_buffer is not None and depth + 1 > limits.max_nested_depth:
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="zip_bomb")

        try:
            with archive.open(info) as stream:
                while chunk := stream.read(_READ_CHUNK_BYTES):
                    member_bytes += len(chunk)
                    state[0] += len(chunk)
                    if member_bytes > limits.max_member_bytes or state[0] > limits.max_total_bytes:
                        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="zip_bomb")
                    if nested_buffer is not None:
                        nested_buffer.write(chunk)
        except McpToolError:
            raise
        except (
            zipfile.BadZipFile,
            RuntimeError,
            NotImplementedError,
            zlib.error,
            EOFError,
            OSError,
        ) as exc:
            raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE, reason_code="bad_zip") from exc

        # Check compression ratio against ACTUAL decompressed bytes, never trusting info.file_size.
        if (
            member_bytes > _RATIO_MIN_SIZE
            and member_bytes > max(info.compress_size, 1) * limits.max_ratio
        ):
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="zip_bomb")

        if nested_buffer is not None:
            nested_buffer.seek(0)
            try:
                with zipfile.ZipFile(nested_buffer) as nested_archive:
                    _inspect_zip_stream(nested_archive, limits, state, depth + 1)
            except McpToolError:
                raise
            except (zipfile.BadZipFile, OSError, ValueError) as exc:
                raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE, reason_code="bad_zip") from exc


def inspect_zip_safety(
    source: bytes | Path,
    *,
    limits: ZipLimits | None = None,
    max_file_bytes: int | None = None,
) -> None:
    """Inspect a ZIP archive for Zip-Slip, symlinks, and Zip-Bombs using actual byte counting."""
    effective_limits = limits if limits is not None else ZipLimits()
    if isinstance(source, Path):
        if max_file_bytes is not None:
            _check_file_size(source, max_file_bytes)
        zip_target: Path | io.BytesIO = source
    else:
        if max_file_bytes is not None and len(source) > max_file_bytes:
            raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")
        zip_target = io.BytesIO(source)

    try:
        with zipfile.ZipFile(zip_target) as archive:
            _inspect_zip_stream(archive, effective_limits, [0, 0], depth=0)
    except McpToolError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise McpToolError(McpErrorCode.E_INPUT_UNREADABLE, reason_code="bad_zip") from exc
