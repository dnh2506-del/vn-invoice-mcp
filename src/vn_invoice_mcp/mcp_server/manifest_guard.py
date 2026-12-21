"""Shadow manifest verification (`--shadow-only` & `redact='off'`) and TOCTOU guards.

Explicit security boundaries & accepted limits:
- Layer 1 (manifest integrity): `shadow.manifest.json` proves integrity against accidental use
  of real data; it does NOT stop an intentional adversary who already has write access to a
  configured sandbox root and can forge both data files and the manifest.
- Layer 2 (defense in depth): checks ONLY structured tax-ID / CCCD XML tags (sourced from
  `einvoice.fieldmap.PARTY_TAGS`), mapped/labeled MST/CCCD spreadsheet columns (sourced from
  `recon.profiles.DEFAULT_FIELD_CATALOG`), and explicitly labeled MST/CCCD text tokens. It does
  NOT blindly scan free-text notes or 10-digit monetary/phone/account columns (to avoid false
  positives). Accepted limit: an MST hidden inside a free-text note is not caught by Layer 2;
  Layer 1 remains the primary gate.
"""

from __future__ import annotations

import hmac
import json
import os
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from pydantic import ValidationError

from vn_invoice_mcp.core.ids import normalize_tax_code
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.einvoice.fieldmap import PARTY_TAGS
from vn_invoice_mcp.einvoice.xml_safe import local_name, parse_xml_safe
from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.sandbox import (
    is_reparse_or_symlink,
    list_raw_dataset_entries,
    resolve_read_path,
)
from vn_invoice_mcp.recon.profiles import DEFAULT_FIELD_CATALOG
from vn_invoice_mcp.shadow.manifest import LEAK_REPORT_FILENAME, MANIFEST_FILENAME, sha256_bytes
from vn_invoice_mcp.shadow.models import ShadowManifest

_T = TypeVar("_T")

_STRUCTURED_XML_ID_TAGS: frozenset[str] = frozenset(
    {
        *(tag.upper() for tag in PARTY_TAGS["tax_code"]),
        "CCCD",
        "CMND",
    }
)
_TABULAR_ID_HEADERS: frozenset[str] = frozenset(
    {
        *(normalize_text(s) for s in DEFAULT_FIELD_CATALOG["tax_code"].synonyms),
        *(normalize_text(s) for s in DEFAULT_FIELD_CATALOG["cccd"].synonyms),
        "tax_code",
        "tax code",
        "cccd",
        "cmnd",
        "mst",
        "seller_tax_code",
        "buyer_tax_code",
        "company_tax_code",
        "personal_id",
    }
)
_LABELED_TAX_OR_CCCD_RE = re.compile(
    r"(?i)(?:mã\s*số\s*thuế|ma\s*so\s*thue|\bmst\b|tax\s*(?:code|id)|"
    r"số\s*định\s*danh|so\s*dinh\s*danh|\bcccd\b|\bcmnd\b)"
    r"[\s:=#-]{0,6}(\d{10}(?:-\d{3})?|\d{12})(?!\d)"
)
_HEX_64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_READ_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class VerifiedFile:
    """Single resolved file with optional manifest-pinned SHA-256 digest."""

    path: Path
    root: Path
    expected_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class VerifiedSources:
    """Outcome of all-or-nothing source policy verification for a single tool invocation."""

    paths: tuple[Path, ...]
    manifest_verified: bool
    file_hashes: dict[Path, str]
    allow_unredacted: bool


def _normalize_manifest_rel(rel_path: str) -> str:
    cleaned = rel_path.replace("\\", "/").lstrip("./")
    if os.name == "nt":
        return cleaned.casefold()
    return cleaned


def _verify_no_symlink_chain(path: Path, matched_root: Path, error_code: McpErrorCode) -> None:
    """Verify `path` and every ancestor strictly below `matched_root` are non-symlink/reparse."""
    if os.path.islink(path) or is_reparse_or_symlink(path):
        raise McpToolError(error_code, reason_code="symlink_in_manifest_path")

    current = path.parent
    while current != matched_root:
        if os.path.islink(current) or is_reparse_or_symlink(current):
            raise McpToolError(error_code, reason_code="symlink_in_manifest_path")
        if current.parent == current:
            raise McpToolError(error_code, reason_code="outside_roots")
        current = current.parent


def _find_manifest_dir(
    target: Path,
    matched_root: Path,
    error_code: McpErrorCode,
) -> Path:
    start_dir = target if target.is_dir() else target.parent
    current = start_dir
    while True:
        candidate = current / MANIFEST_FILENAME
        if os.path.lexists(candidate):
            _verify_no_symlink_chain(candidate, matched_root, error_code)
            try:
                resolved = candidate.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise McpToolError(error_code, reason_code="manifest_invalid") from exc
            try:
                in_root = resolved.is_relative_to(matched_root)
            except ValueError:
                in_root = False
            if not in_root:
                raise McpToolError(error_code, reason_code="symlink_in_manifest_path")
            if not resolved.is_file():
                raise McpToolError(error_code, reason_code="manifest_invalid")
            return current

        if current == matched_root or current.parent == current:
            break
        current = current.parent

    raise McpToolError(error_code, reason_code="manifest_missing")


def _load_manifest(
    manifest_path: Path,
    *,
    max_file_bytes: int,
    error_code: McpErrorCode,
) -> tuple[ShadowManifest, dict[str, str], str, str | None]:
    try:
        size = os.lstat(manifest_path).st_size
    except OSError as exc:
        raise McpToolError(error_code, reason_code="manifest_missing") from exc
    if size > max_file_bytes:
        raise McpToolError(error_code, reason_code="manifest_invalid")

    try:
        raw = manifest_path.read_bytes()
        manifest_raw_sha = sha256_bytes(raw)
        payload = json.loads(raw.decode("utf-8"))
        manifest_report_sha: str | None = None
        if isinstance(payload, dict) and "report_sha256" in payload:
            raw_rep_sha = payload.pop("report_sha256")
            if not isinstance(raw_rep_sha, str) or not _HEX_64_RE.fullmatch(raw_rep_sha):
                raise McpToolError(error_code, reason_code="manifest_invalid")
            manifest_report_sha = raw_rep_sha.lower()
        manifest = ShadowManifest.model_validate(payload)
    except McpToolError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise McpToolError(error_code, reason_code="manifest_invalid") from exc

    if manifest.is_synthetic is not True or not manifest.files:
        raise McpToolError(error_code, reason_code="manifest_invalid")

    normalized_map: dict[str, str] = {}
    for rel_key, digest in manifest.files.items():
        if not rel_key or not isinstance(digest, str) or not _HEX_64_RE.fullmatch(digest):
            raise McpToolError(error_code, reason_code="manifest_invalid")
        norm_key = _normalize_manifest_rel(rel_key)
        if norm_key in normalized_map:
            raise McpToolError(error_code, reason_code="manifest_invalid")
        normalized_map[norm_key] = digest.lower()

    return manifest, normalized_map, manifest_raw_sha, manifest_report_sha


def _verify_leak_report_file(
    file_path: Path,
    matched_root: Path,
    *,
    max_file_bytes: int,
    manifest_raw_sha256: str,
    manifest_report_sha256: str | None,
    error_code: McpErrorCode,
) -> None:
    """Validate companion M7 `leak_report.json` under all 5 compatibility conditions."""
    # 1. No symlink / reparse point on file or any ancestor below matched_root.
    _verify_no_symlink_chain(file_path, matched_root, error_code)

    # 2. Resolved path stays inside matched_root.
    try:
        resolved = file_path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise McpToolError(error_code, reason_code="symlink_in_manifest_path") from exc
    try:
        in_root = resolved.is_relative_to(matched_root)
    except ValueError:
        in_root = False
    if not in_root or not resolved.is_file():
        raise McpToolError(error_code, reason_code="symlink_in_manifest_path")

    # 3. Bounded size <= max_file_bytes.
    try:
        size = os.lstat(resolved).st_size
    except OSError as exc:
        raise McpToolError(error_code, reason_code="manifest_invalid") from exc
    if size > max_file_bytes:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")

    try:
        with resolved.open("rb") as fh:
            raw = fh.read(max_file_bytes + 1)
    except OSError as exc:
        raise McpToolError(error_code, reason_code="manifest_invalid") from exc
    if len(raw) > max_file_bytes:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")

    # 4. Valid UTF-8 JSON object.
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise McpToolError(error_code, reason_code="manifest_invalid") from exc
    if not isinstance(payload, dict):
        raise McpToolError(error_code, reason_code="manifest_invalid")

    # 5. Hash integrity checks using hmac.compare_digest.
    if manifest_report_sha256 is not None:
        actual_raw_sha = sha256_bytes(raw)
        if not hmac.compare_digest(actual_raw_sha, manifest_report_sha256):
            raise McpToolError(error_code, reason_code="hash_mismatch")

    embedded_manifest_sha = payload.get("manifest_sha256")
    if (
        isinstance(embedded_manifest_sha, str)
        and embedded_manifest_sha
        and (
            not _HEX_64_RE.fullmatch(embedded_manifest_sha)
            or not hmac.compare_digest(embedded_manifest_sha.lower(), manifest_raw_sha256.lower())
        )
    ):
        raise McpToolError(error_code, reason_code="hash_mismatch")

    embedded_report_sha = payload.get("report_sha256")
    if isinstance(embedded_report_sha, str) and embedded_report_sha:
        if not _HEX_64_RE.fullmatch(embedded_report_sha):
            raise McpToolError(error_code, reason_code="hash_mismatch")
        unsigned_payload = dict(payload)
        unsigned_payload.pop("report_sha256", None)
        import unicodedata

        canonical = unicodedata.normalize(
            "NFC",
            json.dumps(unsigned_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
        )
        recomputed = sha256_bytes(canonical.encode("utf-8"))
        if not hmac.compare_digest(recomputed, embedded_report_sha.lower()):
            raise McpToolError(error_code, reason_code="hash_mismatch")


def _read_bounded_sha256(path: Path, max_file_bytes: int, error_code: McpErrorCode) -> str:
    try:
        size = os.lstat(path).st_size
    except OSError as exc:
        raise McpToolError(error_code, reason_code="hash_mismatch") from exc
    if size > max_file_bytes:
        raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")

    import hashlib

    digest = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as fh:
            while chunk := fh.read(_READ_CHUNK_BYTES):
                total += len(chunk)
                if total > max_file_bytes:
                    raise McpToolError(McpErrorCode.E_PATH_DENIED, reason_code="file_too_large")
                digest.update(chunk)
    except McpToolError:
        raise
    except OSError as exc:
        raise McpToolError(error_code, reason_code="hash_mismatch") from exc
    return digest.hexdigest()


def verify_shadow_manifest(
    target: Path,
    matched_root: Path,
    *,
    max_file_bytes: int,
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> dict[Path, str]:
    """Verify `target` (file or directory) against `shadow.manifest.json` (Layer 1).

    For directories, lists ALL raw entries WITHOUT skipping `.vninv_tmp_*`, excludes
    `shadow.manifest.json`, and allows sibling `leak_report.json` ONLY when all 5 M7
    compatibility & integrity checks pass. Any other unlisted file or stray directory fails closed.
    Returns mapping of `{resolved_file_path: verified_sha256}`.
    """
    manifest_dir = _find_manifest_dir(target, matched_root, error_code)
    manifest_path = manifest_dir / MANIFEST_FILENAME
    _, files_map, manifest_raw_sha, manifest_report_sha = _load_manifest(
        manifest_path, max_file_bytes=max_file_bytes, error_code=error_code
    )

    verified_hashes: dict[Path, str] = {}
    if target.is_dir():
        raw_files, raw_dirs = list_raw_dataset_entries(target, matched_root)
        # Every subdirectory must contain at least one listed file (no stray .vninv_tmp_* dirs).
        listed_dir_prefixes: set[str] = set()
        for norm_rel in files_map:
            parts = norm_rel.split("/")
            for i in range(1, len(parts)):
                listed_dir_prefixes.add("/".join(parts[:i]))

        for sub_dir in raw_dirs:
            rel_dir = _normalize_manifest_rel(sub_dir.relative_to(manifest_dir).as_posix())
            if rel_dir not in listed_dir_prefixes:
                raise McpToolError(error_code, reason_code="unlisted_file")

        manifest_norm_name = _normalize_manifest_rel(MANIFEST_FILENAME)
        leak_report_norm_name = _normalize_manifest_rel(LEAK_REPORT_FILENAME)
        for file_path in raw_files:
            rel_posix = file_path.relative_to(manifest_dir).as_posix()
            norm_rel = _normalize_manifest_rel(rel_posix)
            if norm_rel == manifest_norm_name:
                continue
            if norm_rel == leak_report_norm_name and norm_rel not in files_map:
                _verify_leak_report_file(
                    file_path,
                    matched_root,
                    max_file_bytes=max_file_bytes,
                    manifest_raw_sha256=manifest_raw_sha,
                    manifest_report_sha256=manifest_report_sha,
                    error_code=error_code,
                )
                continue
            expected = files_map.get(norm_rel)
            if expected is None:
                raise McpToolError(error_code, reason_code="unlisted_file")
            actual = _read_bounded_sha256(file_path, max_file_bytes, error_code)
            if not hmac.compare_digest(actual, expected):
                raise McpToolError(error_code, reason_code="hash_mismatch")
            verified_hashes[file_path] = expected

        # If verifying the manifest root dir itself, ensure no listed file is missing.
        if target == manifest_dir and len(verified_hashes) != len(files_map):
            raise McpToolError(error_code, reason_code="manifest_invalid")
        return verified_hashes

    # Single file verification.
    _verify_no_symlink_chain(target, matched_root, error_code)
    rel_posix = target.relative_to(manifest_dir).as_posix()
    norm_rel = _normalize_manifest_rel(rel_posix)
    expected = files_map.get(norm_rel)
    if expected is None:
        raise McpToolError(error_code, reason_code="unlisted_file")
    actual = _read_bounded_sha256(target, max_file_bytes, error_code)
    if not hmac.compare_digest(actual, expected):
        raise McpToolError(error_code, reason_code="hash_mismatch")
    verified_hashes[target] = expected
    return verified_hashes


def is_non_synthetic_tax_or_cccd(raw: str) -> bool:
    """Return True if a structured MST/CCCD value does not carry the synthetic `99` prefix."""
    normalized = normalize_tax_code(raw)
    digits = normalized.replace("-", "")
    if len(digits) not in (10, 12, 13) or not digits.isdigit():
        return False
    return not digits.startswith("99")


def check_xml_bytes_synthetic_ids(
    data: bytes,
    *,
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> None:
    """Layer 2: inspect ONLY structured MST/CCCD XML tags from `einvoice.fieldmap`."""
    parsed = parse_xml_safe(data, source_ref="shadow-check")
    if not parsed.ok or parsed.root is None:
        return
    for elem in parsed.root.iter():
        lname = local_name(elem).upper()
        if lname not in _STRUCTURED_XML_ID_TAGS:
            continue
        text = (elem.text or "").strip()
        if text and is_non_synthetic_tax_or_cccd(text):
            raise McpToolError(error_code, reason_code="real_id_detected")


def check_tabular_synthetic_ids(
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
    *,
    mapped_id_cols: Collection[int] = (),
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> None:
    """Layer 2: inspect ONLY MST/CCCD columns (never amounts, phones, or bank accounts)."""
    id_cols = set(mapped_id_cols)
    for idx, header in enumerate(headers):
        if normalize_text(str(header)) in _TABULAR_ID_HEADERS:
            id_cols.add(idx)

    if not id_cols:
        return

    for row in rows:
        for col_idx in id_cols:
            if col_idx >= len(row):
                continue
            cell = row[col_idx]
            if cell is None:
                continue
            text = str(cell).strip()
            if text and is_non_synthetic_tax_or_cccd(text):
                raise McpToolError(error_code, reason_code="real_id_detected")


def check_labeled_text_synthetic_ids(
    text: str,
    *,
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> None:
    """Layer 2: inspect ONLY ID tokens explicitly preceded by an MST/CCCD label."""
    for match in _LABELED_TAX_OR_CCCD_RE.finditer(text):
        if is_non_synthetic_tax_or_cccd(match.group(1)):
            raise McpToolError(error_code, reason_code="real_id_detected")


def read_verified_bytes(
    path: Path,
    expected_sha256: str,
    *,
    max_file_bytes: int,
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> bytes:
    """Single-read TOCTOU-safe loader: read bounded bytes once, then verify SHA-256."""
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

    actual = sha256_bytes(data)
    if not hmac.compare_digest(actual, expected_sha256.lower()):
        raise McpToolError(error_code, reason_code="toctou_hash_mismatch")
    return data


def run_with_two_pass_hash(
    path: Path,
    expected_sha256: str,
    reader: Callable[[Path], _T],
    *,
    max_file_bytes: int,
    error_code: McpErrorCode = McpErrorCode.E_SHADOW_ONLY,
) -> _T:
    """Hash before AND after calling a path-only loader; discard result on any mismatch."""
    expected = expected_sha256.lower()
    before_hash = _read_bounded_sha256(path, max_file_bytes, error_code)
    if not hmac.compare_digest(before_hash, expected):
        raise McpToolError(error_code, reason_code="toctou_hash_mismatch")

    result = reader(path)

    after_hash = _read_bounded_sha256(path, max_file_bytes, error_code)
    if not hmac.compare_digest(after_hash, expected) or not hmac.compare_digest(
        before_hash, after_hash
    ):
        raise McpToolError(error_code, reason_code="toctou_hash_mismatch")
    return result


def verify_sources_policy(
    paths: Sequence[str | Path],
    config: McpServerConfig,
    *,
    is_generate_shadow: bool = False,
) -> VerifiedSources:
    """Enforce all-or-nothing `--shadow-only` and `redact='off'` gates across all inputs."""
    if config.shadow_only and is_generate_shadow:
        raise McpToolError(McpErrorCode.E_SHADOW_ONLY, reason_code="shadow_generate_disabled")

    resolved_items: list[tuple[Path, Path]] = [
        resolve_read_path(raw_path, config, allow_dir=True) for raw_path in paths
    ]

    needs_manifest = config.shadow_only or (
        config.redact_mode == "off" and not config.allow_data_leaves_machine
    )
    if not needs_manifest:
        return VerifiedSources(
            paths=tuple(item[0] for item in resolved_items),
            manifest_verified=False,
            file_hashes={},
            allow_unredacted=config.redact_mode == "off" and config.allow_data_leaves_machine,
        )

    error_code = McpErrorCode.E_SHADOW_ONLY if config.shadow_only else McpErrorCode.E_REDACT_DENIED
    combined_hashes: dict[Path, str] = {}
    for resolved_path, matched_root in resolved_items:
        hashes = verify_shadow_manifest(
            resolved_path,
            matched_root,
            max_file_bytes=config.max_file_bytes,
            error_code=error_code,
        )
        combined_hashes.update(hashes)

    return VerifiedSources(
        paths=tuple(item[0] for item in resolved_items),
        manifest_verified=True,
        file_hashes=combined_hashes,
        allow_unredacted=True,
    )
